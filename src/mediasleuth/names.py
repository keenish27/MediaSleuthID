"""Work out what to look up from the name of a disc folder or a movie file."""

import re
import time
from collections.abc import Iterable
from dataclasses import dataclass

_FOLDER = re.compile(
    r"""
    (?P<show>.+?)
    (?:[\s-]+vol(?:ume)?\s*\d+)?
    (?:[\s-]+s(?:eason|eries)?\s*(?P<season>\d{1,2}))?
    (?:[\s-]*(?<=[\s\d-])(?:disc|disk|d)\s*(?P<disc>\d{1,2}[a-z]?))?
    """,
    re.IGNORECASE | re.VERBOSE,
)


@dataclass(frozen=True)
class FolderGuess:
    show: str
    season: int | None
    disc: str | None


def parse_folder_name(name: str) -> FolderGuess:
    text = " ".join(name.replace("_", " ").split())
    match = _FOLDER.fullmatch(text)
    if match is None:
        return FolderGuess(text, None, None)
    season = match["season"]
    return FolderGuess(match["show"], int(season) if season else None, match["disc"])


# --- movies

_YEAR = r"(?P<year>(?:19|20)\d\d)"
_YEAR_IN_BRACKETS = re.compile(rf"(?P<title>.*?)\s*[(\[]{_YEAR}[)\]]")
_YEAR_AT_END = re.compile(rf"(?P<title>.+?)[\s-]+{_YEAR}")
_RELEASE = re.compile(r"[\s(\[-]*\b(\d{3,4}[pi]|4k|uhd|blu-?ray|b[dr]rip|dvd(rip)?|web-?(dl|rip)|hdtv|remux"
                      r"|[xh] ?26[45]|hevc|xvid)\b.*", re.IGNORECASE)
_TRACK = re.compile(r"[\s-]*\b(?:[a-z]\d{1,2}[\s-]*)?t\d{2,3}$", re.IGNORECASE)  # as in B5_t00
_DISC = re.compile(r"[\s-]*\b(?:disc|disk|d)\s*\d{1,2}[a-z]?$", re.IGNORECASE)
_SAYS_NOTHING = re.compile(r"(?:(?:title|track|video|movie|film|feature|main|disc)s?\s*\d*|video ts|[\W_]*)",
                           re.IGNORECASE)
# after the year, since "Part 2" before it can belong to the title
_PART_AFTER_YEAR = re.compile(rf"[(\[]{_YEAR}[)\]].*\b(?:part|pt|cd)\s*(?P<part>[1-8])$", re.IGNORECASE)
_CD = re.compile(r"\bcd\s*(?P<part>[1-8])$", re.IGNORECASE)
_EXTRA = re.compile(r"(?:(?:deleted|extended) scenes?|behind the scenes|bloopers?|outtakes?|gag reel|(?:the )?making of"
                    r"|featurettes?|(?:theatrical )?trailers?|teasers?|extras?|bonus(?: features?)?"
                    r"|special features?|interviews?|alternate ending)[\s-]*\d*", re.IGNORECASE)


@dataclass(frozen=True)
class MovieGuess:
    title: str
    year: str | None


def movie_guesses(name: str) -> tuple[MovieGuess, ...]:
    """What a file name (without its extension) or folder name could mean, likeliest first.

    Empty when it says nothing about the movie, as in "title_t00".
    """
    text = name.replace("_", " ")
    if " " not in name:
        text = text.replace(".", " ")
    text = " ".join(text.split())
    if (found := _YEAR_IN_BRACKETS.match(text)) and _is_year(found["year"]):
        return _unless_empty(MovieGuess(found["title"], found["year"]))
    whole = _RELEASE.sub("", text)
    tagged = whole != text
    whole = _DISC.sub("", _TRACK.sub("", whole)).strip(" -")
    found = _YEAR_AT_END.fullmatch(whole)
    if not found or not _is_year(found["year"]):
        return _unless_empty(MovieGuess(whole, None))
    dated = MovieGuess(found["title"], found["year"])
    return _unless_empty(dated) if tagged else _unless_empty(MovieGuess(whole, None), dated)


def part_of(name: str) -> int | None:
    """Which part of a movie a file's name says it is, as in "Moth (1995) - part 2" or "Moth CD2"."""
    text = " ".join(re.sub(r"[._]", " ", name).split())
    found = _PART_AFTER_YEAR.search(text) or _CD.search(text)
    return int(found["part"]) if found else None


def guesses_from(names: Iterable[str]) -> list[MovieGuess]:
    """What a file's name and then its folder's could mean. One letter counts only if that is all there is."""
    guesses = [guess for name in names for guess in movie_guesses(name)]
    return [guess for guess in guesses if len(guess.title) > 1] or guesses


def _unless_empty(*guesses: MovieGuess) -> tuple[MovieGuess, ...]:
    return tuple(guess for guess in guesses 
                 if not _SAYS_NOTHING.fullmatch(guess.title) and not _EXTRA.fullmatch(guess.title))


def _is_year(text: str) -> bool:
    return 1900 <= int(text) <= time.localtime().tm_year + 1
