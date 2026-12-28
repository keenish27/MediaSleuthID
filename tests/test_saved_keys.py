"""Keys that are saved encrypted, for the server version. All of them are made up."""

import logging
import sqlite3
import stat

import pytest

pytest.importorskip("cryptography")

from mediasleuth.keys import NAMES, NEEDS_LOGIN, NO_LOGIN, SavedKeys
from mediasleuth.store import Store

MADE_UP = {name: f"MADEUP-{name}-ß" for name in NAMES}


@pytest.fixture
def place(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "secret").mkdir()
    return tmp_path


def start(place):
    """What a start of the app does."""
    return SavedKeys(Store(place / "data" / "app.db"), place / "secret" / "key")


def fill(keys):
    for name, value in MADE_UP.items():
        keys.set(name, value)
    keys.answer(NEEDS_LOGIN)


def test_keys_are_still_there_after_a_restart(place):
    fill(start(place))
    again = start(place)
    assert {name: again.get(name) for name in NAMES} == MADE_UP
    assert again.os_login == NEEDS_LOGIN and not again.lost


def test_nothing_readable_is_saved_or_logged(place, caplog):
    caplog.set_level(logging.DEBUG)
    keys = start(place)
    fill(keys)
    for file in place.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            assert not any(value.encode() in content for value in MADE_UP.values()), file
            assert b"MADEUP" not in content and b"os_password" not in content, file
    assert "MADEUP" not in caplog.text + repr(keys) + str(keys)


def test_a_removed_key_stays_removed(place):
    keys = start(place)
    fill(keys)
    keys.forget("tmdb_key")
    assert start(place).get("tmdb_key") is None and start(place).get("os_key") == MADE_UP["os_key"]
    keys.answer(NO_LOGIN)
    assert start(place).get("os_password") is None and start(place).os_login == NO_LOGIN
    keys.clear()
    again = start(place)
    assert not any(again.get(name) for name in NAMES) and again.os_login == "" and not again.lost


def test_the_encryption_key_is_private_and_apart(place):
    fill(start(place))
    key = place / "secret" / "key"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert key.read_bytes().strip() not in (place / "data" / "app.db").read_bytes()


@pytest.mark.parametrize("spoil", ["new", "empty", "nonsense", "other"])
def test_without_the_right_encryption_key_the_app_starts_and_says_so(place, spoil):
    from cryptography.fernet import Fernet
    fill(start(place))
    key = place / "secret" / "key"
    if spoil == "new":
        key.unlink()
    else:
        key.write_bytes({"empty": b"", "nonsense": b"\xff" * 30, "other": Fernet.generate_key()}[spoil])
    keys = start(place)
    assert keys.lost and not any(keys.get(name) for name in NAMES)
    keys.set("tmdb_key", "MADEUP-second")
    assert not keys.lost
    assert start(place).get("tmdb_key") == "MADEUP-second"


def test_a_spoiled_value_in_the_database_counts_as_lost(place):
    fill(start(place))
    with sqlite3.connect(place / "data" / "app.db") as db:
        db.execute("UPDATE sealed SET value = 'x'")
    assert start(place).lost


def test_an_encryption_key_that_cant_be_read_stops_the_start(place):
    (place / "secret" / "key").mkdir()
    with pytest.raises(SystemExit, match="encryption key"):
        start(place)
