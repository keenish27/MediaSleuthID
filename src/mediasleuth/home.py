"""What Home shows: what is happening, the next step, a card for each show and movie, and what was solved lately."""

import re
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path, PurePath
from urllib.parse import quote

from markupsafe import Markup

from .matching import NEEDS_SUBTITLES
from .models import FixSet, Move, VideoFile
from .names import guesses_from, parse_folder_name
from .names_waiting import NamesWaiting
from .reading import file_name
from .review import CHOICE, Item
from .runner import Group
from .show_run import COMPARE, PARTS, Whole

_CD = re.compile(r"\s*\bcd\s*\d$", re.IGNORECASE)
_PART = re.compile(r" - pt\d+$")


@dataclass(frozen=True)
class Action:
    label: str
    to: str
    post: bool = False
    fields: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Opening:
    title: str
    text: str
    scene: str  # one of the band- drawings
    now: str
    note: str = ""
    main: Action | None = None
    others: tuple[Action, ...] = ()
    path: str = ""
    progress: tuple[int, int] | None = None
    about: str = ""  # the show or movie that `now` is about, which has a card on the page
    card: bool = True  # unless this is False
    tab: str = ""  # what the browser tab starts with, instead of `progress`


@dataclass(frozen=True)
class Line:
    """Something else that needs the user, in one line."""

    text: str
    action: Action | None = None
    other: Action | None = None


@dataclass(frozen=True)
class Ask:
    """A folder the app can't match before the user says what it is."""

    name: str
    what: str  # season, show or loose
    folder: str
    files: int


@dataclass(frozen=True)
class State:
    input_dir: str
    has_tmdb: bool
    batch: int | None = None
    last: str = ""  # how it ended: done, interrupted or failed
    matching: tuple[int, int] | None = None
    doing: str = ""
    moving: tuple[int, int] | None = None
    renaming: bool = False
    away: bool = False
    open_moves: int = 0
    open_fixes: bool = False
    finished_away: bool = False
    sure: int = 0
    chosen: int = 0
    unsure: int = 0
    waiting: int = 0  # for subtitles
    new: int = 0
    asks: tuple[Ask, ...] = ()
    problem: str = ""
    resets: str = ""  # when files can be matched again, if the limit stopped them
    keys: str = ""  # what is missing for OpenSubtitles
    speech: str = ""
    unreadable: tuple[str, ...] = ()
    limit: bool = False  # the download limit stopped the files in `waiting`, and hasn't reset
    limit_over: bool = False  # it did, but it has reset
    key_once: str = "It’s free, and you enter it once each time the app starts."
    refused: bool = False  # OpenSubtitles didn't let the files in `waiting` download without a login
    names: str = ""  # the show from Fix names that is being matched, if it isn't Input
    whole: Whole | None = None  # how far all of the matching is
    names_waiting: NamesWaiting | None = None  # results on Fix names
    names_dir: str = ""  # the folder that is open on Fix names
    outage: str = ""  # why a service couldn't give subtitles for the files in `waiting`

    @property
    def to_review(self) -> int:
        return self.sure + self.chosen + self.unsure


def open_names(label: str, folder: str, chosen: str | None) -> Action:
    """Fix names with this show's folder, which has to be chosen again if another is open there."""
    if folder == chosen:
        return Action(label, "/fix")
    return Action(label, "/settings", True, (("section", "names"), ("folder", folder)))


def files(n: int, word: str = "file") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def group_page(folder: str) -> str:
    return f"/group/{quote(folder)}"


# --- the opening

def opening(state: State) -> tuple[Opening, list[Line]]:
    """The first thing that needs doing, and one line for each of the others."""
    found = list(_openings(state))
    return found[0][0], [line for _, line in found[1:] if line] + _notes(state)


def matching_now(label: str) -> str:
    """What a matching does, by the runner's label. There is no count: it starts again in each part, and on its own that looks
    as if work was lost."""
    said = {"Reading": "subtitles", "Reading on-screen text in": "screen", "Listening to": "spoken", "Downloading": COMPARE,
            "Comparing": COMPARE}
    return next((sentence(PARTS[said[start]][3]) for start in sorted(said, key=len, reverse=True) if label.startswith(start)),
                "Matching has started")


def sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def after_name(now: str) -> str:
    """What `matching_now` says, to go on after the name of the show and a colon."""
    return now[:1].lower() + now[1:]


