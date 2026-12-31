"""Data types shared by every part of the app."""

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Credit:
    name: str
    role: str  # "writer" or "director"


@dataclass(frozen=True)
class Episode:
    season: int
    number: int
    title: str
    overview: str
    runtime_min: int | None
    credits: tuple[Credit, ...] = ()

    @property
    def code(self) -> str:
        return f"S{self.season:02d}E{self.number:02d}"

    @property
    def short(self) -> str:
        return self.code

    @property
    def label(self) -> str:
        return f"{self.code} {self.title}"


@dataclass(frozen=True)
class Movie:
    tmdb_id: int
    title: str
    year: str | None
    overview: str
    runtime_min: int | None
    credits: tuple[Credit, ...] = ()

    @property
    def code(self) -> str:
        """Tells it apart in saved data; never shown."""
        return f"movie-{self.tmdb_id}"

    @property
    def short(self) -> str:
        return f"{self.title} ({self.year})" if self.year else self.title

    label = short


Title = Episode | Movie


@dataclass(frozen=True)
class Show:
    tmdb_id: int
    name: str
    year: str | None
    shares_name: bool = False  # TMDB lists another show with exactly this name

    @property
    def label(self) -> str:
        return f"{self.name} ({self.year})" if self.shares_name and self.year else self.name


@dataclass(frozen=True)
class Pick:
    """The user's choice for a file: its episode or episodes, or a typed name.

    For a movie, `episodes` holds that one movie. With a typed name too, the file is an extra of it.
    """

    episodes: tuple[Title, ...] = ()
    typed: str = ""
    part: int | None = None  # for one part of a movie or an episode, from 1
    edition: str = ""  # of a movie, such as Extended Edition

    @property
    def codes(self) -> tuple[str, ...]:
        """What the file will count as once it is in Finished. Nothing, for extras."""
        if self.typed:
            return ()
        part = f"-pt{self.part}" if self.part else ""
        return tuple(e.code + self._edition_code + part for e in self.episodes)

    @property
    def _edition_code(self) -> str:
        return f"-{{{self.edition.casefold()}}}" if self.edition else ""

    @property
    def seen(self) -> str:
        """Identifies the choice on a page, so that a newer one is noticed."""
        if self.typed and self.episodes:
            return f"{self.episodes[0].code}{self._edition_code}: {self.typed}"
        return "+".join(self.codes) or self.typed


@dataclass(frozen=True)
class VideoFile:
    path: Path
    folder: str  # relative to Input; "" means the file is loose
    size: int
    mtime_ns: int

    @property
    def key(self) -> str:
        return str(self.path)

    @property
    def names(self) -> list[str]:
        """Its own name and its folder's, which can say what it is."""
        return [self.path.stem, *([Path(self.folder).name] if self.folder else [])]


@dataclass(frozen=True)
class ScreenLine:
    """A line of on-screen text; lines of one frame are listed top to bottom."""

    text: str
    at_s: float


@dataclass(frozen=True)
class Clue:
    """Evidence that clearly favours one episode."""

    kind: str  # title, credits, summary, subtitles or length
    code: str
    detail: str
    alone: bool  # enough for a strong match by itself


@dataclass(frozen=True)
class FileClues:
    duration_s: float | None
    dialogue: str  # raw SRT text
    problem: str | None
    screen: tuple[ScreenLine, ...] | None = None  # None = not read
    spoken: str | None = None  # speech as SRT text; None = not read

    @property
    def text(self) -> str:
        """What is said, from the file's subtitles if it has any."""
        return self.dialogue or self.spoken or ""


@dataclass(frozen=True)
class MatchResult:
    file_key: str
    episode: Title | None
    strong: bool
    dialogue: float
    runner_up: Title | None
    runner_up_dialogue: float
    reason: str
    likely: bool = False
    clues: tuple[Clue, ...] = ()
    duration_s: float | None = None
    part: int | None = None  # of an episode that is split over two files


@dataclass(frozen=True)
class ReviewRow:
    """The latest result for a file still in Input, and what the user decided about it."""

    id: int
    file: VideoFile
    batch_id: int
    group: dict
    result: MatchResult
    pick: Pick | None
    ticked: bool | None  # None = the default for this kind of match
    rejected: tuple[str, ...]  # episode codes the user said no to


@dataclass(frozen=True)
class Replace:
    """The existing file the user agreed to replace, and where it is set aside."""

    size: int
    mtime_ns: int
    keep_at: Path


@dataclass(frozen=True)
class Move:
    """One approved move.

    status: waiting, moving, copied (whole in both places), look (needs the user), moved,
    failed, cancelled, undoing or undone.
    """

    id: int
    review_id: int
    source: Path
    destination: Path
    size: int
    mtime_ns: int
    tmdb_id: int
    codes: tuple[str, ...]
    replace: Replace | None
    chosen_by: str  # "match" or "you"
    approval: int = 0  # moves approved together share this
    status: str = "waiting"
    step: str = ""
    reason: str = ""
    at: float = 0.0
    placed_ns: int = 0  # the file's modified time once in Finished; some drives round it
    input_marker: str = ""  # shows that Input is the right folder; empty for older moves
    old_file: str = ""  # why the file it replaced isn't kept: deleted, input, or seen (it was missing, and the user knows)


@dataclass(frozen=True)
class NameFix:
    id: int
    old: Path
    new: Path
    temp: Path  # its name while another file takes the old one
    place: Path | None  # which of the three it has now; None if it can't be found
    size: int
    mtime_ns: int
    codes: tuple[str, ...]
    chosen_by: str  # "match" or "you"
    video: bool  # False for a subtitle file that goes with a video


@dataclass(frozen=True)
class FixSet:
    """Files that need each other's names, renamed together or not at all.

    status: waiting, working, half (some have new names), done, back (all have their old
    names), cancelled, or dropped (unfinished, but no longer kept track of).
    """

    id: int
    approval: int  # sets approved together share this
    root: Path  # the show's folder
    marker: str
    show: str
    tmdb_id: int
    files: tuple[NameFix, ...]
    status: str = "waiting"
    reason: str = ""
    at: float = 0.0


@dataclass(frozen=True)
class Reference:
    srt: str
    release: str


class NoUsableSubtitles(Exception):
    """Subtitles are listed for an episode, but the files are no good."""


class SubtitleSource(Protocol):
    remaining: int | None

    def fetch(self, tmdb_id: int, episode: Title,
              skip: Collection[str] = (), named: Callable[[str], Collection[str]] | None = None) -> Reference | None:
        """Return the episode's or movie's subtitles, or None when none exist.

        Releases named in `skip` are passed over. `named` gives the codes of the episodes a release's name says it is.

        Raises NoUsableSubtitles when there are some but they can't be used.
        """
