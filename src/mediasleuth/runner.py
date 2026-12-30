"""Run one batch at a time in the background, and keep its log."""

import resource
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePath

from .fixes import show_changes
from .jobs import unexpected
from .library import NotAShow, ShowFolder, guess_show, looks_like_a_movie, names_fit, read_show
from .limit import LIMIT_REACHED, Reset, forget, learn
from .matching import (MAX_TRIES_PER_FILE, WAITING, StopDownloads, last_cue_seconds,
                       match_with_downloads, solve, verdict)
from .media import read_clues as read_video_clues
from .models import (Episode, FileClues, MatchResult, NoUsableSubtitles, Reference,
                     SubtitleSource, Title, VideoFile)
from .movie_run import match_movies
from .names import parse_folder_name
from .names_waiting import remember
from .naming import name_key
from .picture import read_screen as read_video_screen
from .reading import STILL_COPYING, add_reading, file_name
from .reading_times import timed, weights
from .review import is_movie, title_id
from .scan import InputUnavailable, find_growing as find_growing_files, scan_input
from .screen import named_episodes
from .show_run import COMPARE, ShowRun, Whole
from .store import Store
from .tmdb import ServiceError, Tmdb

CUT_DIFFERENCE = 0.25
A_MOVIE = "This looks like a movie, and Fix names is only for TV shows. If it is a show, choose it and its seasons."
ASK_AGAIN_S = 7 * 86400  # before asking again about an episode without usable subtitles
EXTRA_WAIT_S = 60  # after the limit resets, in case the clocks differ
CHECK_EVERY_S = 60


@dataclass(frozen=True)
class Group:
    """Files handled together: every disc folder of one show and season choice, or all movies."""

    title: str
    tmdb_id: int | None
    seasons: tuple[int, ...]
    folders: tuple[str, ...]
    files: tuple[VideoFile, ...]
    problem: str = ""
    show: str = ""
    names_in: str = ""  # the show's folder, when its names are being checked
    kind: str = "tv"  # or "movie"

    @property
    def ready(self) -> bool:
        return self.kind == "movie" or self.tmdb_id is not None and bool(self.seasons)


def _alone_key(folder: str) -> str:
    return f"//alone//{folder}"  # a folder in Input never starts with a slash


def left_alone(folder: str, store: Store) -> set[str]:
    """The names of the files in this folder that the app shouldn't ask about or match."""
    return set((store.get_choice(_alone_key(folder)) or {}).get("files", ()))


def leave_alone(folder: str, names: Iterable[str], store: Store) -> None:
    """Without names, the app asks about this folder's files again."""
    if names := sorted(names):
        store.set_choice(_alone_key(folder), {"files": names})
    else:
        store.clear_choice(_alone_key(folder))


def not_alone(files: Iterable[VideoFile], store: Store) -> list[VideoFile]:
    files = list(files)
    skip = {folder: left_alone(folder, store) for folder in {file.folder for file in files}}
    return [file for file in files if file.path.name not in skip[file.folder]]


def movie_mark(folder: str, store: Store) -> str | None:
    """The folder whose mark says that this one holds movies: itself, or one it is inside.

    A show chosen for the folder itself wins. A mark on loose files ("") is only for those.
    """
    if own := store.get_choice(folder):
        return folder if own.get("kind") == "movie" else None
    for parent in PurePath(folder).parents:
        if parent.name and (store.get_choice(str(parent)) or {}).get("kind") == "movie":
            return str(parent)
    return None


