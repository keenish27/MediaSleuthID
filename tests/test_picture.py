import re
import subprocess
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import onnxruntime
import pytest
from rapidocr.inference_engine.onnxruntime import main as ort

from mediasleuth import picture, worker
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
    found = read_screen(make(tmp_path))
    assert found == () and found.work.endswith("no engine needed")


def test_unreadable_file_is_a_plain_reason(tmp_path):
    (tmp_path / "x.mkv").write_bytes(b"junk" * 30)
    with pytest.raises(ReadingFailed, match="Couldn't read the picture"):
        read_screen(tmp_path / "x.mkv")


def test_worker_crash_is_a_plain_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(picture, "WORKER", ["false"])
    with pytest.raises(ReadingFailed, match="Couldn't read the picture"):
        read_screen(tmp_path / "x.mkv")


def test_says_where_the_time_went(tmp_path):
    found = read_screen(make(tmp_path, ("IT RUNS DEEPER", 3, 8)))
    assert re.fullmatch(r"\d+ frames? of the first 0\.2 minutes read in [\d.]+, waited [\d.]+ for the video, processor [\d.]+ and [\d.]+, "
                        r"(usual|Intel) engine"
                        r"(, held back [\d.]+)?", found.work)


WRITER, DIRECTOR = "Written by ANN HALE", "Directed by BO REED"
BOTH = "Written and Directed by"


@pytest.mark.parametrize("texts, read, not_read", [
    ([(WRITER, 14, 17), (DIRECTOR, 18, 21), ("MUCH LATER", 28, 34)], [WRITER, DIRECTOR], ["MUCH LATER"]),
    ([(WRITER, 1, 3), (DIRECTOR, 4, 6), ("MUCH LATER", 14, 20)], [WRITER, DIRECTOR], ["MUCH LATER"]),
    ([(WRITER, 1, 4), (DIRECTOR, 9, 13), ("JUST AFTER", 13, 15)], [WRITER, DIRECTOR, "JUST AFTER"], []),
    ([(BOTH, 12, 16), ("MUCH LATER", 25, 29)], [BOTH], ["MUCH LATER"]),
    ([(WRITER, 1, 4), ("MUCH LATER", 22, 28), ("TOO LATE", 32, 38)], [WRITER, "MUCH LATER"], ["TOO LATE"]),
], ids=["late credits", "early credits", "credits at the end of the first part", "one credit for both",
        "no director"])
def test_reads_on_until_the_credits_were_shown(tmp_path, monkeypatch, texts, read, not_read):
    monkeypatch.setattr(ort, "InferenceSession", ort.InferenceSession)  # the reader changes it
    monkeypatch.setattr(worker.logging, "disable", lambda level: None)
    monkeypatch.setattr(worker, "READ_FIRST_S", 10)
    monkeypatch.setattr(worker, "READ_AT_MOST_S", 30)
    monkeypatch.setattr(worker, "AFTER_CREDITS_S", 6)
    lines, _ = worker.read_screen(str(make(tmp_path, *texts, seconds=40)), False)
    found = {text.replace(" ", "").upper() for text, _ in lines}
    plain = [[text.replace(" ", "").upper() for text in some] for some in (read, not_read)]
    assert found.issuperset(plain[0]) and found.isdisjoint(plain[1])


