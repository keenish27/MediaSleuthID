"""Accuracy test: compare the app's matches with an answer key confirmed by the user.

    python -m mediasleuth.scorecard make-key FOLDER
    python -m mediasleuth.scorecard read FOLDER
    python -m mediasleuth.scorecard run FOLDER [--seasons 1,2] [--ignore-subtitles]

FOLDER is a folder inside Input, as the Home page shows it. Everything comes from what the
app has saved, so no keys are needed. An answer is never taken from a file's name alone.
"""

import argparse
import csv
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from .matching import StopDownloads, match_with_downloads, solve
from .media import read_clues
from .models import FileClues, MatchResult, VideoFile
from .picture import read_screen
from .runner import (Group, all_episodes, build_groups, chosen_episodes, no_others_key, none_key,
                     read_free_clues)
from .scan import InputUnavailable, scan_input
from .screen import credits_fit
from .speech import MODEL, read_speech
from .store import Store
from .tmdb import ServiceError, Tmdb

COLUMNS = ("file", "answer", "status", "evidence")  # status: confirmed, unsettled or empty
_CODE = re.compile(r"S(\d{1,2})E(\d{1,3})", re.IGNORECASE)


class NotReady(Exception):
    """Something is missing. The message says what."""


@dataclass(frozen=True)
class Report:
    free: dict[str, int]
    downloads: dict[str, int] | None  # None until every subtitle needed is saved
    results: list[tuple[str, str, MatchResult, MatchResult | None]]  # file, answer, free, downloads
    left_out: list[str]
    downloaded: list[str]
    not_saved: str = ""
    # the app starts with everything saved, which can give a different result from a first run
    saved: dict[str, int] = field(default_factory=dict)
    saved_results: list[tuple[str, str, MatchResult]] = field(default_factory=list)


def score(results: list[MatchResult], key: dict[str, str]) -> dict[str, int]:
    counts = dict.fromkeys(("strong_right", "strong_wrong", "likely_right", "likely_wrong",
                            "unsure_guess_right", "unsure_other"), 0)
    for result in results:
        right = result.episode is not None and result.episode.code == key[result.file_key]
        if result.strong or result.likely:
            kind = "strong" if result.strong else "likely"
            counts[f"{kind}_{'right' if right else 'wrong'}"] += 1
        else:
            counts["unsure_guess_right" if right else "unsure_other"] += 1
    return counts


# --- the answer key

def make_key(store: Store, tmdb: Tmdb, key_path: Path, folder: str) -> None:
    """Add this folder's files to the key; settle those whose name and credits agree."""
    group, input_dir = _group(store, tmdb, folder)
    rows = _read_key(key_path)
    whole_show = all_episodes(group, tmdb)
    for file in group.files:
        name = str(file.path.relative_to(input_dir))
        if rows.get(name, {}).get("status"):
            continue
        saved = store.get_clues(file)
        fit = credits_fit(saved.screen, whole_show) if saved and saved.screen else None
        found = _CODE.search(file.path.stem)
        named = f"S{int(found[1]):02d}E{int(found[2]):02d}" if found else None
        agree = fit is not None and fit == {named}
        evidence = "No credits read" if fit is None else (
            f"Credits fit {', '.join(sorted(fit)) or 'no episode'}")
        rows[name] = {"file": name, "answer": named if agree else "",
                      "status": "confirmed" if agree else "", "evidence": evidence}
    with key_path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, COLUMNS)
        writer.writeheader()
        writer.writerows(rows.values())


