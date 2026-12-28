"""Renaming linked files for real, stopping at every point, and undoing."""

import errno
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mediasleuth import mover
from mediasleuth.fixes import TEMP, temp_path
from mediasleuth.models import FixSet, NameFix
from mediasleuth.moves import Moves
from mediasleuth.mover import MARKER, MovesPaused, MoveRefused, write_marker
from mediasleuth.renamer import NO_NOTES, Renamer
from mediasleuth.runner import Runner
from mediasleuth.store import Store


def content(name):
    return name.encode() * (100 + sum(name.encode()) % 97)


class Killed(BaseException):
    pass


class World:
    """A show's folder, where each file's contents are its first name."""

    def __init__(self, root):
        self.root, self.show = root, root / "Show"
        (self.show / "Season 01").mkdir(parents=True)
        self.store = Store(root / "app.db")
        self.marker = write_marker(self.show)
        self.busy = threading.Lock()
        self.contents = {}
        self.fixer()

    def fixer(self, rename=mover.rename):
        self.fixes = Renamer(self.store, self.root, self.busy, rename=rename)

    def path(self, name):
        return self.show / "Season 01" / name if "/" not in name else self.show / name

    def add(self, name):
        path = self.path(name)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(content(name))
        number = len(self.contents)
        os.utime(path, ns=(1_600_000_000_000_000_000 + number * 10**10,) * 2)
        self.contents[name] = content(name)
        return path

    def approve(self, *sets):
        """Each set is {old name: new name}."""
        saved = []
        for names in sets:
            files = []
            for old, new in names.items():
                path = self.path(old) if old in self.contents else self.add(old)
                info = path.stat()
                files.append(NameFix(0, path, self.path(new), temp_path(path), path, info.st_size,
                                     info.st_mtime_ns, ("S01E01",), "match", not old.endswith(".srt")))
            saved.append(FixSet(0, 0, self.show, self.marker, "Show", 7, tuple(files)))
        self.store.add_fixes(saved)

    def press(self, button, *args):
        assert getattr(self.fixes, button)(*args)
        self.fixes.wait()

    def run(self, *sets):
        self.approve(*sets)
        self.press("start")

    def set(self, number=0):
        return self.store.fix_sets()[number]

    def statuses(self):
        return [one.status for one in self.store.fix_sets()]

    def names(self):
        """Every file in the folder: its name now, and the name it was made with."""
        by_content = {data: name for name, data in self.contents.items()}
        found = {}
        for path in self.show.rglob("*"):
            if path.is_file() and path.name != MARKER:
                folder = "" if path.parent.name == "Season 01" else f"{path.parent.name}/"
                found[folder + path.name] = by_content.get(path.read_bytes(), "?")
        return found

    def whole(self):
        """Each file's contents exist exactly once, and nothing else was left behind."""
        return sorted(self.names().values()) == sorted(self.contents)

    def old(self):
        return self.names() == {name: name for name in self.contents}

    def new(self, *sets):
        wanted = {name: name for name in self.contents}
        for names in sets:
            for old in names:
                wanted.pop(old, None)
        return self.names() == wanted | {new: old for names in sets for old, new in names.items()}

    def restart(self):
        self.store = Store(self.root / "app.db")
        self.fixer()
        self.fixes.settle()

    def places_agree(self):
        return all(file.place.exists() for one in self.store.fix_sets() for file in one.files)


SWAP = {"a.mkv": "b.mkv", "b.mkv": "a.mkv"}
CHAIN = {"a.mkv": "b.mkv", "b.mkv": "c.mkv", "c.mkv": "d.mkv"}
RING = {"a.mkv": "b.mkv", "b.mkv": "c.mkv", "c.mkv": "a.mkv"}
RING4 = {"a.mkv": "b.mkv", "b.mkv": "c.mkv", "c.mkv": "d.mkv", "d.mkv": "a.mkv"}
TWENTY = {f"{n}.mkv": f"{(n + 7) % 20}.mkv" for n in range(20)}
WITH_SUBTITLES = SWAP | {"a.en.srt": "b.en.srt", "b.en.srt": "a.en.srt"}


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


