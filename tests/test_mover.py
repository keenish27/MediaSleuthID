import errno
import os
from pathlib import Path

import pytest

from mediasleuth import mover
from mediasleuth.mover import (MARKER, MovesPaused, MoveRefused, Replace, check_marker, is_protected,
                               move, part_path, read_protected, rename, write_marker)

VIDEO = bytes(range(256)) * 40
OLD = b"the old one" * 100
real_replace = os.replace


class Place:
    def __init__(self, root):
        self.input, self.finished = root / "Input", root / "Finished"
        self.source = self.input / "DISC" / "D1_t00.mkv"
        self.destination = self.finished / "TV Shows" / "Show" / "Show - S01E01.mkv"
        self.kept = self.finished / ".mediasleuth-replaced" / "1.mkv"
        self.source.parent.mkdir(parents=True)
        self.finished.mkdir()
        self.source.write_bytes(VIDEO)
        os.utime(self.source, ns=(1_600_000_000_123_456_789,) * 2)
        self.steps = []

    def add_old(self):
        self.destination.parent.mkdir(parents=True)
        self.destination.write_bytes(OLD)
        info = self.destination.stat()
        return Replace(info.st_size, info.st_mtime_ns, self.kept)

    def move(self, protected=(), step=None, replace=None, size=None, mtime_ns=None):
        info = os.lstat(self.source)
        move(self.source, self.destination, info.st_size if size is None else size,
             info.st_mtime_ns if mtime_ns is None else mtime_ns, protected,
             step or self.steps.append, replace)

    def files(self):
        return sorted(str(p.relative_to(self.finished)) for p in self.finished.rglob("*")
                      if p.is_file())

    def untouched(self):
        return self.source.read_bytes() == VIDEO and self.files() == []


@pytest.fixture
def place(tmp_path):
    return Place(tmp_path)


@pytest.fixture
def surprise_drive(monkeypatch, place):
    """The drives look the same until a rename fails, as on some network drives. Renaming from Input to Finished, or back, fails as it does between two drives."""
    def replace(a, b):
        if Path(a).is_relative_to(place.input) != Path(b).is_relative_to(place.input):
            raise OSError(errno.EXDEV, "Cross-device link")
        real_replace(a, b)
    monkeypatch.setattr(mover.os, "replace", replace)


@pytest.fixture
def other_drive(monkeypatch, surprise_drive):
    monkeypatch.setattr(mover, "_same_drive", lambda a, b: False)


def test_drive_that_turns_out_to_be_another(place, surprise_drive):
    replace = place.add_old()
    place.move(replace=replace)
    assert place.destination.read_bytes() == VIDEO and place.kept.read_bytes() == OLD
    assert not place.source.exists()


def test_same_drive_move_keeps_contents_and_time(place):
    before = place.source.stat()
    place.move()
    after = place.destination.stat()
    assert place.destination.read_bytes() == VIDEO and not place.source.exists()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert place.steps == ["reserved", "placed"]


def test_other_drive_move_copies_checks_then_removes(place, other_drive):
    before = place.source.stat().st_mtime_ns
    seen = {}
    place.move(step=lambda s: seen.update({s: (place.source.exists(), place.files())}))
    assert list(seen) == ["reserved", "copying", "checked", "placed"]
    assert all(source_there for source_there, _ in seen.values())
    assert place.destination.read_bytes() == VIDEO and not place.source.exists()
    assert place.destination.stat().st_mtime_ns == before
    assert place.files() == ["TV Shows/Show/Show - S01E01.mkv"]


@pytest.mark.parametrize("name", ["Show - S01E01.mkv", "SHOW - s01e01.MKV"])
def test_taken_name_is_refused(place, name):
    place.destination.parent.mkdir(parents=True)
    taken = place.destination.with_name(name)
    taken.write_bytes(OLD)
    if not place.destination.exists():
        pytest.skip("this disk treats capitals as different names")
    with pytest.raises(MoveRefused, match="already"):
        place.move()
    assert taken.read_bytes() == OLD and place.source.read_bytes() == VIDEO


def test_name_taken_during_a_copy_is_not_overwritten(place, other_drive):
    def step(name):
        if name == "checked":  # another program saves over the reserved name
            place.destination.write_bytes(OLD)
    with pytest.raises(MoveRefused):
        place.move(step=step)
    assert place.destination.read_bytes() == OLD and place.source.read_bytes() == VIDEO
    assert not part_path(place.destination).exists()


