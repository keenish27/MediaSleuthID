"""The app's own login: one account, who is signed in, and slowing down wrong guesses."""

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

from .store import Store

WORK = 2 ** 17  # scrypt's N, with r 8 and p 1: 0.3 seconds and 128 MB a guess
LONGEST_NAME, SHORTEST, LONGEST = 40, 10, 200
FREE_GUESSES, WAIT_S, FORGET_S = 5, 60, 15 * 60
DAY_S = 24 * 3600
STAY_S = 90 * DAY_S  # without a visit


class WrongLogin(Exception):
    """The username and password don't match. It never says which one is wrong."""


class TooManyGuesses(Exception):
    def __init__(self, seconds: int):
        super().__init__(f"Wait {seconds} seconds")
        self.seconds = seconds


def _bytes(password: str) -> bytes:
    # keyboards and systems write the same accent in two ways
    return unicodedata.normalize("NFC", password).encode("utf-8", "surrogatepass")


def _name_key(username: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", username).strip().casefold())


def same_name(one: str, other: str) -> bool:
    return _name_key(one) == _name_key(other)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(_bytes(password), salt=salt, n=n, r=r, p=p, maxmem=2 ** 28)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${WORK}$8$1${salt.hex()}${_scrypt(password, salt, WORK, 8, 1).hex()}"


def password_matches(password: str, saved: str) -> bool:
    _, n, r, p, salt, right = saved.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p)), bytes.fromhex(right))


def problems_with(username: str, password: str, again: str) -> dict[str, str]:
    """What to say at each field."""
    problems, name = {}, username.strip()
    if not name:
        problems["username"] = "Enter a username."
    elif len(name) > LONGEST_NAME:
        problems["username"] = f"Use {LONGEST_NAME} characters or fewer."
    elif any(unicodedata.category(letter) in ("Cc", "Cs") for letter in name):
        problems["username"] = "Use only letters, numbers and symbols."
    if len(password) < SHORTEST:
        problems["password"] = f"Use at least {SHORTEST} characters."
    elif len(password) > LONGEST:
        problems["password"] = f"Use {LONGEST} characters or fewer."
    elif same_name(password, username):
        problems["password"] = "Use something other than your username."
    elif password != again:
        problems["again"] = "The two passwords aren’t the same. Type both again."
    return problems


def _fingerprint(token: str) -> str:
    """All that is saved of a sign-in, so a copy of the database can't be used to sign in."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


class Login:
    def __init__(self, store: Store, clock: Callable[[], float] = time.time):
        self._store, self._clock = store, clock
        self._guessing = threading.Lock()  # one guess at a time, each takes a lot of memory
        self._wrong, self._last_wrong, self._guessed = 0, 0.0, ""
        if not store.get_setting("install_id"):
            store.set_setting("install_id", secrets.token_hex(4))
        # browsers share cookies between ports, so another copy of the app, or of its data, needs another name
        copy = f"{store.get_setting('install_id')} {Path(store.path()).resolve()}"
        self.cookie = f"mediasleuth_{_fingerprint(copy)[:8]}"

    def exists(self) -> bool:
        return self._store.account() is not None

    def create(self, username: str, password: str) -> str | None:
        """Makes the only account and signs in. None if there is one already."""
        with self._guessing:
            if self.exists() or not self._store.create_account(username.strip(), saved := hash_password(password)):
                return None
        return self._open(saved)

    def open(self) -> str:
        """Signs in without asking, for the tools and tests, which have the database anyway."""
        return self._open((self._store.account() or ("", ""))[1])

    def _open(self, saved: str) -> str:
        """`saved` is what was checked. If the password has changed since, this is no sign-in."""
        token, now = secrets.token_urlsafe(32), self._clock()
        if not self._store.add_session(_fingerprint(token), now, now - STAY_S, saved):
            raise WrongLogin
        return token

    def _check(self, username: str | None, password: str) -> str:
        """Returns the saved password that it was checked against, or raises. None stands for the username there is."""
        with self._guessing:
            now = self._clock()
            passed = now - self._last_wrong
            name, saved = self._store.account() or ("", "")
            # below 0 when the clock was set back; guesses at an earlier password don't count
            if not 0 <= passed < FORGET_S or saved != self._guessed:
                self._wrong = 0
            if self._wrong >= FREE_GUESSES and passed < WAIT_S:
                raise TooManyGuesses(int(WAIT_S - passed) or 1)
            # the password is checked for a wrong username too, so that both take as long
            right = bool(saved) and password_matches(password, saved)
            if not right or (username is not None and not same_name(username, name)):
                self._wrong, self._last_wrong, self._guessed = self._wrong + 1, now, saved
                raise WrongLogin
            self._wrong = 0
            return saved

    def sign_in(self, username: str, password: str) -> str:
        return self._open(self._check(username, password))

    def user(self, token: str | None) -> str | None:
        """The username, if this is a sign-in that still counts."""
        if not token:
            return None
        used_at, now = self._store.session(_fingerprint(token)), self._clock()
        if used_at is None or now - used_at > STAY_S:
            return None
        if now - used_at > DAY_S:
            try:
                self._store.use_session(_fingerprint(token), now)
            except sqlite3.Error:
                pass  # a full disk, for example. The next visit tries again
        account = self._store.account()
        return account[0] if account else None

    def sign_out(self, token: str) -> None:
        self._store.remove_session(_fingerprint(token))

    def change(self, token: str, current: str, username: str, new: str) -> None:
        """An empty new password keeps the one there is. A new one ends every other sign-in."""
        checked = self._check(None, current)
        if new:
            with self._guessing:
                saved = hash_password(new)
            if not self._store.change_account(username.strip(), saved, _fingerprint(token), was=checked):
                raise WrongLogin
        else:
            self._store.rename_account(username.strip())
