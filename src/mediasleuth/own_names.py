"""The user's own naming pattern: what may be typed, and the names it gives. Nothing here touches a disk."""

import difflib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePath

from .models import Episode, Movie, Pick, Show
from .naming import (JELLYFIN, LONGEST_NAME, PLEX, CannotName, MovieNames, check_part, clean, edition_name, episode_words,
                     typed_name, usable)
from .scan import VIDEO_EXTENSIONS

OWN = "own"  # the word that is saved
LONGEST_PATTERN = 300
EPISODE, MOVIE = "episode", "movie"
TOP = {EPISODE: "TV Shows", MOVIE: "Movies"}  # fixed, because the checks on Input and the clean-up rely on them


@dataclass(frozen=True)
class Keyword:
    word: str
    meaning: str
    sample: str

    @property
    def typed(self) -> str:
        return f"{{{self.word}}}"


KEYWORDS = {
    EPISODE: (
        Keyword("show", "Show name. The year is added if two shows share it", "Night Show"),
        Keyword("year", "Year the show began", "2004"),
        Keyword("season", "Season number, two digits", "01"),
        Keyword("season-short", "Season number", "1"),
        Keyword("code", "Season and episode. Needed", "S01E01"),
        Keyword("title", "Episode title", "Pilot"),
        Keyword("tmdb", "The show’s number on TMDB", "1234")),
    MOVIE: (
        Keyword("title", "Movie title. Needed", "Moth"),
        Keyword("year", "Year it came out", "1995"),
        Keyword("edition", "Edition, if it has one", "Extended Edition"),
        Keyword("plex-edition", "Edition, the way Plex reads it", "{edition-Extended Edition}"),
        Keyword("tmdb", "The movie’s number on TMDB", "5678"))}
WORDS = {kind: tuple(one.word for one in some) for kind, some in KEYWORDS.items()}

# what "Start from" puts in the boxes. A test holds them to the names the apps really get
_SHOWS = "{show}/Season {season}/{show} - {code} - {title}"
STARTS = {
    "plex": (_SHOWS, "{title} ({year}) {plex-edition}/{title} ({year}) {plex-edition}"),
    "jellyfin": (_SHOWS, "{title} ({year})/{title} ({year}) - {edition}")}
FLAT_START = (_SHOWS, "{title} ({year}) {plex-edition}")

_KEYWORD = re.compile(r"\{([^{}]*)\}")
_NOTHING = "\0"  # stands for a keyword without a value until what surrounds it is gone too
_BETWEEN = r"[\s\-–_.,]"
_EMPTY_BRACKETS = re.compile(rf"[(\[]{_BETWEEN}*{_NOTHING}(?:{_BETWEEN}|{_NOTHING})*[)\]]")
_SEASON_FOLDER = re.compile(r"season \{season(-short)?\}", re.IGNORECASE)


@dataclass(frozen=True)
class Checked:
    text: str  # tidied, ready to save
    problem: str = ""
    warnings: tuple[str, ...] = ()


def check(kind: str, typed: str) -> Checked:
    text = _tidied(typed)
    if problem := _problem(kind, text):
        return Checked(" ".join(typed.split()), problem)
    return Checked(text, "", tuple(_warnings(kind, text)))


def _tidied(typed: str) -> str:
    text = _KEYWORD.sub(lambda found: f"{{{found[1].strip().casefold()}}}", " ".join(typed.split()))
    text = "/".join(part.strip() for part in text.split("/"))
    text = re.sub(r"/{2,}", "/", text).removeprefix("/")
    ending = PurePath(text).suffix if not text.endswith("/") else ""
    return text[:-len(ending)].rstrip() if ending.lower() in VIDEO_EXTENSIONS else text


