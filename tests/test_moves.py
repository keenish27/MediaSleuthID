import errno
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mediasleuth import mover
from mediasleuth.models import Episode, MatchResult, Move, Pick, Replace, VideoFile
from mediasleuth.mover import MARKER, MovesPaused, part_path, write_marker
from mediasleuth.moves import NO_INPUT, Moves
from mediasleuth.runner import Runner
from mediasleuth.store import Store

VIDEO, OLD = bytes(range(256)) * 4096, b"the old one" * 50


class World:
    disc = "DISC"  # the folder in Input that holds the files

    def __init__(self, root):
        self.root, self.input, self.finished = root, root / "Input", root / "Finished"
        for folder in (self.input / "DISC", self.finished):
            folder.mkdir(parents=True)
        self.store = Store(root / "app.db")
        self.store.set_setting("input_dir", str(self.input))
        self.store.set_setting("finished_dir", str(self.finished))
        self.store.set_setting("finished_marker", write_marker(self.finished))
        self.input_marker = write_marker(self.input)
        self.busy = threading.Lock()
        self.moves = Moves(self.store, root, self.busy)

    def source(self, n=1):
        return self.input / self.disc / f"{n}.mkv"

    def destination(self, n=1):
        return self.finished / "TV Shows" / "Show" / f"Show - S01E{n:02d}.mkv"

    def kept(self, n=1):
        return self.finished / ".mediasleuth-replaced" / f"{n}.mkv"

    def add(self, n=1):
        self.source(n).parent.mkdir(parents=True, exist_ok=True)  # a move removes it once it is empty
        self.source(n).write_bytes(VIDEO + bytes([n]))
        info = self.source(n).stat()
        file = VideoFile(self.source(n), self.disc, info.st_size, info.st_mtime_ns)
        self.store.save_review(1, {"title": "Show"}, [file], [MatchResult(
            file.key, Episode(1, n, "T", "", None), True, 1.0, None, 0.0, "why")])
        return next(r for r in self.store.review_rows() if r.file == file)

    def add_old(self, n=1):
        self.destination(n).parent.mkdir(parents=True, exist_ok=True)
        self.destination(n).write_bytes(OLD)
        info = self.destination(n).stat()
        return Replace(info.st_size, info.st_mtime_ns, self.kept(n))

    def approve(self, *numbers, replacing=False):
        rows = [self.add(n) for n in numbers]
        return self.store.add_moves([Move(
            0, row.id, row.file.path, self.destination(n), row.file.size, row.file.mtime_ns, 7,
            (f"S01E{n:02d}",), self.add_old(n) if replacing else None, "match",
            input_marker=self.input_marker) for n, row in zip(numbers, rows)])

    def run(self):
        assert self.moves.start()
        self.moves.wait()

    def undo(self, *ids):
        assert self.moves.undo(ids or [m.id for m in self.store.moves("moved")])
        self.moves.wait()

    def statuses(self):
        return [m.status for m in self.store.moves()]

    def actions(self):
        return [event["action"] for event in reversed(self.store.history())]

    def whole(self, path, n=1):
        return path.exists() and path.read_bytes() == VIDEO + bytes([n])

    def restart(self):
        self.store = Store(self.root / "app.db")
        self.moves = Moves(self.store, self.root, self.busy)
        self.moves.settle()


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_approved_files_move(world):
    world.approve(1, 2)
    world.run()
    assert world.statuses() == ["moved", "moved"] and world.store.review_rows() == []
    assert world.whole(world.destination(1), 1) and world.whole(world.destination(2), 2)
    assert world.actions() == ["moved", "moved"] and not world.busy.locked()


def test_one_refused_file_does_not_stop_the_rest(world):
    world.approve(1, 2)
    world.add_old(1)
    world.run()
    assert world.statuses() == ["failed", "moved"] and world.actions() == ["failed", "moved"]
    assert "already there" in world.store.moves()[0].reason
    assert world.whole(world.source(1)) and [r.file.path for r in world.store.review_rows()] == [
        world.source(1)]