def doing_now(label: str, card: bool = False) -> str:
    """What the matching is busy with, as a sentence that names the file. A card leaves out how long it can take."""
    for start in sorted(_WITH_IT, key=len, reverse=True):
        if label.startswith(f"{start} "):
            said = _WITH_IT[start][1].replace("{}", label.removeprefix(f"{start} ").rpartition("/")[2])
            return f"{said} {SLOW}" if start == "Listening to" and not card else said
    return f"{label}." if label else ""


def _openings(s: State) -> Iterator[tuple[Opening, Line | None]]:
    """Most urgent first. A state whose files have a card of their own on Home needs no line."""
    choose, again = "/browse?use=", Action("Try again", "/")
    review = Action("Review 1 file" if s.to_review == 1 else f"Review all {s.to_review}", "/review")
    reviews = (review,) if s.to_review else ()
    if s.matching and s.names:
        see = Action("See details", f"/batch/{s.batch}?watching=1&names=1")
        yield Opening(f"Matching {s.names}", "This is the show you chose on Fix names. You can leave this page, and the app "
                      "carries on.", "c", s.whole.text if s.whole else "matching has started", "", None, (see,),
                      progress=s.whole and s.whole.bar, about=s.names, card=False, tab=s.whole.tab if s.whole else ""), Line(
            f"The app is matching {s.names} for Fix names.", see)
    elif s.matching:
        see = Action("See details", f"/batch/{s.batch}?watching=1")
        yield Opening("Matching files", "You can leave this page, and the app carries on. Files stay in this list until you "
                      "approve their new names.", "c", sentence(s.whole.text) if s.whole else matching_now(s.doing),
                      doing_now(s.doing), None, (see,), tab=s.whole.tab if s.whole else "",
                      progress=s.whole.bar if s.whole else None), Line("The app is matching files.", see)
    if s.moving:
        see = Action("See details", "/moves")
        yield Opening("Moving files", "Every copy is checked before the original is removed.", "c",
                      f"Moving {min(s.moving[0] + 1, s.moving[1])} of {s.moving[1]}", "", None, (see,),
                      progress=s.moving), Line("The app is moving files.", see)
    if s.renaming:
        see = Action("See details", "/fix")
        yield Opening("Renaming files", "This takes a moment.", "c", "The app is renaming files", "", None, (see,)), Line(
            "The app is renaming files.", see)
    if s.away:
        yield Opening("Can’t open the Input folder", "Your matches are saved and will be here when it’s back.", "e",
                      "Check that its drive is connected", "Then try again.", again,
                      (*reviews, Action("Choose another folder", f"{choose}input")), s.input_dir), Line(
            "The Input folder can’t be opened.")
    if s.open_moves and not s.moving:
        go = Action("Finish moving", "/moves")
        text = f"{files(s.open_moves, 'approved file')} {'hasn’t' if s.open_moves == 1 else 'haven’t'} moved yet"
        yield Opening(text, "Nothing is lost.", "e", "Next: finish moving",
                      "The app checks how far it got, then carries on.", go), Line(f"{text}.", go)
    if s.open_fixes and not s.renaming:
        go = Action("Finish in Fix names", "/fix")
        yield Opening("Some files are only partly renamed", "The app hasn’t deleted any of them.", "e",
                      "Next: finish renaming", "Fix names shows what is left.", go), Line(
            "Some files are only partly renamed.", go)
    if s.finished_away:
        yield Opening("Can’t open the Finished folder", "You can match and review, but nothing can move until its "
                      "drive is connected.", "e", "Check that its drive is connected", "Then try again.", again,
                      (*reviews, Action("Choose another folder", f"{choose}finished"))), Line(
            "The Finished folder can’t be opened, so nothing can move yet.", Action("Settings", "/settings"))
    if not s.has_tmdb:
        add = Action("Add key", "/settings/tmdb")
        yield Opening("Add your TMDB key", "The app needs it to look up episodes and movies.", "g",
                      "Nothing can be matched without it", s.key_once,
                      add, reviews), Line(
            "Add your TMDB key, so the app can look up episodes and movies.", replace(add, label="Add key"))
    if s.new and s.has_tmdb and not s.away:
        match = Action("Match 1 file" if s.new == 1 else f"Match all {s.new}", "/go", True, (("new", "1"),))
        asked = sum(ask.files for ask in s.asks)
        title, text, others, line = f"{files(s.new + asked, 'new file')}", (
            "The app looks inside each one for clues. Nothing moves until you approve it."), reviews, None
        if s.last == "interrupted":
            title, text = "Matching was interrupted", "The app was closed before it finished. What it had read is saved."
            line = Line("The last matching was interrupted.")
        elif s.last == "failed":
            log = Action("Open the log", f"/batch/{s.batch}")
            title, text = "Matching stopped because of a problem", "No file was changed. The log has the details."
            others, line = (*reviews, log), Line("The last matching stopped because of a problem.", log)
        more = f"{asked} more {'needs an answer on its' if asked == 1 else 'need an answer on their'} card. "
        yield Opening(title, text, "a", f"{files(s.new)} {'can be matched now' if asked else 'to match'}",
                      f"{more if asked else ''}Matching moves nothing.", match, others), line
    if s.to_review and not s.away:
        verb = "is" if s.to_review == 1 else "are"
        n = s.sure + s.unsure + s.waiting  # the user's own choices are final
        everything = Action("Match again" if n == 1 else "Match all again", "/go", True)
        yield Opening(f"{files(s.to_review)} {verb} ready to review", "Nothing moves until you approve the new names.",
                      "b", f"{'Done. ' if s.last == 'done' else ''}{files(s.to_review)} to review", _review_note(s),
                      review, (everything,) if n else ()), None
    if s.waiting and not s.away:
        one = s.waiting == 1
        text, saved = f"{files(s.waiting)} {'needs' if one else 'need'} subtitles", (
                "The app stopped there, because it couldn’t download any to compare with. What it had read is saved.")
        again, which = Action("Match again", "/go", True), Action("Open Review", "/review")
        if s.keys:
            why, to = f"{'It needs' if one else 'They need'} your OpenSubtitles login", "/settings/opensubtitles"
            yield Opening(text, saved, "c", why, "After that, match again.", Action("Open Settings", to), (which,)), Line(
                f"{text}. {why}.", Action("Open Settings", to))
        elif s.refused:
            why, to = "OpenSubtitles refused the download", "/settings/opensubtitles"
            yield Opening(text, saved, "c", why, "To fix it, turn on anonymous downloads for your key on its website, or "
                          "enter your login in Settings. After that, match again.", Action("Open Settings", to), (which, again)), Line(
                f"{text}. {why}.", Action("Open Settings", to))
        elif s.limit:
            yield Opening(text, saved, "c", s.resets, "The OpenSubtitles download limit was reached.", again, (which,)), Line(
                Markup("{}. {}").format(text, s.resets), replace(which, label="See which"))
        elif s.limit_over:
            text = f"{files(s.waiting)} can go on now"
            yield Opening(text, saved, "c", "The OpenSubtitles limit has reset", "You can press Match again now. Matching moves nothing.",
                          again, (which,)), Line(f"{text}, because the OpenSubtitles limit has reset.", again)
        elif s.outage:
            yield Opening(text, saved, "c", s.outage, "Matching moves nothing.", again, (which,)), Line(f"{text}. {s.outage}", again)
        else:
            text = f"{files(s.waiting)} can go on now"
            yield Opening(text, saved, "c", f"{'It needs' if one else 'They need'} subtitles, and the app can try again",
                          "Matching moves nothing.", again, (which,)), Line(f"{text}.", again)
    if s.problem:
        to = Action("Open Settings", "/settings") if "Settings" in s.problem else None
        yield Opening("These files can’t be matched yet", s.problem, "e", "Nothing was changed", "", again,
                      (to,) if to else ()), Line(s.problem, to)
    if s.asks:
        yield Opening("The app needs an answer from you", "Then it can match your new files.", "a",
                      _needs_answer(s.asks), "Choose on the card below."), None
    if s.names_waiting:
        w, stop = s.names_waiting, Action("Stop reminding me", "/fix/quiet", True)
        answers = f"{files(w.unsure)} {'needs' if w.unsure == 1 else 'need'} your answer"
        see = open_names("See names" if w.wrong else "See files", w.root, s.names_dir)
        yield Opening(f"{files(w.wrong, 'name')} to fix" if w.wrong else answers, "Nothing is renamed until you approve it.",
                      "b", f"{w.show} is matched", f"Also, {answers}." if w.wrong and w.unsure else "", see, (stop,)), Line(
            f"{w.show} has {files(w.wrong, 'name')} to fix." if w.wrong else f"{w.show}: {answers}.", see, stop)
    if not s.away:
        yield Opening("No new files", "Put a folder for each disc in the Input folder, or add your movies.", "e",
                      "Add files, then press Refresh", "", Action("Refresh", "/"),
                      (Action("Choose another folder", f"{choose}input"),), path=s.input_dir), None


