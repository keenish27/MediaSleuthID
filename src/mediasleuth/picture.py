"""Ask the worker process to read a file, and get the text shown on screen."""

import json
import subprocess
import sys
from pathlib import Path

from .models import ScreenLine

WORKER = ["nice", "-n", "10", sys.executable, "-m", "mediasleuth.worker"]
_TIMEOUT_S = 30 * 60


class ReadingFailed(Exception):
    """The message is a plain reason that can be shown on the page. `crashed`: the worker didn't get to say anything."""
    crashed = False


def ask_worker(reason: str, *arguments: str, timeout: int = _TIMEOUT_S) -> list:
    try:
        done = subprocess.run([*WORKER, *arguments], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=timeout, check=True)
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        failed = ReadingFailed(reason)
        failed.crashed = isinstance(error, subprocess.CalledProcessError) and error.returncode < 0
        raise failed from None


class Screen(tuple):
    """The lines read from the picture. `work` says where the time went, for the log."""
    work = ""


def read_screen(path: Path) -> Screen:
    asked = ("Couldn't read the picture", "screen", str(path))
    try:
        lines, work = ask_worker(*asked)
    except ReadingFailed as failed:
        if not failed.crashed:
            raise
        lines, work = ask_worker(*asked, "usual")  # without Intel's engine, in case that was it
    found = Screen(ScreenLine(text, at_s) for text, at_s in lines)
    found.work = work
    return found