def test_pause_keeps_the_rest_waiting_and_continue_finishes(world):
    world.approve(1, 2)
    away = world.finished.rename(world.root / "unplugged")
    world.run()
    assert world.statuses() == ["waiting", "waiting"] and "connected" in world.moves.paused
    assert not world.finished.exists()
    world.finished.mkdir()  # an empty mount point
    world.run()
    assert world.moves.paused and list(world.finished.iterdir()) == []
    world.finished.rmdir()
    away.rename(world.finished)
    world.run()
    assert world.statuses() == ["moved", "moved"] and world.moves.paused == ""


def test_missing_disc_folder_fails_only_its_files(world):
    world.approve(1)
    shutil.rmtree(world.source().parent)
    world.run()
    assert world.statuses() == ["failed"] and not world.moves.paused


def test_missing_input_folder_pauses(world):
    world.approve(1)
    world.input.rename(world.root / "gone")
    world.run()
    assert world.statuses() == ["waiting"] and world.moves.paused


def test_protected_folder_stays(world):
    (world.root / "protected-folders.txt").write_text(f"{world.input}\n")
    world.approve(1)
    world.run()
    assert world.statuses() == ["failed"] and "protected" in world.store.moves()[0].reason
    assert world.whole(world.source())


def test_restart_does_not_continue_by_itself(world):
    world.approve(1)
    world.restart()
    assert world.statuses() == ["waiting"] and world.whole(world.source())


def test_cancel_the_rest(world):
    world.approve(1, 2)
    world.moves.cancel_waiting()
    world.run()
    assert world.statuses() == ["cancelled", "cancelled"] and world.whole(world.source())
    assert world.actions() == ["cancelled", "cancelled"] and len(world.store.review_rows()) == 2


def test_unexpected_error_leaves_a_plain_reason(world):
    def broken(*args, **options):
        raise RuntimeError("SECRET")
    world.moves = Moves(world.store, world.root, world.busy, move=broken)
    world.approve(1)
    world.run()
    assert "SECRET" not in world.moves.paused and "RuntimeError" in world.moves.paused
    assert not world.busy.locked()
    world.restart()
    assert world.statuses() == ["failed"] and world.whole(world.source())


# --- what an interrupted move left behind

def interrupted(world, status="moving", replacing=False):
    world.approve(1, replacing=replacing)
    [move] = world.store.moves()
    world.store.update_move(move.id, status=status)
    world.destination().parent.mkdir(parents=True, exist_ok=True)


def test_settle_nothing_arrived(world):
    interrupted(world)
    world.destination().touch()
    part_path(world.destination()).write_bytes(b"half")
    world.restart()
    assert world.statuses() == ["failed"] and "interrupted" in world.store.moves()[0].reason
    assert world.whole(world.source()) and list(world.destination().parent.iterdir()) == []


def test_settle_already_moved(world):
    interrupted(world)
    os.replace(world.source(), world.destination())
    world.restart()
    assert world.statuses() == ["moved"] and world.store.review_rows() == []
    world.undo()
    assert world.whole(world.source())


def test_settle_whole_in_both_places_then_finish(world):
    interrupted(world)
    shutil.copy2(world.source(), world.destination())
    world.restart()
    [move] = world.store.moves()
    assert move.status == "copied" and world.whole(world.source())
    assert world.moves.finish(move.id)
    world.moves.wait()
    assert world.statuses() == ["moved"] and not world.source().exists()
    assert world.whole(world.destination())


def test_finish_removes_nothing_when_the_copies_differ(world):
    interrupted(world)
    shutil.copy2(world.source(), world.destination())
    time = world.source().stat().st_mtime_ns
    world.destination().write_bytes(b"x" * (len(VIDEO) + 1))
    os.utime(world.destination(), ns=(time, time))
    world.restart()
    world.moves.finish(world.store.moves()[0].id)
    world.moves.wait()
    assert world.statuses() == ["look"] and world.whole(world.source())
    assert world.destination().exists()


