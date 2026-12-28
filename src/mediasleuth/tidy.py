"""Once a day, forget what was saved about files that are gone, and subtitles and lookups nobody uses.

Only the app's own database changes here. History, choices and matches stay. A file counts as gone when the app can
reach the folder it was in, by that folder's marker, and the file isn't there. While a drive is away, nothing counts.
"""

import os
import sqlite3
import threading
import time
from pathlib import Path

from .mover import MovesPaused, check_marker
from .store import Store

KEEP_S = 90 * 24 * 3600
FIRST_AFTER_S = 600  # leave the start to the pages
EVERY_S = 24 * 3600


def tidy(store: Store, now: float) -> None:
    roots = _folders(store)
    moved: dict[str, list[Path]] = {}
    for move in store.moves():
        moved.setdefault(str(move.source), []).append(move.destination)
    known = store.clue_paths()
    there = {path: _there([Path(path), *moved.get(path, ())], roots) for path in known}
    if _folders(store) == roots:  # or a drive dropped during the look
        gone = {path: now for path, since in known.items() if there[path] is False and since is None}
        back = [path for path, since in known.items() if there[path] and since is not None]
        old = [path for path, since in known.items() if there[path] is False and since is not None
               and now - since >= KEEP_S]
        if gone or back or old:
            store.set_missing(gone, back, old)
    store.forget_unused(now - KEEP_S)
    store.give_back_space()


def keep_tidy(store: Store) -> None:
    def work():
        time.sleep(FIRST_AFTER_S)
        while True:
            try:
                tidy(store, time.time())
            except (OSError, sqlite3.Error) as error:
                print(f"Old saved data couldn't be cleared: {type(error).__name__}", flush=True)
            time.sleep(EVERY_S)
    threading.Thread(target=work, daemon=True, name="tidy").start()


def _folders(store: Store) -> list[Path]:
    """The folders the app works in that can be reached now, and are the ones that were chosen."""
    named = [(store.get_setting(f"{use}_dir"), store.get_setting(f"{use}_marker")) for use in ("input", "finished")]
    found = []
    for folder, marker in {*named, *((str(one.root), one.marker) for one in store.fix_sets())}:
        try:
            if folder and marker:
                check_marker(Path(folder), marker)
                found.append(Path(folder))
        except MovesPaused:
            pass
    return sorted(found)


def _there(places: list[Path], roots: list[Path]) -> bool | None:
    """Whether the file is in any of these places. None if one of them can't be looked at."""
    unsure = False
    for place in places:
        try:
            os.lstat(place)
            return True
        except FileNotFoundError, NotADirectoryError:
            unsure = unsure or not any(place.is_relative_to(root) for root in roots)
        except OSError:
            unsure = True
    return None if unsure else False
