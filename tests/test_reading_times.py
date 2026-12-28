"""How long each kind of reading takes, and what the bar makes of it."""

import pytest

from mediasleuth.media import DAMAGED, UNREADABLE
from mediasleuth.models import FileClues
from mediasleuth.reading_times import GUESS, note, weights
from mediasleuth.store import Store
from test_runner import world  # noqa: F401


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "app.db")


def took(store, **times):
    for kind, seconds in times.items():
        for one in seconds:
            note(store, kind, one)


def ratio(store, one, other):
    found = weights(store)
    return found[one] / found[other]


def test_a_first_match_uses_the_guess(store):
    assert weights(store) == GUESS and ratio(store, "screen", "subtitles") == 20 and ratio(store, "spoken", "subtitles") == 100


def test_a_few_readings_are_not_enough(store):
    took(store, subtitles=[9] * 4, screen=[9] * 4, spoken=[9] * 4)
    assert weights(store) == GUESS


def test_only_the_comparison_counts_and_not_the_speed_of_the_machine(store):
    took(store, subtitles=[10] * 5, screen=[200] * 5, spoken=[1000] * 5)  # all of it 20 times as slow
    assert ratio(store, "screen", "subtitles") == pytest.approx(20) and ratio(store, "spoken", "screen") == pytest.approx(5)


def test_later_matches_use_what_was_measured(store):
    took(store, subtitles=[4] * 5, screen=[200] * 5, spoken=[400] * 5)
    assert ratio(store, "screen", "subtitles") == pytest.approx(50) and ratio(store, "spoken", "screen") == pytest.approx(2)


def test_one_odd_file_changes_nothing(store):
    took(store, subtitles=[0.5] * 5, screen=[10, 10, 10, 10, 10, 9000], spoken=[50] * 5)
    assert ratio(store, "screen", "subtitles") == pytest.approx(20)


def test_what_was_not_measured_is_as_slow_as_the_rest_of_the_machine(store):
    took(store, subtitles=[2] * 5, screen=[200] * 5)
    assert ratio(store, "spoken", "screen") == pytest.approx(5) and ratio(store, "screen", "subtitles") == pytest.approx(100)


def test_subtitles_alone_say_nothing_about_the_rest(store):
    took(store, subtitles=[40] * 9)
    assert weights(store) == GUESS


def test_a_measurement_moves_only_so_far_from_the_guess(store):
    took(store, subtitles=[100000] * 5, screen=[10] * 5, spoken=[0] * 5)
    assert ratio(store, "subtitles", "screen") == pytest.approx(30 / 20)
    assert ratio(store, "spoken", "screen") == pytest.approx(5 / 30)


def test_old_measurements_make_way_for_new_ones(store):
    took(store, subtitles=[1] * 30, screen=[20] * 30)
    took(store, screen=[100] * 20)
    assert ratio(store, "screen", "subtitles") == pytest.approx(100)


def test_clearing_history_and_logs_keeps_them(store):
    took(store, subtitles=[4] * 5, screen=[200] * 5)
    before = weights(store)
    store.clear_history()
    store.clear_logs()
    store.forget_unused(1e12)
    assert weights(store) == before != GUESS


def times(world):  # noqa: F811
    from mediasleuth.reading_times import measured
    return {kind: len(found) for kind, found in measured(world.store).items()}


def test_only_real_readings_are_measured(world):  # noqa: F811
    for number, seed in enumerate((1, None, None), 1):
        world.add(f"ATLANTIC_LIGHTHOUSES_S4D1/{number}.mkv", seed)
    world.screen["2.mkv"] = "fail to read"
    world.go()
    assert times(world) == {"subtitles": 3, "screen": 2, "spoken": 2}
    world.go()  # all is saved, but for the one that failed again
    assert times(world) == {"subtitles": 3, "screen": 2, "spoken": 2}


@pytest.mark.parametrize("problem", [UNREADABLE, DAMAGED])
def test_a_file_that_cant_be_read_is_not_a_quick_one(world, problem):  # noqa: F811
    world.add("ATLANTIC_LIGHTHOUSES_S4D1/1.mkv", 1)
    world.read_clues = lambda path: FileClues(None, "", problem)
    world.go()
    assert not times(world).get("subtitles")


def test_movies_are_measured_too(world):  # noqa: F811
    world.tmdb.candidates = lambda names: []
    world.store.set_choice("MOTH_AND_OTHERS", {"kind": "movie"})
    world.add("MOTH_AND_OTHERS/1.mkv", None)
    world.go()
    assert times(world)["subtitles"] == times(world)["screen"] == 1


def test_a_match_goes_by_what_earlier_ones_took(world):  # noqa: F811
    from test_show_run import check, watch
    world.add("ATLANTIC_LIGHTHOUSES_S4D1/1.mkv", None)
    assert watch(world)[0].weights == GUESS
    took(world.store, subtitles=[4] * 9, screen=[200] * 9, spoken=[400] * 9)
    for number in range(2, 8):
        world.add(f"ATLANTIC_LIGHTHOUSES_S4D1/{number}.mkv", None)
    seen = check(watch(world))
    assert all(whole.weights["screen"] / whole.weights["subtitles"] == pytest.approx(50) for whole in seen)
