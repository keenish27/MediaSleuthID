import csv

import pytest

from helpers import another, talk
from mediasleuth import scorecard
from mediasleuth.models import (Credit, Episode, FileClues, MatchResult, ScreenLine)
from mediasleuth.scorecard import NotReady, make_key, read, run, score
from mediasleuth.store import Store

FOLDER = "SHOW_S1D1"
LETTERS = "abcdef"


def episode(season, n):
    """Every episode has its own credits, except that E05 and E06 share theirs."""
    who = 5 if n == 6 else n
    name = f"{'Quill' if season == 1 else 'Marsh'}{LETTERS[who - 1] * 5}"
    return Episode(season, n, f"Tale {season} of {n}", "", None,
                   (Credit(f"Dee {name}", "director"), Credit(f"Wyn {name}", "writer")))


def shown(season, n):
    director, writer = (c.name for c in episode(season, n).credits)
    return tuple(ScreenLine(t, 2.0) for t in ("directed by", director, "written by", writer))


class FakeTmdb:
    def search_show(self, query):
        return [{"id": 7, "name": "Show", "year": None}]

    def seasons(self, tmdb_id):
        return [{"number": n, "episodes": 6, "name": ""} for n in (1, 2)]

    def episodes(self, tmdb_id, season):
        return [episode(season, n) for n in range(1, 7)]


class Bench:
    def __init__(self, tmp_path):
        self.input = tmp_path / "Input"
        (self.input / FOLDER).mkdir(parents=True)
        self.store = Store(tmp_path / "app.db")
        self.store.set_setting("input_dir", str(self.input))
        self.key = tmp_path / "answer-key.csv"
        self.args = (self.store, FakeTmdb(), self.key, FOLDER)
        self.clues, self.heard = {}, []

    def add(self, name, screen=(), dialogue="", spoken=None):
        path = self.input / FOLDER / name
        path.write_bytes(b"video")
        self.clues[name] = FileClues(1500.0, dialogue, None, screen, spoken)

    def read(self, **options):
        def speech(path):
            self.heard.append(path.name)
            return self.clues[path.name].spoken or ""
        read(*self.args, lambda p: FileClues(1500.0, self.clues[p.name].dialogue, None),
             lambda p: self.clues[p.name].screen, speech, log=lambda text: None, **options)

    def answers(self):
        with self.key.open(newline="") as file:
            return {row["file"].split("/")[-1]: row for row in csv.DictReader(file)}

    def answer(self, name, code, status="confirmed"):
        rows = self.answers()
        rows[name] |= {"answer": code, "status": status}
        with self.key.open("w", newline="") as file:
            writer = csv.DictWriter(file, scorecard.COLUMNS)
            writer.writeheader()
            writer.writerows(rows.values())


@pytest.fixture
def bench(tmp_path):
    return Bench(tmp_path)


def test_score_counts_each_kind():
    e1, e2 = episode(1, 1), episode(1, 2)

    def result(key, found, strong=False, likely=False):
        return MatchResult(key, found, strong, 0, None, 0, "", likely)
    results = [result("a", e1, strong=True), result("b", e1, strong=True), result("c", e1, likely=True),
               result("d", e1, likely=True), result("e", e1), result("f", e2), result("g", None)]
    key = {"a": "S01E01", "b": "S01E02", "c": "S01E01", "d": "S01E02", "e": "S01E01",
           "f": "S01E01", "g": "S01E01"}
    assert score(results, key) == {"strong_right": 1, "strong_wrong": 1, "likely_right": 1,
                                   "likely_wrong": 1, "unsure_guess_right": 1, "unsure_other": 2}


def test_key_confirms_only_name_and_unique_credits_together(bench):
    bench.add("Show S01E01.mkv", shown(1, 1))
    bench.add("Show S01E05.mkv", shown(1, 5))  # credits shared with E06
    bench.add("Show S01E03.mkv")               # no credits read
    bench.read()
    make_key(*bench.args)
    answers = bench.answers()
    assert (answers["Show S01E01.mkv"]["answer"], answers["Show S01E01.mkv"]["status"]) == (
        "S01E01", "confirmed")
    for name in ("Show S01E05.mkv", "Show S01E03.mkv"):
        assert answers[name]["answer"] == answers[name]["status"] == ""


def test_key_does_not_trust_file_name(bench):
    bench.add("Show S01E02.mkv", shown(1, 4))
    bench.read()
    make_key(*bench.args)
    row = bench.answers()["Show S01E02.mkv"]
    assert row["answer"] == row["status"] == "" and "S01E04" in row["evidence"]