@pytest.mark.parametrize("wrong", [{"size": 5}, {"mtime_ns": 5}])
def test_source_changed_since_matching(place, wrong):
    with pytest.raises(MoveRefused, match="changed"):
        place.move(**wrong)
    assert place.untouched() and list(place.finished.iterdir()) == []


def test_missing_source(place):
    place.source.unlink()
    with pytest.raises(MoveRefused, match="no longer"):
        move(place.source, place.destination, 1, 1, (), place.steps.append)


def test_missing_input_folder_pauses(place):
    place.source.unlink()
    place.source.parent.rmdir()
    with pytest.raises(MovesPaused):
        move(place.source, place.destination, 1, 1, (), place.steps.append)


def test_source_changed_during_the_copy(place, other_drive):
    def step(name):
        if name == "checked":
            place.source.write_bytes(VIDEO + b"more")
    with pytest.raises(MoveRefused, match="changed"):
        place.move(step=step)
    assert place.source.read_bytes() == VIDEO + b"more" and place.files() == []


def test_copy_that_differs_is_thrown_away(place, other_drive, monkeypatch):
    real = mover._copy

    def bad_copy(source, part):
        real(source, part)
        data = bytearray(part.read_bytes())
        data[100] ^= 1
        part.write_bytes(data)
    monkeypatch.setattr(mover, "_copy", bad_copy)
    with pytest.raises(MoveRefused, match="didn't match"):
        place.move()
    assert place.untouched()


STEPS = ["reserved", "copying", "checked", "aside", "placed"]
CALLS = ["_copy", "_digest", "_flush_folder"]


@pytest.mark.parametrize("replacing", [False, True])
@pytest.mark.parametrize("drives", ["same", "other", "surprise"])
@pytest.mark.parametrize("fails_at", STEPS + CALLS)
def test_failure_at_every_step_keeps_one_whole_copy(place, request, monkeypatch, replacing,
                                                    drives, fails_at):
    if drives != "same":
        request.getfixturevalue(f"{drives}_drive")
    replace = place.add_old() if replacing else None
    if fails_at in CALLS:
        def fail(*args):
            raise OSError(errno.EIO, "broken")
        monkeypatch.setattr(mover, fails_at, fail)

    def step(name):
        if name == fails_at:
            raise OSError(errno.EIO, "broken")
    try:
        place.move(step=step, replace=replace)
    except (MoveRefused, MovesPaused):
        pass
    whole = [p for p in (place.source, place.destination)
             if p.exists() and p.read_bytes() == VIDEO]
    assert whole
    if replacing:
        assert [p for p in (place.destination, place.kept) if p.exists() and p.read_bytes() == OLD]
    if place.source.exists() and place.destination not in whole:
        assert place.files() == (["TV Shows/Show/Show - S01E01.mkv"] if replacing else [])


def test_not_enough_space_pauses_before_copying(place, other_drive, monkeypatch):
    monkeypatch.setattr(mover, "_free_space", lambda folder: len(VIDEO) + 1000)
    with pytest.raises(MovesPaused, match="space"):
        place.move()
    assert place.untouched() and "copying" not in place.steps


@pytest.mark.parametrize("code", [errno.ENOENT, errno.EIO, errno.ENOSPC, errno.ENODEV])
def test_drive_lost_during_copy_pauses(place, other_drive, monkeypatch, code):
    def fail(source, part):
        part.write_bytes(b"half")
        raise OSError(code, "gone")
    monkeypatch.setattr(mover, "_copy", fail)
    with pytest.raises(MovesPaused):
        place.move()
    assert place.untouched()


def test_no_permission_refuses_only_this_file(place, other_drive, monkeypatch):
    def fail(source, part):
        raise PermissionError(errno.EACCES, "no")
    monkeypatch.setattr(mover, "_copy", fail)
    with pytest.raises(MoveRefused, match="allowed"):
        place.move()
    assert place.untouched()


# --- replacing

@pytest.mark.parametrize("drives", ["same", "other"])
def test_replace_sets_the_old_file_aside(place, request, drives):
    if drives == "other":
        request.getfixturevalue("other_drive")
    replace = place.add_old()
    place.move(replace=replace)
    assert place.destination.read_bytes() == VIDEO and place.kept.read_bytes() == OLD
    assert place.kept.stat().st_mtime_ns == replace.mtime_ns and not place.source.exists()
    if drives == "other":  # the old file stays in place until the new one is checked
        assert place.steps == ["copying", "checked", "aside", "reserved", "placed"]