@pytest.mark.parametrize("left", [None, b"something else"])
def test_settle_original_missing(world, left):
    interrupted(world)
    world.source().unlink()
    if left:
        world.destination().write_bytes(left)
    world.restart()
    [move] = world.store.moves()
    assert move.status == "look" and str(world.source()) in move.reason
    assert not left or world.destination().read_bytes() == left
    world.moves.dismiss(move.id)
    assert world.statuses() == ["failed"]


def test_settle_puts_a_replaced_file_back(world):
    interrupted(world, replacing=True)
    world.kept().parent.mkdir()
    os.replace(world.destination(), world.kept())
    world.restart()
    assert world.statuses() == ["failed"] and world.destination().read_bytes() == OLD
    assert world.whole(world.source()) and not world.kept().exists()


@pytest.mark.parametrize("restored", ["reserved", "done"])
def test_settle_an_undo_stopped_while_restoring_the_replaced_file(world, restored):
    world.approve(1, replacing=True)
    world.run()
    [move] = world.store.moves()
    world.store.update_move(move.id, status="undoing")
    world.source().parent.mkdir()
    os.replace(world.destination(), world.source())
    if restored == "reserved":
        world.destination().touch()
    else:
        os.replace(world.kept(), world.destination())
    world.restart()
    assert world.statuses() == ["undone"] and world.whole(world.source())
    assert world.destination().read_bytes() == OLD and not world.kept().exists()
    assert world.store.history()[0]["detail"].endswith("is back")


def test_settle_waits_for_a_missing_drive(world):
    interrupted(world)
    os.replace(world.source(), world.destination())
    world.finished.rename(world.root / "unplugged")
    world.restart()
    assert world.statuses() == ["moving"]
    (world.root / "unplugged").rename(world.finished)
    world.run()
    assert world.statuses() == ["moved"]


STEPS = {"same": ["reserved", "aside", "placed", "end"],
         "other": ["reserved", "copying", "half", "checked", "aside", "placed", "end"]}


@pytest.mark.parametrize("replacing", [False, True])
@pytest.mark.parametrize("action", ["move", "undo"])
@pytest.mark.parametrize("drives, die_at", [(d, s) for d, steps in STEPS.items() for s in steps])
def test_killed_at_any_step_loses_nothing(world, action, drives, die_at, replacing):
    if die_at == "aside" and (action == "undo" or not replacing):
        pytest.skip("this step only happens when replacing")
    world.approve(1, replacing=replacing)
    if action == "undo":
        world.run()
    done = subprocess.run([sys.executable, Path(__file__).with_name("kill_helper.py"), world.root,
                           action, drives, die_at])
    assert done.returncode == -9
    world.restart()
    [move] = world.store.moves()
    places = [p for p in (world.source(), world.destination()) if world.whole(p)]
    assert places and not part_path(world.destination()).exists()
    assert not part_path(world.source()).exists()
    if move.status == "copied":
        assert len(places) == 2
        world.moves.finish(move.id)
        world.moves.wait()
        [move] = world.store.moves()
    assert move.status in ("moved", "undone", "failed")
    assert world.whole(world.destination() if move.status == "moved" else world.source())
    if replacing:
        old = world.kept() if move.status == "moved" else world.destination()
        assert old.read_bytes() == OLD
    if move.status == "moved":
        world.undo()
        assert world.whole(world.source()) and world.destination().exists() is replacing
        assert world.statuses() == ["undone"]


# --- the folders a move leaves empty in Input

def in_side(world):
    world.disc = "Show/Disc 1"
    world.source().parent.mkdir(parents=True)
    return world.input / "Show"


