"""One episode split over two files."""

import pytest

from helpers import another, talk, talk_words, to_srt
from mediasleuth.matching import HALF_BY_NAME, match_with_downloads, solve
from mediasleuth.models import Episode, FileClues

WHOLE = 1600  # words


def season(runtime=48):
    return [Episode(8, n, f"Title {n}", "", runtime if n == 18 else 22) for n in range(16, 19)]


def piece(first, last, minutes=22.0, seed=18):
    return FileClues(minutes * 60, to_srt(talk_words(seed, WHOLE)[first:last]), None)


def whole(seed=18):
    """Two separate transcripts of the whole episode."""
    said = talk_words(seed, WHOLE)
    return [to_srt(said), to_srt([f"other{n}" if n % 25 == 0 else word for n, word in enumerate(said)])]


def answers(files, known, runtime=48):
    return {r.file_key: r for r in solve(files, season(runtime), {"S08E18": known})}


FIRST, SECOND = piece(0, 800), piece(800, WHOLE)


@pytest.mark.parametrize("a, b", [(FIRST, SECOND), (SECOND, FIRST)])
def test_halves_are_ordered_by_what_is_said(a, b):
    found = answers({"S08E18.mkv": a, "S08E19.mkv": b}, whole())
    assert [r.part for r in found.values()] == ([1, 2] if a is FIRST else [2, 1])
    for name, r in found.items():
        assert r.episode.code == "S08E18" and r.likely and not r.strong
        assert f"part {r.part} of 2" in r.reason and HALF_BY_NAME not in r.reason and name not in r.reason


def test_file_names_decide_the_order_when_the_subtitles_cant():
    halves = [to_srt(talk_words(18, WHOLE)[:800]), to_srt(talk_words(18, WHOLE)[800:])]
    found = answers({"disc/t10.mkv": SECOND, "disc/t9.mkv": FIRST}, halves)
    assert {key: r.part for key, r in found.items()} == {"disc/t9.mkv": 1, "disc/t10.mkv": 2}
    assert all(HALF_BY_NAME in r.reason for r in found.values())


@pytest.mark.parametrize("files, runtime", [
    ({"a": FIRST, "b": FIRST}, 48),  # copies
    ({"a": FIRST, "b": SECOND}, 22),  # both as long as the episode
    ({"a": FIRST, "b": SECOND}, None),
    ({"a": piece(0, 800, 40), "b": SECOND}, 48),
    ({"a": piece(0, 800, 5), "b": SECOND}, 48),
    ({"a": piece(0, 530, 16), "b": piece(530, 1060, 16), "c": piece(1060, WHOLE, 16)}, 48),
])
def test_other_files_of_one_episode_are_not_halves(files, runtime):
    assert not any(r.part for r in answers(files, whole(), runtime).values())


def test_one_half_alone_is_not_a_part():
    assert answers({"a": FIRST}, whole())["a"].part is None


def test_a_file_with_two_episodes_is_not_a_part():
    both = FileClues(44 * 60, to_srt(talk_words(16, 800) + talk_words(17, 800)), None)
    found = solve({"a": both}, season(), {"S08E16": [talk(16), another(16)], "S08E17": [talk(17), another(17)]})
    assert found[0].part is None


def test_nothing_more_is_downloaded_for_halves():
    asked = []
    outcome = match_with_downloads({"a": FIRST, "b": SECOND}, season(), {"S08E18": whole()[:1]},
                                   lambda e: asked.append(e.code), confirm=lambda e, copy: asked.append(e.code))
    assert [r.part for r in outcome.results] == [1, 2] and asked == []


def test_an_unsure_file_doesnt_get_the_split_episode_as_a_guess():
    files = {"a": FIRST, "b": SECOND, "c": FileClues(22 * 60, talk(99), None)}
    [c] = [r for r in solve(files, season(), {"S08E18": whole()}) if r.file_key == "c"]
    assert c.episode is None or c.episode.code != "S08E18"