def _problem(kind: str, text: str) -> str:
    other = MOVIE if kind == EPISODE else EPISODE
    if not text:
        return "Type a pattern, or choose Plex or Jellyfin."
    if len(text) > LONGEST_PATTERN:
        return f"This pattern has {len(text)} characters. It can have up to {LONGEST_PATTERN}."
    if "\\" in text:
        return "Use / for a folder, not \\."
    if re.search(r"[{}]", _KEYWORD.sub("", text)):
        return "A { or } is missing its partner."
    for word in _KEYWORD.findall(text):
        if word in WORDS[kind]:
            continue
        if word in WORDS[other]:
            return f"{{{word}}} only works for {'movies' if other == MOVIE else 'episodes'}."
        near = difflib.get_close_matches(word, WORDS[kind], 1)
        return f"{{{word}}} isn’t a keyword." + (f" Did you mean {{{near[0]}}}?" if near else "")
    *folders, name = text.split("/")
    if not name:
        return "Add a file name after the last /."
    if any(not usable(folder) for folder in folders):
        return "Each folder’s name needs a letter, a number or a keyword."
    if kind == EPISODE and "{code}" not in name:
        return "Add {code} to the file name, after the last /. Without it, episodes can’t be told apart."
    if kind == EPISODE and "{show}" not in text:
        return "Add {show}. Without it, two shows can get the same names."
    if kind == MOVIE and "{title}" not in name:
        return "Add {title} to the file name, after the last /."
    return ""


def _warnings(kind: str, text: str) -> list[str]:
    folders = text.split("/")[:-1]
    if kind == MOVIE:
        return [f"Without {what}, {two} get the same name. The app will stop the second one." for missing, what, two in (
            ("{year}" not in text, "{year}", "two movies with the same title"),
            ("{edition}" not in text and "{plex-edition}" not in text, "an edition", "two editions of a movie")) if missing]
    return [*(["Fix names needs a folder for each show. Without one, it can’t work with these files."]
              if not any("{show}" in folder for folder in folders) else []),
            *(["Plex and Fix names look for season folders named like Season 01."]
              if not any(_SEASON_FOLDER.fullmatch(folder) for folder in folders) else [])]


@dataclass(frozen=True)
class OwnNames:
    """Does what MovieNames does, with patterns that `check` accepted."""
    episode: str
    movie: str
    app = "My own pattern"

    def tv_path(self, show: Show, pick: Pick, suffix: str) -> PurePath:
        check_part(pick.part)
        if pick.part and len(pick.episodes) != 1:
            raise CannotName("A file can be one part of an episode, or hold two episodes, not both.")
        values = self._show_words(show)
        if not pick.episodes:
            folder = self._show_folder(show) or _fill("{show}", values)
            return PurePath(TOP[EPISODE], folder, "Featurettes", _extra(pick.typed, suffix))
        words = episode_words(pick)
        values |= words | {"season-short": str(int(words["season"]))}
        pattern = self.episode
        if pick.part:
            values["title"] = ""  # Plex joins the parts only without one
            pattern += f" - pt{pick.part}"
        return PurePath(TOP[EPISODE], _fill(pattern, values, suffix, "title"))

    def movie_path(self, movie: Movie, suffix: str, typed: str = "", part: int | None = None,
                   edition: str = "") -> PurePath:
        if typed and part is not None:
            raise CannotName("A file can be a part or an extra, not both.")
        check_part(part)
        values = self._movie_words(movie, edition)
        if typed:
            folder = self._movie_folder(movie, edition) or _fill("{title} ({year})", values)
            return PurePath(TOP[MOVIE], folder, "Featurettes", _extra(typed, suffix))
        return PurePath(TOP[MOVIE], _fill(self.movie + (f" - pt{part}" if part else ""), values, suffix))

    def title_folder(self, title: Show | Movie, edition: str, path: PurePath) -> PurePath | None:
        """The folder that should hold only this show or movie, if there is one."""
        found = (self._show_folder(title), TOP[EPISODE]) if isinstance(title, Show) else (
            self._movie_folder(title, edition), TOP[MOVIE])
        return PurePath(found[1], found[0]) if found[0] else None

    def has_season_folder(self) -> bool:
        return any("{season" in folder for folder in self.episode.split("/")[:-1])

    def _show_words(self, show: Show) -> dict[str, str]:
        dated = "{year}" in self.episode  # the year is there already, so the name doesn't need it too
        return {"show": show.name if dated else show.label, "year": show.year or "", "tmdb": str(show.tmdb_id)}

    def _movie_words(self, movie: Movie, edition: str) -> dict[str, str]:
        name = edition_name(edition) if edition else ""
        return {"title": movie.title, "year": movie.year or "", "tmdb": str(movie.tmdb_id), "edition": name,
                "plex-edition": PLEX.edition_label.format(name) if name else ""}

    def _show_folder(self, show: Show) -> PurePath | None:
        pattern = _until("{show}", self.episode)
        return _fill(pattern, self._show_words(show)) if pattern and not re.search(
            r"\{(season|season-short|code|title)\}", pattern) else None

    def _movie_folder(self, movie: Movie, edition: str) -> PurePath | None:
        pattern = _until("{title}", self.movie)
        return _fill(pattern, self._movie_words(movie, edition)) if pattern else None