def test_a_move_removes_the_folders_it_leaves_empty(world):
    show = in_side(world)
    world.approve(1, 2)
    world.run()
    assert world.statuses() == ["moved", "moved"] and not show.exists()
    assert (world.input / "DISC").is_dir()  # empty before, and not used by these files
    world.undo()
    assert world.whole(world.source(1), 1) and world.whole(world.source(2), 2)


def test_a_folder_stays_until_its_last_file_has_moved(world):
    world.approve(1, 2)
    world.add_old(2)  # so the second one is refused
    world.run()
    assert world.statuses() == ["moved", "failed"] and world.whole(world.source(2), 2)


@pytest.mark.parametrize("theirs", ["Show/Disc 1/1.srt", "Show/Disc 1/.hidden", "Show/notes.txt", "Show/Disc 2/x.mkv"])
def test_a_move_keeps_a_folder_with_anything_in_it(world, theirs):
    show = in_side(world)
    (world.input / theirs).parent.mkdir(exist_ok=True)
    (world.input / theirs).write_bytes(b"")
    (show / "Disc 1/.DS_Store").write_bytes(b"view")
    world.approve(1)
    world.run()
    assert world.statuses() == ["moved"] and (world.input / theirs).exists()
    assert (show / "Disc 1").exists() == (show / "Disc 1/.DS_Store").exists() == ("Disc 1" in theirs)


def test_a_folder_with_only_finders_own_file_counts_as_empty(world):
    show = in_side(world)
    for folder in (show, show / "Disc 1"):
        (folder / ".DS_Store").write_bytes(b"view")
    world.approve(1)
    world.run()
    assert not show.exists()


def test_input_itself_stays(world):
    world.disc = ""
    world.approve(1)
    (world.input / "DISC").rmdir()
    world.run()
    assert world.statuses() == ["moved"] and [f.name for f in world.input.iterdir()] == [MARKER]


def test_a_linked_folder_is_left_alone(world):
    real = world.root / "Elsewhere"
    real.mkdir()
    (real / ".DS_Store").write_bytes(b"view")
    (world.input / "Link").symlink_to(real)
    mover.remove_empty(world.input / "Link", world.input, (), stay=0)
    assert (world.input / "Link").is_symlink() and (real / ".DS_Store").exists()


def test_a_protected_folder_in_input_is_never_removed(world):
    mover.remove_empty(world.input / "DISC", world.input, (world.input / "DISC",), stay=0)
    assert (world.input / "DISC").is_dir()


def test_an_interrupted_move_clears_the_folders_too(world):
    world.approve(1)
    [move] = world.store.moves()
    world.store.update_move(move.id, status="moving")
    world.destination().parent.mkdir(parents=True)
    os.replace(world.source(), world.destination())
    world.restart()
    assert world.statuses() == ["moved"] and not world.source().parent.exists()


# --- undo

def test_undo_puts_the_file_back(world):
    world.approve(1)
    before = world.source().stat().st_mtime_ns
    world.run()
    world.undo()
    assert world.whole(world.source()) and world.source().stat().st_mtime_ns == before
    assert world.statuses() == ["undone"] and world.actions() == ["moved", "undone"]
    [row] = world.store.review_rows()
    assert row.ticked is False and row.file.path == world.source()


def in_season(world, monkeypatch):
    monkeypatch.setattr(World, "destination", lambda self, n=1: (
        self.finished / "TV Shows" / "Show" / "Season 01" / f"Show - S01E{n:02d}.mkv"))
    return world.finished / "TV Shows"


def test_undo_removes_the_folders_it_leaves_empty(world, monkeypatch):
    shows = in_season(world, monkeypatch)
    world.approve(1, 2)
    world.run()
    first, second = world.store.moves("moved")
    world.undo(first.id)
    assert (shows / "Show/Season 01").is_dir()  # the other episode is still in it
    world.undo(second.id)
    assert world.statuses() == ["undone", "undone"] and list(shows.iterdir()) == []  # TV Shows itself stays