def _needs_answer(asks: Sequence[Ask]) -> str:
    if len(asks) == 1:
        only = asks[0]
        name = f"{files(only.files)} outside a folder" if only.what == "loose" else only.name
        return f"{name} {'need' if only.what == 'loose' and only.files > 1 else 'needs'} an answer from you"
    return f"{len(asks)} {'cards' if any(a.what == 'loose' for a in asks) else 'folders'} need an answer from you"


def _review_note(s: State) -> str:
    n = s.to_review
    if n == 1:
        return ("You’ve chosen what it is." if s.chosen else "The app is sure about it." if s.sure else
                "The app isn’t sure about it, so it needs your answer.")
    if s.sure == n:
        return f"The app is sure about all {n}."
    if s.chosen == n:
        return f"You’ve chosen all {n}."
    if s.unsure == n:
        return f"The app isn’t sure about any of them, so all {n} need your answer."
    known = " and ".join(filter(None, [f"the app is sure about {s.sure}" if s.sure else "",
                                       f"you’ve chosen {s.chosen}" if s.chosen else ""])).replace(" and ", ", and ")
    known = known[0].upper() + known[1:]
    if not s.unsure:
        return f"{known}."
    return f"{known}. The other {'one needs' if s.unsure == 1 else f'{s.unsure} need'} your answer."


