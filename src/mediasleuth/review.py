"""What the review list shows, and where approved files would go. Nothing here moves a file."""

import os
import re
import stat
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePath

from .matching import (CLUE_LABELS, NEEDS_SUBTITLES, NO_MATCH, NOTHING_COMPARED, ONLY_LEFT, SPOKEN_STRONG_DIALOGUE,
                       STRONG_DIALOGUE, TOO_CLOSE, WAITING)
from .models import Episode, FileClues, MatchResult, Move, Pick, ReviewRow, Show, Title
from .mover import is_protected, unchanged
from .names import edition_from
from .naming import JELLYFIN, PLEX, PLEX_FLAT, CannotName, name_key
from .own_names import Names
from .scan import VIDEO_EXTENSIONS
from .screen import credits_begun, credits_fit, titles_shown

CHOICE = "Your choice"
CLUE_KINDS = {"title-card": ("title",), "credits": ("credits", "shared credits"),
              "what-is-said": ("summary", "subtitles"), "length": ("length",)}
SAME_NAME = "Another included file would get this same name, so neither will move."
_PARTS_DIFFER = "Its parts have different formats, so they may not play as one video."
CHANGED = "This file has changed since it was matched. Press Match again."
NOW_MOVIE = "This is now marked as a movie. Press Match again to match it as one."
NOW_OTHER = "You changed its show or season, so its match is out of date. Press Match again."
NOT_MOVIE = ("This is no longer marked as a movie, so its match is out of date. Say what it is on Home, "
             "then press Match again.")
_CUE_LINE = re.compile(r"^\s*(\d+|.*-->.*)?\s*$")
_TAG = re.compile(r"<[^<>]*>|\{[^{}]*\}")


@dataclass(frozen=True)
class Item:
    row: ReviewRow
    kind: str
    ticked: bool
    default: bool  # whether it would be ticked if the user hadn't said
    can_tick: bool
    choice: str
    why: str
    notes: tuple[str, ...]  # why it isn't selected
    guesses: tuple[Title, ...]  # the one or two best answers
    stopped: str = ""  # why it can't be approved until it is matched again

    @property
    def id(self) -> int:
        return self.row.id

    @property
    def could_use_key(self) -> bool:
        return self.kind == "Unsure" and bool(self.row.group.get("wants_key"))

    @property
    def seen(self) -> str:
        """Identifies the match on the page, so that a newer one is noticed."""
        pick = pick_of(self.row)
        return pick.seen if pick else ""


@dataclass(frozen=True)
class Section:
    title: str
    group: dict
    items: list[Item]

    @property
    def counts(self) -> dict[str, int]:
        kinds = [item.kind for item in self.items]
        return {kind: kinds.count(kind) for kind in ("Strong", "Likely", "Unsure", NEEDS_SUBTITLES, CHOICE)
                if kind in kinds}


@dataclass(frozen=True)
class Existing:
    size: int
    mtime_ns: int

    @property
    def seen(self) -> str:
        return f"{self.size}:{self.mtime_ns}"


@dataclass(frozen=True)
class Planned:
    item: Item
    destination: Path | None
    problem: str = ""
    warning: str = ""
    existing: Existing | None = None  # it can move only by replacing this


def pick_of(row: ReviewRow) -> Pick | None:
    """The user's choice, or else the app's match."""
    if row.pick:
        return row.pick
    if not row.result.episode:
        return None
    return Pick((row.result.episode,), part=row.result.part,
                edition=edition_from(row.file.names) if is_movie(row) else "")


def is_movie(row: ReviewRow) -> bool:
    return row.group.get("kind") == "movie"


def title_id(row: ReviewRow) -> int | None:
    """TMDB's number for the movie it is, or for its show."""
    if not is_movie(row):
        return row.group["tmdb_id"]
    pick = pick_of(row)
    return pick.episodes[0].tmdb_id if pick else None


def place_for(row: ReviewRow, show: Show | None, names: Names) -> PurePath:
    """Where the file would go inside Finished. Raises CannotName. Movies need no show."""
    pick, suffix = pick_of(row), row.file.path.suffix
    if is_movie(row):
        return names.movie_path(pick.episodes[0], suffix, pick.typed, pick.part, pick.edition)
    return names.tv_path(show, pick, suffix)


