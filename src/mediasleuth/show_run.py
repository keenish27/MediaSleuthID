"""How far the matching of a show's own folder is, for the page that follows it.

It is only in memory, because a matching ends when the app does. The files are gone through more than once: each step
takes only the files that still need it, so its count starts again.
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
    def progress(self) -> tuple[int, int] | None:
        """How far this step is. None if there is nothing to count."""
        return (self.done, len(self.todo)) if self.now and len(self.todo) > 1 else None

    @property
    def headline(self) -> str:
        if self.progress:
            return f"{self.doing}, file {self.done + 1} of {len(self.todo)}"
        return f"{self.doing}, {self.downloads} so far" if self.downloading and self.downloads else self.doing

    @property
    def shown(self) -> VideoFile:
        """The file whose picture is shown. While it compares, that is always the same one."""
        return self.now or self.files[0]

    @property
    def steps(self) -> list[Step]:
        order = [step for step in STEPS if step != "spoken" or self.listens]
        found, place = [], order.index(self.step)
        for number, step in enumerate(order):
            name, icon, _ = STEPS[step]
            if self.counts.get(step) == 0 and step != COMPARE:
                found.append(Step(name, icon, "skipped", "Not needed"))
            elif number < place:
                found.append(Step(name, icon, "done", "Done"))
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