def build_groups(files: list[VideoFile], store: Store, tmdb: Tmdb) -> list[Group]:
    by_folder: dict[str, list[VideoFile]] = {}
    for file in files:
        by_folder.setdefault(file.folder, []).append(file)

    groups: dict[object, Group] = {}
    movies = Group("Movies", None, (), (), (), kind="movie")
    for folder, members in by_folder.items():
        if movie_mark(folder, store) is not None:
            movies = replace(movies, folders=(*movies.folders, folder), files=(*movies.files, *members))
            continue
        show, tmdb_id, seasons, problem = _identify(folder, store, tmdb)
        if tmdb_id is None or not seasons:
            groups[folder] = Group(folder or "Loose files", tmdb_id, seasons,
                                   (folder,), tuple(members), problem)
            continue
        same = groups.get((tmdb_id, seasons))
        groups[tmdb_id, seasons] = Group(
            _title(show, seasons), tmdb_id, seasons,
            (*(same.folders if same else ()), folder),
            (*(same.files if same else ()), *members), show=show)
    return [*groups.values(), *([movies] if movies.files else [])]


def library_group(show: ShowFolder, store: Store, tmdb: Tmdb) -> Group:
    """All of a show's files, since one can belong to another season than its folder says."""
    choice = store.get_choice(str(show.root))
    title, tmdb_id, seasons, problem = show.name, None, (), ""
    try:
        if choice:
            title, tmdb_id = choice["show"], choice["tmdb_id"]
            seasons = tuple(sorted(choice["seasons"]))
        elif looks_like_a_movie(show):
            problem = A_MOVIE
        elif (found := guess_show(show.name, tmdb)) and not names_fit(show.name, found["name"]):
            problem = f"TMDB’s first answer is “{found['name']}”, which doesn’t fit this folder’s name. Choose the show."
        elif found:
            title, tmdb_id = found["name"], found["id"]
            listed = [season["number"] for season in tmdb.seasons(tmdb_id) if season["number"]]
            here = [number for number in show.seasons if number]
            seasons = tuple(sorted(number for number in listed if number in here or not here))
            problem = "" if seasons else f"TMDB doesn't list these seasons for {title}. Choose the seasons."
        else:
            problem = "Couldn't find this show on TMDB. Choose the show and seasons."
    except ServiceError as error:
        problem = str(error)
    folders = tuple(dict.fromkeys(file.folder or show.name for file in show.videos))
    return Group(_title(title, seasons), tmdb_id, seasons, folders, show.videos, problem, title,
                 str(show.root))


def _title(show: str, seasons: tuple[int, ...]) -> str:
    if not seasons:
        return show
    return f"{show}, {'Season' if len(seasons) == 1 else 'Seasons'} {', '.join(map(str, seasons))}"


def _identify(folder: str, store: Store, tmdb: Tmdb
              ) -> tuple[str, int | None, tuple[int, ...], str]:
    """Show name, TMDB id, seasons, and what is unclear."""
    if not folder:
        return "", None, (), (
            "These files aren't in a disc folder. If they are movies, mark them as movies. Episodes need a "
            "disc folder.")
    choice = store.get_choice(folder)
    if choice:
        return choice["show"], choice["tmdb_id"], tuple(sorted(choice["seasons"])), ""
    guess = parse_folder_name(PurePath(folder).name)
    try:
        found = tmdb.search_show(guess.show)
        if not found:
            return "", None, (), (
                "Couldn't find this show on TMDB. Choose the show and season, or mark it as movies.")
        show = found[0]
        if guess.season in [season["number"] for season in tmdb.seasons(show["id"])]:
            return show["name"], show["id"], (guess.season,), ""
    except ServiceError as error:
        return "", None, (), str(error)
    return show["name"], show["id"], (), (
        f"Looks like {show['name']}, but the season isn't clear. Choose the season.")


def none_key(tmdb_id: int, code: str) -> str:
    return f"no-subtitles-by-title:{tmdb_id}:{code}"


def no_others_key(tmdb_id: int, code: str) -> str:
    return f"no-other-subtitles-by-title:{tmdb_id}:{code}"


