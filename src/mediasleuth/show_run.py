"""How far a matching is, for the pages that follow it. It is only in memory, because a matching ends when the app does.

The files are gone through more than once: each part takes only the files that still need it, and nobody knows beforehand
how many those are. So a count of files belongs to one part. The bar moves for each file that was read, by about as much as
that kind of reading takes of the time.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .library import ShowFolder
from .media import UNREADABLE
from .models import FileClues, VideoFile
from .reading import STILL_COPYING, file_name
from .reading_times import GUESS

COMPARE = "compare"
# what each part is called, its icon, its name in the browser tab, and what the app does in it
PARTS = {"subtitles": ("Subtitles", "subtitle-file", "Subtitles", "reading subtitles"),
         "screen": ("Text on screen", "title-card", "Text on screen", "reading the text on screen"),
         "spoken": ("Listening", "what-is-said", "Listening", "listening to what is said"),
         COMPARE: ("Compare", "match", "Comparing", "comparing, and getting subtitles if needed")}
BEGINS, ENDS = 0.02, 0.95  # the bar is never empty, and is full only when all is done
SUBTITLES_PIECE = 0.05  # the least that the subtitles get of the bar, or it would seem to stand still
MOVIE = "movie"  # working out one movie, whatever it takes


@dataclass(frozen=True)
class Part:
    name: str
    icon: str
    state: str  # done, now, next or skipped
    note: str


def _files(n: int) -> str:
    return f"{n} file{'' if n == 1 else 's'}"


def may_need(clues: FileClues | None, listens: bool) -> dict[str, float]:
    """The readings that a file may still need after its subtitles."""
    if clues is None:  # nobody knows yet whether it has dialogue
        return {"screen": 1, "spoken": listens / 2}
    if clues.problem in (UNREADABLE, f"Skipped: {STILL_COPYING}"):
        return {}
    return {"screen": clues.screen is None, "spoken": listens and clues.spoken is None and not clues.dialogue}


def _sum(needs: Iterable[Mapping[str, float]]) -> dict[str, float]:
    found = Counter()
    for need in needs:
        found.update(need)
    return {kind: many for kind, many in found.items() if many}


def shares(counts: Mapping[str, float], weights: Mapping[str, float]) -> dict[str, float]:
    """How much of all these readings one of each kind is. That goes by the time it takes, but with few files one long
    reading would be a leap. So none is more than a tenth, or than one and a half times what it would be if all counted the same."""
    if not counts:
        return {}
    highest = max(0.1, 1.5 / sum(counts.values()))
    kinds = sorted(counts, key=lambda kind: weights[kind], reverse=True)
    for cut in range(len(kinds)):  # the longest kinds are cut down to the highest, until all others are below it
        rest = sum(counts[kind] * weights[kind] for kind in kinds[cut:])
        total = rest / (1 - highest * sum(counts[kind] for kind in kinds[:cut]))
        if weights[kinds[cut]] <= highest * total * (1 + 1e-9):
            break
    return {kind: highest if kind in kinds[:cut] else weights[kind] / total for kind in kinds}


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
    weights: Mapping[str, float] = field(default_factory=lambda: GUESS)  # how long each kind of reading takes
    at_bar: float = BEGINS
    reads: bool = False  # whether there was anything to read when it began
    unread: int = 0  # how many files had no subtitles read when it began
    needs: tuple[Mapping[str, float], ...] = ()  # for each group, the most readings that can still follow, by kind
    steps: Mapping[str, float] = field(default_factory=dict)  # how far one reading of each kind moves the bar
    limits: Mapping[str, float] = field(default_factory=dict)  # the furthest it may ever move it

    # --- what the runner tells

    def start(self, saved: Mapping[str, FileClues | None]) -> "Whole":
        """`saved` has what is known already of each file, and None for a file that must be read."""
        found = self._needing(saved)
        unread = sum(clues is None for clues in saved.values())
        found = replace(found, unread=unread, reads=bool(unread or any(found.needs)),
                        todo=tuple(file for group in self.groups for file in group))
        if not unread:
            return found
        steps = found._steps({"subtitles": unread, **found._later()})
        return replace(found, steps={"subtitles": max(steps["subtitles"], SUBTITLES_PIECE / unread)})

    def know(self, clues: Mapping[str, FileClues | None]) -> "Whole":
        """All subtitles are read, so it is known which files have dialogue. What is left of the bar is for the rest."""
        found = self._needing(clues)
        steps = found._steps(found._later())
        return replace(found, limits={kind: max(step, min(max(2 * step, 0.05), 0.15)) for kind, step in steps.items()})

    def _needing(self, clues: Mapping[str, FileClues | None]) -> "Whole":
        needs, weights = [], dict(self.weights)
        for files, movies in zip(self.groups, self.movies):
            need = _sum(may_need(clues[file.key], self.listens) for file in files)
            if movies and files:  # each is worked out as a whole. Not every one without dialogue is listened to
                time = need.get("screen", 0) * weights["screen"] + need.get("spoken", 0) / 2 * weights["spoken"]
                weights[MOVIE] = weights["subtitles"] + time / len(files)
                need = {MOVIE: len(files)}
            needs.append(need)
        return replace(self, needs=tuple(needs), weights=weights)

    def _later(self) -> dict[str, float]:
        return _sum(self.needs[self.place + 1:])

    def _steps(self, left: Mapping[str, float]) -> dict[str, float]:
        return {kind: share * (ENDS - self.at_bar) for kind, share in shares(left, self.weights).items()}

    def _planned(self, *left: Mapping[str, float]) -> "Whole":
        """Divide what is left of the bar by the most that can still follow. When that turns out to be less, the bar goes
        faster, but only up to its limits: it must never jump. So it can end before it is full."""
        steps = self._steps(_sum((*left, self._later())))
        return replace(self, steps={kind: min(step, self.limits.get(kind, step)) for kind, step in steps.items()})

    def enter(self, place: int) -> "Whole":
        found = replace(self, place=place, part="subtitles", todo=(), done=0, counts={"subtitles": len(self.groups[place])})
        if self.movies[place]:
            found = replace(found, todo=self.groups[place])
        return found._planned(found.needs[place])

    def begin(self, part: str, files: Sequence[VideoFile] = ()) -> "Whole":
        counts = {**self.counts, part: len(files)}
        if part != COMPARE and not files:  # not needed, so the bar and the part before it stay as they are
            return replace(self, counts=counts)
        found = replace(self, part=part, todo=tuple(files), done=0, counts=counts)
        if part == COMPARE:
            return found
        return found._planned({part: len(files)}, {"spoken": self.needs[self.place].get("spoken", 0)} if part == "screen" else {})

    def at(self, done: int) -> "Whole":
        """It is busy with this file of the part. In the first part, `read` moves the bar instead."""
        found = replace(self, done=done)
        for _ in range(done - self.done if self.place >= 0 else 0):
            found = found.read(MOVIE if self._of_movies else self.part)
        return found

    def read(self, kind: str) -> "Whole":
        """One more file was read."""
        return replace(self, at_bar=min(self.at_bar + self.steps.get(kind, 0), ENDS))

    # --- what the pages say

    @property
    def bar(self) -> tuple[int, int] | None:
        """None if there is too little to count: with one file it would jump, and look stuck in between."""
        many = sum(map(len, self.groups))
        return (int(1000 * self.at_bar), 1000) if self.reads and many > 1 else None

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
