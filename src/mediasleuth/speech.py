"""Turn a video's English speech into text, in the same form as its subtitles."""

import subprocess
from itertools import groupby
from pathlib import Path

from . import picture
from .matching import words
from .media import audio_track
from .picture import ReadingFailed

FEWEST_WORDS = 50  # fewer than this is noise the model took for speech
MODEL = "tiny.en"  # the smallest one that recognised every practice episode
NO_MODEL = "The speech model isn't installed"
NO_ENGLISH = "No English audio"
_FAILED = "Couldn't read the speech"
_TIMEOUT_S = 6 * 3600


def read_speech(path: Path, model_folder: Path) -> str:
    """Speech as SRT text, or "" when there is hardly any. Raises ReadingFailed."""
    if not has_model(model_folder):
        raise ReadingFailed(NO_MODEL)
    try:
        track = audio_track(path)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ReadingFailed(_FAILED) from None
    if track is None:
        raise ReadingFailed(NO_ENGLISH)
    srt = to_srt(picture.ask_worker(_FAILED, "speech", str(path), str(model_folder), str(track),
                                    timeout=_TIMEOUT_S))
    return srt if len(words(srt)) >= FEWEST_WORDS else ""


def has_model(folder: Path) -> bool:
    return (folder / "model.bin").is_file()


def to_srt(segments: list[tuple[float, float, str]]) -> str:
    """The model repeats a line over silence or music, so long repeats are kept once."""
    kept = []
    for _, run in groupby(segments, key=lambda segment: segment[2].strip()):
        run = list(run)
        kept += run[:1] if len(run) > 2 else run
    return "\n".join(f"{number}\n{_time(start)} --> {_time(end)}\n{text.strip()}\n"
                     for number, (start, end, text) in enumerate(kept, 1))


def _time(seconds: float) -> str:
    thousandths = round(seconds * 1000)
    minutes, rest = divmod(thousandths, 60_000)
    return f"{minutes // 60:02d}:{minutes % 60:02d}:{rest // 1000:02d},{rest % 1000:03d}"
