"""How far the matching of a show's own folder is: the steps, the seasons and what the page says."""

from dataclasses import replace
from pathlib import Path

import pytest

from mediasleuth.library import read_show
from mediasleuth.show_run import COMPARE, ShowRun, Whole
from test_runner import library_world, world  # noqa: F401


SHOW1, SHOW3, FILM = "ATLANTIC_LIGHTHOUSES_S4D1", "ATLANTIC_LIGHTHOUSES_S3D1", "Moth (1995)"


def follow(world):  # noqa: F811
    """What the runner says, each time that it says something."""
    runner, seen = world.runner(), []
    tell = world.store.set_progress

    def told(*progress):
        tell(*progress)
        seen.append((progress[3], runner.show))
    world.store.set_progress = told
    return runner, seen


@pytest.fixture
def show(world):  # noqa: F811
    root = library_world(world, {"Season 04/c.mkv": 3, "Season 03/a.mkv": 301, "Season 03/b.mkv": None, "Season 04/d.mkv": None})
    return ShowRun.of(read_show(root), True)


def states(run):
    return [(step.state, step.note) for step in run.steps]


def says(run):
    return [(row.name, row.says) for row in run.rows]


def test_each_step_counts_only_the_files_that_need_it(show):
    a, b, c, d = show.files
    run = show.begin("subtitles", show.files).at(1)
    assert run.whole.text == "part 1 of 4, subtitles, file 2 of 4" and run.now == b and run.whole.tab == "Part 1: 2/4"
    assert says(run) == [("Season 3", "File 2 of 2"), ("Season 4", "Waiting its turn")]
    run = run.at(4).begin("screen", [b, d]).at(1)
    assert run.whole.text == "part 2 of 4, text on screen, file 2 of 2" and run.now == d
    assert says(run) == [("Season 3", "Done"), ("Season 4", "File 1 of 1")]
    run = run.at(2).begin("spoken", [d])
    assert run.whole.text == "part 3 of 4, listening" and run.whole.tab == "Part 3 ·"  # one file has no count
    assert says(run) == [("Season 3", "None needed"), ("Season 4", "File 1 of 1")]
    assert states(run) == [("done", "Done, 4 files"), ("done", "Done, 2 files"), ("now", "Now"), ("next", "At the end")]


def test_a_step_that_no_file_needs_is_skipped(show):
    run = show.begin("subtitles", show.files).at(4).begin("screen").begin("spoken").begin(COMPARE)
    assert states(run) == [("done", "Done, 4 files"), ("skipped", "Not needed"), ("skipped", "Not needed"), ("now", "Now")]
    assert run.whole.text == "part 4 of 4, comparing" and run.now is None and run.shown == show.files[0]
    assert says(run) == [("Season 3", "2 files"), ("Season 4", "2 files")]


def test_downloads_are_counted_while_it_compares(show):
    run = show.begin(COMPARE).fetching(True)
    assert run.whole.text == "part 4 of 4, getting subtitles"
    run = run.fetching(True, got=1).fetching(True).fetching(True, got=1)
    assert run.whole.text == "part 4 of 4, getting subtitles, 2 so far"
    assert run.fetching(False).whole.text == "part 4 of 4, comparing"


def test_without_listening_there_is_no_such_step(show):
    assert [step.name for step in replace(show, listens=False).steps] == ["Subtitles", "Text on screen", "Compare"]
    assert replace(show, listens=False).begin(COMPARE).whole.text == "part 3 of 3, comparing"


def test_the_seasons_keep_their_order_from_start_to_end(world):  # noqa: F811
    root = library_world(world, {"Season 04/c.mkv": 3, "Season 03/a.mkv": 301, "Season 03/b.mkv": None, "Season 04/d.mkv": None})
    runner, seen = follow(world)
    runner.run(world.store.start_batch(), names_in=root)
    runs = [run for _, run in seen if run]
    assert {tuple(row.name for row in run.rows) for run in runs} == {("Season 3", "Season 4")}
    assert {len(run.steps) for run in runs} == {4}
    for label, run in seen:  # the file that the page names is the one the runner is busy with
        if run and run.now and run.step != COMPARE:
            assert label.endswith(run.now.path.name), label
    assert runner.show is None  # over


def test_the_runner_tells_each_step_and_its_downloads(world):  # noqa: F811
    root = library_world(world, {"Season 04/a.mkv": None, "Season 04/b.mkv": 4})
    runner, seen = follow(world)
    runner.run(world.store.start_batch(), names_in=root)
    steps = [run.step for _, run in seen if run]
    assert list(dict.fromkeys(steps)) == ["subtitles", "screen", "spoken", COMPARE]
    assert "Downloading subtitles for S04E04" in [label for label, _ in seen]
    assert max(run.downloads for _, run in seen if run) == len(world.source.fetched) > 0
    assert not seen[-1][1].downloading


def test_files_of_input_have_no_show(world):  # noqa: F811
    world.add("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", 1)
    runner, seen = follow(world)
    runner.run(world.store.start_batch())
    assert seen and not any(run for _, run in seen)


@pytest.mark.parametrize("folders, says", [
    ((SHOW1,), "part 1 of 4, subtitles, file 1 of 3"), ((SHOW1, SHOW3), "part 1 of 4, subtitles, file 1 of 6"),
    ((FILM,), "part 1 of 2, subtitles, file 1 of 3"), ((SHOW1, SHOW3, FILM), "part 1, subtitles, file 1 of 9")])
def test_the_bar_never_goes_back_and_a_count_only_starts_again_with_a_new_step(world, folders, says):  # noqa: F811
    world.tmdb.search_movie = lambda title, year=None: []
    if FILM in folders:
        world.store.set_choice(FILM, {"kind": "movie"})
    for folder in folders:
        for number, seed in enumerate((None, 2, None), 1):
            world.add(f"{folder}/{number}.mkv", seed)
    runner, seen = world.runner(), []
    tell = world.store.set_progress

    def told(*progress):
        tell(*progress)
        seen.append(runner.whole)
    world.store.set_progress = told
    runner.run(world.store.start_batch())
    seen = [whole for whole in seen if whole.total or whole.place >= 0]
    assert says in [whole.text for whole in seen]
    bars = [whole.bar[0] for whole in seen]
    assert bars == sorted(bars) and 0 < bars[0] and bars[-1] <= 1000
    for before, after in zip(seen, seen[1:]):
        if before.count and after.count and after.count[0] < before.count[0]:
            assert (before.place, before.step_text) != (after.place, after.step_text)
    assert runner.whole is None


def test_one_file_still_says_the_step():
    whole = Whole((False,)).at(0, 1)
    assert whole.text == "part 1 of 4, subtitles" and whole.bar == (125, 1000)
