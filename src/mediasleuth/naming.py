"""Work out an approved file's folder and name. Nothing here touches a disk."""

import re
import unicodedata
from pathlib import PurePath

from .models import Movie, Pick, Show

# {show} is the show's name, with its year if another show has the same name
EPISODE_NAME = "TV Shows/{show}/Season {season}/{show} - {code} - {title}"
EPISODE_PART = "TV Shows/{show}/Season {season}/{show} - {code} - pt{part}"  # no title, as Plex asks
EXTRA_NAME = "TV Shows/{show}/Featurettes/{name}"
# {edition} is Plex's label, such as {edition-Extended Edition}, or empty
MOVIE_NAME = "Movies/{movie} {edition}/{movie} {edition}"
MOVIE_FLAT = "Movies/{movie} {edition}"  # for people who don't want a folder for each movie
MOVIE_PART = "Movies/{movie} {edition}/{movie} {edition} - pt{part}"
MOVIE_EXTRA = "Movies/{movie} {edition}/Featurettes/{name}"
MOST_PARTS = 8  # as many as Plex joins
LONGEST_EDITION = 32  # characters, in Plex
LONGEST_NAME = 255  # bytes, on every common disk
TEMP = ".mediasleuth-temp"  # added to the old name, so Plex ignores it and people can read it

_WORD = re.compile(r"\{(\w+)\}")
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(?=\.|$)", re.IGNORECASE)  # on Windows


class CannotName(Exception):
    """No usable name can be made. The message is safe to show."""


class BadEdition(CannotName):
    """The edition is what can't be used."""


def clean(text: str) -> str:
    """Text that is safe as one folder or file name on a Mac, Linux, Windows or network drive."""
    text = unicodedata.normalize("NFC", text)
    text = "".join(c for c in text if not unicodedata.category(c).startswith("C"))
    text = re.sub(r"\s*:\s+", " - ", text)
    text = re.sub(r"[/\\:|]", "-", text)
    text = " ".join(re.sub(r'[*?"<>]', "", text).split())
    text = re.sub(r"^[\s.-]*(?=[^\s.-])", "", text).rstrip(" .")  # no hidden files or "../"
    return _RESERVED.sub(r"\1_", text, count=1) if _RESERVED.match(text) else text


def tv_path(show: Show, pick: Pick, suffix: str,
            episode_name: str = EPISODE_NAME, extra_name: str = EXTRA_NAME, part_name: str = EPISODE_PART) -> PurePath:
    """Where a file goes, relative to the Finished folder."""
    _check_part(pick.part)
    if pick.part and len(pick.episodes) != 1:
        raise CannotName("A file can be one part of an episode, or hold two episodes, not both.")
    values = {"show": show.label, "name_only": show.name, "year": show.year or ""}
    if pick.episodes:
        return _fill(part_name if pick.part else episode_name,
                     values | _episode_words(pick) | {"part": str(pick.part)}, "title", suffix)
    return _fill(extra_name, values | {"name": _typed_name(pick.typed, suffix)}, "name", suffix)


def movie_path(movie: Movie, suffix: str, typed: str = "", part: int | None = None,
               own_folder: bool = True, edition: str = "") -> PurePath:
    """Where a movie, one part of it or an extra goes, relative to the Finished folder."""
    if typed and part is not None:
        raise CannotName("A file can be a part or an extra, not both.")
    _check_part(part)
    values = {"movie": movie.short, "title": movie.title, "part": str(part),
              "edition": _edition_label(edition)}
    needed = {"movie": "The movie's title", "title": "The movie's title"}
    if typed:
        return _fill(MOVIE_EXTRA, values | {"name": _typed_name(typed, suffix)}, "name", suffix, needed)
    pattern = MOVIE_PART if part else MOVIE_NAME if own_folder else MOVIE_FLAT
    return _fill(pattern, values, None, suffix, needed)


def _check_part(part: int | None) -> None:
    if part is not None and not 1 <= part <= MOST_PARTS:
        raise CannotName(f"A part's number must be from 1 to {MOST_PARTS}.")


def _edition_label(edition: str) -> str:
    if not edition:
        return ""
    name = clean(re.sub(r"[{}]", "", edition))
    if not _usable(name):
        raise BadEdition("An edition needs at least one letter or number.")
    if len(name) > LONGEST_EDITION:
        raise BadEdition(f"This edition has {len(name)} characters. Plex allows up to {LONGEST_EDITION}. Make it shorter.")
    return f"{{edition-{name}}}"


def _typed_name(typed: str, suffix: str) -> str:
    typed = typed.strip()
    if typed.lower().endswith(suffix.lower()):
        typed = typed[:-len(suffix)]
    if not _usable(clean(typed)):
        raise CannotName("Type a name with at least one letter or number.")
    return typed


def library_path(show_name: str, pick: Pick, suffix: str) -> PurePath:
    """A file's name inside a show's folder that exists already, using the name that folder has."""
    show = Show(0, show_name, None)
    return tv_path(show, pick, suffix, *(pattern.replace("TV Shows/{show}/", "")
                                         for pattern in (EPISODE_NAME, EXTRA_NAME, EPISODE_PART)))


def name_key(path: PurePath) -> str:
    """Equal for names that a Mac or Windows disk would treat as the same."""
    return unicodedata.normalize("NFC", str(path)).casefold()


def _episode_words(pick: Pick) -> dict[str, str]:
    episodes = sorted(pick.episodes, key=lambda e: (e.season, e.number))
    first = episodes[0]
    if [(e.season, e.number) for e in episodes] != [
            (first.season, first.number + n) for n in range(len(episodes))]:
        raise CannotName("Two episodes in one file must be next to each other in the same season.")
    last = f"-E{episodes[-1].number:02d}" if len(episodes) > 1 else ""
    return {"season": f"{first.season:02d}", "code": first.code + last,
            "title": " + ".join(e.title for e in episodes)}


_SHOW_NEEDED = {"show": "The show's name", "name_only": "The show's name"}


def _fill(pattern: str, values: dict[str, str], shorten: str | None, suffix: str,
          needed: dict[str, str] = _SHOW_NEEDED) -> PurePath:
    """Fill in each part of the pattern. Only the word named `shorten` may be cut to fit.

    `needed` holds the words that can't be left out, and what to call them in a message.
    """
    values = {word: clean(value) for word, value in values.items()}
    for word, called in needed.items():
        if not _usable(values[word]):
            raise CannotName(f"{called} can't be used as a folder name.")
    if shorten and not _usable(values[shorten]):
        values[shorten] = ""
    parts = pattern.split("/")
    filled = []
    for part in parts:
        ending = suffix if part is parts[-1] else ""
        text = _fill_part(part, values)
        excess = len((text + ending).encode()) - LONGEST_NAME
        if excess > 0 and shorten and f"{{{shorten}}}" in part:
            shorter = values[shorten].encode()[:-excess].decode(errors="ignore").rstrip(" .")
            text = _fill_part(part, values | {shorten: shorter})
        if not _usable(text) or len((text + ending).encode()) > LONGEST_NAME:
            raise CannotName("The name is too long or can't be used.")
        filled.append(text + ending)
    return PurePath(*filled)


def _fill_part(part: str, values: dict[str, str]) -> str:
    # one pass, so a title that contains {show} stays as it is
    text = _WORD.sub(lambda word: values.get(word[1], word[0]), part)
    return clean(re.sub(r"\s*\(\)", "", text)).rstrip(" -")


def _usable(text: str) -> bool:
    return any(c.isalnum() for c in text)
