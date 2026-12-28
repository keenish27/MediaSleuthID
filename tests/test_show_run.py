"""How far a matching is: the bar, the parts and the counts, through whole runs."""

import re
from pathlib import Path

import pytest

from mediasleuth.library import read_show
from mediasleuth.models import FileClues, VideoFile
from mediasleuth.runner import Runner
from mediasleuth.show_run import COMPARE, ShowRun, Whole
from test_runner import FakeSource, library_world, world  # noqa: F401

S1, S3, S4, FILMS = ("ATLANTIC_LIGHTHOUSES_S1D1", "ATLANTIC_LIGHTHOUSES_S3D1", "ATLANTIC_LIGHTHOUSES_S4D1", "MOTH_AND_OTHERS")
RANK = {"next": 0, "now": 1, "done": 2, "skipped": 2}


class Watched(Runner):
    """Keeps every state that a page could show."""

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        if name == "whole" and value is not None and value.most:
            self.__dict__.setdefault("seen", []).append(value)


def watch(world, **options):  # noqa: F811
    runner = Watched(world.store, lambda: world.tmdb, world.make_source, world.read_clues, lambda files: world.growing,
                     world.read_screen, world.read_speech)
    runner.run(world.store.start_batch(), **options)
    assert runner.whole is None  # over
    return runner.__dict__.get("seen", [])


def add(world, folder, *seeds):  # noqa: F811
    for number, seed in enumerate(seeds, 1):
        world.add(f"{folder}/{number}.mkv", seed)


def check(seen):
    """Nothing goes back, nothing jumps, and no count is higher than the files there are."""
    bars = [whole.at_bar for whole in seen]
    steps = [after - before for before, after in zip(bars, bars[1:])]
    assert all(step >= 0 for step in steps), "the bar went back"
    assert max(steps, default=0) <= 2 / seen[0].most + 1e-9, "the bar jumped"
    assert bars[0] > 0 and bars[-1] <= 0.95 + 1e-9, "the bar was empty, or full too early"
    assert len({whole.bar is None for whole in seen}) == 1, "the bar came or went"
    for group, files in enumerate(seen[0].groups):
        if seen[0].movies[group]:
            continue
        lists = [whole.parts(group) for whole in seen if whole.place <= group]
        for before, after in zip(lists, lists[1:]):
            assert [part.name for part in before] == [part.name for part in after]
            for one, then in zip(before, after):
                assert RANK[one.state] <= RANK[then.state], "a tick went back"
                counts = [re.match(r"File (\d+) of (?:the )?(\d+)", part.note) for part in (one, then)]
                if all(counts):
                    assert int(counts[0][1]) <= int(counts[1][1]), "a count went back within its part"
        for found in lists:
            assert sum(part.state == "now" for part in found) <= 1
            for part in found:
                assert all(int(n) <= len(files) for n in re.findall(r"\d+", part.note)), "more than the files there are"
    return seen


def notes(whole, group=0):
    return [part.note for part in whole.parts(group)]


# --- the bar, in every kind of run

@pytest.mark.parametrize("seeds", [(None,) * 6, (1, 2, None, None, 5, 6), (1, 2, 3, 4, 5, 6)], ids=["all", "some", "none"])
@pytest.mark.parametrize("speech", ["1", "0"])
def test_listening_for_all_some_or_no_files(world, seeds, speech):  # noqa: F811
    world.store.set_setting("use_speech", speech)
    add(world, S4, *seeds)
    seen = check(watch(world))
    last = notes(seen[-1])
    assert last[0] == "Done, 6 files" and last[-1] == "Now, all files together" and len(last) == (4 if speech == "1" else 3)
    if speech == "1":
        assert last[2] == ("Done, 6 files" if not any(seeds) else "Not needed" if all(seeds) else "Done, 2 files")
    assert seen[-1].at_bar > 0.6


def test_many_files_and_one_to_listen_to(world):  # noqa: F811
    add(world, S4, *range(1, 11), None)
    seen = check(watch(world))
    assert any("Now, 1 file needs it" in notes(whole) for whole in seen)


def test_ten_files_of_which_three_need_listening(world):  # noqa: F811
    add(world, S4, *range(1, 8), None, None, None)
    assert "File 1 of the 3 that need it" in [note for whole in check(watch(world)) for note in notes(whole)]


def test_later_parts_that_are_not_needed_do_not_move_the_bar(world):  # noqa: F811
    add(world, S4, 1, 2, 3, 4)
    watch(world)
    files = tuple(VideoFile(Path(f"/{n}.mkv"), "", 1, n) for n in range(4))
    whole = Whole((files,), (False,)).start({f.key: None for f in files})
    for number in range(4):
        whole = whole.at(number).read()
    whole = whole.at(4).know({f.key: FileClues(1.0, "talk", None) for f in files}).enter(0)
    before = whole.at_bar
    whole = whole.begin("screen").begin("spoken").begin(COMPARE)
    assert whole.at_bar == before and notes(whole)[1:3] == ["Not needed", "Not needed"]


def test_files_that_were_read_in_an_earlier_match(world):  # noqa: F811
    add(world, S4, 1, None, 3, None)
    watch(world)
    assert not watch(world)  # nothing to read any more, so there is no bar
    add(world, S3, 301, None, None)
    seen = check(watch(world))
    assert seen[0].most <= 9  # only the new ones count