@pytest.mark.parametrize("theirs", ["Show/Season 01/notes.txt", "Show/poster.jpg", "Show/Season 02/x.mkv"])
def test_undo_keeps_a_folder_with_anything_in_it(world, monkeypatch, theirs):
    shows = in_season(world, monkeypatch)
    world.approve(1)
    world.run()
    (shows / theirs).parent.mkdir(exist_ok=True)
    (shows / theirs).write_bytes(b"")
    world.undo()
    assert world.statuses() == ["undone"] and (shows / theirs).exists()
    assert (shows / "Show/Season 01").exists() == ("Season 01" in theirs)


def test_undo_keeps_empty_folders_it_did_not_use(world, monkeypatch):
    shows = in_season(world, monkeypatch)
    for folder in ("Show/Season 05", "Other show"):
        (shows / folder).mkdir(parents=True)
    world.approve(1)
    world.run()
    world.undo()
    assert sorted(str(f.relative_to(shows)) for f in shows.rglob("*")) == ["Other show", "Show", "Show/Season 05"]


def test_undo_never_removes_a_protected_folder(world, monkeypatch):
    shows = in_season(world, monkeypatch)
    (shows / "Show/Season 01").mkdir(parents=True)
    (world.root / mover.PROTECTED_LIST).write_text(f"{shows}/Show\n")
    mover.remove_empty(shows / "Show/Season 01", world.finished, mover.read_protected(world.root))
    assert (shows / "Show/Season 01").is_dir()


def test_folders_outside_finished_are_never_removed(world):
    elsewhere = world.root / "Elsewhere/TV Shows/Show"
    elsewhere.mkdir(parents=True)
    for folder in (elsewhere, world.finished, world.finished / "Movies", world.finished / "../Elsewhere/TV Shows/Show"):
        folder.mkdir(exist_ok=True)
        mover.remove_empty(folder, world.finished, ())
        assert folder.is_dir()


def test_an_interrupted_undo_clears_the_folders_too(world, monkeypatch):
    shows = in_season(world, monkeypatch)
    world.approve(1)
    world.run()
    [move] = world.store.moves()
    world.store.update_move(move.id, status="undoing")
    world.source().parent.mkdir()
    os.replace(world.destination(), world.source())
    world.restart()
    assert world.statuses() == ["undone"] and list(shows.iterdir()) == []


def test_undo_recreates_the_disc_folder(world):
    world.approve(1)
    world.run()
    assert not world.source().parent.exists()
    world.undo()
    assert world.whole(world.source())


@pytest.mark.parametrize("problem", ["taken", "changed", "gone"])
def test_undo_refused_when_name_taken_or_file_changed(world, problem):
    world.approve(1)
    world.run()
    if problem == "taken":
        world.source().parent.mkdir()
        world.source().write_bytes(b"new")
    elif problem == "changed":
        world.destination().write_bytes(b"new")
    else:
        world.destination().unlink()
    world.undo()
    [move] = world.store.moves()
    assert move.status == "moved" and move.reason and world.actions()[-1] == "undo failed"
    if problem == "taken":
        assert world.source().read_bytes() == b"new" and world.whole(world.destination())


def test_undo_pauses_when_input_is_unreachable(world):
    world.approve(1, 2)
    world.run()
    shutil.rmtree(world.input)
    world.undo()
    assert world.statuses() == ["moved", "moved"] and world.moves.paused
    assert not world.input.exists() and world.whole(world.destination())


@pytest.mark.parametrize("instead", ["empty", "another drive"])
def test_undo_into_the_wrong_folder_pauses(world, instead):
    world.approve(1)
    world.run()
    world.input.rename(world.root / "unplugged")
    world.input.mkdir()  # what can be left where a drive was
    if instead == "another drive":
        write_marker(world.input)
    before = sorted(world.input.rglob("*"))
    world.undo()
    assert world.moves.paused == NO_INPUT and world.statuses() == ["moved"]
    assert world.whole(world.destination()) and sorted(world.input.rglob("*")) == before
    shutil.rmtree(world.input)
    (world.root / "unplugged").rename(world.input)
    world.undo()
    assert world.statuses() == ["undone"] and world.whole(world.source())


