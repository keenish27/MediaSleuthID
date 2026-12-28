import json
import subprocess
import sys

import pytest

from mediasleuth import speech
from mediasleuth.matching import last_cue_seconds, words
from mediasleuth.media import pick_audio
from mediasleuth.picture import ReadingFailed
from mediasleuth.speech import read_speech, to_srt


def audio(index, language=None, title="", **disposition):
    tags = {key: value for key, value in (("language", language), ("title", title)) if value}
    return {"index": index, "codec_type": "audio", "tags": tags, "disposition": disposition}


def test_english_audio_preferred_over_first_track():
    streams = [{"index": 0, "codec_type": "video"}, audio(1, "fre"), audio(2, "eng")]
    assert pick_audio(streams) == 2


@pytest.mark.parametrize("extra", [audio(1, "eng", "Director's Commentary"),
                                   audio(1, "eng", comment=1)])
def test_commentary_is_not_preferred(extra):
    assert pick_audio([extra, audio(2, "eng")]) == 2
    assert pick_audio([extra]) == 1


def test_untagged_audio_is_used():
    assert pick_audio([audio(1, "spa"), audio(2, "und")]) == 2
    assert pick_audio([audio(1)]) == 1


def test_only_foreign_or_no_audio():
    assert pick_audio([audio(1, "spa")]) is None
    assert pick_audio([{"index": 0, "codec_type": "video"}]) is None


# --- text

def test_segments_become_srt():
    srt = to_srt([(1.0, 2.5, " Hello there."), (3661.25, 3662.5, "It's late")])
    assert words(srt) == ["hello", "there", "its", "late"]
    assert last_cue_seconds(srt) == 3662.5


def test_repeated_lines_are_dropped():
    segments = [(n, n + 1, " Thank you.") for n in range(9)] + [(20, 21, "Goodbye")]
    assert words(to_srt(segments)) == ["thank", "you", "goodbye"]


def test_a_line_said_twice_is_kept():
    assert words(to_srt([(0, 1, "No."), (1, 2, "No."), (2, 3, "Yes")])) == ["no", "no", "yes"]


# --- reading a file

@pytest.fixture
def make_audio(tmp_path):
    def build(language="eng"):
        path = tmp_path / "v.mkv"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "sine=duration=2", "-metadata:s:a:0", f"language={language}",
                        "-c:a", "aac", str(path)], check=True)
        return path
    return build


@pytest.fixture
def model(tmp_path):
    folder = tmp_path / "model"
    folder.mkdir()
    (folder / "model.bin").write_bytes(b"fake")
    return folder


def answer(monkeypatch, segments):
    """A stand-in worker that checks it was given a video, a model and a track."""
    code = ("import sys, json; assert sys.argv[1] == 'speech' and len(sys.argv) == 5; "
            f"print({json.dumps(segments)!r})")
    monkeypatch.setattr(speech.picture, "WORKER", [sys.executable, "-c", code])


def test_speech_is_returned_as_srt(make_audio, model, monkeypatch):
    answer(monkeypatch, [[n, n + 1, f"word{n} and another{n} thing{n}"] for n in range(30)])
    srt = read_speech(make_audio(), model)
    assert len(words(srt)) == 120 and last_cue_seconds(srt) == 30


def test_a_few_words_count_as_no_speech(make_audio, model, monkeypatch):
    answer(monkeypatch, [[0, 1, "Thank you."]])
    assert read_speech(make_audio(), model) == ""


def test_only_foreign_audio(make_audio, model):
    with pytest.raises(ReadingFailed, match="No English audio"):
        read_speech(make_audio("spa"), model)


def test_missing_model_says_so(make_audio, tmp_path):
    with pytest.raises(ReadingFailed, match="The speech model isn't installed"):
        read_speech(make_audio(), tmp_path / "none")


def test_worker_crash_is_a_reason(make_audio, model, monkeypatch):
    monkeypatch.setattr(speech.picture, "WORKER", ["false"])
    with pytest.raises(ReadingFailed, match="Couldn't read the speech"):
        read_speech(make_audio(), model)


def test_unreadable_file_is_a_reason(tmp_path, model):
    (tmp_path / "x.mkv").write_bytes(b"junk")
    with pytest.raises(ReadingFailed, match="Couldn't read the speech"):
        read_speech(tmp_path / "x.mkv", model)
