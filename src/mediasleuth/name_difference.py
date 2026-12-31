"""What differs between a file's old and new name: the words to mark, and a note that says it."""

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import combinations

Pieces = tuple[tuple[str, bool], ...]  # text, and whether it is marked

FEW = 2  # more changes than this aren't quoted
MOST_QUOTED = 4  # words
MOST_MARKED, MOST_REWRITTEN = 0.5, 0.75  # share of the words, for other words and for the same ones written differently


@dataclass(frozen=True)
class Difference:
    """Each name in three parts, as `name_parts` gives them, and each part in pieces."""

    old: tuple[Pieces, Pieces, Pieces]
    new: tuple[Pieces, Pieces, Pieces]
    note: str = ""


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


_KINDS: dict[str, Callable[[str], str]] = {
    "spaces": lambda text: re.sub(r"\s", "", text),
    "capital letters": str.casefold,
    "accents": _plain,
    "punctuation": lambda text: " ".join(re.sub(r"[^\w\s]|_", " ", re.sub(r"['’‘`]", "", text)).split())}


def _kind(old: str, new: str) -> str:
    """The one kind of difference between two texts, "several", or "" if they have other words."""
    for size in range(1, len(_KINDS) + 1):
        for kinds in combinations(_KINDS, size):
            a, b = old, new
            for kind in kinds:
                a, b = _KINDS[kind](a), _KINDS[kind](b)
            if a == b:
                return kinds[0] if size == 1 else "several"
    return ""


def _same_ending(old: str, new: str) -> int:
    """How long the ending is that both names have, such as .mkv or .en.srt."""
    a, b = (re.search(r"(?:\.[^.\s]+)*$", name)[0] for name in (old, new))
    length = 0
    for one, other in zip(reversed(re.findall(r"\.[^.]+", a)), reversed(re.findall(r"\.[^.]+", b))):
        if one != other:
            break
        length += len(one)
    return length


def _words(text: str) -> list[re.Match]:
    return list(re.finditer(r"\S+", text))


def _in_pieces(parts: tuple[str, str, str], marked: list[tuple[int, int]]) -> tuple[Pieces, Pieces, Pieces]:
    found, start = [], 0
    for part in parts:
        end, at, pieces = start + len(part), start, []
        for first, last in marked:
            first, last = max(first, start), min(last, end)
            if first < last:
                pieces += [(part[at - start:first - start], False), (part[first - start:last - start], True)]
                at = last
        pieces.append((part[at - start:], False))
        found.append(tuple(piece for piece in pieces if piece[0]))
        start = end
    return tuple(found)


def _said(old: str, new: str) -> str:
    return f"“{old}” becomes “{new}”" if old and new else f"“{new}” is added" if new else f"“{old}” is removed"


def _note(kind: str, changed: list[tuple[str, str]], quoted: bool) -> str:
    quoted = quoted and 0 < len(changed) <= FEW and all(len(text.split()) <= MOST_QUOTED for pair in changed for text in pair)
    said = ", and ".join(_said(*pair) for pair in changed) if quoted else ""
    if kind and kind != "several":
        verb = "changes" if kind == "punctuation" else "change"
        return f"Only {kind} {verb}" + (f": {said}." if said else ".")
    if quoted and not kind and len(changed) == 1 and all(re.fullmatch(r"[^\W\d_]+", text) for text in changed[0]):
        return f"Only one word changes: {said}."
    return f"{said}." if said else ""


def difference(old: str, new: str, parts: Callable[[str], tuple[str, str, str]], moves: bool = False) -> Difference:
    """`moves` says that the file goes to another folder as well. Names that differ in most words get no marks."""
    old, new = unicodedata.normalize("NFC", old), unicodedata.normalize("NFC", new)
    old_parts, new_parts = parts(old), parts(new)
    if old == new:
        return Difference(_in_pieces(old_parts, []), _in_pieces(new_parts, []), "Only the folder changes." if moves else "")
    ending = _same_ending(old, new)
    a, b = (name[:len(name) - ending] for name in (old, new))
    before, after = _words(a), _words(b)
    same = SequenceMatcher(None, [word[0] for word in before], [word[0] for word in after], autojunk=False)
    marked, changed = ([], []), []
    for what, i, j, k, m in same.get_opcodes():
        if what != "equal":
            spans = [(words[start].start(), words[end - 1].end()) if end > start else None
                     for words, start, end in ((before, i, j), (after, k, m))]
            for side, span in zip(marked, spans):
                if span:
                    side.append(span)
            changed.append(tuple(text[slice(*span)] if span else "" for text, span in zip((a, b), spans)))
    kind = _kind(a, b)
    mostly = any(_share(words, spans, len(named[0])) > (MOST_REWRITTEN if kind else MOST_MARKED)
                 for words, spans, named in zip((before, after), marked, (old_parts, new_parts)))
    note = _note(kind, changed, not mostly)
    if moves and note.startswith("Only"):
        note = f"In the name, only{note[4:]}"
    if mostly:
        marked = ([], [])
    return Difference(_in_pieces(old_parts, marked[0]), _in_pieces(new_parts, marked[1]), note)


def _share(words: list[re.Match], marked: list[tuple[int, int]], start: int) -> float:
    """How many of the words after the show's name are marked."""
    there = [word for word in words if word.start() >= start and re.search(r"\w", word[0])]
    return sum(any(first <= word.start() < last for first, last in marked) for word in there) / max(1, len(there))