def current(row: ReviewRow) -> bool | None:
    """Whether the file is still the one that was matched. None means it isn't there."""
    return unchanged(row.file.path, row.file.size, row.file.mtime_ns)


def build(rows: Sequence[ReviewRow], approved: Callable[[int], dict[str, Path]],
          marked: Callable[[str], bool], away: bool = False,
          chosen: Callable[[str], dict | None] = lambda folder: None) -> list[Section]:
    """`marked` says whether a folder is marked as movies now, `chosen` is what the user chose for it, and `away`
    whether Input can't be opened. Then no file is looked at, because each could take long."""
    sections: dict[str, Section] = {}
    done = {id: approved(id) if id is not None else {} for id in map(title_id, rows)}
    for row in rows:
        same = None if away else current(row)
        if same is None and not away:
            continue
        section = sections.setdefault(row.group["title"], Section(row.group["title"], row.group, []))
        section.items.append(as_item(row, done[title_id(row)], same, marked(row.file.folder),
                                     chosen(row.file.folder)))
    for section in sections.values():
        section.items.sort(key=_attention)
    return sorted(sections.values(), key=lambda section: section.group.get("kind") == "movie")


def _attention(item: Item) -> int:
    """What needs a look comes first. It goes by the app's match, so a row stays put when the user chooses."""
    kind = kind_of(item.row.result)
    return {"Likely": 0, "Strong": 3, NEEDS_SUBTITLES: 4}.get(kind, 1 if item.row.result.episode else 2)


def as_item(row: ReviewRow, done: dict[str, Path], same: bool | None, marked: bool = False,
            choice: dict | None = None) -> Item:
    """`done` holds what is already in Finished. `same` is whether the file is unchanged, or None if its
    drive is away.

    `marked` is whether the file is marked as a movie now, and `choice` what the user chose for its folder.
    """
    pick, result = pick_of(row), row.result
    refused = not row.pick and pick is not None and any(e.code in row.rejected for e in pick.episodes)
    kind = CHOICE if row.pick else "Unsure" if refused else kind_of(result)
    codes = pick.codes if pick else ()
    notes = []
    stopped = CHANGED if same is False else ""
    if same is not False and marked != is_movie(row):
        stopped = NOW_MOVIE if marked else NOT_MOVIE
    elif same is not False and not marked and _other_show(row, choice):
        stopped = NOW_OTHER
    if stopped:
        notes.append(stopped)
    copies = [f"{_called(pick, code)} is already in Finished, as {done[code].name}"
              for code in codes if code in done]
    if copies:
        notes.append(f"Possible duplicate. {'. '.join(copies)}.")
    usable = pick is not None and not stopped and kind in ("Strong", "Likely", CHOICE)
    default = usable and kind != "Likely" and not copies
    ticked = usable and (default if row.ticked is None else row.ticked)
    why = ("You chose this." if row.pick else f"You said no to {describe(pick)}." if refused else result.reason)
    return Item(row, kind, ticked, default, usable and same is not None, "No guess" if refused else describe(pick),
                why, tuple(notes), () if refused else _guesses(row), stopped)


def _other_show(row: ReviewRow, choice: dict | None) -> bool:
    """Whether the user has chosen another show for the folder since, or other seasons. An episode the user chose
    stays right when only the seasons change."""
    if not choice or choice.get("kind") == "movie":
        return False
    return choice["tmdb_id"] != row.group["tmdb_id"] or (
        not row.pick and sorted(choice["seasons"]) != sorted(row.group["seasons"]))


def _guesses(row: ReviewRow) -> tuple[Title, ...]:
    """The match, and the next best answer if something speaks for it."""
    result = row.result
    if result.episode is None:
        return ()
    second = result.runner_up
    backed = second is not None and second.code not in row.rejected and (
        result.runner_up_dialogue > 0 or any(clue.code == second.code for clue in result.clues))
    return (result.episode, second) if backed else (result.episode,)


