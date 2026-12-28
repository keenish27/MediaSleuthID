"""The app's own dated copies of its data, and putting one back."""

import sqlite3
import stat
import threading
from datetime import date

import pytest

from mediasleuth.copies import KEEP, Copies, put_back
from mediasleuth.store import Store


@pytest.fixture
def data(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def store(data):
    data.mkdir()
    store = Store(data / "app.db")
    store.set_setting("look", "paperback")
    return store


def look(path):
    with sqlite3.connect(path) as db:
        return db.execute("SELECT value FROM settings WHERE name = 'look'").fetchone()[0]


def lose(data):
    """What an Umbrel backup leaves: the copies, without the live database."""
    for name in ("app.db", "app.db-wal", "app.db-shm"):
        (data / name).unlink(missing_ok=True)


def test_a_copy_is_dated_private_and_complete(store, data):
    made = Copies(store, data / "copies", today=lambda: date(2027, 1, 5)).save()
    assert made == data / "copies" / "app-2027-01-05.db" and look(made) == "paperback"
    assert stat.S_IMODE(made.stat().st_mode) == 0o600
    assert [file.name for file in made.parent.iterdir()] == [made.name]  # nothing half-made, and no side files


def test_the_same_day_is_refreshed_only_after_a_change(store, data):
    copies = Copies(store, data / "copies", today=lambda: date(2027, 1, 5))
    made = copies.save()
    assert copies.save() is None
    store.set_setting("look", "night-shift")
    assert copies.save() == made and look(made) == "night-shift"


def test_a_week_is_kept(store, data):
    for day in range(1, 12):
        store.set_setting("look", f"day {day}")
        Copies(store, data / "copies", today=lambda: date(2027, 1, day)).save()
    (data / "copies" / "mine.txt").write_text("x")
    names = sorted(file.name for file in (data / "copies").glob("app-*.db"))
    assert len(names) == KEEP == 7 and names[0] == "app-2027-01-05.db" and (data / "copies" / "mine.txt").exists()


def test_a_copy_can_be_made_while_the_app_writes(store, data):
    stop = threading.Event()

    def write():
        n = 0
        while not stop.is_set():
            store.set_setting("look", f"look {n}")
            n += 1
    writing = threading.Thread(target=write)
    writing.start()
    try:
        for day in range(1, 6):
            made = Copies(store, data / "copies", today=lambda: date(2027, 1, day)).save()
            with sqlite3.connect(made) as db:
                assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        stop.set()
        writing.join()


def test_a_missing_database_comes_back(store, data):
    Copies(store, data / "copies").save()
    lose(data)
    assert "put back" in put_back(data)
    again = Store(data / "app.db")
    assert again.get_setting("look") == "paperback"
    assert list((data / "copies").glob("app-*.db"))  # the copy itself stays


def test_a_new_app_has_nothing_to_put_back(data):
    data.mkdir()
    assert put_back(data) == "" and not (data / "app.db").exists()


def test_a_sound_database_is_left_alone(store, data):
    Copies(store, data / "copies").save()
    store.set_setting("look", "night-shift")
    assert put_back(data) == "" and store.get_setting("look") == "night-shift"


def test_a_damaged_database_is_set_aside_and_replaced(store, data):
    Copies(store, data / "copies").save()
    lose(data)
    (data / "app.db").write_bytes(b"not a database at all" * 500)
    (data / "app.db-wal").write_bytes(b"left over")
    assert "set aside" in put_back(data)
    assert look(data / "app.db") == "paperback"
    aside = [file for file in data.iterdir() if file.name.startswith("damaged-") and file.name.endswith("app.db")]
    assert len(aside) == 1 and aside[0].read_bytes().startswith(b"not a database")


def test_a_damaged_copy_is_passed_over(store, data):
    Copies(store, data / "copies", today=lambda: date(2027, 1, 4)).save()
    (data / "copies" / "app-2027-01-05.db").write_bytes(b"cut off")
    lose(data)
    put_back(data)
    assert look(data / "app.db") == "paperback"


def test_a_damaged_database_without_a_copy_stops_the_start(data):
    data.mkdir()
    (data / "app.db").write_bytes(b"not a database at all" * 500)
    with pytest.raises(SystemExit, match="damaged"):
        put_back(data)
    assert (data / "app.db").read_bytes().startswith(b"not a database")


def test_a_failed_copy_leaves_the_last_one(store, data, monkeypatch):
    copies = Copies(store, data / "copies", today=lambda: date(2027, 1, 5))
    made = copies.save()
    store.set_setting("look", "night-shift")

    def full(to):
        to.write_bytes(b"half")
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(store, "copy_to", full)
    assert copies.save() is None and look(made) == "paperback"
    monkeypatch.undo()
    assert copies.save() == made and look(made) == "night-shift"


def test_a_locked_database_isnt_taken_for_a_damaged_one(store, data, monkeypatch):
    Copies(store, data / "copies").save()

    def locked(path):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr("mediasleuth.copies._is_sound", locked)
    with pytest.raises(SystemExit, match="locked"):
        put_back(data)
    assert store.get_setting("look") == "paperback"