@dataclass
class _Downloads:
    """One batch's subtitle source: logs in on first use, and stays stopped once stopped."""

    make_source: Callable[[], SubtitleSource]
    store: Store
    log: Callable[[str], None]
    source: SubtitleSource | None = None
    stopped: str | None = None
    resets_at: str | None = None
    resets_utc: float | None = None  # only if the exact moment is known
    resets: Reset = Reset()

    def _remember_none(self, tmdb_id: int, episode: Title, another: bool) -> None:
        key = no_others_key if another else none_key
        self.store.set_cached(key(tmdb_id, episode.code), {"none": True})

    def unavailable(self, tmdb_id: int, episodes: Sequence[Title], another: bool = False) -> set[str]:
        """Episodes recently found to have no usable subtitles, or with `another`, none that aren't saved already."""
        key = no_others_key if another else none_key
        return {e.code for e in episodes if self.store.get_cached(key(tmdb_id, e.code), ASK_AGAIN_S)}

    def fetch(self, tmdb_id: int, episode: Title, another: bool = False,
              named: Callable[[str], Collection[str]] | None = None) -> Reference | None:
        """The episode's subtitles, or with `another`, a version that isn't saved yet.

        `named` gives the codes of the episodes that a release's name says it is.
        """
        if self.stopped:
            raise StopDownloads
        try:
            if self.source is None:
                self.source = self.make_source()
            saved = {r.release for r in self.store.get_references(tmdb_id, episode.code)} if another else set()
            if named:  # it can also be saved under another number
                saved |= {release for release in self.store.saved_releases(tmdb_id) if episode.code in named(release)}
            reference = self.source.fetch(tmdb_id, episode, saved, named)
        except ServiceError as error:
            self.stopped = str(error)
            self.log(self.stopped)
            raise StopDownloads from None
        except StopDownloads as stop:
            self.stopped = LIMIT_REACHED
            self.resets_at = getattr(stop, "reset_time", None)
            self.resets = learn(self.store, getattr(stop, "resets_utc", None), self.resets_at)
            self.resets_utc = None if self.resets.about else self.resets.at
            when = (f"It resets in {self.resets_at}." if self.resets_at else "Try again tomorrow." if self.resets.at is None else
                    f"It resets at {time.strftime('%Y-%m-%d %H:%M', time.localtime(self.resets.at))}.")
            self.log(f"{LIMIT_REACHED} {when}")
            raise
        except NoUsableSubtitles:  # a problem with this episode, so the rest carry on
            self._remember_none(tmdb_id, episode, another)
            self.log(f"{episode.short}: the subtitle files found couldn't be used")
            return None
        if reference is None:
            self._remember_none(tmdb_id, episode, another)
            self.log(f"No {'other ' if another else ''}subtitles exist for {episode.short}")
            return None
        forget(self.store)
        self.store.save_reference(tmdb_id, episode.code, reference.srt, reference.release)
        left = "" if self.source.remaining is None else f", {self.source.remaining} downloads left"
        release = " ".join(reference.release.split()) or "unnamed release"
        self.log(f"Downloaded subtitles for {episode.short}: {release}{left}")
        return reference


def chosen_episodes(group: Group, tmdb: Tmdb) -> list[Episode]:
    episodes = [e for season in group.seasons for e in tmdb.episodes(group.tmdb_id, season)]
    if not episodes:
        raise ServiceError("TMDB lists no episodes for this season.")
    return episodes


def all_episodes(group: Group, tmdb: Tmdb) -> list[Episode]:
    return [e for season in tmdb.seasons(group.tmdb_id)
            for e in tmdb.episodes(group.tmdb_id, season["number"])]


