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


_YEAR = r"(?P<year>(?:19|20)\d\d)"
_YEAR_IN_BRACKETS = re.compile(rf"(?P<title>.*?)\s*[(\[]{_YEAR}[)\]]")
_YEAR_AT_END = re.compile(rf"(?P<title>.+?)[\s-]+{_YEAR}")
_RELEASE_WORD = (r"(?:\d{3,4}[pi]|4k|uhd|blu-?ray|b[dr]rip|dvd(?:rip)?|web-?(?:dl|rip)|hdtv|remux"
                 r"|[xh] ?26[45]|hevc|xvid)\b")
_RELEASE = re.compile(rf"[\s(\[-]*\b{_RELEASE_WORD}.*", re.IGNORECASE)
_TRACK = re.compile(r"[\s-]*\b(?:[a-z]\d{1,2}[\s-]*)?t\d{2,3}$", re.IGNORECASE)  # as in B5_t00
_DISC = re.compile(r"[\s-]*\b(?:disc|disk|d)\s*\d{1,2}[a-z]?$", re.IGNORECASE)
_SAYS_NOTHING = re.compile(r"(?:(?:title|track|video|movie|film|feature|main|disc)s?\s*\d*|video ts|[\W_]*)",
                           re.IGNORECASE)
# after the year, since "Part 2" before it can belong to the title
_PART_AFTER_YEAR = re.compile(rf"[(\[]{_YEAR}[)\]].*\b(?:part|pt|cd)\s*(?P<part>[1-8])$", re.IGNORECASE)
_EPISODE = re.compile(r"(?<![a-z0-9])(?:s\d{1,2}[\s._-]*e\d{1,3}|\d{1,2}x\d{2,3})(?!\d)", re.IGNORECASE)
_CD = re.compile(r"\bcd\s*(?P<part>[1-8])$", re.IGNORECASE)
_EXTRA = re.compile(r"(?:(?:deleted|extended) scenes?|behind the scenes|bloopers?|outtakes?|gag reel|(?:the )?making of"
                    r"|featurettes?|(?:theatrical )?trailers?|teasers?|extras?|bonus(?: features?)?"
                    r"|special features?|interviews?|alternate ending)[\s-]*\d*", re.IGNORECASE)

_EDITION_LABEL = re.compile(r"\s*\{edition-(?P<edition>[^{}]*)\}", re.IGNORECASE)
_KIND = (r"(?:\d+(?:st|nd|rd|th)\s+)?(?:extended|unrated|uncut|theatrical|special|ultimate|limited|deluxe|definitive"
         r"|anniversary|remastered|restored|international|director['’]?s|collector['’]?s)")
_PHRASE = rf"(?:{_KIND}\s+){{1,3}}(?:edition|cut|version)"
# "Uncut" or "The Final Cut" can be a title, so these count only in brackets or after the year
_SHORT = rf"(?:{_PHRASE}|final\s+cut|extended|unrated|uncut|theatrical|remastered)"
_ENDS = (rf"(?=\s*(?:$|[\-()\[\]]|(?:part|pt|cd|disc|disk|d)\s*\d|(?:[a-z]\d{{1,2}}\s*)?t\d{{2,3}}$|(?:19|20)\d\d\b"
         rf"|{_RELEASE_WORD}))")
_EDITIONS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"\s*[(\[]\s*(?P<edition>{_SHORT})\s*[)\]]",
    rf"(?<=[\s(\[](?:19\d\d|20[0-3]\d))[)\]]?(?:.*?[^\w'’])??\b(?P<edition>{_SHORT}){_ENDS}",
    rf"(?<=[^\s-])(?<!^the)[\s-]+(?P<edition>{_PHRASE}){_ENDS}",
    rf"^(?P<edition>{_PHRASE})$"))


@dataclass(frozen=True)
class MovieGuess:
    title: str
    year: str | None


def movie_guesses(name: str) -> tuple[MovieGuess, ...]:
    """What a file name (without its extension) or folder name could mean, likeliest first.

    Empty when it says nothing about the movie, as in "title_t00".
    """
    whole = _EDITION_LABEL.sub("", _spaced(name))
    named, rest = _named_edition(whole)
    # "Special Edition" could still belong to the title, so the whole name comes second
    return tuple(dict.fromkeys((*_title_guesses(rest), *(_title_guesses(whole) if named and rest else ()))))


def _title_guesses(text: str) -> tuple[MovieGuess, ...]:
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


def edition_from(names: Iterable[str]) -> str:
    """The edition the first of these names to say one holds, as in "Moth (1995) {edition-Extended Edition}"."""
    for name in names:
        if (label := _EDITION_LABEL.search(name)) and label["edition"].strip():
            return label["edition"].strip()
        if found := _named_edition(_spaced(name))[0]:
            return found
    return ""


def _spaced(name: str) -> str:
    text = name.replace("_", " ")
    if " " not in name:
        text = text.replace(".", " ")
    return " ".join(text.split())


def _named_edition(text: str) -> tuple[str, str]:
    """An edition in ordinary words, and the text without it."""
    found = next((match for pattern in _EDITIONS if (match := pattern.search(text))), None)
    if not found:
        return "", text
    start, end = found.span() if text[found.start("edition") - 1:found.start("edition")] in ("(", "[") else (
        found.span("edition"))
    words = re.sub(r"\b(director|collector)[’']?s\b", r"\1's", found["edition"], flags=re.IGNORECASE).split()
    rest = " ".join(f"{text[:start].rstrip(' -')} {text[end:]}".split())
    return " ".join(word.capitalize() for word in words), rest


def part_of(name: str) -> int | None:
    """Which part of a movie a file's name says it is, as in "Moth (1995) - part 2" or "Moth CD2"."""
    text = " ".join(re.sub(r"[._]", " ", name).split())
    found = _PART_AFTER_YEAR.search(text) or _CD.search(text)
    return int(found["part"]) if found else None


def names_an_episode(name: str) -> bool:
    return bool(_EPISODE.search(name))


def names_a_movie(name: str, folder: str) -> bool:
    """Whether a file is named the way Plex or Jellyfin wants a movie: with an edition label, with a part after the
    year, or like its folder, whose name has a year, also with an edition behind it."""
    plain, home = (_EDITION_LABEL.sub("", _spaced(text)).strip().casefold() for text in (name, folder))
    return bool(_EDITION_LABEL.search(name) or _PART_AFTER_YEAR.search(" ".join(re.sub(r"[._]", " ", name).split()))
                or _YEAR_IN_BRACKETS.fullmatch(home) and (
                    plain == home or plain.startswith(f"{home} - ") and edition_from([name])))


def guesses_from(names: Iterable[str]) -> list[MovieGuess]:
    """What a file's name and then its folder's could mean. One letter counts only if that is all there is."""
    guesses = [guess for name in names for guess in movie_guesses(name)]
    return [guess for guess in guesses if len(guess.title) > 1] or guesses


def _unless_empty(*guesses: MovieGuess) -> tuple[MovieGuess, ...]:
    return tuple(guess for guess in guesses 
                 if not _SAYS_NOTHING.fullmatch(guess.title) and not _EXTRA.fullmatch(guess.title))


def _is_year(text: str) -> bool:
    return 1900 <= int(text) <= time.localtime().tm_year + 1