def _notes(s: State) -> list[Line]:
    settings = "/settings"
    found = []
    if s.keys and (s.away or not s.waiting):  # else the line about the waiting files says it
        found.append(Line(s.keys, Action("Open Settings", f"{settings}/opensubtitles")))
    if s.speech:
        found.append(Line(f"{s.speech}, so files without subtitles are harder to match.",
                          Action("How to set it up", f"{settings}/listening")))
    if s.unreadable:
        found.append(Line(f"These couldn’t be read: {', '.join(s.unreadable)}"))
    return found


# --- the cards

@dataclass(frozen=True)
class Shown:
    name: str
    path: str  # inside Input
    size: str
    length: str
    seen: int  # when it was last changed, so the browser gets a new picture


@dataclass(frozen=True)
class Folder:
    name: str
    to: str
    files: tuple[Shown, ...]

    @property
    def many(self) -> int:
        return len(self.files)


@dataclass(frozen=True)
class Job:
    title: str
    kind: str  # show, movie or ask
    folders: tuple[Folder, ...]
    stage: str = ""  # empty when `counts` say it
    say: str = ""
    counts: Mapping[str, int] = field(default_factory=dict)  # how sure, for files on Review
    actions: tuple[Action, ...] = ()
    again: Action | None = None
    take_back: Action | None = None
    aside: Action | None = None  # leave the files alone
    answered: bool = False  # the user just said what this is
    no_hint: bool = False
    reviewed: int = 0  # files with a match, or stopped for want of subtitles
    new: int = 0
    in_match: bool = False  # some of its files are in the matching that runs now

    @property
    def busy(self) -> bool:
        return self.stage == NOW

    @property
    def waits(self) -> bool:
        return self.stage == NEXT

    @property
    def files(self) -> tuple[Shown, ...]:
        return tuple(file for folder in self.folders for file in folder.files)


NOW, NEXT = "Matching now", "Waiting its turn."
# what the runner says it does with a file: for a card with one file, and with more
_WITH_IT = {"Looking up": ("Looking it up on TMDB.", "Looking up {} on TMDB."),
            "Reading": ("Reading its length and subtitles.", "Reading the length and subtitles of {}."),
            "Reading on-screen text in": ("Reading the text on screen.", "Reading the text on screen in {}."),
            "Listening to": ("Listening to what is said.", "Listening to what is said in {}.")}
SLOW = "This can take a few minutes."


@dataclass(frozen=True)
class Matching:
    batch: int
    doing: str
    only: Collection[str] | None = None  # the keys of its files, if not all
    now: Collection[str] = ()  # the keys of the files it is busy with, for a step that names no file


def ask_of(group: Group) -> str:
    """What to ask about a group that can't be matched. Empty if only TMDB is the problem."""
    if not group.folders[0]:
        return "loose"
    if group.tmdb_id is not None:
        return "season"
    return "show" if group.problem.startswith("Couldn't find") else ""


