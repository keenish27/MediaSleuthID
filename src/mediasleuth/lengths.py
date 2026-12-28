"""How long the videos in Input are. Read in the background, one at a time, and kept."""

import threading
from collections.abc import Callable, Sequence
from pathlib import Path

from .media import read_duration
from .models import VideoFile
from .store import Store

KEEP_S = 10 * 365 * 86400


class Lengths:
    def __init__(self, store: Store, read: Callable[[Path], float | None] = read_duration):
        self._store, self._read = store, read
        self._lock = threading.Lock()
        self._todo: dict[str, VideoFile] = {}  # by the name it is saved under
        self._failed: set[str] = set()  # tried again only after a restart, since its drive may have been away
        self._thread: threading.Thread | None = None

    def of(self, files: Sequence[VideoFile], wait_s: float = 0.0) -> dict[str, float | None]:
        """The lengths known so far, by file key. The rest are read in the background; `wait_s` waits a little."""
        found = {file.key: self._saved(file) for file in files}
        missing = {_name(file): file for file in files if found[file.key] is None}
        with self._lock:
            self._todo |= {name: file for name, file in missing.items() if name not in self._failed}
            if self._todo and not self._thread:
                self._thread = threading.Thread(target=self._work, daemon=True)
                self._thread.start()
            busy = bool(self._todo)
        if wait_s and busy:
            self.wait(wait_s)
            found |= {file.key: self._saved(file) for file in missing.values()}
        return found

    def one(self, file: VideoFile) -> float | None:
        """This file's length, read now if it isn't known."""
        return self._saved(file) or self._read_one(file)

    def wait(self, seconds: float = 5.0) -> None:
        if thread := self._thread:
            thread.join(seconds)

    def _saved(self, file: VideoFile) -> float | None:
        return (self._store.get_cached(_name(file), KEEP_S) or {}).get("seconds")

    def _read_one(self, file: VideoFile) -> float | None:
        seconds = self._read(file.path)
        if seconds is None:
            self._failed.add(_name(file))
        else:
            self._store.set_cached(_name(file), {"seconds": seconds})
        return seconds

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._todo:
                    self._thread = None
                    return
                name = next(iter(self._todo))
                file = self._todo[name]
            try:
                self._read_one(file)
            finally:
                with self._lock:
                    self._todo.pop(name, None)


def _name(file: VideoFile) -> str:
    return f"length:{file.path}:{file.size}:{file.mtime_ns}"