Names = MovieNames | OwnNames


def _until(keyword: str, pattern: str) -> str:
    """The folders of the pattern, up to the first that has the keyword."""
    folders = pattern.split("/")[:-1]
    at = next((n for n, folder in enumerate(folders, 1) if keyword in folder), 0)
    return "/".join(folders[:at])


def _extra(typed: str, suffix: str) -> PurePath:
    return _fill("{name}", {"name": typed_name(typed, suffix)}, suffix, "name")


def _fill(pattern: str, values: Mapping[str, str], suffix: str = "", shorten: str = "") -> PurePath:
    """Only the word named `shorten` may be cut to fit. A folder that turns out empty is left out."""
    values = {word: clean(value) for word, value in values.items()}
    for word, called in (("show", "The show's name"), ("title", "The movie's title")):
        if word in values and not usable(values[word]) and (word == "show" or "show" not in values):
            raise CannotName(f"{called} can't be used as a folder name.")
    *folders, name = pattern.split("/")
    parts = [part for folder in folders if (part := _fill_part(folder, values))]
    file = _fill_part(name, values) + suffix
    excess = len(file.encode()) - LONGEST_NAME
    if excess > 0 and values.get(shorten):
        shorter = values[shorten].encode()[:-excess].decode(errors="ignore").rstrip(" .")
        file = _fill_part(name, values | {shorten: shorter}) + suffix
    parts.append(file)
    if any(not usable(part) or len(part.encode()) > LONGEST_NAME for part in parts) or not usable(file.removesuffix(suffix)):
        raise CannotName("The name is too long or can't be used.")
    return PurePath(*parts)


def _fill_part(part: str, values: Mapping[str, str]) -> str:
    text = _KEYWORD.sub(lambda found: values.get(found[1]) or _NOTHING, part)
    while _EMPTY_BRACKETS.search(text):
        text = _EMPTY_BRACKETS.sub(_NOTHING, text)
    text = re.sub(rf"^\s*{_NOTHING}(?:{_BETWEEN}|{_NOTHING})*", "", text)
    return clean(re.sub(rf"{_BETWEEN}*{_NOTHING}", "", text))


SHOW = Show(1234, "Night Show", "2004")
PILOT, SECOND = Episode(1, 1, "Pilot", "", None), Episode(1, 2, "The Long Way Home", "", None)
MOTH = Movie(5678, "Moth", "1995", "", None)
SAMPLE_EDITION = "Extended Edition"


def examples(kind: str, pattern: str) -> list[tuple[PurePath, list[tuple[str, str]]]]:
    """Each folder, with its files: what the file is, and its name."""
    names = OwnNames(pattern, pattern)
    made = [("One episode", names.tv_path(SHOW, Pick((PILOT,)), ".mkv")),
            ("Two episodes in one file", names.tv_path(SHOW, Pick((PILOT, SECOND)), ".mkv")),
            *((f"Part {n} of an episode in two files", names.tv_path(SHOW, Pick((SECOND,), part=n), ".mkv"))
              for n in (1, 2))] if kind == EPISODE else [
        ("A movie", names.movie_path(MOTH, ".mkv")),
        ("Another edition of it", names.movie_path(MOTH, ".mkv", edition=SAMPLE_EDITION))]
    folders: dict[PurePath, list[tuple[str, str]]] = {}
    for called, path in made:
        folders.setdefault(path.parent, []).append((called, path.name))
    return list(folders.items())
