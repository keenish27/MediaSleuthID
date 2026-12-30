"""Find title cards and credits in text read from the picture. No file access."""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import groupby

from .models import Clue, Episode, ScreenLine
from .nicknames import SAME_NAME, same_first_name

TITLE_SIMILARITY = 0.90
NAME_SIMILARITY = 0.88
_SHORT_TITLE = 6  # letters; shorter titles turn up by chance

_WRITER = re.compile(r"writ\w{2,4}\s*by|teleplay|screenplay|story\s*by", re.IGNORECASE)
_DIRECTOR = re.compile(r"direct\w{0,3}\s*by", re.IGNORECASE)
_BOTH = re.compile(r"writ\w{2,4}\s*(and|&)\s*direct\w{0,3}\s*by|direct\w{0,3}\s*(and|&)\s*writ\w{2,4}\s*by", re.IGNORECASE)
_OTHER = re.compile(r"produc|created|starring|music|edit(ed|or)|photograph|casting", re.IGNORECASE)
_BETWEEN_NAMES = re.compile(r"\band\b|&|,|\bby\b", re.IGNORECASE)
_APOSTROPHE = re.compile("['\u2018\u2019\u02bc`]")
_NUMBER = re.compile(r"(?<![a-z0-9])(?:s\d+[ ._]?e\d+(?:-?e\d+)*|\d+x\d+)[a-z]?(?![a-z0-9])", re.IGNORECASE)
_PART = re.compile(r"\s*\((part )?\d+\)\s*$", re.IGNORECASE)


@lru_cache(maxsize=20_000)
def _plain(text: str) -> str:
    """Lowercase letters and digits only, without accents."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text.lower() if c.isascii() and c.isalnum())


def _any_similar(texts: Iterable[str], wanted: str, least: float) -> bool:
    if not wanted:
        return False
    compared = SequenceMatcher(None, "", wanted, autojunk=False)
    for text in texts:
        if 2 * min(len(text), len(wanted)) < least * (len(text) + len(wanted)):  # too different in length
            continue
        compared.set_seq1(text)
        if compared.quick_ratio() >= least and compared.ratio() >= least:
            return True
    return False


def _frames(lines: Iterable[ScreenLine]) -> list[list[str]]:
    return [[line.text for line in frame] for _, frame in groupby(lines, key=lambda x: x.at_s)]


def titles_shown(lines: Sequence[ScreenLine], episodes: Sequence[Episode]) -> list[Episode]:
    """Episodes whose full title is on screen, on one line or two."""
    shown = set()
    for frame in _frames(lines):
        shown.update(_plain(text) for text in frame)
        shown.update(_plain(a + b) for a, b in zip(frame, frame[1:]))
    found = []
    for episode in episodes:
        title = _plain(_PART.sub("", episode.title))
        if _any_similar(shown, title, TITLE_SIMILARITY):
            found.append(episode)
    return found


def title_clue(lines: Sequence[ScreenLine], episodes: list[Episode], show: str) -> Clue | None:
    """The one episode whose full title is on screen."""
    found = titles_shown(lines, episodes)
    if len(found) != 1:
        return None
    title = _PART.sub("", found[0].title)
    weak = (len(title.split()) < 2 or len(_plain(title)) < _SHORT_TITLE
            or _plain(title) == _plain(show))
    return Clue("title", found[0].code, f"“{found[0].title}” is on screen", not weak)


def title_in_name(name: str, episode: Episode, episodes: list[Episode], show: str) -> bool:
    """Whether a subtitle file's name holds this episode's full title and no other's."""
    def title(e: Episode) -> str:
        return _plain(_PART.sub("", e.title))

    named, own = _plain(name), title(episode)
    if len(own) < _SHORT_TITLE or own in _plain(show) or own not in named:
        return False
    # a shorter title inside this one, as in "Harbor" and "Harbor Returns", is no rival
    return not any(title(e) in named and (title(e) == own or title(e) not in own)
                   for e in episodes if e.code != episode.code and title(e))


def named_episodes(name: str, episodes: Iterable[Episode]) -> list[Episode]:
    """The one or two episodes whose titles come right after the number in a subtitle file's name.

    Empty when there is no title, or when it doesn't name one episode for certain.
    """
    number = _NUMBER.search(name)
    if not number:
        return []
    rest = [plain for word in re.split(r"[\W_]+", _APOSTROPHE.sub("", name[number.end():])) if (plain := _plain(word))]
    titles: dict[str, list[Episode]] = {}
    for episode in episodes:
        titles.setdefault(_plain(_PART.sub("", episode.title)), []).append(episode)
    found: list[Episode] = []
    while rest and len(found) < 2:
        if found and rest[0] == "and":
            rest = rest[1:]
        lengths = [n for n in range(1, len(rest) + 1) if "".join(rest[:n]) in titles]
        if not lengths:
            break
        title = "".join(rest[:lengths[-1]])
        if len(titles[title]) > 1 or len(title) < _SHORT_TITLE:
            return []
        found += titles[title]
        rest = rest[lengths[-1]:]
    return found if len({e.code for e in found}) == len(found) else []