def describe(pick: Pick | None) -> str:
    if pick is None:
        return "No guess"
    if pick.typed:
        return f"“{pick.typed}”, " + (f"an extra of {pick.episodes[0].short}{_edition(pick)}" if pick.episodes
                                      else "in Featurettes")
    return " + ".join(e.label for e in pick.episodes) + _edition(pick) + (f", part {pick.part}" if pick.part else "")


def _edition(pick: Pick) -> str:
    return f", {pick.edition}" if pick.edition else ""


def _called(pick: Pick, code: str) -> str:
    """What a page calls one of the choice's codes."""
    if pick.part:
        return f"Part {pick.part} of {pick.episodes[0].short}{_edition(pick)}"
    if pick.edition:
        return f"{pick.episodes[0].short}{_edition(pick)},"
    return next(e.short for e in pick.episodes if e.code == code)


def plan_moves(items: Sequence[Item], shows: dict[int | None, Show | str], finished: Path,
               protected: Sequence[Path], moved: Sequence[Move] = (),
               unfinished: Sequence[Move] = (), busy_names: Collection[str] = (),
               names: Names = PLEX) -> list[Planned]:
    """Where each file would go. `shows` holds a message instead of a show that can't be found.

    `busy_names` are the names, as name_key gives them, of files being renamed in a show's folder.
    """
    plans = [_plan(item, shows.get(item.row.group["tmdb_id"]), finished, protected, moved, names)
             for item in items]
    plans = [replace(plan, warning=f"{plan.warning} {_PARTS_DIFFER}".strip())
             if _parts_differ(plan, plans) else plan for plan in plans]
    taken = {name_key(move.destination) for move in unfinished}
    plans = [replace(plan, existing=None, problem="Another approved file is still waiting to get this "
                                                  "name. Finish or cancel that one first.")
             if plan.destination and name_key(plan.destination) in taken else plan for plan in plans]
    plans = [replace(plan, existing=None, problem="This name is part of an unfinished change on the "
                                                  "Fix names page. Finish that first.")
             if plan.destination and name_key(plan.destination) in busy_names else plan
             for plan in plans]
    names = [name_key(plan.destination) if plan.destination else "" for plan in plans]
    return [replace(plan, existing=None, problem=SAME_NAME)
            if plan.destination and names.count(name) > 1 else plan
            for plan, name in zip(plans, names)]


def blocked(plans: Sequence[Planned]) -> list[tuple[str, list[Planned]]]:
    """The files that can't move, under each reason once."""
    found: dict[tuple[str, str], list[Planned]] = {}
    for plan in plans:
        if plan.problem:
            found.setdefault((plan.problem, name_key(plan.destination) if plan.problem == SAME_NAME else ""), []
                             ).append(plan)
    return [(_same_name(some) if problem == SAME_NAME else problem, some) for (problem, _), some in found.items()]


def _same_name(plans: Sequence[Planned]) -> str:
    who = "Both" if len(plans) == 2 else f"All {len(plans)}"
    return f"{who} would be named {plans[0].destination.name}. Only one can have that name."


def same_answers(items: Sequence[Item]) -> dict[int, list[str]]:
    """By file: the names of the others that would be the same episode or movie."""
    found: dict[tuple[int | None, str], list[Item]] = {}
    for item in items:
        if item.kind in ("Strong", "Likely", CHOICE) and not item.stopped:
            found.setdefault((title_id(item.row), item.choice), []).append(item)
    return {item.id: [other.row.file.path.name for other in some if other is not item]
            for some in found.values() if len(some) > 1 for item in some}


def _parts_differ(plan: Planned, plans: Sequence[Planned]) -> bool:
    """Whether another part of the same movie or episode, ticked or in its folder, has another format."""
    if plan.destination is None or not pick_of(plan.item.row).part:
        return False
    try:
        beside = [plan.destination.parent / name for name in os.listdir(plan.destination.parent)]
    except OSError:
        beside = []
    beside += [other.destination for other in plans if other.destination]
    start, _, _ = name_key(plan.destination).rpartition(" - pt")
    return any(name_key(other).startswith(f"{start} - pt") and other.suffix.lower() in VIDEO_EXTENSIONS
               and other.suffix.lower() != plan.destination.suffix.lower() for other in beside)