def test_files_that_are_being_copied_or_cant_be_read(world):  # noqa: F811
    from mediasleuth.media import UNREADABLE
    add(world, S4, 1, None, None, 4, None)
    world.growing = {world.input / S4 / "2.mkv"} and {str(world.input / S4 / "2.mkv")}
    read = world.read_clues
    world.read_clues = lambda path: FileClues(None, "", UNREADABLE) if path.name == "3.mkv" else read(path)
    world.screen["4.mkv"] = "fail to read"
    check(watch(world))


@pytest.mark.parametrize("folders", [(S1, S3, S4), (S4, S3)])
def test_several_shows_or_seasons_in_one_match(world, folders):  # noqa: F811
    for folder in folders:
        add(world, folder, None, 2, None, None)
    seen = check(watch(world))
    assert {whole.place for whole in seen} == set(range(-1, len(folders)))


def test_a_group_that_tmdb_cant_help_with(world):  # noqa: F811
    add(world, S1, None, None)
    add(world, S4, None, 2, 3)
    groups = world.groups()
    broken = groups[0].seasons[0]
    episodes = world.tmdb.episodes

    def fail(tmdb_id, season):
        from mediasleuth.tmdb import ServiceError
        if failing and season == broken:
            raise ServiceError("TMDB isn't responding. Try again later.")
        return episodes(tmdb_id, season)
    failing = False
    world.tmdb.episodes = fail
    read = world.read_clues

    def reading(path):
        nonlocal failing
        failing = True
        return read(path)
    world.read_clues = reading
    check(watch(world))


@pytest.mark.parametrize("limit", [100, 2, 0])
def test_downloads_and_the_daily_limit(world, limit):  # noqa: F811
    world.source = FakeSource(limit=limit)
    add(world, S4, None, 2, 3, None)
    seen = check(watch(world))
    assert seen[-1].text == "comparing, and getting subtitles if needed" and seen[-1].tab == "Comparing"


@pytest.mark.parametrize("shows, films", [((), (None, None, None)), ((S4,), (None, 5)), ((S1, S4), (3,))])
def test_movies_alone_and_with_shows(world, shows, films):  # noqa: F811
    world.tmdb.search_movie = lambda title, year=None: []
    world.store.set_choice(FILMS, {"kind": "movie"})
    add(world, FILMS, *films)
    for folder in shows:
        add(world, folder, None, 2, 3)
    seen = check(watch(world))
    assert "working out which movie it is" in [whole.text for whole in seen]


def test_one_file_has_no_bar_and_no_count(world):  # noqa: F811
    add(world, S4, None)
    seen = watch(world)
    assert not any(whole.bar for whole in seen)
    assert not any(re.search(r"\d", note) for whole in seen for note in notes(whole))


@pytest.mark.parametrize("most", [2, 3, 7, 132, 900])
def test_the_bar_can_take_more_readings_than_expected(most):
    files = tuple(VideoFile(Path(f"/{n}.mkv"), "", 1, n) for n in range(2))
    whole = Whole((files,), (False,), most=most, left=0)
    for _ in range(3 * most):
        after = whole.read()
        assert whole.at_bar <= after.at_bar <= 0.95
        whole = after


# --- a show from Fix names

def test_a_show_from_fix_names(world):  # noqa: F811
    root = library_world(world, {"Season 04/c.mkv": 3, "Season 03/a.mkv": 301, "Season 03/b.mkv": None, "Season 04/d.mkv": None})
    seen = check(watch(world, names_in=root))
    assert [part.name for part in seen[0].parts(0)] == ["Subtitles", "Text on screen", "Listening", "Compare"]
    assert list(dict.fromkeys(whole.tab for whole in seen if whole.tab != "Matching")) == [
        "Subtitles", "Text on screen", "Listening", "Comparing"]
    run = ShowRun.of(read_show(root))
    at = next(whole.now for whole in seen if whole.now and whole.now.path.name == "c.mkv")
    assert run.place(at) == "Season 4: " and run.files[run.picture(at)] == at and run.picture(None) == 0


def test_every_file_of_a_part_is_named_in_turn(world):  # noqa: F811
    add(world, S4, None, None, None)
    seen = watch(world)
    names = [whole.now.path.name for whole in seen if whole.part == "spoken" and whole.now]
    assert list(dict.fromkeys(names)) == ["1.mkv", "2.mkv", "3.mkv"]


def test_when_much_less_is_needed_than_expected_the_bar_still_does_not_jump():
    files = tuple(VideoFile(Path(f"/{n}.mkv"), "", 1, n) for n in range(20))
    seen = [Whole((files,), (False,)).start({file.key: None for file in files})]
    for number in range(20):
        seen.append(seen[-1].at(number).read())
    seen.append(seen[-1].know({file.key: FileClues(1.0, "talk", None) for file in files}).enter(0))
    seen.append(seen[-1].begin("screen", files[:1]))  # one file would fill all that is left of the bar
    seen.append(seen[-1].at(1).begin("spoken").begin(COMPARE))
    check(seen)
    assert seen[-1].at_bar > seen[-3].at_bar
