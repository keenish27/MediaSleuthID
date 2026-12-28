import pytest

from mediasleuth import scan
from mediasleuth.scan import InputUnavailable, find_growing, scan_input


def test_scan_finds_videos_by_folder(tmp_path):
    for name in ("S4D1/D1_t00.mkv", "S4D2/D1_t00.mkv", "loose.MP4",
                 "S4D1/notes.txt", "S4D1/._D1_t00.mkv"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"x")
    files = scan_input(tmp_path)
    assert [(f.folder, f.path.name) for f in files] == [
        ("", "loose.MP4"), ("S4D1", "D1_t00.mkv"), ("S4D2", "D1_t00.mkv")]


def test_missing_input_is_not_empty(tmp_path):
    with pytest.raises(InputUnavailable):
        scan_input(tmp_path / "gone")


def test_find_growing_reports_only_changed_file(tmp_path, monkeypatch):
    a, b = tmp_path / "a.mkv", tmp_path / "b.mkv"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    files = scan_input(tmp_path)

    def copy_continues(_seconds):
        with a.open("ab") as handle:
            handle.write(b"more")

    monkeypatch.setattr(scan.time, "sleep", copy_continues)
    assert find_growing(files, wait_s=0) == {str(a)}


def test_find_growing_reports_vanished_file(tmp_path):
    a = tmp_path / "a.mkv"
    a.write_bytes(b"x")
    files = scan_input(tmp_path)
    a.unlink()
    assert find_growing(files, wait_s=0) == {str(a)}


def test_unreadable_folder_is_reported(tmp_path):
    for folder in ("open", "locked"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "a.mkv").write_bytes(b"x")
    (tmp_path / "locked").chmod(0)
    unreadable = []
    try:
        files = scan_input(tmp_path, unreadable)
    finally:
        (tmp_path / "locked").chmod(0o700)
    assert [f.folder for f in files] == ["open"] and unreadable == ["locked"]