def jobs(groups: Sequence[Group], reviewed: Mapping[str, tuple[Item, int]], lengths: Mapping[str, float | None],
         size_text: Callable[[int], str], marked: Callable[[str], str | None], movie_named: Callable[[str], str],
         matching: Matching | None = None, answered: str | None = None) -> list[Job]:
    """One card for each show and season and for each movie, in the order of their folders, so none jumps around.

    `reviewed` has each file's item and section on Review. `marked` is runner.movie_mark.
    """
    found = []
    if matching and matching.only is None:
        matching = replace(matching, only={file.key for group in groups if group.ready for file in group.files})
    if matching and any(matching.doing.endswith(file_name(file)) for group in groups for file in group.files):
        matching = replace(matching, now=())  # the card with that file is the one
    for group in groups:
        for title, members in _movies(group, reviewed) if group.kind == "movie" else [(group.title, group.files)]:
            names = dict.fromkeys(file.folder for file in members)
            folders = folders_of(members, size_text, lengths)
            one = replace(group, files=tuple(members), folders=tuple(names))
            job = _job(one, title, folders, reviewed, movie_named, matching)
            first = next(iter(names))
            if group.kind == "movie" and marked(first) == first:
                job = replace(job, take_back=Action(
                    "Not a movie?" if len(members) == 1 or first else "Not movies?", group_page(first), True,
                    (("kind", "none"),)))
            job = replace(job, answered=answered == first)
            if answered is not None and answered == first and not job.actions[1:] and job.actions[:1] and (
                    job.actions[0].label == "Match"):
                which = "movie it is" if group.kind == "movie" else "episodes these are"
                job = replace(job, say=f"Got it. Press Match to find out which {which}.")
            found.append((first.casefold(), title.casefold(), job))
    return [job for *_, job in sorted(found, key=lambda one: one[:2])]


def by_need(cards: Sequence[Job], matching: bool) -> list[tuple[str, list[Job]]]:
    """The cards under headings, those that need an answer first. While matching they all stay where they are.
    A card that was just answered keeps its place too."""
    asks = [job for job in cards if job.kind == "ask" or job.answered]
    rest = [job for job in cards if job not in asks]
    ready = [] if matching else [job for job in rest if job.reviewed and not job.new]
    n = sum(job.kind == "ask" for job in asks)
    found = [(f"Need an answer from you ({n})" if n else "Just answered", asks),
             (f"Ready to match ({len(rest) - len(ready)})" if not matching else "Your other files",
              [job for job in rest if job not in ready]),
             (f"Ready to review ({len(ready)})", ready)]
    found = [(title, jobs) for title, jobs in found if jobs]
    return found if len(found) > 1 else [("", jobs) for _, jobs in found]


def folders_of(found: Sequence[VideoFile], size_text: Callable[[int], str],
               lengths: Mapping[str, float | None]) -> tuple[Folder, ...]:
    return tuple(Folder(name, group_page(name), tuple(
        Shown(file.path.name, file_name(file), size_text(file.size), length_text(lengths.get(file.key)), file.mtime_ns)
        for file in found if file.folder == name)) for name in dict.fromkeys(file.folder for file in found))


def _doing(label: str, files: Sequence[VideoFile]) -> str:
    """What is being done, for the card. It names the file only if the card has more."""
    file = next(file for file in files if label.endswith(file_name(file)))
    start = label.removesuffix(file_name(file)).strip()
    return _WITH_IT[start][0] if len(files) == 1 and start in _WITH_IT else doing_now(label, card=True)


