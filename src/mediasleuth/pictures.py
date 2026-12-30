"""Pictures from the user's own videos. Each is read once and saved, so pages are quick after that."""

import hashlib
import os
import secrets
import threading
from collections.abc import Callable
from functools import partial, wraps
from pathlib import Path

from anyio import CapacityLimiter, to_thread
from anyio.lowlevel import RunVar

from .media import read_frame

FRAMES = 4  # taken at even distances through the video
_one_frame = threading.Lock()  # one ffmpeg at a time
_apart: RunVar[CapacityLimiter] = RunVar("pictures")


def on_its_own(address: Callable) -> Callable:
    """For an address that may read a picture from a video: many of them at once must not keep the pages waiting."""
    @wraps(address)
    async def answer(*args, **values):
        if (limit := _apart.get(None)) is None:
            _apart.set(limit := CapacityLimiter(6))
        return await to_thread.run_sync(partial(address, *args, **values), limiter=limit)
    return answer


class Pictures:
    """The name depends on the file's path, size and time, so a changed file gets new pictures."""

    def __init__(self, folder: Path):
        self.folder = folder

    def _at(self, path: Path | str, size: int, mtime_ns: int, number: int | str) -> Path:
        name = hashlib.sha256(f"{path}\0{size}\0{mtime_ns}".encode("utf-8", "surrogateescape")).hexdigest()
        return self.folder / f"{name}-{number}.jpg"

    def has(self, path: Path | str, size: int, mtime_ns: int, number: int = 2) -> bool:
        return self._at(path, size, mtime_ns, number).is_file()

    def get(self, path: Path | str, size: int, mtime_ns: int, number: int | str) -> bytes | None:
        """The saved picture. Never looks at the video, whose drive may be away."""
        try:
            return self._at(path, size, mtime_ns, number).read_bytes()
        except OSError:
            return None

    def make(self, path: Path | str, size: int, mtime_ns: int, number: int, duration_s: float,
             now_at: Path | None = None) -> bytes:
        """The saved picture, or else a new one. Raises OSError if the video has none. A file that has moved since is read
        `now_at` its new place, and saved under the old one."""
        if (picture := self.get(path, size, mtime_ns, number)) is not None:
            return picture  # without waiting for another video's picture
        return self._read(path, size, mtime_ns, number, duration_s * number / (FRAMES + 1), now_at)

    def make_at(self, path: Path | str, size: int, mtime_ns: int, at_s: float) -> bytes:
        """The same for one moment, to compare the video with another. Raises OSError if it ends before that."""
        name = f"at-{at_s:.2f}"
        found = self.get(path, size, mtime_ns, name)
        return self._read(path, size, mtime_ns, name, at_s) if found is None else found

    def _read(self, path: Path | str, size: int, mtime_ns: int, name: int | str, at_s: float,
              now_at: Path | None = None) -> bytes:
        with _one_frame:
            picture = self.get(path, size, mtime_ns, name)  # it may have been made meanwhile
            if picture is None:
                picture = read_frame(now_at or Path(path), at_s)
                self._save(self._at(path, size, mtime_ns, name), picture)
        return picture

    def _save(self, target: Path, picture: bytes) -> None:
        """A picture that can't be saved is only read again next time."""
        temp = target.with_name(f"{secrets.token_hex(8)}.tmp")
        try:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
                file.write(picture)
            temp.replace(target)
        except OSError:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def clear(self) -> None:
        for path in [*self.folder.glob("*.jpg"), *self.folder.glob("*.tmp")]:
            path.unlink(missing_ok=True)
