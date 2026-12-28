"""Find video files in the Input folder. Nothing here changes a file."""

import os
import time
from pathlib import Path

from .models import VideoFile
from .mover import MovesPaused, check_marker

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts"}


class InputUnavailable(Exception):
    """The Input folder can't be listed, which is not the same as empty."""


def scan_input(root: Path, unreadable: list[str] | None = None, marker: str = "") -> list[VideoFile]:
    """Names of folders and files that can't be read are added to `unreadable`.

    With a `marker`, an empty folder without it counts as unavailable: it is where a drive was.
    """
    missed = unreadable if unreadable is not None else []

    def note(path: str | Path) -> None:
        missed.append(str(Path(path).relative_to(root)))

    look(root, marker)
    files = []
    for directory, subfolders, names in os.walk(root, onerror=lambda error: note(error.filename)):
        subfolders[:] = [name for name in subfolders if not name.startswith(".")]
        relative = Path(directory).relative_to(root)
        folder = "" if relative == Path(".") else str(relative)
        for name in names:
            path = Path(directory, name)
            if name.startswith(".") or path.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            try:
                info = path.stat()
            except OSError:
                note(path)
                continue
            files.append(VideoFile(path, folder, info.st_size, info.st_mtime_ns))

    look(root, marker)  # a drive that dropped during the walk must not look like missing files
    return sorted(files, key=lambda f: (f.folder, f.path.name))


def look(root: Path, marker: str = "") -> None:
    """Raises InputUnavailable if this isn't the folder, or it can't be read."""
    try:
        if marker and not any(not name.startswith(".") for name in os.listdir(root)):
            check_marker(root, marker)
        os.listdir(root)
    except OSError, MovesPaused:
        raise InputUnavailable(str(root)) from None


def find_growing(files: list[VideoFile], wait_s: float = 2.0) -> set[str]:
    """Keys of files that changed or vanished, after one wait for the whole list."""
    if not files:
        return set()
    time.sleep(wait_s)
    changed = set()
    for file in files:
        try:
            info = file.path.stat()
        except OSError:
            changed.add(file.key)
            continue
        if (info.st_size, info.st_mtime_ns) != (file.size, file.mtime_ns):
            changed.add(file.key)
    return changed