# --- renaming

@pytest.mark.parametrize("names", [
    {"a.mkv": "b.mkv"}, SWAP, CHAIN, RING, TWENTY, {"show.mkv": "Show.mkv"}, WITH_SUBTITLES,
    SWAP | {"a.en.srt": "b.en.srt"},
    {"a.mkv": "Season 02/a.mkv", "Season 03/b.mkv": "a.mkv"},
], ids=["plain", "swap", "chain", "ring", "twenty", "capitals", "subtitles", "one_subtitle", "seasons"])
def test_renamed_then_undone(world, names):
    world.run(names)
    assert world.statuses() == ["done"] and world.new(names) and world.places_agree()
    videos = sum(not name.endswith(".srt") for name in names)
    assert [e["action"] for e in world.store.history()] == ["renamed"] * videos
    world.press("undo", [world.set().id])
    assert world.statuses() == ["back"] and world.old() and world.places_agree()
    assert [e["action"] for e in world.store.history()][:videos] == ["undone"] * videos
    assert not world.busy.locked()


def test_independent_sets_do_not_stop_each_other(world):
    other = {"x.mkv": "y.mkv"}
    world.approve(SWAP, other)
    world.path("a.mkv").write_bytes(b"changed")
    world.contents["a.mkv"] = b"changed"
    world.press("start")
    assert world.statuses() == ["back", "done"] and world.new(other)
    assert "a.mkv" in world.set().reason and world.set(1).reason == ""


def test_pictures_and_nfo_files_are_untouched(world):
    for name in ("a.nfo", "a-thumb.jpg", "b.nfo"):
        world.add(name)
    world.run(SWAP)
    assert world.new(SWAP)


def refuse(name, times=99):
    """A rename that refuses the file which was first called `name`."""
    left = [times]

    def rename(start, end, *rest):
        if start.exists() and start.read_bytes() == content(name) and left[0]:
            left[0] -= 1
            raise MoveRefused(mover.IN_USE)
        mover.rename(start, end, *rest)
    return rename


@pytest.mark.parametrize("name", RING4)
def test_refused_file_puts_the_whole_ring_back(world, name):
    world.fixer(refuse(name, times=1))
    world.run(RING4)
    assert world.statuses() == ["back"] and world.old()
    assert name in world.set().reason and "in use" in world.set().reason
    assert world.store.history()[0]["action"] == "failed"


def test_refused_subtitle_file_puts_the_whole_set_back(world):
    world.fixer(refuse("b.en.srt"))
    world.run(WITH_SUBTITLES)
    assert world.statuses() == ["back"] and world.old() and "b.en.srt" in world.set().reason


@pytest.mark.parametrize("button, status", [("finish", "done"), ("put_back", "back")])
def test_half_when_putting_back_fails_then_both_buttons_work(world, button, status):
    calls = []

    def rename(*args):
        calls.append(args)
        if len(calls) > 2:
            raise MoveRefused("stuck")
        mover.rename(*args)
    world.fixer(rename)
    world.run(RING)
    assert world.statuses() == ["half"] and world.whole() and "stuck" in world.set().reason
    world.press(button, world.set().id)  # still stuck
    assert world.statuses() == ["half"] and world.whole()
    world.fixer()
    world.press(button, world.set().id)
    assert world.statuses() == [status] and world.whole() and world.set().reason == ""
    assert world.new(RING) if status == "done" else world.old()


# --- other programs

@pytest.mark.parametrize("taken", [b"stranger", b""])
def test_name_taken_after_approval_changes_nothing(world, taken):
    world.approve(CHAIN)
    world.add("d.mkv")
    world.path("d.mkv").write_bytes(taken)
    world.contents["d.mkv"] = taken
    world.press("start")
    assert world.statuses() == ["back"] and world.old() and "already there" in world.set().reason


