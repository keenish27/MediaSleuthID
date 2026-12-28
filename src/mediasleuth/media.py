"""Read a video's length and English subtitle text with ffprobe and ffmpeg.

The video is only ever an input. Subtitle text goes to a temporary folder.
"""

import json
import subprocess
import tempfile
from pathlib import Path

from .models import FileClues

TEXT_CODECS = {"subrip", "ass", "ssa", "mov_text", "webvtt"}
UNREADABLE = "Couldn't read this file"
DAMAGED = "This file may be damaged. Some of its subtitles couldn't be read"
NO_SUBTITLES = "No English text subtitles"
_LOW_PRIORITY = ["nice", "-n", "10"]


def read_clues(path: Path) -> FileClues:
    """Never raises for a bad file; `problem` says what went wrong."""
    try:
        info = _probe(path)
        duration = _duration(info)
        tracks = _english_tracks(info.get("streams", []))
        if not tracks:
            return FileClues(duration, "", NO_SUBTITLES)
        dialogue, damaged = _extract_longest(path, tracks)
        path.stat()  # a drive that dropped part-way leaves partial text behind
    except (OSError, ValueError, subprocess.SubprocessError):
        return FileClues(None, "", UNREADABLE)
    if not dialogue.strip():
        return FileClues(duration, "", NO_SUBTITLES)
    return FileClues(duration, dialogue, DAMAGED if damaged else None)


def audio_track(path: Path) -> int | None:
    """The best English audio track's number. Raises if the file can't be read."""
    return pick_audio(_probe(path).get("streams", []))


def pick_audio(streams: list[dict]) -> int | None:
    english, untagged = [], []
    for stream in streams:
        if stream.get("codec_type") != "audio":
            continue
        tags = stream.get("tags", {})
        commentary = ("comment" in tags.get("title", "").lower()
                      or bool(stream.get("disposition", {}).get("comment")))
        language = tags.get("language", "und").lower()
        if language in ("eng", "en"):
            english.append((commentary, stream["index"]))
        elif language in ("und", ""):
            untagged.append((commentary, stream["index"]))
    return min(english or untagged, default=(None, None))[1]


def read_duration(path: Path) -> float | None:
    """The video's length in seconds, or None if it can't be read."""
    try:
        return _duration(_probe(path))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def read_frame(path: Path, at_s: float) -> bytes:
    """One small JPEG picture from the video. Raises OSError if there is none."""
    try:
        picture = subprocess.run(
            [*_LOW_PRIORITY, "ffmpeg", "-nostdin", "-v", "error", "-ss", f"{at_s:.2f}", "-i", str(path),
             "-map", "0:V:0", "-frames:v", "1", "-vf", "scale='min(640,iw)':-2", "-f", "image2pipe",
             "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=True).stdout
    except subprocess.SubprocessError:
        raise OSError("ffmpeg couldn't read a picture") from None
    if not picture:
        raise OSError("There is no picture at that time")
    return picture


def _probe(path: Path) -> dict:
    done = subprocess.run(
        [*_LOW_PRIORITY, "ffprobe", "-v", "error", "-show_format", "-show_streams",
         "-of", "json", str(path)],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=True)
    return json.loads(done.stdout)


def _duration(info: dict) -> float | None:
    value = info.get("format", {}).get("duration")
    return float(value) if value is not None else None


def _english_tracks(streams: list[dict]) -> list[int]:
    english, untagged = [], []
    for stream in streams:
        if stream.get("codec_type") != "subtitle" or stream.get("codec_name") not in TEXT_CODECS:
            continue
        language = stream.get("tags", {}).get("language", "und").lower()
        if language in ("eng", "en"):
            english.append(stream["index"])
        elif language in ("und", ""):
            untagged.append(stream["index"])
    return english or untagged


def _extract_longest(path: Path, tracks: list[int]) -> tuple[str, bool]:
    """The longest track, and whether ffmpeg met errors in the file.

    One pass covers every track, since each pass reads the whole video.
    """
    with tempfile.TemporaryDirectory(prefix="mediasleuth-") as folder:
        outputs = [Path(folder, f"{index}.srt") for index in tracks]
        command = [*_LOW_PRIORITY, "ffmpeg", "-nostdin", "-v", "error", "-i", str(path)]
        for index, output in zip(tracks, outputs):
            command += ["-map", f"0:{index}", "-f", "srt", str(output)]
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=30 * 60, check=True)
        texts = [output.read_text(encoding="utf-8", errors="replace") for output in outputs]
    return max(texts, key=lambda text: len(text.split())), bool(done.stderr.strip())
