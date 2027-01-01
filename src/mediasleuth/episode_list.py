"""The order of the episodes to choose from by hand: what other files have goes last, what is likely goes first."""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from .fixes import Change, codes_in
from .models import Episode
from .review import CHOICE, Item, is_movie, pick_of

NEAR = 8
SHORT = 12  # a list this long needs no groups of its own
_HOW = {CHOICE: "You chose this for ", "Strong": "Matched to ", "Likely": "Likely match for "}


@dataclass(frozen=True)
class Note:
    """Words about an episode, around the name of a file."""

    before: str
    name: str = ""
    after: str = ""


@dataclass(frozen=True)
class Known:
    """What the app knows about the other files of a show, by episode code."""

    taken: Mapping[str, Note]
    given_up: Mapping[str, Note]  # in the name of a file that is another episode


@dataclass(frozen=True)
class Shelves:
    near: Sequence[Episode]
    rest: Sequence[Episode]
    taken: Sequence[Episode]
    number: str  # in this file's name, if `near` goes by it


def known(item: Item, others: Iterable[Item | Change], finished: Collection[str] = ()) -> Known:
    """`finished` holds the codes of episodes that are already in Finished."""
    holders: dict[str, list[tuple[str, str]]] = {}
    given_up = {}
    for other in others:
        change = other if isinstance(other, Change) else None
        one = change.item if change else other
        name = one.row.file.path.name
        if (one.id == item.id or one.stopped or is_movie(one.row)
                or one.row.group["tmdb_id"] != item.row.group["tmdb_id"]):
            continue
        named = [f"S{season:02d}E{number:02d}" for season, number in sorted(codes_in(name))]
        if change and change.kind == "probable":
            for code in named:
                holders.setdefault(code, []).append(("Probably ", name))
            continue
        pick = pick_of(one.row)
        if one.kind not in _HOW or not pick or pick.typed or not pick.episodes:
            continue
        for code in pick.codes:
            holders.setdefault(code, []).append((_HOW[one.kind], name))
        if not set(named) & set(pick.codes):
            now = "-".join(pick.codes)
            given_up |= {code: Note("", name, f" has this number now, but it matches {now}.") for code in named}
    taken = {code: Note(found[0][0], found[0][1], f" and {len(found) - 1} more" if len(found) > 1 else "")
             for code, found in holders.items()}
    taken |= {code: Note("You already have this one") for code in finished}
    return Known(taken, {code: note for code, note in given_up.items() if code not in taken})


def shelves(episodes: Sequence[Episode], guesses: Collection[str], name: str, about: Known) -> Shelves:
    """`name` is the file's. An episode nobody claims whose number another file gives up comes first."""
    left = [e for e in episodes if e.code not in guesses]
    taken, free = [e for e in left if e.code in about.taken], [e for e in left if e.code not in about.taken]
    own = min(codes_in(name), default=None)
    if len(free) <= SHORT or own is None or not any(e.season == own[0] for e in episodes):
        return Shelves(free, (), taken, "")
    closest = sorted((e for e in free if e.season == own[0]), key=lambda e: (abs(e.number - own[1]), e.number))
    spare = [e for e in closest if e.code in about.given_up][:NEAR // 2]
    near = spare + sorted([e for e in closest if e not in spare][:NEAR - len(spare)], key=lambda e: e.number)
    return Shelves(near, [e for e in free if e not in near], taken, f"S{own[0]:02d}E{own[1]:02d}")
