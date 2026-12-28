"""Slow reading, run as a separate process so its memory is freed afterwards.

    python -m mediasleuth.worker screen VIDEO
    python -m mediasleuth.worker speech VIDEO MODEL_FOLDER TRACK

Prints JSON. Loads the heavy libraries only here, never in the web app.
"""

import json
import logging
import subprocess
import sys

FRAME_EVERY_S = 2
READ_FIRST_S = 300
LISTEN_FIRST_S = 2 * 3600
THREADS = 2
_WIDEST = 1280
_BLANK = 4      # brightness spread below which a frame is blank
_CHANGED = 12   # brightness change that makes a frame worth reading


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


def read_screen(path: str) -> list[tuple[str, float]]:
    import cv2
    import numpy as np
    from rapidocr import RapidOCR

    logging.disable(logging.CRITICAL)
    cv2.setNumThreads(1)
    read = RapidOCR(params={
        "EngineConfig.onnxruntime.intra_op_num_threads": THREADS,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Global.use_cls": False, "Det.limit_type": "max", "Det.limit_side_len": 480})
    width, height = _size(path)
    frame_bytes = width * height * 3
    command = ["ffmpeg", "-nostdin", "-v", "error", "-threads", str(THREADS), "-i", path,
               "-map", "0:V:0", "-t", str(READ_FIRST_S),
               "-vf", f"fps=1/{FRAME_EVERY_S},scale={width}:{height}",
               "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    lines, last, number = [], None, 0
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as video:
        while len(data := video.stdout.read(frame_bytes)) == frame_bytes:
            frame = np.frombuffer(data, np.uint8).reshape(height, width, 3)
            small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (96, 64),
                               interpolation=cv2.INTER_AREA).astype(int)
            changed = last is None or abs(small - last).max() >= _CHANGED
            if small.std() >= _BLANK and changed:
                last = small
                found = read(frame)
                if found.txts:
                    rows = sorted(zip(found.boxes, found.txts), key=lambda x: x[0][:, 1].mean())
                    lines += [(text, float(number * FRAME_EVERY_S)) for _, text in rows]
            number += 1
    if not number:
        raise RuntimeError("no frames")
    return lines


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


def main(arguments: list[str]) -> None:
    match arguments:
        case ["screen", path]:
            print(json.dumps(read_screen(path)))
        case ["speech", path, model_folder, track]:
            print(json.dumps(read_speech(path, model_folder, track)))
        case _:
            raise SystemExit("usage: python -m mediasleuth.worker screen|speech VIDEO ...")


if __name__ == "__main__":
    main(sys.argv[1:])
