"""Fix the names of files already in a show's folder: decide what changes, and in what order.

Nothing here changes a file.
"""

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .library import ShowFolder, season_folder, season_number, subtitle_ending
from .matching import HOLDS_TWO, NOT_CHOSEN
from .models import Pick, VideoFile
from .mover import ROUNDING_NS, is_protected
from .naming import LONGEST_NAME, TEMP, CannotName, library_path, name_key
from .review import CHOICE, Item, pick_of

_CODES = re.compile(r"(?<![a-z0-9])s(\d{1,2})((?:-?e\d{1,3})+)(?!\d)", re.IGNORECASE)


@dataclass(frozen=True)
class Step:
    id: int
    start: Path
    end: Path


def temp_path(old: Path) -> Path:
    """Where a file waits while others take their names."""
    name = old.name
    if len((name + TEMP).encode()) > LONGEST_NAME:
        code = "-" + hashlib.sha256(name.encode()).hexdigest()[:8]
        room = LONGEST_NAME - len((code + TEMP).encode())
        name = name.encode()[:room].decode(errors="ignore") + code
    return old.with_name(name + TEMP)


def order(now: dict[int, Path], goal: dict[int, Path], temp: dict[int, Path]) -> list[Step]:
    """Renames that never need a taken name, from wherever the files are.

    When every wanted name is held, the files form a ring, so one of them steps aside.
    """
    at, steps = dict(now), []
    left = {id for id in at if at[id] != goal[id]}
    while left:
        held = {name_key(path) for path in at.values()}
        free = [id for id in sorted(left) if name_key(goal[id]) not in held]
        id = free[0] if free else min(left)
        end = goal[id] if free else temp[id]
        steps.append(Step(id, at[id], end))
        at[id] = end
        if free:
            left.discard(id)
    return steps


@dataclass(frozen=True)
class Change:
    """A video, and the name it should have.

    kind: wrong (its name says another episode, or none), wording (the right episode, written or
    filed differently), right, probable (a guess, but the episode in its name), or unsure (`new` is a
    guess, if there is one).
    """

    item: Item
    old: Path
    new: Path | None
    kind: str
    ticked: bool


@dataclass(frozen=True)
class Planned:
    """Files that are renamed together or not at all."""

    changes: tuple[Change, ...]
    subtitles: tuple[tuple[VideoFile, Path], ...] = ()  # each with its new name
    problem: str = ""


def changes(items: Sequence[Item], show: ShowFolder) -> list[Change]:
    """Each item's tick box is set to suit renaming: only a sure, wrong name starts ticked."""
    found = []
    answers = Counter(code for item in items if (pick := pick_of(item.row)) for code in pick.codes)
    for item in items:
        old, pick, new = item.row.file.path, pick_of(item.row), None
        if pick:
            try:
                new = _new_path(old, pick, show)
            except CannotName:
                pass
        same = new is not None and _written(new) == _written(old)
        if new is None or not item.can_tick or item.kind not in ("Strong", "Likely", CHOICE):
            kind = "probable" if _probable(item, answers) else "unsure"
        elif same:
            kind = "right"
        else:
            codes = {(e.season, e.number) for e in pick.episodes}
            kind = "wording" if codes and codes == _codes_in(old.name) else "wrong"
        can_tick = item.can_tick and new is not None and not same
        default = can_tick and item.default and kind == "wrong"
        ticked = can_tick and (default if item.row.ticked is None else item.row.ticked)
        found.append(Change(replace(item, can_tick=can_tick, default=default, ticked=ticked),
                            old, new, kind, ticked))
    return found


def _probable(item: Item, answers: Counter) -> bool:
    """Whether a guess is the episode in the file's name, and nothing but proof is missing."""
    result = item.row.result
    if item.kind != "Unsure" or item.stopped or not item.guesses:
        return False
    guess = result.episode
    return ({(guess.season, guess.number)} == _codes_in(item.row.file.path.name) and answers[guess.code] == 1
            and result.reason != HOLDS_TWO and not result.reason.endswith(NOT_CHOSEN))


def _new_path(old: Path, pick: Pick, show: ShowFolder) -> Path:
    path = library_path(show.name, pick, old.suffix)
    if pick.episodes:
        return season_folder(show, pick.episodes[0].season, old) / path.name
    folder = show.root / path.parent
    return next((f for f in show.names if name_key(f) == name_key(folder)), folder) / path.name


def _written(path: Path) -> str:
    return unicodedata.normalize("NFC", str(path))


def _codes_in(name: str) -> set[tuple[int, int]]:
    return {(int(season), int(number)) for season, numbers in _CODES.findall(name)
            for number in re.findall(r"\d+", numbers)}


def _slot(path: Path) -> str:
    """A name without its ending: X.mkv and X.mp4 are one episode to Plex and to subtitle files."""
    return name_key(path.with_suffix(""))


def links(found: Sequence[Change]) -> list[tuple[Change, ...]]:
    """Wrong names, with those that need each other's together."""
    return _linked([change for change in found if change.kind == "wrong"])