def _read_key(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as file:
        return {row["file"]: row for row in csv.DictReader(file)}


# --- reading and scoring

def read(store: Store, tmdb: Tmdb, key_path: Path, folder: str,
         read_clues: Callable = read_clues, read_screen: Callable = read_screen,
         read_speech: Callable | None = None, ignore_subtitles: bool = False,
         log: Callable[[str], None] = print) -> None:
    """Read the clues the app would need, in its order, and save them."""
    group, _ = _group(store, tmdb, folder)
    clues = {}
    for file in group.files:
        found = store.get_clues(file)
        if found is None:
            found = read_clues(file.path)
            store.save_clues(file, found)
        clues[file.key] = replace(found, dialogue="") if ignore_subtitles else found
    read_free_clues(group, clues, (chosen_episodes(group, tmdb), all_episodes(group, tmdb), {}),
                    read_screen, read_speech, store.add_reading, log, lambda *progress: None)


def run(store: Store, tmdb: Tmdb, key_path: Path, folder: str, seasons: tuple[int, ...] = (),
        ignore_subtitles: bool = False) -> Report:
    """Score a folder with free clues only, then with downloads replayed from saved ones."""
    group, input_dir = _group(store, tmdb, folder)
    if seasons:
        group = replace(group, seasons=seasons)
    names = {f.key: str(f.path.relative_to(input_dir)) for f in group.files}
    rows = _read_key(key_path)
    open_answers = [name for name in names.values()
                    if rows.get(name, {}).get("status") not in ("confirmed", "unsettled")]
    if open_answers:
        raise NotReady("The answer key isn't confirmed for: " + ", ".join(open_answers))
    left_out = [name for name in names.values() if rows[name]["status"] == "unsettled"]
    key = {k: rows[name]["answer"] for k, name in names.items() if name not in left_out}

    # every file is matched, as in the app, but only settled ones are scored
    episodes, whole_show = chosen_episodes(group, tmdb), all_episodes(group, tmdb)
    clues = _replay(group, store, ignore_subtitles, (episodes, whole_show, {}))
    free = solve(clues, episodes, {}, group.show, whole_show)
    not_saved = []

    replayed = Counter()

    def fetch(episode, known_none=none_key):
        versions = store.get_references(group.tmdb_id, episode.code)[replayed[episode.code]:]
        if versions:
            replayed[episode.code] += 1
            return versions[0]
        if store.get_cached(known_none(group.tmdb_id, episode.code), 10**12) is None:
            not_saved.append(episode.code)
            raise StopDownloads
        return None

    outcome = match_with_downloads(
        clues, episodes, {}, fetch, store.get_setting("confirm_likely") != "1",
        show=group.show, whole_show=whole_show,
        fetch_other=lambda episode: fetch(episode, no_others_key))
    after = {} if not_saved else {r.file_key: r for r in outcome.results}
    versions = {e.code: store.get_references(group.tmdb_id, e.code)
                for e in episodes}
    again = [r for r in solve(clues, episodes, {c: v for c, v in versions.items() if v},
                              group.show, whole_show) if r.file_key in key]
    scored = [r for r in free if r.file_key in key]
    return Report(
        score(scored, key), score([after[k] for k in key], key) if after else None,
        [(names[r.file_key], key[r.file_key], r, after.get(r.file_key)) for r in scored],
        left_out, outcome.downloaded, "".join(not_saved), score(again, key),
        [(names[r.file_key], key[r.file_key], r) for r in again])


def _replay(group: Group, store: Store, ignore_subtitles: bool, known) -> dict[str, FileClues]:
    """The clues the app would have gathered, taken from what is saved."""
    saved = {}
    for file in group.files:
        saved[file.key] = store.get_clues(file)
        if saved[file.key] is None:
            raise NotReady(f"{file.path.name} hasn't been read. Use read first.")

    def reader(field: str, what: str) -> Callable:
        def found(path: Path):
            value = getattr(saved[str(path)], field)
            if value is None:
                raise NotReady(f"{path.name}: its {what} hasn't been read. Use read first.")
            return value
        return found

    clues = {key: replace(c, dialogue="" if ignore_subtitles else c.dialogue,
                          screen=None, spoken=None) for key, c in saved.items()}
    read_free_clues(group, clues, known, reader("screen", "picture"), reader("spoken", "speech"),
                    lambda *reading: None, lambda text: None, lambda *progress: None)
    return clues


def _group(store: Store, tmdb: Tmdb, folder: str) -> tuple[Group, Path]:
    input_dir = Path(store.get_setting("input_dir") or "")
    files: list[VideoFile] = [f for f in scan_input(input_dir) if f.folder == folder]
    if not files:
        raise NotReady(f"There is no folder {folder} with videos in {input_dir}")
    [group] = build_groups(files, store, tmdb)
    if not group.ready:
        raise NotReady(f"{folder}: {group.problem}")
    return group, input_dir


def _show(report: Report) -> None:
    for name, answer, free, after in report.results:
        for label, r in (("free", free), ("with downloads", after)):
            if r is None:
                continue
            kind = "strong" if r.strong else "likely" if r.likely else "unsure"
            guess = r.episode.code if r.episode else "none"
            clues = ", ".join(f"{c.kind} {c.code}" for c in r.clues) or "no clues"
            print(f"{'ok   ' if guess == answer else 'WRONG'} {name} [{label}] {kind} {guess}, "
                  f"answer {answer}. {r.reason} ({clues})")
    print("Free clues only:", report.free)
    print("With downloads:", report.downloads
          or f"not complete, because {report.not_saved} isn't saved yet")
    print("With everything saved so far:", report.saved)
    for name, answer, r in report.saved_results:
        if r.strong and r.episode.code != answer:
            print(f"WRONG {name} [everything saved] strong {r.episode.code}, answer {answer}. "
                  f"{r.reason}")
    print("Downloads used:", ", ".join(report.downloaded) or "none")
    print("Left out, answer not settled:", ", ".join(report.left_out) or "none")


def main() -> None:
    parser = argparse.ArgumentParser(prog="mediasleuth.scorecard")
    parser.add_argument("action", choices=("make-key", "read", "run"))
    parser.add_argument("folder")
    parser.add_argument("--seasons", default="", help="for run: for example 1,2")
    parser.add_argument("--ignore-subtitles", action="store_true")
    options = parser.parse_args()
    data = Path("data").resolve()
    store = Store(data / "app.db")
    place = (store, Tmdb(None, store), data / "answer-key.csv", options.folder)
    try:
        if options.action == "make-key":
            make_key(*place)
        elif options.action == "read":
            model = data / "models" / MODEL
            read(*place, read_speech=lambda path: read_speech(path, model),
                 ignore_subtitles=options.ignore_subtitles)
        else:
            seasons = tuple(int(n) for n in options.seasons.split(",") if n)
            _show(run(*place, seasons=seasons, ignore_subtitles=options.ignore_subtitles))
    except (NotReady, ServiceError, InputUnavailable) as problem:
        raise SystemExit(str(problem)) from None


if __name__ == "__main__":
    main()