def test_temporary_name_that_is_taken_changes_nothing(world):
    world.approve(SWAP)
    world.add(f"a.mkv{TEMP}")
    world.press("start")
    assert world.statuses() == ["back"] and world.old()


@pytest.mark.parametrize("when", range(1, 4))
def test_name_taken_partway_is_never_overwritten(world, when):
    calls = []

    def rename(start, end, *rest):
        mover.rename(start, end, *rest)
        calls.append(start)
        if len(calls) == when:  # another program saves over the name just given up
            start.write_bytes(b"stranger")
    world.fixer(rename)
    world.run(RING)
    names = world.names()
    assert sorted(names.values()) == ["?", "a.mkv", "b.mkv", "c.mkv"]
    assert world.statuses() == ["half"] and world.set().reason


def test_file_changed_partway_is_not_mistaken_for_another(world):
    calls = []

    def rename(*args):
        calls.append(args)
        mover.rename(*args)
        if len(calls) == 1:
            world.path("c.mkv").write_bytes(b"edited")
    world.fixer(rename)
    world.run(RING)
    assert sorted(world.names().values()) == ["?", "a.mkv", "b.mkv"]
    assert world.path("c.mkv").read_bytes() == b"edited" and "c.mkv" in world.set().reason


def test_subtitle_file_missing_partway_does_not_block_its_video(world):
    def rename(start, end, *rest):
        world.path("a.en.srt").unlink(missing_ok=True)
        mover.rename(start, end, *rest)
    world.fixer(rename)
    names = SWAP | {"a.en.srt": "b.en.srt"}
    world.run(names)
    world.fixer()
    if world.statuses() == ["half"]:
        world.press("finish", world.set().id)
    assert world.names() == {"b.mkv": "a.mkv", "a.mkv": "b.mkv"} or world.names() == {
        "a.mkv": "a.mkv", "b.mkv": "b.mkv"}
    assert world.statuses()[0] in ("done", "back") and "a.en.srt" in world.set().reason


def test_every_file_missing_is_not_called_renamed(world):
    world.approve(SWAP)
    world.store.update_fix(world.set().id, "working")
    for name in SWAP:
        world.path(name).unlink()
    world.restart()
    assert world.statuses() == ["back"] and "a.mkv" in world.set().reason


@pytest.mark.parametrize("error", [MovesPaused("lost"), MoveRefused("no")])
@pytest.mark.parametrize("when", range(1, 5))
def test_rename_that_happened_but_reported_an_error(world, error, when):
    calls = []

    def rename(*args):
        mover.rename(*args)
        calls.append(args)
        if len(calls) == when:
            raise error
    world.fixer(rename)
    world.run(RING)
    assert world.statuses() == ["done"] and world.new(RING) and not world.fixes.paused


# --- drives, disks and interruptions

@pytest.mark.parametrize("when", range(1, 5))
def test_drive_full_pauses_and_can_continue(world, when):
    calls = []

    def rename(*args):
        calls.append(args)
        if len(calls) >= when:
            raise MovesPaused(mover.NO_ROOM)
        mover.rename(*args)
    world.fixer(rename)
    other = {"x.mkv": "y.mkv"}
    world.run(RING, other)
    assert world.fixes.paused == mover.NO_ROOM and world.whole()
    assert world.statuses() == ["waiting" if when == 1 else "half", "waiting"]
    world.fixer()
    if when > 1:
        world.press("finish", world.set().id)
    world.press("start")
    assert world.statuses() == ["done", "done"] and world.new(RING, other)