def test_replace_refused_when_the_old_file_changed(place):
    replace = place.add_old()
    place.destination.write_bytes(b"a newer one")
    with pytest.raises(MoveRefused, match="changed"):
        place.move(replace=replace)
    assert place.destination.read_bytes() == b"a newer one" and place.source.exists()
    assert not place.kept.exists()


def test_replace_when_the_old_file_has_gone(place):
    replace = place.add_old()
    place.destination.unlink()
    with pytest.raises(MoveRefused, match="changed"):
        place.move(replace=replace)
    assert place.source.exists()


def test_replace_never_overwrites_a_kept_file(place):
    replace = place.add_old()
    place.kept.parent.mkdir()
    place.kept.write_bytes(b"kept earlier")
    with pytest.raises(MoveRefused):
        place.move(replace=replace)
    assert place.kept.read_bytes() == b"kept earlier" and place.destination.read_bytes() == OLD


def test_replacing_a_link_is_refused(place, tmp_path):
    replace = place.add_old()
    elsewhere = tmp_path / "elsewhere.mkv"
    real_replace(place.destination, elsewhere)
    place.destination.symlink_to(elsewhere)
    with pytest.raises(MoveRefused):
        place.move(replace=replace)
    assert elsewhere.read_bytes() == OLD and place.source.exists()


# --- links and protected folders

def test_link_is_refused(place):
    real = place.source.with_name("real.mkv")
    place.source.rename(real)
    place.source.symlink_to(real)
    with pytest.raises(MoveRefused, match="link"):
        place.move()
    assert real.exists() and place.source.is_symlink() and place.files() == []


@pytest.mark.parametrize("which", ["input", "finished"])
def test_protected_source_or_destination_is_refused(place, which):
    with pytest.raises(MoveRefused, match="protected"):
        place.move(protected=(getattr(place, which),))
    assert place.untouched()


