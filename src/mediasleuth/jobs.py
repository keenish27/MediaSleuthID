"""One background job at a time, shared by everything that changes files."""

import threading
import traceback
from collections.abc import Callable
from pathlib import Path

from .mover import MovesPaused


def unexpected(error: Exception) -> str:
    """What to say about a mistake in the app. The error's message could hold anything, so only its type and place."""
    place = traceback.extract_tb(error.__traceback__)[-1]
    return f"Something unexpected went wrong: {type(error).__name__} at {Path(place.filename).name}:{place.lineno}"


class Background:
    """Holds `busy` while it works, so that a batch, moves and renames never overlap."""

    def __init__(self, busy: threading.Lock):
        self._busy = busy
        self._thread: threading.Thread | None = None
        self.running = False
        self.paused = ""  # why work stopped before the end

    def wait(self) -> None:
        if self._thread:
            self._thread.join()

    def _launch(self, work: Callable[[], None]) -> bool:
        """False if something else is running."""
        if not self._busy.acquire(blocking=False):
            return False
        self.running, self.paused = True, ""

        def run() -> None:
            try:
                work()
            except MovesPaused as pause:
                self.paused = str(pause)
            except Exception as error:
                self.paused = unexpected(error)
            finally:
                self.running = False
                self._busy.release()
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        return True