@pytest.mark.parametrize("failing", range(1, 8))
@pytest.mark.parametrize("button, status", [("finish", "done"), ("put_back", "back")])
def test_notes_cannot_be_saved(world, monkeypatch, failing, button, status):
    world.approve(RING)
    writes = []
    for name in ("set_places", "update_fix", "add_history"):
        real = getattr(world.store, name)

        def write(*args, real=real, **options):
            writes.append(args)
            if len(writes) >= failing:
                raise sqlite3.OperationalError("database or disk is full")
            return real(*args, **options)
        monkeypatch.setattr(world.store, name, write)
    world.press("start")
    assert world.fixes.paused == NO_NOTES and world.whole() and not world.busy.locked()
    world.restart()
    settle_with(world, button, status, RING)


def settle_with(world, button, status, names):
    """After a restart: nothing moved by itself, and the button ends it."""
    before = world.names()
    assert world.whole() and sum(TEMP in name for name in before) <= 1
    assert not any(path.stat().st_size == 0 for path in world.show.rglob("*") if path.is_file())
    assert world.statuses()[0] in ("waiting", "half", "done", "back")
    if world.statuses() == ["half"]:
        assert world.places_agree()
        world.press(button, world.set().id)
        assert world.statuses() == [status]
    if world.statuses() == ["done"]:
        assert world.new(names)
    else:
        assert world.old()


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("when", range(1, 6))
def test_unplugged_at_any_step(world, when, empty):
    away, calls = world.root / "unplugged", []

    def rename(*args):
        calls.append(args)
        if len(calls) == when:
            world.show.rename(away)
            if empty:
                world.show.mkdir()
        mover.rename(*args)
        if when == 5 and len(calls) == 4:  # just after the last one
            world.show.rename(away)
    world.fixer(rename)
    world.run(RING, {"x.mkv": "y.mkv"})
    assert world.fixes.paused and world.statuses()[1] == "waiting"
    assert not world.show.exists() or list(world.show.iterdir()) == []
    if world.show.exists():
        world.show.rmdir()
    world.fixer()
    world.press("start")
    assert world.fixes.paused and world.statuses()[1] == "waiting" and not world.show.exists()
    away.rename(world.show)
    world.press("start")
    assert world.whole() and world.statuses()[1] == "done"
    if world.statuses()[0] == "half":
        world.press("finish", world.set().id)
    assert world.statuses()[0] == ("back" if when == 1 else "done")


def test_unplugged_before_the_start_stays_waiting(world):
    world.approve(SWAP)
    world.show.rename(world.root / "unplugged")
    world.press("start")
    assert world.fixes.paused and world.statuses() == ["waiting"] and not world.show.exists()


@pytest.mark.parametrize("button, status", [("finish", "done"), ("put_back", "back")])
@pytest.mark.parametrize("names, steps", [(SWAP, 3), (WITH_SUBTITLES, 6), (RING, 4)],
                         ids=["swap", "subtitles", "ring"])
def test_stopped_after_any_step(world, names, steps, button, status):
    for stop in range(1, steps + 1):
        calls = []

        def rename(*args):
            mover.rename(*args)
            calls.append(args)
            if len(calls) == stop:
                raise Killed  # before the app could note it
        world.fixer(rename)
        world.approve(names)
        threading.excepthook, hook = lambda args: None, threading.excepthook
        world.press("start")
        threading.excepthook = hook
        world.store._db.execute("DELETE FROM fix_sets WHERE id < ?", (world.set(-1).id,))
        assert world.statuses() == ["working"] and len(calls) == stop
        world.restart()
        settle_with(world, button, status, names)
        if world.statuses() == ["done"]:
            world.press("undo", [world.set().id])
        assert world.old()


@pytest.mark.parametrize("action, names, number, point", [
    (action, names, number, point)
    for action, names, steps in (("fix", "swap", 3), ("fix", "subtitles", 6), ("fix", "ring", 4),
                                 ("unfix", "swap", 3))
    for number in range(1, steps + 1) for point in ("reserved", "after")])