def test_key_keeps_answers_already_given(bench):
    bench.add("a.mkv", shown(1, 1))
    bench.read()
    make_key(*bench.args)
    bench.answer("a.mkv", "S01E01")
    bench.add("b.mkv", shown(1, 2))
    bench.read()
    make_key(*bench.args)
    assert bench.answers()["a.mkv"]["answer"] == "S01E01" and "b.mkv" in bench.answers()


def test_run_refuses_unconfirmed_key(bench):
    bench.add("a.mkv", shown(1, 1))
    bench.read()
    with pytest.raises(NotReady, match="answer key"):
        run(*bench.args)
    make_key(*bench.args)
    with pytest.raises(NotReady, match="a.mkv"):
        run(*bench.args)


def test_unsettled_files_are_left_out_and_listed(bench):
    bench.add("a.mkv", shown(1, 1))
    bench.add("b.mkv", shown(1, 2))
    bench.read()
    make_key(*bench.args)
    bench.answer("a.mkv", "S01E01")
    bench.answer("b.mkv", "", "unsettled")
    report = run(*bench.args)
    assert report.free["strong_right"] == 1 and sum(report.free.values()) == 1
    assert [name.split("/")[-1] for name in report.left_out] == ["b.mkv"]


def save_both(bench, n):
    for version, release in ((talk, "r"), (another, "s")):
        bench.store.save_reference(7, f"S01E{n:02d}", version(n), f"{release} Tale 1 of {n}")


def ready(bench, name, code):
    make_key(*bench.args)
    bench.answer(name, code)


def test_ignore_subtitles_uses_speech_only(bench):
    bench.add("a.mkv", dialogue=talk(1), spoken=talk(3))
    bench.read()
    assert bench.heard == []
    bench.read(ignore_subtitles=True)
    assert bench.heard == ["a.mkv"]
    ready(bench, "a.mkv", "S01E03")
    for n in range(1, 7):
        save_both(bench, n)
    assert run(*bench.args, ignore_subtitles=True).downloads["strong_right"] == 1
    assert run(*bench.args).downloads["strong_wrong"] == 1  # its subtitles say E01
    [file] = [f for f in scorecard.scan_input(bench.input)]
    assert bench.store.get_clues(file).dialogue == talk(1)  # nothing saved was lost


def test_run_refuses_missing_reading(bench):
    bench.add("a.mkv", dialogue=talk(1))
    bench.read()
    ready(bench, "a.mkv", "S01E01")
    run(*bench.args)
    with pytest.raises(NotReady, match="a.mkv.*speech"):
        run(*bench.args, ignore_subtitles=True)


def test_free_result_ignores_saved_subtitles(bench):
    bench.add("a.mkv", dialogue=talk(1))
    bench.read()
    ready(bench, "a.mkv", "S01E01")
    save_both(bench, 1)
    for n in range(2, 7):
        save_both(bench, n)
    report = run(*bench.args)
    assert report.free["strong_right"] == 0 and report.downloads["strong_right"] == 1
    assert report.downloaded[0] == "S01E01"


def test_downloads_not_saved_yet_are_named(bench):
    bench.add("a.mkv", dialogue=talk(1))
    bench.read()
    ready(bench, "a.mkv", "S01E01")
    report = run(*bench.args)
    assert report.downloads is None and report.not_saved.startswith("S01E")


def test_seasons_can_be_widened(bench):
    bench.add("a.mkv", shown(2, 4))
    bench.read()
    ready(bench, "a.mkv", "S02E04")
    assert run(*bench.args).free["strong_right"] == 0
    assert run(*bench.args, seasons=(1, 2)).free["strong_right"] == 1


def test_other_folders_are_left_alone(bench):
    bench.add("a.mkv", shown(1, 1))
    other = bench.input / "SHOW_S2D1"
    other.mkdir()
    (other / "z.mkv").write_bytes(b"video")
    bench.read()
    make_key(*bench.args)
    assert list(bench.answers()) == ["a.mkv"]
    with pytest.raises(NotReady, match="NOWHERE"):
        make_key(*bench.args[:3], "NOWHERE")


def test_scores_what_the_app_says_with_everything_saved(bench):
    """A first run may stop early; a later one starts with every saved version."""
    bench.add("a.mkv", dialogue=talk(1))
    bench.read()
    ready(bench, "a.mkv", "S01E01")
    save_both(bench, 1)
    for version, release in ((talk, "r"), (another, "s")):
        bench.store.save_reference(7, "S01E02", version(1), release)
    report = run(*bench.args)
    assert report.saved["strong_right"] == 0 and report.saved["strong_wrong"] == 0
    [(_, _, result)] = report.saved_results
    assert "too close" in result.reason