def _plan(item: Item, show: Show | str | None, finished: Path, protected: Sequence[Path],
          moved: Sequence[Move], names: Names) -> Planned:
    source, pick, movie = item.row.file.path, pick_of(item.row), is_movie(item.row)
    if isinstance(show, str):
        return Planned(item, None, show)
    if pick is None or not item.can_tick:
        return Planned(item, None, item.stopped or (
            "Choose a movie first." if movie else "Choose an episode first."))
    try:
        destination = finished / place_for(item.row, show, names)
    except CannotName as error:
        return Planned(item, None, str(error))
    if is_protected(source, protected):
        return Planned(item, destination, "This file is in a protected folder, so it stays there.")
    if is_protected(destination, protected):
        return Planned(item, destination, "That place is protected, so nothing can be moved there.")
    title = pick.episodes[0] if movie else show
    inside = names.title_folder(title, pick.edition, destination.relative_to(finished))
    folder = inside and finished / inside
    warnings = []
    if folder and any(move.tmdb_id != title_id(item.row) and folder in move.destination.parents for move in moved):
        warnings.append(f"The folder “{folder.name}” already holds a different "
                        f"{'movie' if movie else 'show'} with the same name.")
    if movie and pick.typed and names is PLEX_FLAT:
        warnings.append("Plex shows extras only for a movie that is in its own folder.")
    if movie and not pick.typed and not os.path.lexists(destination):
        others = {place_for(item.row, None, app): None for app in (PLEX, PLEX_FLAT, JELLYFIN)}
        for other in [path for path in others if os.path.lexists(finished / path)][:1]:
            warnings.append(f"This movie may already be in Finished, as {other}.")
    warning = " ".join(warnings)
    try:
        info = os.lstat(destination)
    except FileNotFoundError:
        return Planned(item, destination, warning=warning)
    except OSError:
        return Planned(item, destination, "Can't look in the Finished folder.")
    if not stat.S_ISREG(info.st_mode):
        return Planned(item, destination, "Something that isn't an ordinary file has this name.")
    return Planned(item, destination, "", warning, Existing(info.st_size, info.st_mtime_ns))


def something_new(row: ReviewRow, choice: dict | None, clues: FileClues | None, listens: bool,
                  marked: bool) -> str:
    """Why running this file again could give another answer; empty if it couldn't.

    `marked` is whether the file is marked as a movie now.
    """
    if marked != is_movie(row):
        return "You marked it as a movie" if marked else "It isn't marked as a movie any more"
    if not marked and choice and (choice["tmdb_id"], sorted(choice["seasons"])) != (
            row.group["tmdb_id"], sorted(row.group["seasons"])):
        return "You changed its show or season"
    if not current(row) or clues is None:
        return "The file has changed"
    if clues.screen is None or (listens and not clues.dialogue and clues.spoken is None):
        return "Not every clue has been read yet"
    if row.group["missing_references"] and not row.result.strong:
        return f"Some {'movies' if marked else 'episodes'}' subtitles haven't been compared yet"
    return ""


def dialogue_lines(srt: str, most: int = 40) -> list[str]:
    lines = (_TAG.sub("", line).strip() for line in srt.splitlines() if not _CUE_LINE.match(line))
    return [line for line, _ in zip(filter(None, lines), range(most))]


def screen_lines(clues: FileClues, most: int = 40) -> list[str]:
    """Different lines of text read on screen, in the order they appeared."""
    lines: dict[str, str] = {}
    for line in clues.screen or ():
        if sum(c.isalnum() for c in line.text) >= 3:
            lines.setdefault(" ".join(line.text.split()).casefold(), line.text)
    return list(lines.values())[:most]


def size_text(size: int) -> str:
    return f"{size / 1024**3:.2f} GB" if size >= 1024**3 else f"{size / 1024**2:.0f} MB" if (
        size >= 1024**2) else f"{size / 1024:.0f} KB"


# --- a match in words

def kind_of(result: MatchResult) -> str:
    return ("Strong" if result.strong else NEEDS_SUBTITLES if result.reason == WAITING
            else "Likely" if result.likely else "Unsure")


