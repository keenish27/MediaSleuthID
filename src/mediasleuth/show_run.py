"""How far a matching is, for the pages that follow it. It is only in memory, because a matching ends when the app does.

The files are gone through more than once: each part takes only the files that still need it, and nobody knows beforehand
how many those are. So a count of files belongs to one part, and the bar moves a little for each file that was read.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .library import ShowFolder
from .media import UNREADABLE
from .models import FileClues, VideoFile
from .reading import STILL_COPYING, file_name

COMPARE = "compare"
# what each part is called, its icon, its name in the browser tab, and what the app does in it
PARTS = {"subtitles": ("Subtitles", "subtitle-file", "Subtitles", "reading subtitles"),
         "screen": ("Text on screen", "title-card", "Text on screen", "reading the text on screen"),
         "spoken": ("Listening", "what-is-said", "Listening", "listening to what is said"),
         COMPARE: ("Compare", "match", "Comparing", "comparing, and getting subtitles if needed")}
BEGINS, ENDS = 0.02, 0.95  # the bar is never empty, and is full only when all is done


@dataclass(frozen=True)
class Part:
    name: str
    icon: str
    state: str  # done, now, next or skipped
    note: str


def _files(n: int) -> str:
    return f"{n} file{'' if n == 1 else 's'}"


def may_need(clues: FileClues | None, listens: bool) -> tuple[int, int]:
    """Whether the text on screen of a file may still have to be read, and whether it may have to be listened to."""
    if clues is None:
        return 1, int(listens)
    if clues.problem in (UNREADABLE, f"Skipped: {STILL_COPYING}"):
        return 0, 0
    return int(clues.screen is None), int(listens and clues.spoken is None and not clues.dialogue)


@dataclass(frozen=True)
class Whole:
    """All of a matching. The subtitles of every file are read first. The other parts follow for one show after another.
    Movies have no such parts: each one is worked out on its own."""

    groups: tuple[tuple[VideoFile, ...], ...]  # the files of each show, or of all movies
    movies: tuple[bool, ...]  # which of these are movies
    listens: bool = True
    place: int = -1  # the group it is busy with. -1 while it reads the subtitles of all
    part: str = "subtitles"
    todo: tuple[VideoFile, ...] = ()  # the files of this part
    done: int = 0
    counts: Mapping[str, int] = field(default_factory=dict)  # how many files each part so far had, for this group
    # for the bar
    at_bar: float = BEGINS
    most: int = 0  # the most readings that this matching could need, as it was known when it began
    left: int = 0  # the most that can still follow
    needs: tuple[tuple[int, int], ...] = ()  # for each group, the most files to read on screen and to listen to

    # --- what the runner tells

    def start(self, saved: Mapping[str, FileClues | None]) -> "Whole":
        """`saved` has what is known already of each file, and None for a file that must be read."""
        found = self.know(saved)
        most = sum(clues is None for clues in saved.values()) + sum(map(sum, found.needs))
        return replace(found, most=most, left=most, todo=tuple(file for group in self.groups for file in group))

    def know(self, clues: Mapping[str, FileClues | None]) -> "Whole":
        return replace(self, needs=tuple(
            (len(files), 0) if movies else tuple(map(sum, zip(*(may_need(clues[f.key], self.listens) for f in files))))
            for files, movies in zip(self.groups, self.movies)))

    def _later(self) -> int:
        return sum(map(sum, self.needs[self.place + 1:]))

    def enter(self, place: int) -> "Whole":
        found = replace(self, place=place, part="subtitles", todo=(), done=0, counts={"subtitles": len(self.groups[place])})
        if self.movies[place]:
            found = replace(found, todo=self.groups[place])
        return replace(found, left=sum(found.needs[place]) + found._later())

    def begin(self, part: str, files: Sequence[VideoFile] = ()) -> "Whole":
        counts = {**self.counts, part: len(files)}
        if part != COMPARE and not files:  # not needed, so the bar and the part before it stay as they are
            return replace(self, counts=counts)
        left = len(files) + (self.needs[self.place][1] if part == "screen" else 0) + self._later()
        return replace(self, part=part, todo=tuple(files), done=0, counts=counts, left=left)

    def at(self, done: int) -> "Whole":
        """It is busy with this file of the part. In the first part, `read` moves the bar instead."""
        found = replace(self, done=done)
        for _ in range(done - self.done if self.place >= 0 else 0):
            found = found.read()
        return found

    def read(self) -> "Whole":
        """One more file was read. The bar divides what is left of it by the most that can still follow. When that turns out
        to be less, the bar goes a little faster, but at most twice as fast: it must never jump."""
        step = min((ENDS - self.at_bar) / max(self.left, 1), 2 / max(self.most, 1))
        return replace(self, at_bar=min(self.at_bar + max(step, 0), ENDS), left=max(self.left - 1, 0))

    # --- what the pages say

    @property
    def bar(self) -> tuple[int, int] | None:
        """None if there is too little to count: with one file it would jump, and look stuck in between."""
        many = sum(map(len, self.groups))
        return (int(1000 * self.at_bar), 1000) if self.most and many > 1 else None

    @property
    def now(self) -> VideoFile | None:
        """The file it is busy with."""
        return self.todo[self.done] if self.done < len(self.todo) else None

    @property
    def _of_movies(self) -> bool:
        return self.place >= 0 and self.movies[self.place]

    @property
    def text(self) -> str:
        """What it does, to go on after a name and a colon."""
        if self._of_movies:
            return "working out which movie it is"
        return PARTS[self.part][3] if self.now or self.part == COMPARE else "looking at what it found"

    @property
    def tab(self) -> str:
        return PARTS[self.part][2] if not self._of_movies and (self.now or self.part == COMPARE) else "Matching"

    def group_of(self, names: Sequence[str]) -> int | None:
        """The show that has one of these files, by the names they have in Input."""
        return next((n for n, files in enumerate(self.groups) if not self.movies[n] and any(file_name(f) in names for f in files)), None)

    def parts(self, group: int) -> list[Part]:
        """The parts of one show, and in the one it is busy with, how many of the show's own files."""
        order = [part for part in PARTS if part != "spoken" or self.listens]
        files, here = self.groups[group], self.place == group
        found = []
        for part in order:
            name, icon, *_ = PARTS[part]
            state, note = "next", "Only if needed" if part in ("screen", "spoken") else "At the end" if part == COMPARE else ""
            if part == "subtitles":
                finished = {file.key for file in self.todo[:self.done]}
                done = len(files) if self.place >= 0 else sum(file.key in finished for file in files)
                state = "done" if done == len(files) else "now" if self.now in files else "next"
                note = self._note(state, done, len(files), len(files)) if state != "next" else "Waiting its turn"
            elif here and self.counts.get(part) == 0 and part != COMPARE:
                state, note = "skipped", "Not needed"
            elif here and part == self.part:
                state = "now" if self.now or part == COMPARE else "done"
                note = ("Now, all files together" if len(files) > 1 else "Now") if part == COMPARE else self._note(
                    state, self.done, len(self.todo), len(files))
            elif here and part in self.counts:
                state, note = "done", self._note("done", 0, self.counts[part], len(files))
            found.append(Part(name, icon, state, note))
        return found

    @staticmethod
    def _note(state: str, done: int, todo: int, many: int) -> str:
        if state == "done":
            return f"Done, {_files(todo)}" if many > 1 else "Done"
        if many == 1:
            return "Now"
        if todo == 1:
            return "Now, 1 file needs it"
        return f"File {done + 1} of {todo}" if todo == many else f"File {done + 1} of the {todo} that need it"


@dataclass(frozen=True)
class ShowRun:
    """The show from Fix names that is being matched."""

    root: Path
    name: str
    files: tuple[VideoFile, ...]
    seasons: Mapping[Path, int]  # by folder

    @classmethod
    def of(cls, show: ShowFolder) -> "ShowRun":
        return cls(show.root, show.name, show.videos,
                   {folder: number for number, found in show.seasons.items() for folder in found})

    def place(self, file: VideoFile) -> str:
        """The season, to go before the name of the file."""
        number = self.seasons.get(file.path.parent)
        return "" if number is None else f"Season {number}: "

    def picture(self, file: VideoFile | None) -> int:
        """The number of the picture to show. While no file is read, that is always the first."""
        return self.files.index(file) if file in self.files else 0
