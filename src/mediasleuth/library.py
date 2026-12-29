"""Read the folder of a show the user already has. Nothing here changes a file."""

import os
import re
import stat
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING

from .models import VideoFile
from .names import names_a_movie, names_an_episode
from .naming import TEMP, name_key
from .scan import VIDEO_EXTENSIONS, InputUnavailable

if TYPE_CHECKING:  # it loads the internet library, which reading a folder doesn't need
    from .tmdb import Tmdb

SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup"}
DEEPEST = 3  # how far down to look for videos that will be left alone

_SEASON = re.compile(r"(?:season|series|s)[\s._-]*(\d{1,4})", re.IGNORECASE)
_YEAR = re.compile(r"\s*\((\d{4})\)\s*$")
_SMALL_WORDS = {"a", "an", "and", "at", "for", "in", "of", "on", "or", "series", "show", "the", "to", "tv", "with"}
_ALIKE = 0.8  # lets a typing mistake through


class NotAShow(Exception):
    """The folder doesn't hold one show. The message is safe to show, and says what to pick."""


@dataclass(frozen=True)
class ShowFolder:
    root: Path
    name: str
    videos: tuple[VideoFile, ...]
    seasons: dict[int, tuple[Path, ...]]  # 0 is Specials, whose files are left alone
    left_alone: tuple[Path, ...]
    unreadable: tuple[str, ...]
    subtitles: dict[Path, tuple[VideoFile, ...]] = field(default_factory=dict)  # by video
    strays: tuple[tuple[Path, str], ...] = ()  # subtitle files that stay, and why
    names: dict[Path, tuple[str, ...]] = field(default_factory=dict)  # everything in each folder
    linked_seasons: dict[int, Path] = field(default_factory=dict)  # links, which are never followed


def season_number(folder_name: str) -> int | None:
    if folder_name.strip().casefold() == "specials":
        return 0
    found = _SEASON.fullmatch(folder_name.strip())
    return int(found[1]) if found else None


def season_folder(show: ShowFolder, season: int, now: Path) -> Path:
    usual = f"Season {season:02d}"
    folders = show.seasons.get(season, ())
    if now.parent in folders:
        return now.parent
    named = [folder for folder in folders if folder.name.casefold() == usual.casefold()]
    return next(iter((*named, *folders)), show.root / usual)


def looks_like_a_movie(show: ShowFolder) -> bool:
    names = [video.path.stem for video in show.videos]
    return (not show.seasons and not show.linked_seasons and not any(map(names_an_episode, names))
            and any(names_a_movie(name, show.root.name) for name in names))


def without_year(folder_name: str) -> str:
    return _YEAR.sub("", folder_name) or folder_name


def names_fit(folder_name: str, show_name: str) -> bool:
    """Whether a folder could be named after this show. TMDB can answer with a show that has another name entirely."""
    ours, theirs = _words(without_year(folder_name)), _words(show_name)
    if any(word in theirs and not word.isdigit() for word in ours):
        return True
    a, b = "".join(ours), "".join(theirs)
    return a == b or min(len(a), len(b)) >= 3 and (a in b or b in a) or SequenceMatcher(None, a, b).ratio() >= _ALIKE


def _words(name: str) -> list[str]:
    """The words that matter, without accents and apostrophes."""
    text = "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(c))
    words = re.findall(r"\w+", re.sub("['’*.]", "", text))
    return [word for word in words if word not in _SMALL_WORDS] or words


def guess_show(name: str, tmdb: "Tmdb") -> dict | None:
    """The show a folder is named after; a year in brackets picks between shows of one name."""
    year = _YEAR.search(name)
    found = tmdb.search_show(without_year(name))
    if year:
        found = [show for show in found if show["year"] == year[1]] or found
    return found[0] if found else None


def subtitle_ending(video: Path, name: str) -> str | None:
    """What follows the video's name, such as ".en.srt". None if it isn't named after the video."""
    if Path(name).suffix.lower() not in SUBTITLE_EXTENSIONS:
        return None
    wanted = name_key(Path(video.stem))
    for end in (at for at, letter in enumerate(name) if letter == "."):
        if name_key(Path(name[:end])) == wanted:
            return name[end:]
    return None


def subtitle_files(video: Path, names: Sequence[str]) -> list[Path]:
    """The files among `names`, all in the video's folder, that belong to this video alone."""
    return [video.with_name(name) for name in names if _owners(name, names) == [video.name]]


def _owners(name: str, names: Sequence[str]) -> list[str]:
    """The videos a subtitle file is named after. The longest name wins; two can share it."""
    if Path(name).suffix.lower() not in SUBTITLE_EXTENSIONS:
        return []
    fits = [video for video in names if _is_video(video) and subtitle_ending(Path(video), name)]
    longest = max((len(name_key(Path(Path(video).stem))) for video in fits), default=0)
    return [video for video in fits if len(name_key(Path(Path(video).stem))) == longest]