def test_move_approved_before_markers_can_still_be_undone(world):
    world.input_marker = ""
    (world.input / MARKER).unlink()
    world.approve(1)
    world.run()
    world.undo()
    assert world.statuses() == ["undone"] and world.whole(world.source())


def test_undo_twice_does_nothing_more(world):
    world.approve(1)
    world.run()
    [move] = world.store.moves()
    world.undo(move.id)
    world.moves.undo([move.id])
    world.moves.wait()
    assert world.actions() == ["moved", "undone"]


def test_undo_of_a_replacement_restores_both_files(world):
    world.approve(1, replacing=True)
    world.run()
    assert world.whole(world.destination()) and world.kept().read_bytes() == OLD
    world.undo()
    assert world.whole(world.source()) and world.destination().read_bytes() == OLD
    assert not world.kept().exists()


def test_undo_of_a_replacement_whose_old_file_is_gone(world):
    world.approve(1, replacing=True)
    world.run()
    world.kept().unlink()
    world.undo()
    assert world.whole(world.source()) and not world.destination().exists()
    assert "no longer" in world.store.history()[0]["detail"]


def test_undo_of_a_file_that_was_replaced_says_so(world):
    world.approve(1)
    world.run()
    first = world.store.moves()[0].id
    row = world.add(2)
    info = world.destination(1).stat()
    world.store.add_moves([Move(0, row.id, row.file.path, world.destination(1), row.file.size,
                                row.file.mtime_ns, 7, ("S01E01",),
                                Replace(info.st_size, info.st_mtime_ns, world.kept(9)), "you")])
    world.run()
    world.undo(first)
    assert "replaced" in world.store.move(first).reason and world.whole(world.destination(1), 2)
    world.undo(world.store.moves()[1].id)
    world.undo(first)
    assert world.whole(world.source(1), 1) and world.whole(world.source(2), 2)


