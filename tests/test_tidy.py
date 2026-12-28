"""Saved clues, subtitles and lookups are cleared after 90 days. A drive that is away is not a file that is gone."""

import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from test_moves import VIDEO, World

from mediasleuth.__main__ import main
from mediasleuth.models import FileClues, VideoFile
from mediasleuth.mover import write_marker
from mediasleuth.store import Store
from mediasleuth.tidy import EVERY_S, FIRST_AFTER_S, KEEP_S, keep_tidy, tidy

DAY = 24 * 3600
START = 2_000_000_000.0


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path)
    world.store.set_setting("input_marker", world.input_marker)
    return world


def read(world, n=1):
    """As matching leaves it: a file in Input, and what was read in it."""
    world.approve(n)
    file = world.store.review_rows()[-1].file
    world.store.save_clues(file, FileClues(1300.0, "what is said", None))
    return file


def later(world, *days):
    for day in days:
        tidy(world.store, START + day * DAY)


def test_ninety_days():
    assert KEEP_S == 90 * DAY


def test_clues_go_ninety_days_after_the_file(world):
    file = read(world)
    later(world, 0, 200)
    assert world.store.get_clues(file)  # the file is there, however long it has been
    file.path.unlink()
    later(world, 201, 290)
    assert world.store.get_clues(file)
    later(world, 291)
    assert world.store.get_clues(file) is None


def test_a_moved_file_counts_as_there_and_undo_finds_its_clues(world):
    file = read(world)
    world.run()
    assert not file.path.exists() and world.destination().exists()
    later(world, 0, 100, 200)
    world.undo()
    assert file.path.exists() and world.store.get_clues(world.store.review_rows()[0].file)


def test_a_moved_file_that_is_deleted_later_goes_and_history_stays(world):
    file = read(world)
    world.run()
    history, moves = world.store.history(), world.store.moves()
    world.destination().unlink()
    later(world, 0, 91)
    assert world.store.get_clues(file) is None
    assert world.store.history() == history and world.store.moves() == moves and world.store.review_rows() is not None


def test_a_file_that_comes_back_starts_over(world):
    file = read(world)
    aside = world.root / "aside.mkv"
    file.path.rename(aside)
    later(world, 0, 60)
    aside.rename(file.path)
    later(world, 61)
    file.path.rename(aside)
    later(world, 62, 120)
    assert world.store.get_clues(file)
    later(world, 153)
    assert world.store.get_clues(file) is None


@pytest.mark.parametrize("which", ["input", "finished"])
@pytest.mark.parametrize("instead", ["nothing", "empty", "another drive"])
def test_a_drive_that_is_away_is_not_a_file_that_is_gone(world, which, instead):
    file = read(world)
    world.run()
    folder = getattr(world, which)
    if which == "input":  # its file is in Finished, which is not where this one can be seen
        world.destination().unlink()
    folder.rename(world.root / "unplugged")
    if instead != "nothing":
        folder.mkdir()
    if instead == "another drive":
        write_marker(folder)
    later(world, 0, 100, 200)
    assert world.store.get_clues(file)
    if instead != "nothing":
        shutil.rmtree(folder)
    (world.root / "unplugged").rename(folder)
    later(world, 201)
    assert world.store.get_clues(file)  # the days it was away don't count


def test_a_drive_that_drops_during_the_look_counts_nothing(world, monkeypatch):
    file = read(world)
    real = os.lstat

    def dropping(path, *more, **named):
        if str(path) == file.key:
            world.input.rename(world.root / "unplugged")
        return real(path, *more, **named)
    monkeypatch.setattr("mediasleuth.tidy.os.lstat", dropping)
    later(world, 0)
    monkeypatch.undo()
    (world.root / "unplugged").rename(world.input)
    file.path.unlink()
    later(world, 95)
    assert world.store.get_clues(file)  # first seen missing now


def test_a_file_outside_the_known_folders_is_left_alone(world):
    file = VideoFile(world.root / "Old input/D/x.mkv", "D", 5, 6)
    world.store.save_clues(file, FileClues(1.0, "x", None))
    later(world, 0, 100, 200)
    assert world.store.get_clues(file)


def test_subtitles_go_when_unused(world, monkeypatch):
    clock = [START]
    monkeypatch.setattr("mediasleuth.store.time.time", lambda: clock[0])
    world.store.save_reference(7, "S01E01", "used", "r")
    world.store.save_reference(7, "S01E02", "unused", "r")
    clock[0] += 80 * DAY
    assert world.store.get_references(7, "S01E01")
    later(world, 91)
    assert [r.srt for r in world.store.get_references(7, "S01E01")] == ["used"]
    assert world.store.get_references(7, "S01E02") == []


def test_subtitles_from_before_this_version_get_ninety_days_from_now(tmp_path):
    store = Store(tmp_path / "app.db")
    store.save_reference(7, "S01E01", "old", "r")
    store._write("ALTER TABLE known_subtitles DROP COLUMN used_at")
    store = Store(tmp_path / "app.db")
    tidy(store, time.time() + 89 * DAY)
    assert store._row("SELECT COUNT(*) AS n FROM known_subtitles")["n"] == 1
    tidy(store, time.time() + 91 * DAY)
    assert store._row("SELECT COUNT(*) AS n FROM known_subtitles")["n"] == 0


def test_old_lookups_go(world, monkeypatch):
    monkeypatch.setattr("mediasleuth.store.time.time", lambda: START)
    world.store.set_cached("a", {"x": 1})
    later(world, 89)
    assert world.store.get_cached("a", 10**9)
    later(world, 91)
    assert world.store.get_cached("a", 10**9) is None


def test_the_file_on_disk_gets_smaller(world, monkeypatch):
    monkeypatch.setattr("mediasleuth.store.time.time", lambda: START)
    for n in range(200):
        world.store.save_reference(7, f"S01E{n}", "words " * 5000, "r")
    size = lambda: world.store._row("PRAGMA page_count")[0]  # noqa: E731
    before = size()
    later(world, 91)
    assert size() < before / 4


def test_nothing_is_written_when_nothing_changes(world):
    read(world)
    later(world, 0)
    before = world.store.changes()
    later(world, 1)
    assert world.store.changes() == before  # or each day's copy would be made again


def test_no_video_is_touched(world):
    read(world)
    later(world, 0, 100, 200)
    assert world.source().read_bytes() == VIDEO + bytes([1])


def test_it_starts_with_the_app_and_a_problem_doesnt_end_it(world, monkeypatch, capsys):
    waits, looked, done = [], [], threading.Event()

    def wait(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            done.set()
            raise SystemExit  # ends only this thread

    def look(store, now):
        looked.append(store)
        if len(looked) == 1:
            raise sqlite3.OperationalError("a name that must not be shown")
    monkeypatch.setattr("mediasleuth.tidy.time.sleep", wait)
    monkeypatch.setattr("mediasleuth.tidy.tidy", look)
    keep_tidy(world.store)
    assert done.wait(5) and looked == [world.store] * 2 and waits == [FIRST_AFTER_S, EVERY_S, EVERY_S]
    assert "couldn't be cleared: OperationalError" in capsys.readouterr().out
    assert "keep_tidy(app.state.store)" in Path(main.__code__.co_filename).read_text()
