"""Slow reading, run as a separate process so its memory is freed afterwards.

    python -m mediasleuth.worker screen VIDEO [usual]
    python -m mediasleuth.worker speech VIDEO MODEL_FOLDER TRACK

Prints JSON. Loads the heavy libraries only here, never in the web app.
"""

import json
import logging
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

from .screen import credits_begun

FRAME_EVERY_S = 2
READ_FIRST_S = 300
READ_AT_MOST_S = 600  # if the writer's and the director's credit weren't both shown by then
AFTER_CREDITS_S = 10  # a name can appear a moment after "Directed by"
LISTEN_FIRST_S = 2 * 3600
THREADS = 2  # and as many cores
_WIDEST = 1280
_BLANK = 4      # brightness spread below which a frame is blank
_CHANGED = 12   # brightness change that makes a frame worth reading
_LIMIT = Path("/sys/fs/cgroup/cpu.stat")  # what a container's processor limit did
_PROCESSOR = Path("/proc/cpuinfo")


def _size(path: str) -> tuple[int, int]:
    done = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
         "stream=width,height", "-of", "json", path],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=True)
    stream = json.loads(done.stdout)["streams"][0]
    width, height = stream["width"], stream["height"]
    if width > _WIDEST:
        width, height = _WIDEST, height * _WIDEST // width
    return width // 2 * 2, height // 2 * 2


def is_intel(about: Path = _PROCESSOR) -> bool:
    try:
        return any(line.split() == ["vendor_id", ":", "GenuineIntel"] for line in about.read_text().splitlines())
    except (OSError, ValueError):
        return False


class _IntelSession:
    """A loaded model that Intel's own engine runs, many times faster on some of its processors. The text is the same.

    After an error the usual engine takes over. It is loaded anyway, since it knows what the model needs."""

    def __init__(self, usual, path: str):
        import openvino

        self._usual = usual
        self._model = openvino.Core().compile_model(
            path, "CPU", {"INFERENCE_NUM_THREADS": THREADS, "PERFORMANCE_HINT": "LATENCY"})

    @property
    def used(self) -> bool:
        return self._model is not None

    def run(self, names, given: dict) -> list:
        import numpy as np

        if self._model is not None:
            try:
                return [np.array(self._model(list(given.values()))[0])]  # a copy, since the next one goes in its place
            except Exception:  # whatever it is, the other engine can do it
                self._model = None
        return self._usual.run(names, given)

    def __getattr__(self, name: str):
        return getattr(self._usual, name)