def read_show(root: Path) -> ShowFolder:
    """Raises InputUnavailable if the folder can't be read, and NotAShow if it isn't a show's."""
    try:
        device = os.stat(root).st_dev
        top = _entries(root)
    except OSError:
        raise InputUnavailable(str(root)) from None
    folders = [entry for entry in top if entry.is_dir(follow_symlinks=False)]
    in_season = [entry for entry in folders if season_number(entry.name) is not None]
    loose = [entry for entry in top if _is_video(entry.name) or entry.name.endswith(TEMP)]
    if not in_season:
        if season_number(root.name) is not None:
            raise NotAShow(f"This is one season. Choose the show's folder, “{root.parent.name}”, instead.")
        if any(_looks_like_a_show(entry.path, bool(loose)) for entry in folders):
            raise NotAShow("This folder holds shows. Open it and choose one.")
        if not loose:
            raise NotAShow("No video files were found here. Choose the folder of one show.")

    reading = _Reading(root)
    reading.take(root, top)
    seasons: dict[int, tuple[Path, ...]] = {}
    for entry in in_season:
        path, number = root / entry.name, season_number(entry.name)
        seasons[number] = (*seasons.get(number, ()), path)
    for entry in folders:
        path, number = root / entry.name, season_number(entry.name)
        reading.look_in(path, matched=bool(number))

    try:  # a drive that dropped meanwhile must not look like missing files
        os.listdir(root)
        if os.stat(root).st_dev != device:
            raise OSError
    except OSError:
        raise InputUnavailable(str(root)) from None
    return ShowFolder(root, root.name, tuple(sorted(reading.videos, key=lambda v: (v.folder, v.path.name))),
                      seasons, tuple(sorted(reading.left_alone)), tuple(sorted(reading.unreadable)),
                      reading.subtitles, tuple(sorted(reading.strays)), reading.names,
                      {number: root / entry.name for entry in top if entry.is_symlink()
                       and (number := season_number(entry.name)) is not None})


class _Reading:
    def __init__(self, root: Path):
        self.root = root
        self.videos: list[VideoFile] = []
        self.left_alone: list[Path] = []
        self.unreadable: list[str] = []
        self.subtitles: dict[Path, tuple[VideoFile, ...]] = {}
        self.strays: list[tuple[Path, str]] = []
        self.names: dict[Path, tuple[str, ...]] = {}

    def look_in(self, folder: Path, matched: bool, depth: int = 1) -> None:
        """A folder's files, and those in folders inside it, which are never matched."""
        if folder.name.startswith("."):
            return
        try:
            entries = _entries(folder)
        except OSError:
            self.unreadable.append(str(folder.relative_to(self.root)))
            return
        self.take(folder, entries, matched)
        if depth < DEEPEST:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    self.look_in(folder / entry.name, False, depth + 1)

    def take(self, folder: Path, entries: list[os.DirEntry], matched: bool = True) -> None:
        names = self.names[folder] = tuple(entry.name for entry in entries)
        relative = folder.relative_to(self.root)
        for entry in entries:
            path = folder / entry.name
            if entry.name.startswith("."):
                continue
            if entry.name.endswith(TEMP):
                self.left_alone.append(path)
            elif entry.is_symlink():
                if _is_video(entry.name) or entry.is_dir():
                    self.left_alone.append(path)
            elif _is_video(entry.name) and entry.is_file():
                if not matched:
                    self.left_alone.append(path)
                elif file := self._file(path, "" if relative == Path(".") else str(relative)):
                    self.videos.append(file)
        if matched:
            for name in names:
                self._take_subtitles(folder, name, names)

    def _take_subtitles(self, folder: Path, name: str, names: tuple[str, ...]) -> None:
        owners = [] if name.startswith(".") else _owners(name, names)
        if not owners:
            return
        path, video = folder / name, folder / owners[0]
        file = self._file(path, "")
        if file is None:
            self.strays.append((path, "It is a link"))
        elif not file.size:  # recovery takes an empty file for one the app made itself
            self.strays.append((path, "It is empty"))
        elif len(owners) > 1:
            self.strays.append((path, "Two videos have this name"))
        else:
            self.subtitles[video] = (*self.subtitles.get(video, ()), file)

    def _file(self, path: Path, folder: str) -> VideoFile | None:
        """None if it isn't an ordinary file."""
        try:
            info = os.lstat(path)
        except OSError:
            self.unreadable.append(str(path.relative_to(self.root)))
            return None
        return VideoFile(path, folder, info.st_size, info.st_mtime_ns) if stat.S_ISREG(
            info.st_mode) else None


def _entries(folder: str | Path) -> list[os.DirEntry]:
    with os.scandir(folder) as found:
        return sorted(found, key=lambda entry: entry.name)


def _is_video(name: str) -> bool:
    return not name.startswith(".") and Path(name).suffix.lower() in VIDEO_EXTENSIONS


def _looks_like_a_show(folder: str, only_seasons: bool) -> bool:
    """Whether it holds seasons, or videos too unless `only_seasons`. Looks no deeper."""
    if Path(folder).name.startswith("."):
        return False
    try:
        entries = _entries(folder)
    except OSError:
        return False
    return any(season_number(entry.name) is not None and entry.is_dir(follow_symlinks=False)
               or not only_seasons and _is_video(entry.name) for entry in entries)
