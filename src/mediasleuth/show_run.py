"""How far a matching is: all of it, and in more detail for a show's own folder.

It is only in memory, because a matching ends when the app does. The files are gone through more than once: each step
takes only the files that still need it, so its count starts again. The step is always said with the count, and the bar is
for the whole matching, so that nobody thinks work was lost.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .library import ShowFolder
from .models import VideoFile

COMPARE = "compare"
# what each step is called, its icon, and what the app does in it
STEPS = {"subtitles": ("Subtitles", "subtitle-file", "Reading lengths and subtitles"),
         "screen": ("Text on screen", "title-card", "Reading the text on screen"),
         "spoken": ("Listening", "what-is-said", "Listening to what is said"),
         COMPARE: ("Compare", "match", "Comparing clues")}


def order_of(listens: bool) -> list[str]:
    return [step for step in STEPS if step != "spoken" or listens]


@dataclass(frozen=True)
class Whole:
    """All of a matching. First the subtitles of every file are read, then the other steps follow for each show in turn.
    Movies have one step instead of those, in which each movie is worked out on its own."""

    movies: tuple[bool, ...]  # for each show or group of movies, whether it is movies
    listens: bool = True
    place: int = -1  # the one it is busy with. -1 while it reads the subtitles of all
    step: str = "subtitles"
    done: int = 0
    total: int = 0
    downloading: bool = False
    downloads: int = 0

    def enter(self, place: int) -> "Whole":
        return replace(self, place=place, step="screen", done=0, total=0, downloading=False, downloads=0)

    def begin(self, step: str, many: int) -> "Whole":
        return replace(self, step=step, done=0, total=many) if many or step == COMPARE else self

    def at(self, done: int, total: int) -> "Whole":
        return replace(self, done=done, total=total)

    def fetching(self, now: bool, got: int = 0) -> "Whole":
        return replace(self, downloading=now, downloads=self.downloads + got)

    @property
    def _is_movies(self) -> bool:
        return self.place >= 0 and self.movies[self.place]

    @property
    def number(self) -> int:
        return 2 if self._is_movies else order_of(self.listens).index(self.step) + 1

    @property
    def last(self) -> int | None:
        """How many steps there are. The page calls them parts, because Match itself is step 1 of the page's own.
        None while shows and movies, which differ, are read together."""
        if self.place < 0 and len(set(self.movies)) > 1:
            return None
        return 2 if (self.movies[self.place] if self.place >= 0 else all(self.movies)) else len(order_of(self.listens))

    @property
    def count(self) -> tuple[int, int] | None:
        """The file it is at and how many this step has. None if there is nothing to count."""
        return (self.done + 1, self.total) if self.done < self.total and self.total > 1 else None

    @property
    def step_text(self) -> str:
        what = ("working out which movie it is" if self._is_movies else "getting subtitles" if self.downloading else
                "comparing" if self.step == COMPARE else STEPS[self.step][0].lower())
        return f"part {self.number}{f' of {self.last}' if self.last else ''}, {what}"

    @property
    def text(self) -> str:
        """To go on after a name and a colon."""
        if self.count and not self.downloading:
            return f"{self.step_text}, file {self.count[0]} of {self.count[1]}"
        return f"{self.step_text}, {self.downloads} so far" if self.downloading and self.downloads else self.step_text

    @property
    def tab(self) -> str:
        return f"Part {self.number}: {self.count[0]}/{self.count[1]}" if self.count and not self.downloading else f"Part {self.number} ·"

    @property
    def bar(self) -> tuple[int, int]:
        """How much of the steps is behind it. This never goes back. A step can take longer than another."""
        each = len(order_of(self.listens)) - 1  # steps of each show, after the first one
        began = 0 if self.place < 0 else 1 + each * self.place + (0 if self._is_movies else self.number - 2)
        part = min((2 * self.done + 1) / (2 * self.total), 1) if self.total else 0
        return int(1000 * (began + part * (each if self._is_movies else 1)) / (1 + each * len(self.movies))), 1000


@dataclass(frozen=True)
class Step:
    name: str
    icon: str
    state: str  # done, now, next or skipped
    note: str


@dataclass(frozen=True)
class Season:
    name: str
    says: str
    done: int = 0
    todo: int = 0  # 0 if none of its files are in this step
    state: str = "next"  # done, now, next or skipped


@dataclass(frozen=True)
class ShowRun:
    root: Path
    name: str
    files: tuple[VideoFile, ...]
    seasons: tuple[tuple[str, frozenset[str]], ...]  # each season's name, and the keys of its files
    listens: bool = True
    step: str = "subtitles"
    todo: tuple[VideoFile, ...] = ()  # the files of this step
    done: int = 0
    counts: dict[str, int] = field(default_factory=dict)  # how many files each step so far had
    downloading: bool = False
    downloads: int = 0

    @classmethod
    def of(cls, show: ShowFolder, listens: bool) -> "ShowRun":
        folders = {folder: number for number, found in show.seasons.items() for folder in found}
        keys: dict[int | None, set[str]] = {}
        for file in show.videos:
            keys.setdefault(folders.get(file.path.parent), set()).add(file.key)
        ordered = sorted(keys, key=lambda number: (number is None, number or 0))
        return cls(show.root, show.name, show.videos, tuple(
            ("Not in a season’s folder" if number is None else f"Season {number}", frozenset(keys[number]))
            for number in ordered), listens)

    def begin(self, step: str, files: Sequence[VideoFile] = ()) -> "ShowRun":
        counts = {**self.counts, step: len(files)}
        if step != COMPARE and not files:  # nothing to do in it, so the page stays where it is
            return replace(self, counts=counts)
        return replace(self, step=step, todo=tuple(files), done=0, counts=counts)

    def at(self, done: int) -> "ShowRun":
        return replace(self, done=done)

    def fetching(self, now: bool, got: int = 0) -> "ShowRun":
        return replace(self, downloading=now, downloads=self.downloads + got)

    # --- what the page says

    @property
    def now(self) -> VideoFile | None:
        """The file it is busy with."""
        return self.todo[self.done] if self.done < len(self.todo) else None

    @property
    def doing(self) -> str:
        if self.downloading:
            return "Getting subtitles to compare"
        if self.step != COMPARE and self.counts and not self.now:  # between two steps
            return STEPS[COMPARE][2]
        return STEPS[self.step][2] if self.counts else "Looking through the files"

    @property
    def whole(self) -> Whole:
        return Whole((False,), self.listens, -1 if self.step == "subtitles" else 0, self.step, self.done, len(self.todo),
                     self.downloading, self.downloads)

    @property
    def shown(self) -> VideoFile:
        """The file whose picture is shown. While it compares, that is always the same one."""
        return self.now or self.files[0]

    @property
    def steps(self) -> list[Step]:
        order = order_of(self.listens)
        found, place = [], order.index(self.step)
        for number, step in enumerate(order):
            name, icon, _ = STEPS[step]
            if self.counts.get(step) == 0 and step != COMPARE:
                found.append(Step(name, icon, "skipped", "Not needed"))
            elif number < place:
                many = self.counts.get(step, 0)
                found.append(Step(name, icon, "done", f"Done, {many} file{'' if many == 1 else 's'}"))
            elif number == place:
                found.append(Step(name, icon, "now", "Now"))
            else:
                found.append(Step(name, icon, "next", "Only if needed" if step in ("screen", "spoken") else "At the end"))
        return found

    @property
    def rows(self) -> list[Season]:
        """Each season in this step, always in the same order."""
        finished = {file.key for file in self.todo[:self.done]}
        found = []
        for name, keys in self.seasons:
            files = f"{len(keys)} file{'' if len(keys) == 1 else 's'}"
            todo, done = sum(file.key in keys for file in self.todo), len(finished & keys)
            if self.step == COMPARE or not self.counts:
                found.append(Season(name, files))
            elif not todo:
                found.append(Season(name, "None needed", state="skipped"))
            elif done == todo:
                found.append(Season(name, "Done", done, todo, "done"))
            elif self.now and self.now.key in keys:
                found.append(Season(name, f"File {done + 1} of {todo}", done, todo, "now"))
            else:
                found.append(Season(name, "Waiting its turn", done, todo))
        return found