def text_reader(intel: bool):
    """What reads text in a picture, with Intel's engine if asked for and there."""
    from rapidocr import RapidOCR
    from rapidocr.inference_engine.onnxruntime import main as engine

    make = engine.InferenceSession

    def session(path, sess_options, **settings):
        # by default waiting threads keep the processor busy, which under a limit takes time from the work itself
        sess_options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        usual = make(path, sess_options=sess_options, **settings)
        if intel:
            try:
                return _IntelSession(usual, path)
            except Exception:  # not in this package, or not for this processor
                pass
        return usual

    engine.InferenceSession = session  # for good: the models are only loaded at the first picture
    return RapidOCR(params={
        "EngineConfig.onnxruntime.intra_op_num_threads": THREADS,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Global.use_cls": False, "Det.limit_type": "max", "Det.limit_side_len": 480})


def engine_used(read) -> str:
    """Which engine finds the text in this reader. That is most of the work."""
    if read.text_det is None or read.text_det.session is None:
        return "no engine needed"  # every frame was blank
    session = read.text_det.session.session
    return "Intel engine" if isinstance(session, _IntelSession) and session.used else "usual engine"


def held_back(limit: Path = _LIMIT) -> float:
    """Seconds this container has been stopped by its processor limit."""
    try:
        lines = dict(line.split() for line in limit.read_text(encoding="ascii").splitlines())
        return int(lines.get("throttled_usec", 0)) / 1e6
    except (OSError, ValueError):
        return 0.0


def _processor(who: int) -> float:
    used = resource.getrusage(who)
    return used.ru_utime + used.ru_stime


def read_screen(path: str, intel: bool) -> tuple[list[tuple[str, float]], str]:
    """The text with its time in the video, and where the time went."""
    import cv2
    import numpy as np

    held = held_back()
    logging.disable(logging.CRITICAL)
    cv2.setNumThreads(1)
    read = text_reader(intel)
    width, height = _size(path)
    frame_bytes = width * height * 3
    command = ["ffmpeg", "-nostdin", "-v", "error", "-threads", str(THREADS), "-i", path,
               "-map", "0:V:0", "-t", str(READ_AT_MOST_S),
               "-vf", f"fps=1/{FRAME_EVERY_S},scale={width}:{height}",
               "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    lines, last, number = [], None, 0
    credited: dict[str, float] = {}
    looked, reading, began = 0, 0.0, time.monotonic()
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as video:
        while len(data := video.stdout.read(frame_bytes)) == frame_bytes:
            at_s = float(number * FRAME_EVERY_S)
            if at_s >= READ_FIRST_S and len(credited) == 2 and at_s >= max(credited.values()) + AFTER_CREDITS_S:
                video.terminate()
                break
            frame = np.frombuffer(data, np.uint8).reshape(height, width, 3)
            small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (96, 64),
                               interpolation=cv2.INTER_AREA).astype(int)
            changed = last is None or abs(small - last).max() >= _CHANGED
            if small.std() >= _BLANK and changed:
                last = small
                started = time.monotonic()
                found = read(frame)
                reading += time.monotonic() - started
                looked += 1
                if found.txts:
                    rows = sorted(zip(found.boxes, found.txts), key=lambda x: x[0][:, 1].mean())
                    lines += [(text, at_s) for _, text in rows]
                    for role in {role for _, text in rows for role in credits_begun(text)}:
                        credited.setdefault(role, at_s)
            number += 1
    if not number:
        raise RuntimeError("no frames")
    waited = time.monotonic() - began - reading
    work = (f"{looked} {'frame' if looked == 1 else 'frames'} of the first "
            f"{number * FRAME_EVERY_S / 60:.1f} minutes read in {reading:.1f}, waited {waited:.1f} for the video, "
            f"processor {_processor(resource.RUSAGE_SELF):.1f} and {_processor(resource.RUSAGE_CHILDREN):.1f}, {engine_used(read)}")
    if held := held_back() - held:
        work += f", held back {held:.1f}"
    return lines, work


def read_speech(path: str, model_folder: str, track: str) -> list[tuple[float, float, str]]:
    import numpy as np
    from faster_whisper import WhisperModel

    command = ["ffmpeg", "-nostdin", "-v", "error", "-threads", str(THREADS), "-i", path,
               "-map", f"0:{track}", "-t", str(LISTEN_FIRST_S), "-ac", "1", "-ar", "16000",
               "-f", "s16le", "-"]
    sound = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, check=True).stdout
    samples = np.frombuffer(sound, np.int16).astype(np.float32) / 32768
    model = WhisperModel(model_folder, device="cpu", compute_type="int8", cpu_threads=THREADS,
                         local_files_only=True)
    segments, _ = model.transcribe(samples, language="en", vad_filter=True,
                                   condition_on_previous_text=False)
    return [(s.start, s.end, s.text) for s in segments]


def keep_to_few_cores() -> None:
    """Leave the other cores to the app's pages and to other apps. What this starts, such as ffmpeg, keeps to them too."""
    try:
        os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[-THREADS:])
    except (AttributeError, OSError):  # macOS can't, and a server may not allow it
        pass


def main(arguments: list[str]) -> None:
    keep_to_few_cores()
    match arguments:
        case ["screen", path]:
            print(json.dumps(read_screen(path, is_intel())))
        case ["screen", path, "usual"]:
            print(json.dumps(read_screen(path, False)))
        case ["speech", path, model_folder, track]:
            print(json.dumps(read_speech(path, model_folder, track)))
        case _:
            raise SystemExit("usage: python -m mediasleuth.worker screen|speech VIDEO ...")


if __name__ == "__main__":
    main(sys.argv[1:])