_NOTHING_FOUND = (NO_MATCH, NOTHING_COMPARED, ONLY_LEFT)


def reason_of(result: MatchResult, clues: FileClues | None) -> str:
    """Why the app is as sure as it is, in sentences. A number says what it measures."""
    thing = "movie" if result.episode and result.episode.code.startswith("movie-") else "episode"
    if result.part:
        said = [result.reason]
    elif result.strong or result.likely:
        said = _agreeing(result, thing)
    elif result.reason == TOO_CLOSE and result.episode and result.runner_up:
        said = [f"Two episodes fit almost equally well: {result.episode.short} has {result.dialogue:.0%} of the "
                f"dialogue in common, and {result.runner_up.short} has {result.runner_up_dialogue:.0%}"]
    elif result.reason in _NOTHING_FOUND and clues and not clues.text and not result.clues:
        said = ["This video has no subtitles to check, and the app hasn't listened to it" if clues.spoken is None
                else "This video has no speech or subtitles to check"]
        said += [ONLY_LEFT] if result.reason == ONLY_LEFT else []
    elif result.reason == NO_MATCH and result.episode and result.dialogue:
        said = [f"Only {result.dialogue:.0%} of the dialogue matches this episode's subtitles"]
    elif result.reason == WAITING:
        said = ["The other clues didn't settle it, and the app couldn't download subtitles to compare"]
    else:
        said = []
    return " ".join(f"{text.rstrip('.')}." for text in said or [result.reason]).replace("'", "’")


def _agreeing(result: MatchResult, thing: str) -> list[str]:
    agree = {clue.kind: clue.detail for clue in result.clues if clue.code == result.episode.code}
    length = agree.pop("length", None)
    if not agree:
        return []
    if "credits" in agree:
        agree["credits"] = f"The credits on screen fit this {thing}"
    if "summary" in agree:
        agree["summary"] = agree["summary"].replace("the summary's words", f"the words in this {thing}'s summary")
    if "subtitles" in agree:
        agree["subtitles"] = re.sub(r"matches (known subtitles|the known subtitles of .*? \(\d{4}\))",
                                    f"matches this {thing}'s subtitles", agree["subtitles"])
        if len(agree) > 1:
            agree["subtitles"] = agree["subtitles"].removesuffix(", but nothing else backs it up")
    said = list(agree.values())
    if result.likely and len(said) == 1 and not re.search(r", (but|which) ", said[0]):
        said.append("That alone isn't enough to be sure")
    if result.strong and length and len(said) == 1:
        said.append(f"The length fits this {thing}")
    return said


def evidence_of(result: MatchResult) -> list[tuple[str, str]]:
    # a movie's clues name it already
    evidence = [(CLUE_LABELS[c.kind], c.detail if c.code.startswith("movie-") else f"{c.code}: {c.detail}")
                for c in result.clues
                if c.kind != "length"]
    if result.duration_s:
        evidence.append((CLUE_LABELS["length"], _length(result)))
    return evidence


def decided_by(result: MatchResult) -> str:
    """The clues behind a match, as in "title card" or "dialogue and length"."""
    if not (result.strong or result.likely):
        return ""
    agreeing = [c for c in result.clues if c.code == result.episode.code]
    enough = [c for c in agreeing if c.alone][:1] or agreeing
    return " and ".join(dict.fromkeys(CLUE_LABELS[c.kind].lower() for c in enough))


def clue_marks(result: MatchResult) -> list[tuple[str, str]]:
    """What each of the four kinds of clue says about the match: full, half, cross or none."""
    marks = []
    for shown, kinds in CLUE_KINDS.items():
        found = [clue for clue in result.clues if clue.kind in kinds]
        agree = [clue for clue in found if result.episode and clue.code == result.episode.code]
        marks.append((shown, "full" if any(clue.alone for clue in agree) else "half" if agree
                      else "cross" if found else "none"))
    return marks