def read_free_clues(group: Group, clues: dict[str, FileClues],
                    known: tuple[list[Episode], list[Episode], dict[str, list[Reference]]],
                    read_screen: Callable[[Path], tuple], read_speech: Callable[[Path], str] | None,
                    save: Callable[[VideoFile, str, object], None], log: Callable[[str], None],
                    progress: Callable[[int, int, str], None],
                    begin: Callable[[str, Sequence[VideoFile]], None] = lambda step, files: None) -> None:
    """Add to `clues` what is on screen, then what is said, for files that still need it.

    `known` is the chosen episodes, the whole show's, and the saved subtitles. A failed
    reading is logged and left empty, so the next run tries it again.
    """
    episodes, whole_show, references = known

    def not_strong(known_subtitles: dict[str, list[Reference]]) -> list[VideoFile]:
        results = solve({f.key: clues[f.key] for f in group.files}, episodes, known_subtitles,
                        group.show, whole_show)
        return [f for f, result in zip(group.files, results) if not result.strong]

    def add(files: list[VideoFile], field: str, read: Callable, doing: str, done: str) -> None:
        add_reading(clues, files, field, read, doing, done, save, log, progress, lambda lacking: begin(field, lacking))

    # saved subtitles may be another episode's, so they never replace looking at the picture
    add(not_strong({}), "screen", read_screen, "Reading on-screen text in", "read the picture")
    if read_speech:
        add([f for f in not_strong(references) if not clues[f.key].dialogue], "spoken", read_speech,
            "Listening to", "listened to the speech")