@lru_cache(maxsize=50_000)
def _same_person(a: str, b: str) -> bool:
    if _any_similar([_plain(a)], _plain(b), NAME_SIMILARITY):
        return True
    first, second = ([_plain(word) or word.lower() for word in name.split()] for name in (a, b))
    if len(first) > 1 and len(second) > 1:  # with or without a middle name
        return first[-1] == second[-1] and same_first_name(first[0], second[0])
    return _plain(a) in _with_nicknames(second) or _plain(b) in _with_nicknames(first)  # read without its spaces


def _with_nicknames(name: Sequence[str]) -> set[str]:
    if len(name) < 2:
        return set()
    return {other + rest for other in SAME_NAME.get(name[0], ()) for rest in ("".join(name[1:]), name[-1])}


def _names_in(text: str, known: Iterable[str]) -> set[str]:
    parts = [part.strip() for part in _BETWEEN_NAMES.split(text) if part.strip()]
    whole = _plain(text)
    return {name for name in known
            if _plain(name) in whole or any(_same_person(part, name) for part in parts)}


def _labels(text: str) -> list[tuple[int, int, tuple[str, ...]]]:
    """Where each label starts and ends, and the roles it is for."""
    if both := _BOTH.search(text):
        return [(both.start(), both.end(), ("writer", "director"))]
    return sorted((m.start(), m.end(), (role,)) for role, label in (("writer", _WRITER), ("director", _DIRECTOR))
                  for m in label.finditer(text))


def credits_begun(text: str) -> set[str]:
    return {role for _, _, roles in _labels(text) for role in roles}


def _read_credits(lines: Sequence[ScreenLine], episodes: list[Episode]) -> dict[str, set[str]]:
    known = {role: {c.name for e in episodes for c in e.credits if c.role == role}
             for role in ("writer", "director")}
    read: dict[str, set[str]] = {"writer": set(), "director": set()}
    for frame in _frames(lines):
        blended = len({label for text in frame for _, _, label in _labels(text)}) > 1
        roles: tuple[str, ...] = ()
        for text in frame:
            labels = _labels(text)
            if not labels and _OTHER.search(text):
                roles = ()
                continue
            # what follows each label on its own line, or the whole line under an earlier label
            pieces = [(roles, text[:labels[0][0]] if labels else text)]
            for number, (_, end, label) in enumerate(labels):
                stop = labels[number + 1][0] if number + 1 < len(labels) else len(text)
                pieces.append((label, text[end:stop]))
                roles = label
            for label, piece in pieces:
                for role in label:
                    names = _names_in(piece, known[role])
                    if blended:  # one credit fading into the next: whose is it?
                        names = {name for name in names if not all(
                            any(_same_person(name, other) for other in people) for people in known.values())}
                    read[role] |= names
    return read


def _fits(episode: Episode, read: dict[str, set[str]]) -> bool:
    return all(any(c.role == role and _same_person(c.name, name) for c in episode.credits)
               for role, names in read.items() for name in names)


def credits_fit(lines: Sequence[ScreenLine], episodes: list[Episode]) -> frozenset[str] | None:
    """Codes of the episodes the credits allow, or None without usable credits.

    A name that was missed can only let more episodes fit.
    """
    read = _read_credits(lines, episodes)
    if not all(read.values()):
        return None
    return frozenset(e.code for e in episodes if _fits(e, read))


def credits_allow(lines: Sequence[ScreenLine], episodes: list[Episode]) -> frozenset[str]:
    """Codes of episodes whose TMDB credits have gaps, so the names read can't rule them out."""
    read = _read_credits(lines, episodes)
    gaps = [(e, {c.role for c in e.credits}) for e in episodes]
    return frozenset(e.code for e, roles in gaps if not roles >= set(read)
                     and _fits(e, {role: read[role] for role in roles & set(read)}))


def credits_clue(lines: Sequence[ScreenLine], chosen: list[Episode],
                 whole_show: list[Episode]) -> Clue | None:
    fit = credits_fit(lines, whole_show)
    if fit is None or len(fit) != 1 or not fit <= {e.code for e in chosen}:
        return None
    read = _read_credits(lines, whole_show)
    complete = all({c.role for c in e.credits} >= {"writer", "director"} for e in whole_show
                   if e.season or e in chosen)  # specials often have none
    return Clue("credits", next(iter(fit)),
                f"Written by {', '.join(sorted(read['writer']))}; "
                f"directed by {', '.join(sorted(read['director']))}", complete)