def shown(text="IT RUNS DEEPER"):
    image = np.full((240, 640, 3), 40, np.uint8)
    cv2.putText(image, text, (20, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
    return image


@pytest.fixture
def reader(monkeypatch):
    """Makes a reader with its models loaded, and puts back what it changes in RapidOCR."""
    monkeypatch.setattr(ort, "InferenceSession", ort.InferenceSession)

    def make(intel):
        read = worker.text_reader(intel)
        assert read(shown()).txts  # the models are loaded only now
        return read
    return make


class FakeModel:
    """Stands in for Intel's engine, which isn't made for every computer: the usual one does the work."""
    def __init__(self, path, broken=False):
        self.session, self.broken, self.asked = onnxruntime.InferenceSession(path), broken, 0

    def __call__(self, given):
        self.asked += 1
        if self.broken:
            raise RuntimeError("out of order")
        return self.session.run(None, {self.session.get_inputs()[0].name: given[0]})


def fake_engine(monkeypatch, **how):
    made = []

    class Core:
        def compile_model(self, path, device, settings):
            assert device == "CPU" and settings["INFERENCE_NUM_THREADS"] == worker.THREADS
            made.append(FakeModel(path, **how))
            return made[-1]
    monkeypatch.setitem(sys.modules, "openvino", SimpleNamespace(Core=Core))
    return made


def test_threads_do_not_stay_busy_while_they_wait(reader):
    read = reader(False)
    for part in (read.text_det, read.text_rec):
        options = part.session.session.get_session_options()
        assert options.get_session_config_entry("session.intra_op.allow_spinning") == "0"
        assert options.intra_op_num_threads == worker.THREADS
    assert worker.engine_used(read) == "usual engine"


@pytest.mark.parametrize("maker, intel", [("GenuineIntel", True), ("AuthenticAMD", False)])
def test_only_intel_processors_use_intels_engine(tmp_path, maker, intel):
    about = tmp_path / "cpuinfo"
    about.write_text(f"processor\t: 0\nvendor_id\t: {maker}\nmodel name\t: One\n")
    assert worker.is_intel(about) is intel
    assert not worker.is_intel(tmp_path / "none")  # a Mac


def test_intels_engine_does_the_work(reader, monkeypatch):
    made = fake_engine(monkeypatch)
    read = reader(True)
    assert len(made) == 2 and all(model.asked for model in made)
    assert worker.engine_used(read) == "Intel engine"


def test_without_intels_engine_the_usual_one_reads(reader, monkeypatch):
    monkeypatch.setitem(sys.modules, "openvino", None)  # importing it fails
    assert worker.engine_used(reader(True)) == "usual engine"


def test_when_intels_engine_fails_the_usual_one_reads(reader, monkeypatch):
    made = fake_engine(monkeypatch, broken=True)
    read = reader(True)
    assert read(shown()).txts and [model.asked for model in made] == [1, 1]  # not tried again
    assert worker.engine_used(read) == "usual engine"


def test_when_intels_engine_crashes_the_file_is_read_again(tmp_path, monkeypatch):
    crash = tmp_path / "worker.sh"
    crash.write_text('if [ "$3" = usual ]; then echo \'[[["FOG", 2.0]], "read"]\'; else kill -SEGV $$; fi\n')
    monkeypatch.setattr(picture, "WORKER", ["sh", str(crash)])
    found = read_screen(tmp_path / "x.mkv")
    assert [line.text for line in found] == ["FOG"] and found.work == "read"


def test_both_engines_read_the_same(reader):
    pytest.importorskip("openvino", reason="Intel's engine is only in the package for Intel and AMD")
    usual, intel = reader(False), reader(True)
    assert (worker.engine_used(usual), worker.engine_used(intel)) == ("usual engine", "Intel engine")
    for text in ("IT RUNS DEEPER", "Written by Ada Moss", "Directed by Lee Finch", "Zero", "THE HARBOR LIGHT"):
        assert usual(shown(text)).txts == intel(shown(text)).txts


@pytest.mark.parametrize("free, kept", [({0, 1, 2, 3}, [2, 3]), ({1, 5, 7}, [5, 7]), ({0}, [0])])
def test_reading_keeps_to_two_cores(monkeypatch, free, kept):
    chosen = []
    monkeypatch.setattr(worker.os, "sched_getaffinity", lambda who: free, raising=False)
    monkeypatch.setattr(worker.os, "sched_setaffinity", lambda who, cores: chosen.append((who, cores)), raising=False)
    monkeypatch.setattr(worker, "read_screen", lambda path, intel: chosen.append(path) or ([], ""))
    worker.main(["screen", "v.mkv"])
    assert chosen == [(0, kept), "v.mkv"]


def test_reading_works_where_cores_cannot_be_chosen(monkeypatch):
    def refused(*_):
        raise PermissionError
    monkeypatch.setattr(worker.os, "sched_getaffinity", refused, raising=False)
    worker.keep_to_few_cores()
    monkeypatch.delattr(worker.os, "sched_getaffinity")
    worker.keep_to_few_cores()


def test_time_held_back_by_the_limit(tmp_path):
    stat = tmp_path / "cpu.stat"
    stat.write_text("usage_usec 9000000\nnr_throttled 4\nthrottled_usec 2500000\n")
    assert worker.held_back(stat) == 2.5
    assert worker.held_back(tmp_path / "none") == 0.0  # not in a container
