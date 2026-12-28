"""How long each kind of reading takes on this machine, compared to the others. Only the bar of a matching uses it.

A match uses the times of earlier ones. They are kept with the settings, so clearing the history or the logs keeps them.
"""

import json
import statistics
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from .media import DAMAGED, UNREADABLE
from .models import FileClues
from .store import Store

GUESS = {"subtitles": 0.5, "screen": 10.0, "spoken": 50.0}  # seconds. Only their comparison matters
_NAME = "reading_times"
_ENOUGH, _KEPT = 5, 20  # readings of one kind
_FURTHEST = 30  # how many times quicker or slower a kind can be than guessed, compared to the others


def measured(store: Store) -> dict[str, list[float]]:
    return json.loads(store.get_setting(_NAME) or "{}")


def note(store: Store, kind: str, seconds: float) -> None:
    found = measured(store)
    found[kind] = [*found.get(kind, []), round(seconds, 3)][-_KEPT:]
    store.set_setting(_NAME, json.dumps(found))


def timed(store: Store, kind: str, read: Callable[[Path], object]) -> Callable[[Path], object]:
    """`read`, but the time it takes is noted. A reading that fails says nothing about the others."""
    def reading(path: Path) -> object:
        started = time.monotonic()
        found = read(path)
        if not (isinstance(found, FileClues) and found.problem in (UNREADABLE, DAMAGED)):
            note(store, kind, time.monotonic() - started)
        return found
    return reading


def weights(store: Store) -> Mapping[str, float]:
    """How much each kind of reading counts for."""
    slower = {kind: max(statistics.median(found), 0.001) / GUESS[kind]
              for kind, found in measured(store).items() if len(found) >= _ENOUGH}
    machine = slower.get("screen") or slower.get("spoken")
    if machine is None:  # subtitles take as long as the drive does, which says nothing about the rest
        return GUESS
    return {kind: guess * min(max(slower.get(kind, machine) / machine, 1 / _FURTHEST), _FURTHEST) for kind, guess in GUESS.items()}
