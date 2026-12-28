"""Ask the worker process to read a file, and get the text shown on screen."""

import json
import subprocess
import sys
from pathlib import Path

from .models import ScreenLine

WORKER = ["nice", "-n", "10", sys.executable, "-m", "mediasleuth.worker"]
_TIMEOUT_S = 30 * 60


class ReadingFailed(Exception):
    """The message is a plain reason that can be shown on the page."""


def ask_worker(reason: str, *arguments: str, timeout: int = _TIMEOUT_S) -> list:
    try:
        done = subprocess.run([*WORKER, *arguments], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=timeout, check=True)
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ReadingFailed(reason) from None


def read_screen(path: Path) -> tuple[ScreenLine, ...]:
    lines = ask_worker("Couldn't read the picture", "screen", str(path))
    return tuple(ScreenLine(text, at_s) for text, at_s in lines)