class Runner:
    def __init__(self, store: Store, make_tmdb: Callable[[], Tmdb],
                 make_source: Callable[[], SubtitleSource], read_clues=read_video_clues,
                 find_growing=find_growing_files, read_screen=read_video_screen,
                 read_speech: Callable[[Path], str] | None = None,
                 busy: threading.Lock | None = None):
        """make_source returns a source that is logged in and ready to fetch.

        read_speech returns SRT text; None means speech is never read.
        busy is shared with moves, so files never move while a batch reads them.
        """
        self._store = store
        self._make_tmdb = make_tmdb
        self._make_source = make_source
        self._read_clues = timed(store, "subtitles", read_clues)
        self._find_growing = find_growing
        self._read_screen = timed(store, "screen", read_screen)
        self._read_speech = read_speech and timed(store, "spoken", read_speech)
        self._lock = threading.Lock()
        self._busy = busy or threading.Lock()
        self._thread: threading.Thread | None = None
        self._timer: threading.Timer | None = None
        self._resets_utc: float | None = None  # the last known reset of the download limit
        self.only: Collection[str] | None = None  # the files of the running batch, if not all of Input
        self.now: Collection[str] = ()  # the files of the show it is busy with, or all movies
        self.names_in: Path | None = None  # the show's own folder that is matched, if not Input
        self.whole: Whole | None = None  # how far all of it is
        self.show: ShowRun | None = None  # the show, if it matches a show's own folder
        self.continues_at: float | None = None  # when waiting files run again by themselves
        store.mark_interrupted()

    def start(self, fetch_all: bool = False, only: Collection[str] | None = None,
              names_in: Path | None = None) -> int | None:
        """Start a batch, or return the one already running. None if files are being moved.

        `only` holds file keys: just those are matched again. `names_in` is a show's folder to
        match instead of Input.
        """
        with self._lock:
            latest = self._store.latest_batch_id()
            if latest is not None and self._store.batch(latest)["status"] == "running":
                return latest
            if not self._busy.acquire(timeout=1):  # a batch that just ended lets go in a moment
                return None
            self._stop_timer()
            self.only, self.now, self.show = () if names_in else only, (), None
            self.names_in, self.whole = names_in, None
            batch_id = self._store.start_batch()

            def work() -> None:
                try:
                    self.run(batch_id, fetch_all, only, names_in)
                finally:
                    self._busy.release()
                    self.set_timer()
            self._thread = threading.Thread(target=work, daemon=True)
            self._thread.start()
            return batch_id

    # --- continuing after the daily limit

    def set_timer(self) -> None:
        """Run waiting files again once the limit resets, if the user chose that."""
        with self._lock:
            self._stop_timer()
            if (self._resets_utc and self._store.is_on("continue_waiting")
                    and self._waiting()):
                self.continues_at = max(self._resets_utc + EXTRA_WAIT_S, time.time())
                self._start_timer(self.continues_at - time.time())

    def _stop_timer(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._timer = self.continues_at = None

    def _start_timer(self, wait_s: float) -> None:
        # checked every minute, because a timer stands still while the Mac sleeps
        self._timer = threading.Timer(min(max(wait_s, 0), CHECK_EVERY_S), self._tick)
        self._timer.daemon = True
        self._timer.start()

    def _tick(self) -> None:
        with self._lock:
            if self.continues_at is None:  # turned off, or a new batch started
                return
            latest = self._store.latest_batch_id()
            busy = self._busy.locked() or self._store.batch(latest)["status"] == "running"
            if busy or time.time() < self.continues_at:
                self._start_timer(CHECK_EVERY_S if busy else self.continues_at - time.time())
                return
            self._stop_timer()
            known, self._resets_utc = self._resets_utc, None  # used once, so this can't repeat
            waiting = self._waiting()
        if waiting and self.start(only=waiting) is None:  # moves started just now
            self._resets_utc = known
            self.set_timer()

    def _waiting(self) -> set[str]:
        input_dir = self._store.input_folder()
        return {row.file.key for row in self._store.review_rows()
                if not row.pick and row.result.reason == WAITING and input_dir in row.file.path.parents}

    def run(self, batch_id: int, fetch_all: bool = False,
            only: Collection[str] | None = None, names_in: Path | None = None) -> None:
        status = "failed"
        try:
            self._run(batch_id, fetch_all, only, names_in)
            status = "done"
        except InputUnavailable as error:
            which = "show's" if names_in else "Input"
            self._store.log(batch_id, f"Can't reach the {which} folder: {error}")
        except NotAShow as error:
            self._store.log(batch_id, str(error))
        except Exception as error:
            self._store.log(batch_id, unexpected(error))
        finally:
            self._store.finish_batch(batch_id, status)
            self.show = self.whole = None

    def _run(self, batch_id: int, fetch_all: bool, only: Collection[str] | None,
             names_in: Path | None) -> None:
        def log(message: str) -> None:
            self._store.log(batch_id, message)

        folder = names_in or self._store.get_setting("input_dir")
        if not folder:
            raise InputUnavailable("not set")
        unreadable: list[str] = []
        if names_in:
            show, busy = read_show(names_in), self._store.open_names()
            show = replace(show, videos=tuple(f for f in show.videos if name_key(f.path) not in busy))
            files, unreadable = list(show.videos), list(show.unreadable)
            if files:
                self.show = ShowRun.of(show)
        else:
            files = not_alone(scan_input(Path(folder), unreadable, self._store.get_setting("input_marker") or ""), self._store)
        log(f"Found {len(files)} video files in {folder}")
        for name in unreadable:
            log(f"Skipped {name}: couldn't read it")
        if only is not None:  # the season's Strong files help, and need no reading or downloads
            rows = self._store.review_rows()
            movies = {title_id(row) for row in rows if row.file.key in only and is_movie(row)} - {None}
            helpers = {row.file for row in rows if self._store.get_clues(row.file)
                       and (row.result.strong or is_movie(row) and title_id(row) in movies)}
            files = [f for f in files if f.key in only or f in helpers]
            log(f"Matching {sum(f.key in only for f in files)} chosen files again")
        tmdb = self._make_tmdb()
        groups = []
        chosen_rows = {} if fetch_all else {row.file: row for row in self._store.review_rows() if row.pick}
        found = ([replace(library_group(show, self._store, tmdb), files=tuple(files))] if names_in
                 else build_groups(files, self._store, tmdb))
        for file, row in list(chosen_rows.items()):  # an episode can't be meant for a movie
            if any(file in group.files and is_movie(row) != (group.kind == "movie") for group in found):
                self._store.set_pick(chosen_rows.pop(file).id, None)
        picks = {file: row.pick for file, row in chosen_rows.items()}
        for group in found:
            if group.ready:
                log(f"{group.title}: {len(group.files)} files in {', '.join(group.folders)}")
                for file in group.files:  # the user's choice is final
                    if file in picks:
                        chosen = ", ".join(e.short for e in picks[file].episodes)
                        log(f"{file_name(file)}: you chose {chosen or picks[file].typed}")
                left = tuple(f for f in group.files if f not in picks)
                if any(only is None or f.key in only for f in left):
                    groups.append(replace(group, files=left))
            else:
                log(f"Skipped {group.title}: {group.problem}")

        downloads = _Downloads(self._make_source, self._store, log)
        try:
            self._work_through(batch_id, groups, tmdb, downloads, log, fetch_all, only)
        finally:
            self._resets_utc = downloads.resets_utc or self._resets_utc

    def _work_through(self, batch_id: int, groups: list[Group], tmdb: Tmdb, downloads: _Downloads,
                      log, fetch_all: bool, only: Collection[str] | None) -> None:
        if fetch_all:
            self._fetch_all(batch_id, [g for g in groups if g.kind == "tv"], tmdb, downloads, log)
        else:
            self.whole = Whole(tuple(group.files for group in groups), tuple(group.kind == "movie" for group in groups),
                               bool(self._read_speech) and self._store.is_on("use_speech"), weights=weights(self._store))
            clues = self._read_all(batch_id, [f for g in groups for f in g.files], log)
            for place, group in enumerate(groups):
                self.whole = self.whole.enter(place)
                self.now = frozenset(file.key for file in group.files)
                (self._match_movies if group.kind == "movie" else self._match)(
                    batch_id, group, clues, tmdb, downloads, log, only)
        log(_peak_memory())
        log("Finished")

    def _progress(self, batch_id: int, done: int, total: int, label: str) -> None:
        if self.whole:
            self.whole = self.whole.reached(done)
        self._store.set_progress(batch_id, done, total, label)

    def _begin(self, part: str, files: Sequence[VideoFile] = ()) -> None:
        if self.whole:
            self.whole = self.whole.begin(part, files)

    def _read_all(self, batch_id: int, files: list[VideoFile], log) -> dict[str, FileClues]:
        self._store.set_progress(batch_id, 0, len(files), "Checking for files still being copied")
        growing = self._find_growing(files)
        saved = {file.key: self._store.get_clues(file) for file in files}
        copying = FileClues(None, "", f"Skipped: {STILL_COPYING}")
        clues = {}
        self.whole = self.whole.start({key: copying if key in growing else found for key, found in saved.items()})
        for number, file in enumerate(files):
            name = file_name(file)
            self._progress(batch_id, number, len(files), f"Reading {name}")
            if file.key in growing:
                log(f"Skipped {name}: {STILL_COPYING}")
                clues[file.key] = copying
                continue
            found = saved[file.key]
            if found:
                log(f"{name}: unchanged, using saved subtitles")
            else:
                started = time.monotonic()
                found = self._read_clues(file.path)
                self._store.save_clues(file, found)
                log(f"{name}: {found.problem or 'read subtitles'} "
                    f"({time.monotonic() - started:.1f} seconds)")
                self.whole = self.whole.count_read("subtitles")
            clues[file.key] = found
        self._progress(batch_id, len(files), len(files), "Comparing dialogue")
        self.whole = self.whole.know(clues)
        return clues

    def _match(self, batch_id: int, group: Group, clues: dict[str, FileClues], tmdb: Tmdb,
               downloads: _Downloads, log, only: Collection[str] | None) -> None:
        def save(missing: list[str], results: list[MatchResult]) -> None:
            pairs = [(f, r) for f, r in zip(group.files, results) if only is None or f.key in only]
            self._save(batch_id, replace(group, files=tuple(f for f, _ in pairs)), missing, downloads,
                       [r for _, r in pairs])

        try:
            episodes = chosen_episodes(group, tmdb)
            whole_show = all_episodes(group, tmdb)
        except ServiceError as error:
            log(f"{group.title}: {error}")
            save([], [
                MatchResult(f.key, None, False, 0.0, None, 0.0, str(error)) for f in group.files])
            return
        log(f"{group.title}: TMDB lists {len(episodes)} episodes")
        references = self._saved_references(group, episodes)
        named = _namer(whole_show)
        for episode in episodes:
            if episode.code in references and named(references[episode.code][0].release) in ([], [episode.code]):
                _warn_about_cut(episode, references[episode.code][0].srt, log)

        def progress(done: int, total: int, label: str) -> None:
            self._progress(batch_id, done, total, label)

        listens = self._store.is_on("use_speech")
        read_free_clues(group, clues, (episodes, whole_show, references), self._read_screen,
                        self._read_speech if listens else None, self._store.add_reading,
                        log, progress, self._begin)
        self._begin(COMPARE)
        self._store.set_progress(batch_id, len(group.files), len(group.files), "Comparing clues")

        def fetch(episode: Episode, another: bool = False) -> Reference | None:
            if not downloads.stopped:
                self._store.set_progress(batch_id, 0, 0, f"Downloading subtitles for {episode.code}")
            reference = downloads.fetch(group.tmdb_id, episode, another, named)
            if reference is not None and named(reference.release) in ([], [episode.code]):
                _warn_about_cut(episode, reference.srt, log)
            return reference

        skip_likely = not self._store.is_on("confirm_likely")
        files = {f.key: clues[f.key] for f in group.files}
        outcome = match_with_downloads(files, episodes, references, fetch, skip_likely,
                                       downloads.unavailable(group.tmdb_id, episodes),
                                       group.show, whole_show,
                                       lambda episode: fetch(episode, another=True),
                                       downloads.unavailable(group.tmdb_id, episodes, another=True))
        self._store.set_progress(batch_id, len(group.files), len(group.files), "Comparing clues")
        for code in sorted(outcome.misfiled):
            log(f"{code}: some subtitles listed for it seem to belong to another episode, so they "
                "weren't used")

        for code, others in sorted(outcome.misnumbered.items()):
            log(f"{code}: some subtitles listed for it are named as {' and '.join(others)}, so they were compared as "
                f"{'that' if len(others) == 1 else 'those'}")

        missing = [e.code for e in episodes if e.code not in outcome.compared]
        if only is not None:  # a file that had been sure may now be contradicted, so save that too
            only = set(only) | {f.key for f, r in zip(group.files, outcome.results) if not r.strong}
        save(missing, outcome.results)
        kept = self._keeping_names(group)
        for file, result in zip(group.files, outcome.results):
            scores = ", ".join(f"{code} dialogue {dialogue:.2f} summary {summary:.2f}"
                               for code, dialogue, summary in outcome.top_scores[file.key])
            log(f"Scores for {file_name(file)}: {scores}")
            found = result.episode.code if result.episode else "no guess"
            if result.clues:
                named = ", ".join(f"{clue.kind} {clue.code}" for clue in result.clues)
                log(f"Clues for {file_name(file)}: {named}")
            keeps = ". The file keeps its name, because no other file claims its episode" if file.path in kept else ""
            log(f"{file_name(file)}: {found}, {verdict(result)}{keeps}")
            if file.key in outcome.out_of_tries:
                log(f"{file_name(file)}: Tried {MAX_TRIES_PER_FILE} sets of subtitles. Run again to try more.")
            if file.key in outcome.nothing_left:
                log(f"{file_name(file)}: No subtitles left to try for the episodes it could be, so running again "
                    "won't help.")

    def _keeping_names(self, group: Group) -> set[Path]:
        """The files whose name the Fix names page keeps although the guess is another episode. Also notes for Home
        what that page has to show."""
        if not group.names_in:
            return set()
        try:
            show = read_show(Path(group.names_in))
        except (InputUnavailable, NotAShow):
            return set()
        found = show_changes(show, self._store)
        remember(show, found, self._store)
        return {change.old for change in found if change.kept}

    def _match_movies(self, batch_id: int, group: Group, clues: dict[str, FileClues], tmdb: Tmdb,
                      downloads: _Downloads, log, only: Collection[str] | None) -> None:
        found = match_movies(
            group.files, clues, tmdb, self._store, downloads, self._read_screen,
            self._read_speech if self._store.is_on("use_speech") else None,
            self._store.is_on("confirm_likely"), log,
            lambda done, total, label: self._progress(batch_id, done, total, label))
        found = [one for one in found if only is None or one.file.key in only
                 or not (one.result.strong or one.failed)]
        self._store.save_results(batch_id, _details(group, [], downloads), [one.result for one in found])
        for one in found:  # each has its own list of movies not compared
            self._store.save_review(batch_id, _details(group, list(one.not_compared), downloads),
                                    [one.file], [one.result])

    def _fetch_all(self, batch_id: int, groups: list[Group], tmdb: Tmdb,
                   downloads: _Downloads, log) -> None:
        for group in groups:
            try:
                episodes, named = chosen_episodes(group, tmdb), _namer(all_episodes(group, tmdb))
            except ServiceError as error:
                log(f"{group.title}: {error}")
                continue
            have = {code for own, versions in self._saved_references(group, episodes).items()
                    for reference in versions for code in named(reference.release) or [own]}
            wanted = [e for e in episodes if e.code not in have]
            log(f"{group.title}: {len(wanted)} episodes still need subtitles")
            try:
                for number, episode in enumerate(wanted):
                    self._store.set_progress(batch_id, number, len(wanted),
                                             f"Downloading subtitles for {episode.code}")
                    if episode.code in have:  # in the same file as an earlier one
                        continue
                    reference = downloads.fetch(group.tmdb_id, episode, named=named)
                    if reference is not None:
                        found = named(reference.release) or [episode.code]
                        have.update(found)
                        if found == [episode.code]:
                            _warn_about_cut(episode, reference.srt, log)
                self._store.set_progress(batch_id, len(wanted), len(wanted), "Downloads finished")
            except StopDownloads:
                pass
            self._save(batch_id, group, [e.code for e in wanted if e.code not in have], downloads, [])

    def _saved_references(self, group: Group, episodes: list[Episode]
                          ) -> dict[str, list[Reference]]:
        saved = {e.code: self._store.get_references(group.tmdb_id, e.code)
                 for e in episodes}
        return {code: versions for code, versions in saved.items() if versions}

    def _save(self, batch_id: int, group: Group, missing: list[str], downloads: _Downloads,
              results: list[MatchResult]) -> None:
        details = _details(group, missing, downloads)
        self._store.save_results(batch_id, details, results)
        if results:
            self._store.save_review(batch_id, details, group.files, results)


def _namer(whole_show: Iterable[Episode]) -> Callable[[str], list[str]]:
    regular = [e for e in whole_show if e.season]
    return lambda release: [e.code for e in named_episodes(release, regular)]


def _details(group: Group, missing: list[str], downloads: _Downloads) -> dict:
    return {"title": group.title, "missing_references": missing,
            "resets_at": downloads.resets_at, "resets_utc": downloads.resets.at,
            "resets_about": downloads.resets.about, "stopped": downloads.stopped,
            "downloads_left": downloads.source.remaining if downloads.source else None,
            "tmdb_id": group.tmdb_id, "show": group.show, "seasons": list(group.seasons),
            "folders": list(group.folders), "names_in": group.names_in, "kind": group.kind}


def _peak_memory() -> str:
    """The most memory used so far by the app, and by any one ffmpeg."""
    unit = 1024 ** 2 if sys.platform == "darwin" else 1024  # macOS counts bytes, Linux KB
    app, tools = (resource.getrusage(who).ru_maxrss / unit
                  for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    return f"Peak memory: app {app:.0f} MB, ffmpeg {tools:.0f} MB"


def _warn_about_cut(episode: Episode, srt: str, log) -> None:
    last = last_cue_seconds(srt)
    if not last or not episode.runtime_min:
        return
    if abs(last / 60 - episode.runtime_min) > CUT_DIFFERENCE * episode.runtime_min:
        log(f"{episode.code}: the subtitles end at {last / 60:.0f} minutes but TMDB says "
            f"{episode.runtime_min} minutes, so they may be a different cut")
