import subprocess

import cv2
import numpy as np
import pytest

from mediasleuth import picture
from mediasleuth.picture import ReadingFailed, read_screen


def make(tmp_path, *shown, seconds=10):
    """A plain video; each of shown is (text, from, to)."""
    path, inputs, chain = tmp_path / "v.mkv", [], "[0:v]null[v0]"
    for n, (text, start, end) in enumerate(shown):
        image = np.full((240, 640, 3), 40, np.uint8)
        cv2.putText(image, text, (20, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
        cv2.imwrite(str(tmp_path / f"{n}.png"), image)
        inputs += ["-i", str(tmp_path / f"{n}.png")]
        chain += f";[v{n}][{n + 1}:v]overlay=enable='between(t,{start},{end})'[v{n + 1}]"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    f"color=c=black:s=640x240:r=5:d={seconds}", *inputs, "-filter_complex", chain,
                    "-map", f"[v{len(shown)}]", "-c:v", "mpeg4", "-q:v", "2", str(path)], check=True)
    return path


def test_reads_text_with_its_time(tmp_path):
    lines = read_screen(make(tmp_path, ("IT RUNS DEEPER", 3, 8)))
    found = [line for line in lines if line.text.replace(" ", "").upper() == "ITRUNSDEEPER"]
    assert found and all(3 <= line.at_s <= 8 for line in found)


def test_blank_video_gives_nothing(tmp_path):
    assert read_screen(make(tmp_path)) == ()


def test_unreadable_file_is_a_plain_reason(tmp_path):
    (tmp_path / "x.mkv").write_bytes(b"junk" * 30)
    with pytest.raises(ReadingFailed, match="Couldn't read the picture"):
        read_screen(tmp_path / "x.mkv")


def test_worker_crash_is_a_plain_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(picture, "WORKER", ["false"])
    with pytest.raises(ReadingFailed, match="Couldn't read the picture"):
        read_screen(tmp_path / "x.mkv")