def test_protection_sees_through_links_and_dots(place, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(place.input)
    protected = (place.input,)
    assert is_protected(place.input, protected) and is_protected(place.source, protected)
    assert is_protected(link / "DISC" / "new.mkv", protected)
    assert is_protected(place.finished / ".." / "Input" / "x", protected)
    assert is_protected(place.source, (link,))
    assert not is_protected(tmp_path / "Input2" / "x", protected)
    if (tmp_path / "INPUT").exists():
        assert is_protected(tmp_path / "INPUT" / "DISC" / "D1_t00.mkv", protected)


def test_protected_list(tmp_path):
    assert read_protected(tmp_path) == ()
    (tmp_path / "protected-folders.txt").write_text("# mine\n\n  /a/b c \n~/Movies\n")
    assert read_protected(tmp_path) == (Path("/a/b c"), Path.home() / "Movies")


@pytest.mark.parametrize("content", [b"\xff\xfe\x00", b"relative/folder\n"])
def test_unreadable_protected_list_stops_all_moves(tmp_path, content):
    (tmp_path / "protected-folders.txt").write_bytes(content)
    with pytest.raises(MovesPaused, match="protected"):
        read_protected(tmp_path)


# --- the marker

def test_marker_is_kept(tmp_path):
    first = write_marker(tmp_path)
    assert write_marker(tmp_path) == first and (tmp_path / MARKER).read_text().strip() == first
    check_marker(tmp_path, first)


def test_missing_marker_pauses_and_creates_nothing(tmp_path):
    marker = write_marker(tmp_path)
    (tmp_path / MARKER).unlink()
    for folder in (tmp_path / "gone", tmp_path):
        with pytest.raises(MovesPaused):
            check_marker(folder, marker)
    assert list(tmp_path.iterdir()) == []


def test_marker_of_another_folder_pauses(tmp_path):
    write_marker(tmp_path)
    for marker in ("another", ""):
        with pytest.raises(MovesPaused):
            check_marker(tmp_path, marker)


# --- renaming inside one folder

class Season:
    def __init__(self, root):
        self.root = root / "Show"
        self.start = self.root / "Season 01" / "a.mkv"
        self.end = self.root / "Season 02" / "b.mkv"
        self.start.parent.mkdir(parents=True)
        self.start.write_bytes(VIDEO)
        os.utime(self.start, ns=(1_600_000_000_123_456_789,) * 2)

    def rename(self, end=None, protected=(), size=None, mtime_ns=None):
        info = os.lstat(self.start)
        rename(self.start, end or self.end, info.st_size if size is None else size,
               info.st_mtime_ns if mtime_ns is None else mtime_ns, protected)

    def untouched(self):
        return self.start.read_bytes() == VIDEO and [
            p for p in self.root.rglob("*") if p.is_file()] == [self.start]


@pytest.fixture
def season(tmp_path):
    return Season(tmp_path)


def fail_replace(monkeypatch, code):
    def fail(a, b):
        raise OSError(code, "no")
    monkeypatch.setattr(mover.os, "replace", fail)


def test_rename_keeps_contents_time_and_makes_the_season_folder(season):
    before = season.start.stat()
    season.rename()
    after = season.end.stat()
    assert season.end.read_bytes() == VIDEO and not season.start.exists()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


@pytest.mark.parametrize("taken", ["file", "empty", "folder", "capitals"])
def test_rename_never_overwrites(season, taken):
    season.end.parent.mkdir()
    there = season.end.with_name("B.MKV") if taken == "capitals" else season.end
    if taken == "folder":
        there.mkdir()
    else:
        there.write_bytes(b"" if taken == "empty" else OLD)
    if not season.end.exists():
        pytest.skip("this disk treats capitals as different names")
    with pytest.raises(MoveRefused, match="already"):
        season.rename()
    assert season.start.read_bytes() == VIDEO
    assert there.is_dir() if taken == "folder" else there.read_bytes() == (b"" if taken == "empty" else OLD)


@pytest.mark.parametrize("known", [True, False])
def test_rename_to_another_drive_is_refused_and_copies_nothing(season, monkeypatch, known):
    if known:
        monkeypatch.setattr(mover, "_same_drive", lambda a, b: False)
    else:
        fail_replace(monkeypatch, errno.EXDEV)
    monkeypatch.setattr(mover, "_copy", lambda *args: pytest.fail("copied"))
    with pytest.raises(MoveRefused, match="another drive"):
        season.rename()
    assert season.untouched()


@pytest.mark.parametrize("code", [errno.EBUSY, errno.ETXTBSY])
def test_file_in_use_is_refused_not_paused(season, monkeypatch, code):
    fail_replace(monkeypatch, code)
    with pytest.raises(MoveRefused, match="in use"):
        season.rename()
    assert season.untouched()


@pytest.mark.parametrize("wrong", [{"size": 5}, {"mtime_ns": 5}])
def test_rename_of_a_changed_file_is_refused(season, wrong):
    with pytest.raises(MoveRefused, match="changed"):
        season.rename(**wrong)
    assert season.untouched() and not season.end.parent.exists()


def test_rename_of_a_link_is_refused(season, tmp_path):
    real = season.start.rename(tmp_path / "real.mkv")
    season.start.symlink_to(real)
    with pytest.raises(MoveRefused, match="link"):
        season.rename()
    assert season.start.is_symlink() and not season.end.exists()


def test_rename_in_a_protected_folder_is_refused(season):
    for protected in (season.start.parent, season.end.parent):
        with pytest.raises(MoveRefused, match="protected"):
            season.rename(protected=(protected,))
    assert season.untouched()


@pytest.mark.parametrize("call", ["open", "mkdir"])
def test_full_drive_pauses_and_leaves_no_empty_file(season, monkeypatch, call):
    def full(*args, **options):
        raise OSError(errno.ENOSPC, "full")
    monkeypatch.setattr(mover.os, call, full)
    with pytest.raises(MovesPaused, match="space"):
        season.rename()
    monkeypatch.undo()
    assert season.untouched()


def test_failed_rename_clears_only_its_own_empty_file(season, monkeypatch):
    def fail(a, b):
        b = Path(b)
        b.unlink()
        b.write_bytes(OLD)  # another program took the name
        raise OSError(errno.EIO, "gone")
    monkeypatch.setattr(mover.os, "replace", fail)
    with pytest.raises(MovesPaused):
        season.rename()
    assert season.end.read_bytes() == OLD and season.start.read_bytes() == VIDEO


def test_rename_makes_nothing_when_the_show_folder_is_gone(season, monkeypatch):
    real = mover._check

    def check(*args):
        real(*args)
        season.root.rename(season.root.with_name("unplugged"))  # just after the file was looked at
    monkeypatch.setattr(mover, "_check", check)
    with pytest.raises(MovesPaused):
        season.rename()
    assert not season.root.exists()
