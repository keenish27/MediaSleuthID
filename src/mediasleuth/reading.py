"""Reading a clue from files and saving it, for shows and movies alike."""

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from .media import UNREADABLE
from .models import FileClues, VideoFile
from .picture import ReadingFailed

STILL_COPYING = "still being copied, or no longer there"


def file_name(file: VideoFile) -> str:
    return f"{file.folder}/{file.path.name}" if file.folder else file.path.name


def add_reading(clues: dict[str, FileClues], files: Sequence[VideoFile], field: str,
                read: Callable[[Path], object], doing: str, done: str,
                save: Callable[[VideoFile, str, object], None], log: Callable[[str], None],
                progress: Callable[[int, int, str], None],
                begin: Callable[[list[VideoFile]], None] = lambda files: None) -> None:
    """Fill in one field of `clues` for the files that lack it.

    A failed reading is logged and left empty, so the next run tries it again. `begin` gets the files that lack it.
    """
    files = [f for f in files if getattr(clues[f.key], field) is None
             and clues[f.key].problem not in (UNREADABLE, f"Skipped: {STILL_COPYING}")]
    begin(files)
    for number, file in enumerate(files):
        progress(number, len(files), f"{doing} {file_name(file)}")
        started = time.monotonic()
        try:
            found = read(file.path)
        except ReadingFailed as error:
            log(f"{file_name(file)}: {error}")
            continue
        clues[file.key] = replace(clues[file.key], **{field: found})
        save(file, field, found)
        work = getattr(found, "work", "")
        log(f"{file_name(file)}: {done} ({time.monotonic() - started:.1f} seconds{': ' + work if work else ''})")
    if files:
        progress(len(files), len(files), "Comparing clues")