def test_killed_at_any_step(world, action, names, number, point):
    names = {"swap": SWAP, "subtitles": WITH_SUBTITLES, "ring": RING}[names]
    if action == "unfix":
        world.run(names)
    else:
        world.approve(names)
    done = subprocess.run([sys.executable, Path(__file__).with_name("kill_helper.py"), world.root,
                           action, str(number), point])
    assert done.returncode == -9
    world.restart()
    button, status = ("finish", "done") if point == "after" else ("put_back", "back")
    settle_with(world, button, status, names)


def test_settle_renames_nothing(world):
    world.approve(RING)
    world.store.update_fix(world.set().id, "working")
    os.rename(world.path("a.mkv"), world.path(f"a.mkv{TEMP}"))
    os.rename(world.path("c.mkv"), world.path("a.mkv"))
    before = world.names()
    world.restart()
    assert world.statuses() == ["half"] and world.names() == before
    assert world.set().reason == "1 of 3 files have their new names"


def test_settle_leaves_an_empty_file_that_is_not_the_apps(world):
    world.approve(RING)
    world.store.update_fix(world.set().id, "working")
    world.path("notes.txt").touch()
    world.path(f"b.mkv{TEMP}").touch()  # not the next name in either direction
    world.restart()
    assert world.path("notes.txt").exists() and world.path(f"b.mkv{TEMP}").exists()


def test_restart_does_not_continue_by_itself(world):
    world.approve(SWAP)
    world.restart()
    assert world.statuses() == ["waiting"] and world.old()


def test_cancel_waiting(world):
    world.approve(SWAP, {"x.mkv": "y.mkv"})
    assert world.fixes.cancel_waiting()
    assert world.statuses() == ["cancelled"] * 2 and world.old()
    with world.busy:
        assert not world.fixes.cancel_waiting()


# --- undo

def test_undo_twice_does_nothing_more(world):
    world.run(SWAP)
    for _ in range(2):
        world.press("undo", [world.set().id])
    assert world.statuses() == ["back"] and world.old() and len(world.store.history()) == 4


def test_undo_when_an_old_name_is_taken_changes_nothing(world):
    names = {"a.mkv": "b.mkv", "b.mkv": "c.mkv"}
    world.run(names)
    world.path("a.mkv").write_bytes(b"stranger")
    before = world.names()
    world.press("undo", [world.set().id])
    assert world.statuses() == ["done"] and world.names() == before
    assert "a.mkv" in world.set().reason and world.store.history()[0]["action"] == "undo failed"


def test_undo_newest_first_when_two_sets_used_one_name(world):
    world.run({"a.mkv": "b.mkv"})
    world.contents["c.mkv"] = world.contents.pop("a.mkv")  # the same file, for the names check below
    path = world.path("b.mkv")
    info = path.stat()
    world.store.add_fixes([FixSet(0, 0, world.show, world.marker, "Show", 7, (NameFix(
        0, path, world.path("d.mkv"), temp_path(path), path, info.st_size, info.st_mtime_ns, (),
        "match", True),))])
    world.press("start")
    assert world.path("d.mkv").exists()
    world.press("undo", [one.id for one in world.store.fix_sets()])
    assert world.statuses() == ["back", "back"] and world.path("a.mkv").exists()


# --- safety

def test_protected_folder_is_never_renamed(world):
    world.approve(SWAP)
    (world.root / mover.PROTECTED_LIST).write_text(f"{world.show}\n")
    world.press("start")
    assert world.statuses() == ["back"] and world.old() and "protected" in world.set().reason


def test_season_folder_that_is_a_link_is_refused(world):
    elsewhere = world.root / "Elsewhere"
    elsewhere.mkdir()
    (world.show / "Season 02").symlink_to(elsewhere)
    world.run({"a.mkv": "Season 02/a.mkv"})
    assert world.statuses() == ["back"] and list(elsewhere.iterdir()) == []


