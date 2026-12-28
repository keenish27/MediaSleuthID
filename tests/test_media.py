import subprocess

import pytest

from mediasleuth.media import read_clues

SRT = "1\n00:00:00,100 --> 00:00:01,500\n{}\n"


@pytest.fixture
def make_video(tmp_path):
    def build(*tracks):
        """Each track is (language or None, text)."""
        inputs, options = [], []
        for number, (language, text) in enumerate(tracks):
            srt = tmp_path / f"{number}.srt"
            srt.write_text(SRT.format(text), encoding="utf-8")
            inputs += ["-i", str(srt)]
            options += ["-map", f"{number + 1}:0"]
            if language:
                options += [f"-metadata:s:s:{number}", f"language={language}"]
        video = tmp_path / "video.mkv"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error",
             "-f", "lavfi", "-i", "testsrc=duration=2:size=64x64:rate=10",
             *inputs, "-map", "0:v", *options, "-c:v", "mpeg4", "-c:s", "srt", str(video)],
            check=True)
        return video
    return build


def test_reads_english_text_track(make_video):
    c = read_clues(make_video(("spa", "hola desde espana"), ("eng", "hello from english")))
    assert "hello from english" in c.dialogue and "hola" not in c.dialogue
    assert c.problem is None and 1.5 < c.duration_s < 2.6


def test_untagged_track_is_used(make_video):
    assert "hello" in read_clues(make_video((None, "hello"))).dialogue


def test_longest_english_track_is_kept(make_video):
    c = read_clues(make_video(("eng", "forced sign"), ("eng", "the full dialogue is here")))
    assert "full dialogue" in c.dialogue


def test_no_text_subtitles(make_video):
    c = read_clues(make_video())
    assert c.dialogue == "" and c.problem == "No English text subtitles"


def test_only_foreign_subtitles(make_video):
    c = read_clues(make_video(("spa", "hola")))
    assert c.dialogue == "" and c.problem == "No English text subtitles"


def test_broken_file(tmp_path):
    path = tmp_path / "x.mkv"
    path.write_bytes(b"junk" * 25)
    c = read_clues(path)
    assert c.duration_s is None and c.problem == "Couldn't read this file"


def test_missing_file(tmp_path):
    assert read_clues(tmp_path / "gone.mkv").problem == "Couldn't read this file"


def test_damaged_file_says_so(tmp_path):
    srt = tmp_path / "long.srt"
    srt.write_text("\n".join(
        f"{n}\n00:00:{n:02d},000 --> 00:00:{n:02d},900\nline number {n}\n" for n in range(1, 40)))
    whole, cut = tmp_path / "whole.mkv", tmp_path / "cut.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=duration=40:size=128x128:rate=10", "-i", str(srt),
                    "-c:v", "mpeg4", "-c:s", "srt", str(whole)], check=True)
    cut.write_bytes(whole.read_bytes()[:whole.stat().st_size // 3])
    assert read_clues(whole).problem is None
    c = read_clues(cut)
    assert "line number 1" in c.dialogue and "damaged" in c.problem
