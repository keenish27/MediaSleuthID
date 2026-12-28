"""Find title cards and credits in text read from the picture. No file access."""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from difflib import SequenceMatcher
from itertools import groupby

from .models import Clue, Episode, ScreenLine

TITLE_SIMILARITY = 0.90
NAME_SIMILARITY = 0.88
_SHORT_TITLE = 6  # letters; shorter titles turn up by chance

_WRITER = re.compile(r"writ\w{2,4}\s*by|teleplay|screenplay|story\s*by", re.IGNORECASE)
_DIRECTOR = re.compile(r"direct\w{0,3}\s*by", re.IGNORECASE)
_OTHER = re.compile(r"produc|created|starring|music|edit(ed|or)|photograph|casting", re.IGNORECASE)
_BETWEEN_NAMES = re.compile(r"\band\b|&|,|\bby\b", re.IGNORECASE)
_PART = re.compile(r"\s*\((part )?\d+\)\s*$", re.IGNORECASE)


def _plain(text: str) -> str:
    """Lowercase letters and digits only, without accents."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text.lower() if c.isascii() and c.isalnum())


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0.0


def _frames(lines: Iterable[ScreenLine]) -> list[list[str]]:
    return [[line.text for line in frame] for _, frame in groupby(lines, key=lambda x: x.at_s)]


# --- titles

def title_clue(lines: Sequence[ScreenLine], episodes: list[Episode], show: str) -> Clue | None:
    """The one episode whose full title is on screen, on one line or two."""
    shown = set()
    for frame in _frames(lines):
        shown.update(_plain(text) for text in frame)
        shown.update(_plain(a + b) for a, b in zip(frame, frame[1:]))
    found = []
    for episode in episodes:
        title = _plain(_PART.sub("", episode.title))
        if any(_similar(text, title) >= TITLE_SIMILARITY for text in shown):
            found.append(episode)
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


# --- credits

def _same_person(a: str, b: str) -> bool:
    if _similar(_plain(a), _plain(b)) >= NAME_SIMILARITY:
        return True
    first, second = a.lower().split(), b.lower().split()  # with or without a middle name
    return len(first) > 1 and len(second) > 1 and (first[0], first[-1]) == (second[0], second[-1])


def _names_in(text: str, known: Iterable[str]) -> set[str]:
    parts = [part.strip() for part in _BETWEEN_NAMES.split(text) if part.strip()]
    whole = _plain(text)
    return {name for name in known
            if _plain(name) in whole or any(_same_person(part, name) for part in parts)}


def credits_begun(text: str) -> set[str]:
    """Which of the two useful credits this line announces: the writer's, the director's, or both."""
    return {role for role, label in (("writer", _WRITER), ("director", _DIRECTOR)) if label.search(text)}


def _read_credits(lines: Sequence[ScreenLine], episodes: list[Episode]) -> dict[str, set[str]]:
    """The show's writers and directors named on screen under the right label."""
    known = {role: {c.name for e in episodes for c in e.credits if c.role == role}
             for role in ("writer", "director")}
    read: dict[str, set[str]] = {"writer": set(), "director": set()}
    for frame in _frames(lines):
        both = any(map(_WRITER.search, frame)) and any(map(_DIRECTOR.search, frame))
        role = None
        for text in frame:
            labels = sorted([(m.start(), m.end(), "writer") for m in _WRITER.finditer(text)]
                            + [(m.start(), m.end(), "director") for m in _DIRECTOR.finditer(text)])
            if not labels and _OTHER.search(text):
                role = None
                continue
            # what follows each label on its own line, or the whole line under an earlier label
            pieces = [(role, text[:labels[0][0]] if labels else text)]
            for number, (_, end, label) in enumerate(labels):
                stop = labels[number + 1][0] if number + 1 < len(labels) else len(text)
                pieces.append((label, text[end:stop]))
                role = label
            for label, piece in pieces:
                if label:
                    names = _names_in(piece, known[label])
                    if both:  # one credit fading into the next: whose is it?
                        names -= known["writer"] & known["director"]
                    read[label] |= names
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
