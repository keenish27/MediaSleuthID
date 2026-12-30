"""Service keys: held in memory only, or on a server also saved encrypted."""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store

NAMES = ("tmdb_key", "os_key", "os_user", "os_password")
NO_LOGIN, NEEDS_LOGIN = "none", "needed"  # answers to: can the OpenSubtitles key download without a login?
CHOOSE = "Choose one of these, so that downloads don’t stop later."
BOTH_OR_NEITHER = "Enter both the username and the password, or leave both empty."
BOTH_NEEDED = ("Enter both your username and password. If you turn on anonymous downloads for this key, "
               "choose Yes instead.")


class Keys:
    """Never written to disk. The user enters them again after each start."""

    def __init__(self):
        self._values: dict[str, str] = {}
        self.os_login = ""  # NO_LOGIN, NEEDS_LOGIN, or "" while not answered
        self.lost = False
        self.on_other_account: Callable[[], None] = lambda: None  # the OpenSubtitles key or login was replaced or removed

    def __repr__(self) -> str:
        return f"<Keys: {len(self._values)} entered>"

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def set(self, name: str, value: str) -> None:
        if name not in NAMES:
            raise ValueError(f"Unknown key name: {name}")
        before = self._values.get(name)
        self._values[name] = value
        if name in ("os_key", "os_user") and before not in (None, value):
            self.on_other_account()

    def forget(self, name: str) -> None:
        if self._values.pop(name, None) and name in ("os_key", "os_user"):
            self.on_other_account()
        if name == "os_key":
            self.os_login = ""  # the answer was about that key

    def clear(self) -> None:
        self._values.clear()
        self.os_login = ""
        self.on_other_account()

    def answer(self, os_login: str) -> None:
        """Anything but the two answers changes nothing. A key that needs no login forgets the login."""
        if os_login in (NO_LOGIN, NEEDS_LOGIN):
            self.os_login = os_login
        if os_login == NO_LOGIN:
            self.forget("os_user")
            self.forget("os_password")

    def login_problems(self) -> dict[str, str]:
        """What is still missing before the OpenSubtitles key can download, by where the page shows it."""
        user, password = bool(self.get("os_user")), bool(self.get("os_password"))
        if self.get("os_key") and self.os_login == NEEDS_LOGIN and not (user and password):
            return {"login": BOTH_NEEDED}
        if user != password:
            return {"login": BOTH_OR_NEITHER}
        if self.get("os_key") and not user and not self.os_login:
            return {"ask": CHOOSE}
        return {}


class SavedKeys(Keys):
    """Kept between starts, encrypted, in the database. What they are encrypted with is a file elsewhere."""

    def __init__(self, store: "Store", key_file: Path):
        super().__init__()
        from cryptography.fernet import Fernet  # only the server version has it
        self._store, self._box = store, Fernet(_encryption_key(key_file))
        self.lost = False  # keys were saved, but can't be read any more
        if sealed := store.sealed():
            self._open(sealed)

    def _open(self, sealed: str) -> None:
        from cryptography.fernet import InvalidToken
        try:
            saved = json.loads(self._box.decrypt(sealed))
        except InvalidToken:
            self.lost = True  # it stays until new keys are entered
            return
        self._values = {name: saved[name] for name in NAMES if name in saved}
        self.os_login = saved.get("os_login", "")

    def _save(self) -> None:
        held = {**self._values, "os_login": self.os_login}
        self._store.set_sealed(self._box.encrypt(json.dumps(held).encode()).decode())
        self.lost = False

    def set(self, name: str, value: str) -> None:
        super().set(name, value)
        self._save()

    def forget(self, name: str) -> None:
        super().forget(name)
        self._save()

    def clear(self) -> None:
        super().clear()
        self._save()

    def answer(self, os_login: str) -> None:
        super().answer(os_login)
        if os_login:
            self._save()


def save_secret(file: Path, content: bytes) -> None:
    """Whole or not at all, and only the app's own user can read it."""
    new = file.with_name(f"{file.name}.new")
    new.unlink(missing_ok=True)
    with open(os.open(new, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as writing:
        writing.write(content)
        writing.flush()
        os.fsync(writing.fileno())
    os.replace(new, file)


def _encryption_key(file: Path) -> bytes:
    """The key in this file. Makes a new one if there is none that can be used."""
    from cryptography.fernet import Fernet
    try:
        try:
            Fernet(found := file.read_bytes().strip())
            return found
        except FileNotFoundError, ValueError:
            pass
        save_secret(file, (made := Fernet.generate_key()) + b"\n")
        return made
    except OSError as error:
        raise SystemExit(f"The encryption key at {file} can't be read or made: {error.strerror}") from None