def _linked(found: Sequence[Change]) -> list[tuple[Change, ...]]:
    """Files in one set wherever one has a name that another needs. Each set keeps the order given."""
    sets: list[tuple[set[str], set[str], list[int]]] = []  # names held, names needed, places in found
    for place, change in enumerate(found):
        held, needed, places = {_slot(change.old)}, {_slot(change.new)}, [place]
        apart = []
        for one in sets:
            if one[0] & needed or one[1] & held:
                held, needed, places = held | one[0], needed | one[1], places + one[2]
            else:
                apart.append(one)
        sets = [*apart, (held, needed, places)]
    return [tuple(found[place] for place in places)
            for places in sorted(sorted(places) for _, _, places in sets)]


def plan(ticked: Collection[int], found: Sequence[Change], show: ShowFolder,
         protected: Sequence[Path], busy_names: Collection[str]) -> list[Planned]:
    """One for each linked set of ticked files. A set with a problem can't go ahead.

    `busy_names` are the names, as name_key gives them, that unfinished moves use.
    """
    chosen = [change for change in found if change.item.id in ticked and change.item.can_tick]
    wanted = Counter(_slot(change.new) for change in chosen)
    names = {name_key(folder): {name_key(Path(name)): name for name in inside}
             for folder, inside in show.names.items()}
    plans = []
    for group in _linked(chosen):
        subtitles = tuple(
            (file, change.new.with_name(change.new.stem + subtitle_ending(change.old, file.path.name)))
            for change in group for file in show.subtitles.get(change.old, ()))
        problem = (_held(group, found, wanted) or _taken(group, subtitles, names, show)
                   or _not_allowed(group, subtitles, protected, busy_names))
        plans.append(Planned(group, subtitles, problem))
    return plans


def _held(group: Sequence[Change], found: Sequence[Change], wanted: Counter) -> str:
    """Whether another episode's file has, or would get, one of the names."""
    ids = {change.item.id for change in group}
    holders = {_slot(change.old): change for change in found if change.item.id not in ids}
    for change in group:
        if wanted[_slot(change.new)] > 1:
            return (f"Another ticked file would get the same name, “{change.new.name}”, so neither is "
                    "changed.")
        holder = holders.get(_slot(change.new))
        if holder and holder.kind in ("right", "wording"):
            codes = " and ".join(e.code for e in pick_of(holder.item.row).episodes)
            return (f"“{holder.old.name}” is also {codes}. Two files seem to hold the same episode, so "
                    "neither is changed.")
        if holder:
            return (f"“{holder.old.name}” still has a name that is needed here. Tick it too, or choose its "
                    "episode first.")
    return ""


def _files(group: Sequence[Change], subtitles: Iterable[tuple[VideoFile, Path]]
           ) -> list[tuple[VideoFile, Path]]:
    return [*((change.item.row.file, change.new) for change in group), *subtitles]


def _taken(group: Sequence[Change], subtitles: Sequence[tuple[VideoFile, Path]],
           names: dict[str, dict[str, str]], show: ShowFolder) -> str:
    """Whether something else has a name that is needed, even for a moment."""
    files = _files(group, subtitles)
    leaving = {name_key(file.path) for file, _ in files}
    for file, new in files:
        if len(new.name.encode()) > LONGEST_NAME:
            return f"The new name for “{file.path.name}” is too long."
        folder = names.get(name_key(new.parent))
        link = show.linked_seasons.get(season_number(new.parent.name))
        if folder is None and (link or name_key(Path(new.parent.name)) in names[name_key(show.root)]):
            return (f"“{(link or new.parent).name}” isn't a folder the app can use. It may be a link, or a folder "
                    "that can't be read.")
        for path in (new, temp_path(file.path)):
            there = names.get(name_key(path.parent), {}).get(name_key(Path(path.name)))
            if there and name_key(path) not in leaving:
                return f"A file called “{there}” is already there. Move or rename it yourself first."
    return ""


def _not_allowed(group: Sequence[Change], subtitles: Sequence[tuple[VideoFile, Path]],
                 protected: Sequence[Path], busy_names: Collection[str]) -> str:
    files = _files(group, subtitles)
    for file, new in files:
        if is_protected(file.path, protected) or is_protected(new, protected):
            return "This is in a protected folder, so the app won't change it."
        if {name_key(file.path), name_key(new)} & set(busy_names):
            return (f"“{file.path.name}” is part of an unfinished move. Finish or cancel it on the Moves "
                    "page first.")
    for at, (file, _) in enumerate(files):
        for other, _ in files[:at]:
            if file.size == other.size and abs(file.mtime_ns - other.mtime_ns) < ROUNDING_NS:
                return (f"“{other.path.name}” and “{file.path.name}” have the same size and time, so the "
                        "app couldn't tell them apart if it were interrupted.")
    return ""


def digest(plans: Sequence[Planned]) -> str:
    """Differs if any file, size, time, name or problem does."""
    said = [[one.problem, [[str(file.path), file.size, file.mtime_ns, str(new)]
                           for file, new in _files(one.changes, one.subtitles)]] for one in plans]
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()