def test_drive_that_shows_times_a_little_differently_after_a_restart(world):
    world.approve(SWAP)
    for file in world.set().files:
        os.utime(file.old, ns=(file.mtime_ns + 10**9,) * 2)
    world.store.update_fix(world.set().id, "working")
    os.rename(world.path("a.mkv"), world.path(f"a.mkv{TEMP}"))
    world.restart()
    world.press("finish", world.set().id)
    assert world.statuses() == ["done"] and world.new(SWAP)


def test_batch_moves_and_renames_never_overlap(world):
    world.approve(SWAP)
    runner = Runner(world.store, lambda: None, lambda: None, busy=world.busy)
    with world.busy:
        assert not world.fixes.start() and world.old()
    go, going = threading.Event(), threading.Event()

    def rename(*args):
        going.set()
        go.wait(5)
        mover.rename(*args)
    world.fixer(rename)
    assert world.fixes.start() and going.wait(5)
    assert not Moves(world.store, world.root, world.busy).start() and runner.start() is None
    go.set()
    world.fixes.wait()
    assert world.statuses() == ["done"]


# --- names the user changed by hand

def test_undo_changes_nothing_if_the_user_already_put_the_name_back(world):
    world.run({"a.mkv": "b.mkv"})
    os.rename(world.path("b.mkv"), world.path("a.mkv"))
    world.press("undo", [world.set().id])
    assert world.old() and world.statuses() == ["back"]


def test_waiting_names_the_user_already_fixed_stay_fixed(world):
    world.approve(RING)
    os.rename(world.path("a.mkv"), world.path("x"))
    for start, end in (("c.mkv", "a.mkv"), ("b.mkv", "c.mkv"), ("x", "b.mkv")):
        os.rename(world.path(start), world.path(end))
    world.press("start")
    assert world.new(RING) and world.statuses() == ["done"]


def test_waiting_names_the_user_partly_fixed_are_left_as_they_are(world):
    world.approve(CHAIN)
    os.rename(world.path("c.mkv"), world.path("d.mkv"))
    before = world.names()
    world.press("start")
    assert world.names() == before and world.statuses() == ["back"]
    assert "c.mkv: It has been changed, renamed or removed" in world.set().reason


def test_refused_undo_can_be_tried_again(world):
    world.run(SWAP)
    os.rename(world.path("b.mkv"), world.path("away.mkv"))
    before = world.names()
    world.press("undo", [world.set().id])
    assert world.names() == before and world.statuses() == ["done"] and "removed since" in world.set().reason
    assert world.store.history()[0]["action"] == "undo failed"
    os.rename(world.path("away.mkv"), world.path("b.mkv"))
    world.press("undo", [world.set().id])
    assert world.old() and world.statuses() == ["back"]


def test_undo_of_a_changed_file_stays_available(world):
    world.run({"a.mkv": "b.mkv"})
    world.path("b.mkv").write_bytes(b"new tags")
    world.press("undo", [world.set().id])
    assert world.statuses() == ["done"] and world.path("b.mkv").read_bytes() == b"new tags"


# --- giving up on a set

@pytest.mark.parametrize("status", ["half", "working"])
def test_forget_works_without_the_folder_and_renames_nothing(world, status):
    world.approve(SWAP)
    os.rename(world.path("a.mkv"), world.path(f"a.mkv{TEMP}"))
    world.store.update_fix(world.set().id, status)
    (world.show / MARKER).unlink()
    before = world.names()
    assert world.fixes.forget(world.set().id)
    assert world.statuses() == ["dropped"] and world.names() == before and not world.store.open_names()
    assert world.store.history()[0]["action"] == "no longer tracked"


def test_forget_leaves_other_sets_alone(world):
    world.run({"a.mkv": "b.mkv"})
    world.fixes.forget(world.set().id)
    assert world.statuses() == ["done"]
    with world.busy:
        assert not world.fixes.forget(world.set().id)