def test_undo_when_the_drive_rounds_times(world, monkeypatch):
    real = os.utime
    monkeypatch.setattr(mover, "_same_drive", lambda a, b: False)
    monkeypatch.setattr(mover.os, "utime", lambda p, ns: real(p, ns=tuple(t // 10**9 * 10**9 for t in ns)))
    world.approve(1)
    world.run()
    world.undo()
    assert world.statuses() == ["undone"] and world.whole(world.source())


# --- one job at a time

def test_batch_and_moves_never_overlap(world):
    release, started = threading.Event(), threading.Event()

    def slow(*args, **options):
        started.set()
        release.wait(5)
        raise MovesPaused("stop")
    runner = Runner(world.store, lambda: None, lambda: None, busy=world.busy)
    world.moves = Moves(world.store, world.root, world.busy, move=slow)
    world.approve(1)
    assert world.moves.start() and started.wait(5)
    assert world.moves.running and runner.start() is None and not world.moves.start()
    assert not world.moves.undo([1])
    release.set()
    world.moves.wait()
    assert not world.moves.running
    world.busy.acquire()
    assert not world.moves.start()


# --- the drive goes away part-way

def unplug_at(world, monkeypatch, when):
    """Take Finished away at one step of the next move. Returns what has happened so far."""
    monkeypatch.setattr(mover, "_same_drive", lambda *paths: False)
    seen = []

    def move(source, destination, size, mtime_ns, protected, step, replace=None):
        def stepper(name):
            step(name)
            seen.append(name)
            if len(seen) == when:
                world.finished.rename(world.root / "unplugged")
        mover.move(source, destination, size, mtime_ns, protected, stepper, replace=replace)
    world.moves._move = move
    return seen


def plug_in(world):
    world.moves._move = mover.move
    if (world.root / "unplugged").exists():
        assert not world.finished.exists()  # nothing was made where the drive had been
        (world.root / "unplugged").rename(world.finished)


def files_in(world):
    return sorted(p for folder in (world.input, world.finished) for p in folder.rglob("*")
                  if p.is_file() and p.name != MARKER)


@pytest.mark.parametrize("replacing", [False, True])
@pytest.mark.parametrize("when", range(1, 7))
def test_unplugged_at_any_step_then_continued(world, monkeypatch, when, replacing):
    world.approve(1, replacing=replacing)
    seen = unplug_at(world, monkeypatch, when)
    world.run()
    if len(seen) < when:
        pytest.skip("this move has fewer steps")
    assert world.moves.paused and world.statuses()[0] in ("waiting", "moving")
    plug_in(world)
    world.run()
    if world.statuses() == ["copied"]:
        world.moves.finish(1)
        world.moves.wait()
    assert world.statuses() == ["moved"] and world.whole(world.destination())
    assert files_in(world) == sorted([world.destination()] + [world.kept()] * replacing)
    assert not replacing or world.kept().read_bytes() == OLD


@pytest.mark.parametrize("replacing", [False, True])
@pytest.mark.parametrize("when", range(1, 7))
def test_unplugged_during_undo_then_continued(world, monkeypatch, when, replacing):
    world.approve(1, replacing=replacing)
    world.run()
    seen = unplug_at(world, monkeypatch, when)
    world.undo()
    if len(seen) < when:
        pytest.skip("this undo has fewer steps")
    assert world.moves.paused and world.statuses() == ["undoing"]
    plug_in(world)
    world.run()
    if world.statuses() == ["copied"]:
        world.moves.finish(1)
        world.moves.wait()
    if world.statuses() == ["moved"]:
        world.undo()
    assert world.statuses() == ["undone"] and world.whole(world.source())
    assert files_in(world) == sorted([world.source()] + [world.destination()] * replacing)
    assert not replacing or world.destination().read_bytes() == OLD


def test_cancel_after_unplugging_cleans_up_or_says_why_not(world, monkeypatch):
    world.approve(1, 2)
    unplug_at(world, monkeypatch, 2)
    world.run()
    world.moves.cancel_waiting()
    assert world.statuses() == ["waiting", "cancelled"]
    assert "Connect the drive" in world.moves.paused
    plug_in(world)
    world.moves.cancel_waiting()
    assert world.statuses() == ["cancelled", "cancelled"] and world.moves.paused == ""
    assert files_in(world) == [world.source(1), world.source(2)]


# --- found in review

def test_cancel_does_nothing_while_something_is_moving(world):
    world.approve(1)
    world.store.update_move(1, step="unsettled")
    with world.busy:
        assert world.moves.cancel_waiting() is False
    assert world.statuses() == ["waiting"]
    assert world.moves.cancel_waiting() is True and world.statuses() == ["cancelled"]
    assert not world.busy.locked()


@pytest.fixture
def locked(world, monkeypatch):
    """Locks a file as Finder does, so it can be read but not deleted."""
    monkeypatch.setattr(mover, "_same_drive", lambda *paths: False)
    paths, unlink = [], os.unlink

    def lock(path, on=True):
        (paths.append if on else paths.remove)(path)
        if hasattr(os, "chflags"):
            os.chflags(path, stat.UF_IMMUTABLE if on else 0)

    def refuse(path, **more):
        if path in paths:
            raise PermissionError(errno.EPERM, "locked", str(path))
        unlink(path, **more)
    if not hasattr(os, "chflags"):  # Linux has no lock that an ordinary user can set
        monkeypatch.setattr(mover.os, "unlink", refuse)
    yield lock
    for path in [path for path in paths if path.exists()]:
        lock(path, False)


@pytest.mark.parametrize("replacing", [False, True])
def test_original_that_cannot_be_deleted_is_not_called_unmoved(world, locked, replacing):
    world.approve(1, 2, replacing=replacing)
    locked(world.source(1))
    world.run()
    assert world.statuses() == ["copied", "moved"]
    assert "locked" in world.store.move(1).reason
    assert world.whole(world.source()) and world.whole(world.destination())
    world.moves.finish(1)
    world.moves.wait()
    assert world.statuses()[0] == "copied" and "locked" in world.store.move(1).reason
    assert not world.moves.paused
    locked(world.source(1), False)
    world.moves.finish(1)
    world.moves.wait()
    assert world.statuses() == ["moved", "moved"] and not world.source().exists()


def test_undo_of_a_locked_file_then_keep_both(world, locked):
    world.approve(1)
    world.run()
    locked(world.destination())
    world.undo()
    assert world.statuses() == ["copied"] and "locked" in world.store.move(1).reason
    world.moves.keep_both(1)
    world.moves.wait()
    assert world.statuses() == ["undone"]
    assert world.whole(world.source()) and world.whole(world.destination())


def test_keep_both_ends_a_copied_move(world, locked):
    world.approve(1)
    locked(world.source())
    world.run()
    world.moves.keep_both(1)
    world.moves.wait()
    assert world.statuses() == ["moved"] and world.whole(world.source()) and world.whole(world.destination())


def test_undo_does_not_give_a_file_another_ones_match(world):
    world.approve(1)
    world.run()
    world.source().parent.mkdir()
    world.source().write_bytes(b"another video with the same name")
    info = world.source().stat()
    file = VideoFile(world.source(), "DISC", info.st_size, info.st_mtime_ns)
    world.store.save_review(2, {"title": "Show"}, [file], [MatchResult(
        file.key, Episode(1, 5, "Other", "", None), True, 1.0, None, 0.0, "why")])
    world.store.set_pick(1, Pick((Episode(1, 6, "Mine", "", None),)))
    world.source().unlink()
    world.undo()
    [row] = world.store.review_rows()
    assert world.statuses() == ["undone"] and world.whole(world.source())
    assert row.result.episode is None and not row.result.strong and row.pick is None
    assert "Press Match again" in row.result.reason


def test_undo_keeps_the_files_own_match(world):
    world.approve(1)
    world.run()
    world.undo()
    [row] = world.store.review_rows()
    assert row.result.strong and row.result.episode.code == "S01E01"


def test_copy_is_really_on_the_disk_before_the_original_goes(world, monkeypatch):
    monkeypatch.setattr(mover, "_same_drive", lambda *paths: False)
    events, real, unlink = [], mover.fcntl.fcntl, os.unlink
    monkeypatch.setattr(mover.fcntl, "fcntl", lambda fd, what, *a: (events.append(what), real(fd, what, *a))[1])
    monkeypatch.setattr(mover.os, "unlink", lambda path: (events.append(Path(path).name), unlink(path))[1])
    world.approve(1)
    world.run()
    full = getattr(mover.fcntl, "F_FULLFSYNC", None)
    if full is None:
        pytest.skip("only macOS needs this")
    assert events[:events.index("1.mkv")].count(full) == 2  # the copy, then its name
    assert mover.fcntl.F_NOCACHE in events


def test_drive_without_full_flush_still_moves(world, monkeypatch):
    monkeypatch.setattr(mover, "_same_drive", lambda *paths: False)

    def refuse(*args):
        raise OSError(errno.ENOTTY, "not supported")
    monkeypatch.setattr(mover.fcntl, "fcntl", refuse)
    world.approve(1)
    world.run()
    assert world.statuses() == ["moved"] and world.whole(world.destination())


def test_blank_marker_is_written_again(tmp_path):
    (tmp_path / MARKER).write_text("")
    marker = write_marker(tmp_path)
    assert len(marker) == 32
    mover.check_marker(tmp_path, marker)