def clue_lines(result: MatchResult, clues: FileClues | None, episodes: Sequence[Episode] = (),
               missing: Collection[str] = (), movie: bool = False) -> list[tuple[str, str, str, str]]:
    """The four kinds of clue: name of the icon, name, state and what it says, or why it says nothing.

    `episodes` are those of the chosen seasons. `missing` had no known subtitles to compare with."""
    names = dict(zip(CLUE_KINDS, ("Title card", "Credits", "What is said", "Length")))
    thing = "movie" if movie else "episode"
    why_not = {"title-card": lambda: _no_title(clues, episodes, thing),
               "credits": lambda: _no_credits(clues, episodes, thing),
               "what-is-said": lambda: _nothing_said(result, clues, missing, thing),
               "length": lambda: "The app couldn’t read how long this video is."}
    lines = []
    for shown, state in clue_marks(result):
        found = [clue for clue in result.clues if clue.kind in CLUE_KINDS[shown]]
        text = " ".join(f"{'' if clue.code.startswith('movie-') else f'{clue.code}: '}{clue.detail}."
                        for clue in found)
        if shown == "length" and result.duration_s:
            text = f"{_length(result)}."
        lines.append((shown, names[shown], state, text or why_not[shown]()))
    return lines


def _no_title(clues: FileClues | None, episodes: Sequence[Episode], thing: str) -> str:
    if clues and clues.screen is None:
        return "The app hasn’t read the text on screen yet."
    if clues and not screen_lines(clues):
        return "No text was seen on screen in the first minutes."
    if clues and episodes:
        shown = titles_shown(clues.screen, episodes)
        if not shown:
            return "No episode title was seen on screen in the first minutes."
        if len(shown) > 1:
            return f"More than one episode title is on screen: {', '.join(e.code for e in shown)}."
    return f"No title on screen points to one {thing}."


def _no_credits(clues: FileClues | None, episodes: Sequence[Episode], thing: str) -> str:
    if clues and clues.screen is None:
        return "The app hasn’t read the text on screen yet."
    if clues:
        seen = {role for line in clues.screen for role in credits_begun(line.text)}
        if not seen:
            return "No writer or director was seen on screen in the first minutes."
        if len(seen) == 1:
            other = "director" if "writer" in seen else "writer"
            return f"Only the {seen.pop()}’s credit was seen. The app needs the {other}’s too."
    if clues and episodes:
        if not any({c.role for c in e.credits} >= {"writer", "director"} for e in episodes):
            return "TMDB doesn’t list both a writer and a director for these episodes."
        fit = credits_fit(clues.screen, list(episodes))
        if fit is None:
            return "Credits were seen, but the app couldn’t match both the writer and the director with TMDB’s names."
        if len(fit) > 1:
            return f"The credits fit {len(fit)} episodes, so they can’t tell which one this is."
    return f"The credits on screen don’t point to one {thing}."


def _nothing_said(result: MatchResult, clues: FileClues | None, missing: Collection[str], thing: str) -> str:
    if clues and not clues.text:
        return ("This video has no subtitles, and the app hasn’t listened to it." if clues.spoken is None
                else "The app couldn’t read any speech or subtitles in this file.")
    if result.reason == WAITING:
        return "The app couldn’t download subtitles to compare."
    if result.episode and result.episode.short in missing:
        return "Not compared with known subtitles."
    scores = sorted(((share, title.short) for title, share in ((result.episode, result.dialogue),
                     (result.runner_up, result.runner_up_dialogue)) if title and share), reverse=True)
    enough = STRONG_DIALOGUE if clues and clues.dialogue else SPOKEN_STRONG_DIALOGUE
    if len(scores) == 2 and scores[0][0] >= enough:
        (first, best), (second, next_best) = scores
        return f"Two {thing}s fit almost equally well: {best} with {first:.0%}, and {next_best} with {second:.0%}."
    if scores and scores[0][0] < enough:
        share, best = scores[0]
        return f"The closest is {best}, but only {share:.0%} of the dialogue matches its subtitles."
    return f"The dialogue doesn’t point to one {thing}."


def _length(result: MatchResult) -> str:
    text = f"{result.duration_s / 60:.0f} minutes"
    if result.episode is None:
        return text
    runtime = result.episode.runtime_min
    says = f"TMDB says {runtime}" if runtime else "TMDB doesn't say"
    return f"{text}. {says} for {result.episode.short}"