def _job(group: Group, title: str, folders: tuple[Folder, ...], reviewed: Mapping[str, tuple[Item, int]],
         movie_named: Callable[[str], str], matching: Matching | None) -> Job:
    movie, n = group.kind == "movie", len(group.files)
    items = [reviewed[file.key] for file in group.files if file.key in reviewed]
    new = n - len(items)
    kinds = [item.kind for item, _ in items]
    counts = {kind: kinds.count(kind) for kind in ("Strong", "Likely", "Unsure", CHOICE, NEEDS_SUBTITLES) if kind in kinds}
    no_hint = movie and any(not (file.key in reviewed and reviewed[file.key][0].row.pick)
                            and not guesses_from(file.names) for file in group.files)
    job = Job(title, "movie" if movie else "show" if group.ready else "ask", folders, counts=counts, no_hint=no_hint,
              reviewed=len(items), new=new)
    look, waiting = (), counts.get(NEEDS_SUBTITLES, 0)
    ready = len(items) - waiting
    if items:
        sections = [section for _, section in items]
        look = (Action(f"Review {ready}" if ready else "Open Review", f"/review#show-{max(set(sections), key=sections.count)}"),)
    if matching and group.ready:
        keys = [file.key for file in group.files if matching.only is None or file.key in matching.only]
        job = replace(job, in_match=bool(keys))
        if any(matching.doing.endswith(file_name(file)) for file in group.files):
            return replace(job, stage=NOW, say=_doing(matching.doing, group.files), counts={}, actions=())
        if any(key in matching.now for key in keys):
            return replace(job, stage=NOW, say=doing_now(matching.doing, card=True), counts={}, actions=())
        done = sum(item.row.batch_id == matching.batch for item, _ in items)
        if done and done == len(keys):
            return replace(job, stage="Done." if not counts else "", actions=look)
        if keys and len(keys) == len(matching.only or ()):  # nothing else is being matched
            return replace(job, stage=NOW, say=doing_now(matching.doing, card=True), counts={}, actions=())
        if keys:
            return replace(job, stage=NEXT, counts={}, actions=())
    if group.ready:
        what = tuple(("file", file.path) for file in job.files) if movie else tuple(
            ("folder", folder.name) for folder in folders)
        match = Action("Match", "/go", True, (*what, ("new", "1")))
        if not items:
            stage = ("Movie. " if movie else "") + "Not matched yet."
            return replace(job, stage=stage, actions=() if matching else (match,))
        if new:
            return replace(job, stage=", ".join([
                *([f"{ready} ready to review"] if ready else []),
                *([f"{waiting} {'needs' if waiting == 1 else 'need'} subtitles"] if waiting else []), f"{new} still to match"]),
                           actions=look if matching else (match, *look))
        return replace(job, actions=look, again=None if matching else Action("Match again", "/go", True, what))
    ask, page = ask_of(group), group_page(group.folders[0])
    movie_too = Action("Movie", page, True, (("kind", "movie"),))
    leave = Action("Leave it alone" if n == 1 or group.folders[0] else "Leave them alone", page, True, (("kind", "alone"),))
    if ask == "loose":
        return replace(job, title=f"{files(n)} {'isn’t' if n == 1 else 'aren’t'} in a folder",
                       stage="Is this a movie?" if n == 1 else "Are these movies?",
                       say="Episodes need a folder for each disc.",
                       actions=(replace(movie_too, label="Movie" if n == 1 else "Movies"), leave))
    if ask == "season":
        name = _season_less(group)
        return replace(job, title=name, stage="Which season is this?",
                       say=f"It looks like {name}, but the folder name {group.folders[0]} doesn’t say the season.",
                       actions=(Action("Choose season", f"{page}#show"), replace(movie_too, label="It’s a movie")))
    if ask:
        named = movie_named(group.folders[0])
        return replace(job, stage="Is this a movie or a show?", aside=leave,
                       say=f"No show has this name, but there is a movie: {named}." if named else
                       f"No show on TMDB is called {parse_folder_name(PurePath(group.folders[0]).name).show}.",
                       actions=(movie_too, Action("Show", f"{page}#show")))
    return replace(job, stage="Can’t match yet.", say=group.problem, actions=(Action("Try again", "/"),))


def _movies(group: Group, reviewed: Mapping[str, tuple[Item, int]]) -> list[tuple[str, list[VideoFile]]]:
    """The files of each movie, going by their names, or by the user's choice if a name says nothing.

    Discs and extras stay with the movie of their folder."""
    found: dict[tuple[str, str], tuple[str, list[VideoFile]]] = {}
    for file in group.files:
        guess = next(iter(guesses_from(file.names)), None)
        pick = reviewed[file.key][0].row.pick if file.key in reviewed else None
        title = _CD.sub("", guess.title).strip() + (f" ({guess.year})" if guess.year else "") if guess else (
            pick.episodes[0].label if pick and pick.episodes else PurePath(file.folder).name or file.path.name)
        found.setdefault((file.folder, title.casefold()), (title, []))[1].append(file)
    return list(found.values())


def _season_less(group: Group) -> str:
    """The show's name, which build_groups gives only in its problem text."""
    name = group.problem.removeprefix("Looks like ").partition(", but the season")[0]
    return name if name != group.problem else group.title


