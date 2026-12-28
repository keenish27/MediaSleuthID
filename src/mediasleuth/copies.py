"""Dated copies of the app's database, for the server version.

A server's own backup copies files while the app writes, so a copy of the live database could be half old and half new.
The backup takes these instead, and the app puts the newest one back when its database is missing.
"""

import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from .store import Store

KEEP = 7
CHECK_EVERY_S = 3600
FOLDER = "copies"
_NAME = re.compile(r"app-\d{4}-\d\d-\d\d\.db")


class Copies:
    def __init__(self, store: Store, folder: Path, today: Callable[[], date] = date.today):
        self._store, self._folder, self._today = store, folder, today
        self._saved: tuple[Path, int] | None = None  # the last copy, and how many changes it holds

    def save(self) -> Path | None:
        """Today's copy, made again if anything has changed. None if there was nothing to do, or it failed."""
        to = self._folder / f"app-{self._today():%Y-%m-%d}.db"
        changes = self._store.changes()
        if self._saved == (to, changes):
            return None
        half = self._folder / "unfinished.db"
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            half.unlink(missing_ok=True)
            os.close(os.open(half, os.O_CREAT | os.O_EXCL, 0o600))
            self._store.copy_to(half)
            with open(half, "rb") as file:
                os.fsync(file.fileno())
            os.replace(half, to)
            for old in _copies(self._folder)[KEEP:]:
                old.unlink()
        except (OSError, sqlite3.Error) as error:
            print(f"Today's copy of the app's data couldn't be made: {error}", flush=True)
            return None  # tried again at the next check
        self._saved = (to, changes)
        return to

    def keep_saving(self) -> None:
        def check():
            while True:
                self.save()
                time.sleep(CHECK_EVERY_S)
        threading.Thread(target=check, daemon=True, name="copies").start()


def put_back(data: Path) -> str:
    """Before the app opens its database: use the newest sound copy if it is missing or damaged. Says what was done."""
    database, copies = data / "app.db", _copies(data / FOLDER)
    there = database.exists() and database.stat().st_size > 0
    try:
        sound = there and _is_sound(database)
    except sqlite3.OperationalError as error:  # locked, or the disk doesn't answer: that isn't damage
        raise SystemExit(f"The app's database can't be read now: {error}. Nothing was changed.") from None
    if sound or not there and not copies:
        return ""
    copy = next((copy for copy in copies if _can_be_used(copy)), None)
    if not copy:
        raise SystemExit("The app's database is damaged, and there is no sound copy of it. Nothing was changed."
                         if there else "The app's database is missing, and its copies are damaged. Nothing was changed.")
    stamp = time.strftime("damaged-%Y-%m-%d-%H%M%S-")
    for name in ("app.db", "app.db-wal", "app.db-shm"):  # side files of another database would spoil the copy
        if (old := data / name).exists():
            os.replace(old, data / f"{stamp}{name}")
    new = data / "putting-back.db"
    new.unlink(missing_ok=True)
    os.close(os.open(new, os.O_CREAT | os.O_EXCL, 0o600))
    new.write_bytes(copy.read_bytes())
    os.replace(new, database)
    return (f"The database was {'damaged and set aside' if there else 'missing'}. "
            f"The copy {copy.name} was put back.")


def _copies(folder: Path) -> list[Path]:
    """The newest first."""
    try:
        return sorted((file for file in folder.iterdir() if _NAME.fullmatch(file.name)), reverse=True)
    except OSError:
        return []


def _can_be_used(copy: Path) -> bool:
    try:
        return _is_sound(copy)
    except sqlite3.OperationalError:
        return False


def _is_sound(path: Path) -> bool:
    try:
        db = sqlite3.connect(path)
        try:
            return (db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    and bool(db.execute("SELECT 1 FROM sqlite_master WHERE name = 'settings'").fetchone()))
        finally:
            db.close()
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError:
        return False