def length_text(seconds: float | None) -> str:
    if not seconds:
        return ""
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min" if minutes else "Under a minute"
    return f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


# --- solved lately

@dataclass(frozen=True)
class Solved:
    title: str
    text: str
    when: str
    picture: str


def solved(moves: Sequence[Move], fix_sets: Sequence[FixSet], events: Sequence[dict],
           most: int = 3) -> list[Solved]:
    """The last approvals that still stand, newest first. What was cleared from History is left out."""
    kept = {event["move_id"] for event in events}, {event["fix_id"] for event in events}
    approvals: dict[tuple[str, int], list] = {}
    for move in moves:
        if move.status == "moved" and move.id in kept[0]:
            approvals.setdefault(("move", move.approval), []).append(move)
    for one in fix_sets:
        if one.status == "done" and one.id in kept[1]:
            approvals.setdefault(("fix", one.approval), []).append(one)
    newest = sorted(approvals.items(), key=lambda pair: pair[1][0].at, reverse=True)[:most]
    found = []
    for (kind, _), done in newest:
        if kind == "move":
            title, text, one = f"Moved {files(len(done))}", contents(done), done[0]
            picture = f"/history/{one.id}/picture.jpg"
        else:
            videos = [file for one in done for file in one.files if file.video]
            title, text, one = f"Renamed {files(len(videos))}", renamed(done), videos[0]
            picture = f"/history/names/{one.id}/picture.jpg"
        found.append(Solved(title, text, when(done[0].at), picture))
    return found


def contents(moves: Sequence[Move]) -> str:
    """What moved together: "1 movie: Abbots (1986) · 5 episodes of Night Show, Season 1"."""
    movies: dict[str, Move] = {}  # the parts of a movie count once
    episodes, extras = [], []
    for move in moves:
        code = move.codes[0] if move.codes else ""
        if code.startswith("movie-"):
            movies.setdefault(code.partition("-pt")[0], move)
        else:
            (episodes if code else extras).append(move)
    said = []
    if movies:
        name = _PART.sub("", next(iter(movies.values())).destination.stem)
        said.append(f"1 movie: {name}" if len(movies) == 1 else f"{len(movies)} movies")
    if episodes:
        said.append(_episodes([(show_of(move.destination), move.codes[0]) for move in episodes]))
    if extras:
        said.append(f"1 extra: {extras[0].destination.stem}" if len(extras) == 1 else f"{len(extras)} extras")
    return " · ".join(said)


def renamed(sets: Sequence[FixSet]) -> str:
    videos = [(one.show, file) for one in sets for file in one.files if file.video]
    known = [(show, file.codes[0]) for show, file in videos if file.codes]
    others = len(videos) - len(known)
    return " · ".join([*([_episodes(known)] if known else []),
                       *([f"{files(others, 'other file')} of {videos[0][0]}"] if others else [])])


def _episodes(found: Sequence[tuple[str, str]]) -> str:
    """`found` has each episode's show and its code. The parts of an episode count once."""
    found = list(dict.fromkeys((show, code.partition("-pt")[0]) for show, code in found))
    shows, seasons = dict.fromkeys(show for show, _ in found), {code[:3] for _, code in found}
    if len(found) == 1:
        return f"1 episode: {found[0][0]} {found[0][1]}"
    if len(shows) > 1:
        return f"{len(found)} episodes of {len(shows)} shows"
    season = f", Season {int(next(iter(seasons))[1:])}" if len(seasons) == 1 else ""
    return f"{len(found)} episodes of {found[0][0]}{season}"


def show_of(destination: Path) -> str:
    """The show's name, or Movies. Movies can be filed with or without a folder."""
    above = [folder.name for folder in destination.parents[:3]]
    return above[1] if "Movies" not in above or above[2:] == ["TV Shows"] else "Movies"


def when(at: float, now: float | None = None) -> str:
    """"Today, 4:29 PM", or with the date for older things."""
    then, today = time.localtime(at), time.localtime(now)
    clock = time.strftime("%I:%M %p", then).lstrip("0")
    days = (date(*today[:3]) - date(*then[:3])).days
    if days in (0, 1):
        return f"{'Yesterday' if days else 'Today'}, {clock}"
    year = "" if then.tm_year == today.tm_year else f", {then.tm_year}"
    return f"{time.strftime('%b', then)} {then.tm_mday}{year}, {clock}"
