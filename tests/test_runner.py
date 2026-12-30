import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from helpers import another, summary, talk
from mediasleuth.fixes import show_changes
from mediasleuth.library import read_show
from mediasleuth.matching import WAITING, NOTHING_COMPARED, Outcome, solve
from mediasleuth.models import (Credit, Episode, FileClues, MatchResult, NoUsableSubtitles, Pick, Reference,
                                ScreenLine, VideoFile)
from mediasleuth.names_waiting import names_waiting
from mediasleuth.naming import name_key
from mediasleuth.opensubs import OpenSubs, QuotaReached
from mediasleuth.picture import ReadingFailed, Screen
from mediasleuth.reading import add_reading
from mediasleuth.runner import Runner, build_groups, library_group, movie_mark
from mediasleuth.scan import scan_input
from mediasleuth.store import Store
from mediasleuth.tmdb import ServiceError, Tmdb

SHOWS = {"ATLANTIC LIGHTHOUSES": (7589, "Atlantic Lighthouses"), "FOXTAIL": (1437, "Foxtail"),
         "ASHTON FAM": (99, "The Ashton Family")}


class FakeTmdb:
    def __init__(self, overviews=True, runtime=None, broken=(), credits=False):
        self.overviews, self.runtime, self.broken = overviews, runtime, broken
        self.credits = credits

    def search_show(self, query):
        found = SHOWS.get(query.upper())
        return [{"id": found[0], "name": found[1], "year": "2003"}] if found else []

    def seasons(self, tmdb_id):
        return [{"number": n, "episodes": 15, "name": f"Season {n}"} for n in (1, 2, 3, 4)]

    def episodes(self, tmdb_id, season):
        if tmdb_id in self.broken:
            raise ServiceError("TMDB isn't responding. Try again later.")
        words = 0 if season == 4 or tmdb_id == 1437 else 100 * season  # each season's are its own
        title = "Title" if season == (1 if tmdb_id == 1437 else 4) else f"Season {season} Story"
        return [Episode(season, n, f"{title} {n}", summary(words + n) if self.overviews else "",
                        self.runtime,
                        _people(season, n) if self.credits else ())
                for n in range(1, 16)]


def _people(season, n):
    surname = ("Quill", "Marsh", "Boden", "Tovey")[season - 1] + "abcdefghijklmno"[n - 1] * 5
    return Credit(f"Dee {surname}", "director"), Credit(f"Wyn {surname}", "writer")


def credits_on_screen(season, n):
    director, writer = _people(season, n)
    return tuple(ScreenLine(text, 2.0) for text in
                 ("written by", writer.name, "directed by", director.name))


class FakeSource:
    """Has two versions of every episode's subtitles until the limit is used up.

    `fetched` lists episodes, and `others` those fetched again for another version.
    """

    def __init__(self, limit=100, error=None, reset_time="7 hours", resets_utc=None):
        self.resets_utc = resets_utc
        self.remaining, self.error, self.reset_time = limit, error, reset_time
        self.fetched, self.others = [], []
        self.titled = False  # whether file names have the episode's title

    def fetch(self, tmdb_id, episode, skip=(), named=None):
        if self.error:
            raise self.error
        if self.remaining <= 0:
            raise QuotaReached(self.reset_time, self.resets_utc)
        if len(skip) > 1:
            return None
        self.remaining -= 1
        if skip:
            self.others.append(episode.code)
            return Reference(another(episode.number), f"Other.{episode.code}")
        self.fetched.append(episode.code)
        return Reference(talk(episode.number), f"Release.{episode.code}" + f".{episode.title}" * self.titled)


class World:
    """An Input folder, a store, and a runner whose services are fakes."""

    def __init__(self, tmp_path):
        self.input = tmp_path / "Input"
        self.input.mkdir()
        self.store = Store(tmp_path / "app.db")
        self.store.set_setting("input_dir", str(self.input))
        self.store.set_setting("confirm_likely", "1")  # most tests here are about downloading
        self.dialogue, self.read, self.logins = {}, [], 0
        self.tmdb, self.source, self.growing = FakeTmdb(), FakeSource(), set()
        self.screen, self.speech, self.steps = {}, {}, []  # by file name

    def add(self, name, seed):
        path = self.input / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"video")
        self.dialogue[str(path)] = seed
        return str(path)

    def save_both(self, number):
        """Save two separate versions of a season 4 episode's subtitles."""
        for version, release in ((talk, "saved"), (another, "saved too")):
            self.store.save_reference(7589, f"S04E{number:02d}", version(number), release)

    def read_clues(self, path):
        self.read.append(path.name)
        if not path.exists():
            return FileClues(None, "", "Couldn't read this file")
        seed = self.dialogue[str(path)]
        self.steps.append(f"subtitles {path.name}")
        if seed is None:
            return FileClues(1900.0, "", "No English text subtitles")
        return FileClues(1900.0, talk(seed), None)

    def read_screen(self, path):
        self.steps.append(f"picture {path.name}")
        return self._found(self.screen.get(path.name, ()))

    def read_speech(self, path):
        self.steps.append(f"speech {path.name}")
        return self._found(self.speech.get(path.name, ""))

    @staticmethod
    def _found(found):
        if isinstance(found, str) and found.startswith("fail"):
            raise ReadingFailed(found)
        return found

    def make_source(self):
        self.logins += 1
        return self.source

    def runner(self):
        return Runner(self.store, lambda: self.tmdb, self.make_source, self.read_clues,
                      lambda files: self.growing, self.read_screen, self.read_speech)

    def go(self, **options):
        runner = self.runner()
        batch = self.store.start_batch()
        runner.run(batch, **options)
        return batch

    def log(self, batch):
        return "\n".join(self.store.read_log(batch))

    def groups(self):
        return build_groups(scan_input(self.input), self.store, self.tmdb)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


D1, D2 = "ATLANTIC_LIGHTHOUSES_S4D1", "ATLANTIC_LIGHTHOUSES_S4D2"


# --- groups

def test_discs_of_one_season_are_one_group(world):
    world.add(f"{D1}/a.mkv", 1)
    world.add(f"{D2}/a.mkv", 2)
    [group] = world.groups()
    assert group.folders == (D1, D2) and len(group.files) == 2 and group.ready
    assert (group.title, group.tmdb_id, group.seasons) == (
        "Atlantic Lighthouses, Season 4", 7589, (4,))


def test_different_seasons_and_shows_are_separate(world):
    for folder in (D1, "ATLANTIC_LIGHTHOUSES_S1D1", "FOXTAIL_S1D1"):
        world.add(f"{folder}/a.mkv", 1)
    assert sorted(g.title for g in world.groups()) == [
        "Atlantic Lighthouses, Season 1", "Atlantic Lighthouses, Season 4", "Foxtail, Season 1"]


def test_saved_choice_beats_folder_name(world):
    world.add(f"{D1}/a.mkv", 1)
    world.store.set_choice(D1, {"tmdb_id": 1437, "show": "Foxtail", "seasons": [2, 1]})
    [group] = world.groups()
    assert group.tmdb_id == 1437 and group.seasons == (1, 2)
    assert group.title == "Foxtail, Seasons 1, 2"


def test_season_the_show_does_not_have_is_not_ready(world):
    world.add("FOXTAIL_S9D1/a.mkv", 1)
    [group] = world.groups()
    assert not group.ready


def test_loose_files_are_never_ready(world):
    world.add("a.mkv", 1)
    world.store.set_choice("", {"tmdb_id": 1437, "show": "Foxtail", "seasons": [1]})
    [group] = world.groups()
    assert not group.ready and group.folders == ("",)


def test_lookup_failure_leaves_other_groups_usable(world):
    world.add(f"{D1}/a.mkv", 1)
    world.add("FOXTAIL_S1D1/a.mkv", 1)
    world.store.set_choice("FOXTAIL_S1D1", {"tmdb_id": 1437, "show": "Foxtail", "seasons": [1]})

    def no_key(query):
        raise ServiceError("Enter your TMDB key in Settings.")
    world.tmdb.search_show = no_key
    groups = {g.folders[0]: g for g in world.groups()}
    assert groups["FOXTAIL_S1D1"].ready
    assert groups[D1].problem == "Enter your TMDB key in Settings."


# --- batches

def test_folder_without_season_is_not_ready(world):
    world.add("ASHTON_FAM_VOL1_D1A/a.mkv", 1)
    batch = world.go()
    assert "Skipped ASHTON_FAM_VOL1_D1A" in world.log(batch) and "season" in world.log(batch)
    assert world.read == [] and world.store.batch(batch)["status"] == "done"


def test_only_needed_subtitles_are_downloaded(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 4)
    batch = world.go()
    [entry] = world.store.results(batch)
    assert world.source.fetched == ["S04E03", "S04E04"] and world.logins == 1
    assert [(r.episode.number, r.strong) for r in entry["results"]] == [(3, True), (4, True)]
    assert len(entry["group"]["missing_references"]) == 13
    log = world.log(batch)
    assert "Release.S04E03" in log and "98 downloads left" in log


def test_it_knows_which_show_it_is_busy_with(world, monkeypatch):
    seen, match = [], Runner._match

    def noted(runner, batch_id, group, *rest):
        seen.append((set(runner.now), {file.key for file in group.files}))
        return match(runner, batch_id, group, *rest)
    monkeypatch.setattr(Runner, "_match", noted)
    world.add("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", 1)
    world.add("FOXTAIL_S1D1/b.mkv", 1)
    world.go()
    assert len(seen) == 2 and all(now == files for now, files in seen) and seen[0] != seen[1]


def test_log_has_time_and_top_three_scores(world):
    world.add(f"{D1}/a.mkv", 3)
    log = world.log(world.go())
    assert "seconds" in log
    [scores] = [line for line in log.splitlines() if "Scores for" in line]
    assert scores.count("dialogue") == 3 and "S04E03 dialogue 1.00" in scores


def test_likely_is_not_downloaded_by_default(world):
    world.store.set_setting("confirm_likely", "")
    world.add(f"{D1}/a.mkv", 3)
    batch = world.go()
    assert world.source.fetched == [] and world.logins == 0
    assert world.store.results(batch)[0]["results"][0].likely


def test_confirm_likely_setting_downloads(world):
    world.add(f"{D1}/a.mkv", 3)
    world.store.set_setting("confirm_likely", "1")
    world.go()
    assert world.source.fetched == ["S04E03"]


def test_unsure_file_still_downloads(world):
    world.source.titled = True
    world.store.set_setting("confirm_likely", "")
    world.tmdb = FakeTmdb(overviews=False)
    world.add(f"{D1}/a.mkv", 1)
    batch = world.go()
    assert world.source.fetched and world.store.results(batch)[0]["results"][0].strong


def test_no_login_when_nothing_to_download(world):
    world.add(f"{D1}/a.mkv", 3)
    world.save_both(3)
    world.go()
    assert world.logins == 0


def test_references_downloaded_once(world):
    world.add(f"{D1}/a.mkv", 3)
    world.go()
    world.go()
    assert world.source.fetched == ["S04E03"]


def test_unchanged_files_are_not_reread(world):
    world.add(f"{D1}/a.mkv", 3)
    world.go()
    world.go()
    assert world.read == ["a.mkv"]


def test_quota_reached_still_finishes(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 4)
    world.source.remaining = 1
    batch = world.go()
    [entry] = world.store.results(batch)
    assert world.store.batch(batch)["status"] == "done"
    assert entry["group"]["resets_at"] == "7 hours"
    assert "S04E04" in entry["group"]["missing_references"]
    assert [r.reason for r in entry["results"]][1] == "Waiting for subtitles"
    assert "7 hours" in world.log(batch) and "unsure" not in world.log(batch)


def test_quota_stops_later_groups_without_asking_again(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add("FOXTAIL_S1D1/a.mkv", 4)
    world.source.remaining = 0
    asked = []
    fetch = world.source.fetch
    world.source.fetch = lambda *a: asked.append(a) or fetch(*a)
    batch = world.go()
    assert len(asked) == 1
    assert [e["group"]["resets_at"] for e in world.store.results(batch)] == ["7 hours"] * 2


def test_next_run_continues_after_quota(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 4)
    world.source.remaining = 1
    world.go()
    world.source = FakeSource()
    batch = world.go()
    assert world.source.fetched == ["S04E04"]
    assert all(r.strong for r in world.store.results(batch)[0]["results"])


def test_five_tries_is_explained(world):
    world.add(f"{D1}/a.mkv", 77)
    log = world.log(world.go())
    assert len(world.source.fetched) == 5 and "Tried 5 sets of subtitles. Run again to try more." in log


def test_no_new_run_is_suggested_when_only_matched_episodes_are_left(world):
    world.tmdb = FakeTmdb(credits=True)
    for n in range(1, 11):
        world.add(f"{D1}/{n:02d}.mkv", None)
        world.screen[f"{n:02d}.mkv"] = credits_on_screen(4, n)
    world.add(f"{D1}/z.mkv", 77)
    for n in range(11, 16):
        world.store.set_cached(f"no-subtitles-by-title:7589:S04E{n}", {"none": True})
    log = world.log(world.go())
    assert "z.mkv: No subtitles left to try for the episodes it could be" in log and "Run again" not in log


def test_five_tries_not_claimed_when_none_are_left(world):
    world.add(f"{D1}/a.mkv", 77)
    for n in range(1, 16):
        world.store.save_reference(7589, f"S04E{n:02d}", talk(n), "saved")
    assert "Tried 5" not in world.log(world.go())


def test_episode_without_subtitles_is_remembered(world):
    world.add(f"{D1}/a.mkv", 3)
    world.source.fetch = lambda tmdb_id, episode, *_: None
    batch = world.go()
    assert "No subtitles exist for S04E03" in world.log(batch)
    assert world.store.get_cached("no-subtitles-by-title:7589:S04E03", 1000) is not None


def test_next_run_moves_past_episodes_without_subtitles(world):
    world.add(f"{D1}/a.mkv", 77)
    asked = []
    world.source.fetch = lambda tmdb_id, episode, *_: asked.append(episode.code)
    world.go()
    world.go()
    assert len(asked) == len(set(asked)) == 10


def test_one_unusable_subtitle_file_does_not_stop_the_rest(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 4)
    fetch = world.source.fetch

    def first_is_bad(tmdb_id, episode, skip=(), named=None):
        if episode.number == 3:
            raise NoUsableSubtitles
        return fetch(tmdb_id, episode, skip)
    world.source.fetch = first_is_bad
    batch = world.go()
    [entry] = world.store.results(batch)
    assert entry["results"][1].strong and entry["group"]["stopped"] is None
    assert "S04E03: the subtitle files found couldn't be used" in world.log(batch)
    assert world.store.get_references(7589, "S04E03") == []


def test_unreadable_folder_is_logged(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add("Locked_S1D1/a.mkv", 4)
    (world.input / "Locked_S1D1").chmod(0)
    try:
        log = world.log(world.go())
    finally:
        (world.input / "Locked_S1D1").chmod(0o700)
    assert "Skipped Locked_S1D1: couldn't read it" in log


def test_log_reports_peak_memory(world):
    world.add(f"{D1}/a.mkv", 3)
    assert "Peak memory: app" in world.log(world.go())


def test_file_vanishing_mid_batch_does_not_stop_others(world):
    gone = world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 4)
    read = world.read_clues

    def drop_then_read(path):
        Path(gone).unlink(missing_ok=True)
        return read(path)
    world.read_clues = drop_then_read
    results = world.store.results(world.go())[0]["results"]
    assert results[0].reason == "Couldn't read this file" and results[1].strong


def test_growing_file_is_skipped_and_logged(world):
    world.growing = {world.add(f"{D1}/a.mkv", 3)}
    world.add(f"{D1}/b.mkv", 4)
    batch = world.go()
    assert world.read == ["b.mkv"]
    assert f"Skipped {D1}/a.mkv: still being copied" in world.log(batch)
    results = world.store.results(batch)[0]["results"]
    assert "still being copied" in results[0].reason and results[1].strong


def test_service_error_in_one_group_does_not_stop_next(world):
    world.source.titled = True
    world.add(f"{D1}/a.mkv", 3)
    world.add("FOXTAIL_S1D1/a.mkv", 4)
    world.tmdb = FakeTmdb(broken=(7589,))
    batch = world.go()
    entries = {e["group"]["title"]: e["results"] for e in world.store.results(batch)}
    assert entries["Foxtail, Season 1"][0].strong
    assert "TMDB isn't responding" in entries["Atlantic Lighthouses, Season 4"][0].reason
    assert "TMDB isn't responding" in world.log(batch)


def test_input_missing_at_go_fails_plainly(world):
    world.input.rmdir()
    batch = world.go()
    assert world.store.batch(batch)["status"] == "failed"
    assert "Can't reach the Input folder" in world.log(batch)


def test_unexpected_error_marks_batch_failed(world):
    world.add(f"{D1}/a.mkv", 3)

    def explode(path):
        raise RuntimeError("SECRET detail")
    world.read_clues = explode
    batch = world.go()
    assert world.store.batch(batch)["status"] == "failed"
    assert "RuntimeError" in world.log(batch) and "SECRET" not in world.log(batch)


def test_restart_marks_running_batch_interrupted(world):
    batch = world.store.start_batch()
    world.runner()
    assert world.store.batch(batch)["status"] == "interrupted"


def test_start_runs_one_batch_at_a_time(world):
    world.add(f"{D1}/a.mkv", 3)
    release, reading = threading.Event(), threading.Event()
    read = world.read_clues

    def slow(path):
        reading.set()
        release.wait(5)
        return read(path)
    world.read_clues = slow
    runner = world.runner()
    first = runner.start()
    assert reading.wait(5)
    assert runner.start() == first
    release.set()
    runner._thread.join(5)
    assert world.store.batch(first)["status"] == "done"
    second = runner.start()
    runner._thread.join(5)
    assert second != first


def test_warns_when_reference_length_differs(world):
    # talk() lasts under 4 minutes; stretch it to 22 for a 32-minute episode
    world.add(f"{D1}/a.mkv", 3)
    world.tmdb = FakeTmdb(runtime=32)
    world.source.fetch = lambda tmdb_id, e, *_: Reference(
        talk(e.number, seconds_per_cue=22 * 60 / 75), "Release")
    assert "may be a different cut" in world.log(world.go())


def test_no_warning_when_length_is_close(world):
    world.add(f"{D1}/a.mkv", 3)
    world.tmdb = FakeTmdb(runtime=32)
    world.source.fetch = lambda tmdb_id, e, *_: Reference(
        talk(e.number, seconds_per_cue=30 * 60 / 75), "Release")
    assert "different cut" not in world.log(world.go())


def test_missing_opensubtitles_login_still_finishes(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 4)
    world.save_both(3)

    def no_login():
        raise ServiceError("Enter your OpenSubtitles details in Settings.")
    world.make_source = no_login
    batch = world.go()
    [entry] = world.store.results(batch)
    assert world.store.batch(batch)["status"] == "done"
    assert [r.strong for r in entry["results"]] == [True, False]
    assert "Enter your OpenSubtitles details in Settings." in world.log(batch)
    assert entry["group"]["stopped"] == "Enter your OpenSubtitles details in Settings."


def test_fetch_all_downloads_what_is_missing_and_reads_no_video(world):
    world.add(f"{D1}/a.mkv", 3)
    world.store.save_reference(7589, "S04E03", talk(3), "saved")
    batch = world.go(fetch_all=True)
    assert len(world.source.fetched) == 14 and "S04E03" not in world.source.fetched
    assert world.read == [] and world.store.batch(batch)["status"] == "done"


# --- movies

MOVIE = {"kind": "movie"}


def test_marked_folders_and_loose_files_are_one_movies_group(world):
    for name in ("THE_VIOLET/a.mkv", f"{D1}/a.mkv", "b.mkv"):
        world.add(name, 1)
    world.store.set_choice("THE_VIOLET", MOVIE)
    world.store.set_choice("", MOVIE)
    shows, movies = world.groups()
    assert shows.title == "Atlantic Lighthouses, Season 4" and shows.kind == "tv"
    assert (movies.title, movies.kind, movies.ready) == ("Movies", "movie", True)
    assert (movies.folders, movies.tmdb_id, movies.seasons) == (("", "THE_VIOLET"), None, ())
    assert [f.path.name for f in movies.files] == ["b.mkv", "a.mkv"]


def test_mark_covers_folders_inside_but_a_shows_own_choice_wins(world):
    for name in ("Movies/One/a.mkv", "Movies/Deep/Two/b.mkv", "Movies/Show/c.mkv", "Movies 2/d.mkv"):
        (world.input / name).parent.mkdir(parents=True)
        world.add(name, 1)
    world.store.set_choice("Movies", MOVIE)
    world.store.set_choice("Movies/Show", {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4]})
    movies = next(g for g in world.groups() if g.kind == "movie")
    assert movies.folders == ("Movies/Deep/Two", "Movies/One")
    assert movie_mark("Movies/One", world.store) == "Movies" == movie_mark("Movies", world.store)
    assert movie_mark("Movies/Show", world.store) is None is movie_mark("Movies 2", world.store)


def test_mark_on_loose_files_does_not_cover_folders(world):
    world.add("FOXTAIL_S1D1/a.mkv", 1)
    world.add("b.mkv", 1)
    world.store.set_choice("", MOVIE)
    assert [(g.title, g.kind) for g in world.groups()] == [("Foxtail, Season 1", "tv"), ("Movies", "movie")]


def test_unmarked_loose_files_are_skipped_and_say_why(world):
    world.add("b.mkv", 1)
    assert "Loose files: These files aren't in a disc folder. If they are movies, mark them as movies. " \
           "Episodes need a disc folder." in world.log(world.go())


def test_unknown_show_suggests_marking_it_as_movies(world):
    world.add("THE_VIOLET/a.mkv", 1)
    [group] = world.groups()
    assert group.problem == ("Couldn't find this show on TMDB. Choose the show and season, or mark it as "
                             "movies.")


def test_fetch_all_skips_movies(world):
    world.add("b.mkv", 1)
    world.store.set_choice("", MOVIE)
    batch = world.go(fetch_all=True)
    assert world.source.fetched == [] and world.store.results(batch) == []
    assert world.store.batch(batch)["status"] == "done"


# --- real clients with marker keys

MARKERS = ("MARKERTMDB", "MARKERKEY", "MARKERUSER", "MARKERPASS", "MARKERTOKEN")


def fake_internet(request):
    path = request.url.path
    if request.url.host == "api.themoviedb.org":
        if path.endswith("/search/tv"):
            return httpx.Response(200, json={"results": [
                {"id": 7589, "name": "Atlantic Lighthouses", "first_air_date": "2003-10-05"}]})
        if "/season/" in path:
            return httpx.Response(200, json={"episodes": [
                {"episode_number": n, "name": f"T{n}", "overview": summary(n), "runtime": 30}
                for n in (1, 2)]})
        return httpx.Response(200, json={"seasons": [
            {"season_number": 4, "episode_count": 2, "name": "Season 4"}]})
    if path.endswith("/login"):
        return httpx.Response(200, json={"base_url": "api.opensubtitles.com", "token": "MARKERTOKEN"})
    if path.endswith("/infos/user"):
        return httpx.Response(200, json={"data": {"remaining_downloads": 5}})
    # an error page that repeats the request back, as a careless server might
    return httpx.Response(500, text=f"{request.url} {dict(request.headers)}")


@pytest.fixture
def marked_run(tmp_path):
    """A full run with the real clients and marker keys."""
    world = World(tmp_path)
    world.add(f"{D1}/a.mkv", 1)
    client = httpx.Client(transport=httpx.MockTransport(fake_internet))
    world.tmdb = Tmdb("MARKERTMDB", world.store, client)

    def login():
        subs = OpenSubs("MARKERKEY", "MARKERUSER", "MARKERPASS", client, lambda s: None)
        subs.login()
        return subs
    world.make_source = login
    return world


def test_log_never_contains_secrets(marked_run, caplog):
    caplog.set_level("DEBUG")
    log = marked_run.log(marked_run.go())
    assert "OpenSubtitles isn't responding" in log  # it did get that far
    for marker in MARKERS:
        assert marker not in log and marker not in caplog.text


def test_no_key_reaches_disk(marked_run, tmp_path):
    marked_run.go()
    everything = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"Atlantic Lighthouses" in everything
    for marker in MARKERS:
        assert marker.encode() not in everything


# --- free clues before downloads

@pytest.fixture
def encoded(world):
    """Files without subtitles, and a show with credits but no summaries."""
    world.store.set_setting("confirm_likely", "")
    world.tmdb = FakeTmdb(overviews=False, credits=True)
    return world


def test_order_is_subtitles_picture_speech_download(encoded):
    encoded.source.titled = True
    encoded.add(f"{D1}/a.mkv", None)
    encoded.speech["a.mkv"] = talk(3)
    fetch = encoded.source.fetch
    encoded.source.fetch = lambda *a: encoded.steps.append("download") or fetch(*a)
    batch = encoded.go()
    assert list(dict.fromkeys(encoded.steps)) == [
        "subtitles a.mkv", "picture a.mkv", "speech a.mkv", "download"]
    [result] = encoded.store.results(batch)[0]["results"]
    assert result.strong and result.episode.number == 3


def test_strong_after_credits_skips_speech_and_download(encoded):
    encoded.add(f"{D1}/a.mkv", None)
    encoded.screen["a.mkv"] = credits_on_screen(4, 7)
    batch = encoded.go()
    assert encoded.steps == ["subtitles a.mkv", "picture a.mkv"] and encoded.logins == 0
    [result] = encoded.store.results(batch)[0]["results"]
    assert result.strong and result.episode.code == "S04E07"


def test_credits_of_another_season_are_noticed(encoded):
    encoded.add(f"{D1}/a.mkv", None)
    encoded.screen["a.mkv"] = credits_on_screen(2, 7)
    [result] = encoded.store.results(encoded.go())[0]["results"]
    assert not result.strong and "S02E07" in result.reason and encoded.source.fetched == []


def test_saved_subtitles_alone_still_get_the_picture_read(world):
    world.add(f"{D1}/a.mkv", 3)
    world.save_both(3)
    world.go()
    assert world.steps == ["subtitles a.mkv", "picture a.mkv"]


def test_misfiled_saved_subtitles_cannot_hide_the_credits(world):
    world.tmdb = FakeTmdb(credits=True)
    world.add(f"{D1}/a.mkv", 5)
    world.screen["a.mkv"] = credits_on_screen(4, 7)
    for version, release in ((talk, "saved"), (another, "saved too")):
        world.store.save_reference(7589, "S04E09", version(5), release)
    [result] = world.store.results(world.go())[0]["results"]
    assert not result.strong


def test_likely_file_still_gets_picture_read(world):
    world.store.set_setting("confirm_likely", "")
    world.add(f"{D1}/a.mkv", 3)
    world.go()
    assert world.steps == ["subtitles a.mkv", "picture a.mkv"]


def test_speech_only_when_no_subtitles(encoded):
    encoded.add(f"{D1}/a.mkv", 3)
    encoded.add(f"{D1}/b.mkv", None)
    encoded.go()
    assert "speech a.mkv" not in encoded.steps and "speech b.mkv" in encoded.steps


def test_speech_setting_off(encoded):
    encoded.store.set_setting("use_speech", "0")
    encoded.add(f"{D1}/a.mkv", None)
    encoded.go()
    assert encoded.steps == ["subtitles a.mkv", "picture a.mkv"]


def test_picture_and_speech_are_saved_and_not_reread(encoded):
    encoded.add(f"{D1}/a.mkv", None)  # nothing on screen and nothing said is an answer too
    encoded.go()
    before = list(encoded.steps)
    encoded.go()
    assert encoded.steps == before


def test_nothing_is_compared_to_find_what_to_read_when_all_is_read(encoded, monkeypatch):
    """Comparing a long show takes a while, so once is enough."""
    compared = []
    monkeypatch.setattr("mediasleuth.runner.solve", lambda *how: compared.append(1) or solve(*how))
    encoded.add(f"{D1}/a.mkv", None)
    encoded.go()
    assert len(compared) == 2  # before the picture, and before the speech
    encoded.go()
    assert len(compared) == 2


def test_failed_reading_is_retried_next_run(encoded):
    encoded.add(f"{D1}/a.mkv", None)
    encoded.screen["a.mkv"] = "fail: Couldn't read the picture"
    assert "Couldn't read the picture" in encoded.log(encoded.go())
    encoded.screen["a.mkv"] = credits_on_screen(4, 7)
    assert encoded.store.results(encoded.go())[0]["results"][0].strong


def test_failed_reading_does_not_stop_batch(encoded):
    encoded.add(f"{D1}/a.mkv", None)
    encoded.add(f"{D1}/b.mkv", None)
    encoded.screen.update({"a.mkv": "fail: picture", "b.mkv": credits_on_screen(4, 7)})
    encoded.speech["a.mkv"] = "fail: The speech model isn't installed"
    batch = encoded.go()
    assert encoded.store.batch(batch)["status"] == "done"
    assert [r.strong for r in encoded.store.results(batch)[0]["results"]] == [False, True]
    assert "The speech model isn't installed" in encoded.log(batch)


def test_file_changed_on_disk_is_reread(encoded):
    path = encoded.add(f"{D1}/a.mkv", None)
    encoded.go()
    Path(path).write_bytes(b"another video")
    encoded.steps.clear()
    encoded.go()
    assert encoded.steps == ["subtitles a.mkv", "picture a.mkv", "speech a.mkv"]


def test_skipped_and_unreadable_files_are_left_alone(encoded):
    encoded.growing = {encoded.add(f"{D1}/a.mkv", None)}
    gone = encoded.add(f"{D1}/b.mkv", None)
    read = encoded.read_clues

    def vanish(path):
        Path(gone).unlink(missing_ok=True)
        return read(path)
    encoded.read_clues = vanish
    encoded.go()
    assert encoded.steps == []


def test_log_names_the_deciding_clues(encoded):
    encoded.add(f"{D1}/a.mkv", None)
    encoded.screen["a.mkv"] = credits_on_screen(4, 7)
    log = encoded.log(encoded.go())
    assert "a.mkv: read the picture (" in log and "seconds)" in log
    assert "S04E07, strong. The credits fit only this episode" in log
    assert "Clues for ATLANTIC_LIGHTHOUSES_S4D1/a.mkv: credits S04E07" in log


def test_log_says_where_the_time_of_a_reading_went():
    file, found, log = VideoFile(Path("/x/a.mkv"), "", 1, 1), Screen((ScreenLine("FOG", 2.0),)), []
    found.work = "3 frames read in 1.0"
    clues = {file.key: FileClues(None, "", "")}
    add_reading(clues, [file], "screen", lambda path: found, "Reading", "read the picture",
                lambda *saved: None, log.append, lambda *progress: None)
    assert clues[file.key].screen == (ScreenLine("FOG", 2.0),)
    assert log[0].startswith("a.mkv: read the picture (") and log[0].endswith(" seconds: 3 frames read in 1.0)")


def test_log_has_no_dialogue(encoded):
    encoded.add(f"{D1}/a.mkv", None)
    encoded.screen["a.mkv"] = (ScreenLine("SOMETHING PRIVATE", 1.0),)
    encoded.speech["a.mkv"] = talk(3)
    log = encoded.log(encoded.go())
    assert "SOMETHING PRIVATE" not in log
    assert not any(line in log for line in talk(3).splitlines() if len(line) > 12 and "-->" not in line)


def test_five_tries_not_claimed_for_duplicates(world):
    world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 3)
    assert "Tried 5" not in world.log(world.go())


# --- more than one version of an episode's subtitles

def test_second_version_replaces_a_bad_first_and_is_kept(world):
    world.store.save_reference(7589, "S04E03", talk(70), "Dud")  # matches nothing
    world.add(f"{D1}/a.mkv", 3)
    batch = world.go()
    assert world.source.fetched == [] and world.source.others == ["S04E03"]
    assert [r.release for r in world.store.get_references(7589, "S04E03")] == [
        "Dud", "Other.S04E03"]
    assert world.store.results(batch)[0]["results"][0].strong
    world.go()
    assert len(world.source.others) == 1


def test_no_second_version_is_remembered(world):
    world.store.save_reference(7589, "S04E03", talk(70), "Dud")  # matches nothing
    world.add(f"{D1}/a.mkv", 3)
    asked, fetch = [], world.source.fetch
    world.source.fetch = lambda tmdb_id, episode, skip=(), named=None: (
        asked.append(skip) if skip else fetch(tmdb_id, episode))
    batch = world.go()
    world.go()
    assert asked == [{"Dud"}] and "No other subtitles exist for S04E03" in world.log(batch)
    [result] = world.store.results(batch)[0]["results"]
    assert not result.likely and not result.strong


def test_misfiled_subtitles_are_replaced_and_logged(encoded):
    encoded.tmdb = FakeTmdb(credits=True)
    encoded.add(f"{D1}/a.mkv", 7)
    encoded.screen["a.mkv"] = credits_on_screen(4, 7)
    encoded.add(f"{D1}/b.mkv", 9)
    encoded.store.save_reference(7589, "S04E09", talk(7), "Wrong.Label")
    batch = encoded.go()
    a, b = encoded.store.results(batch)[0]["results"]
    assert a.strong and a.episode.number == 7
    assert "S04E09: some subtitles listed for it seem to belong to another episode" in encoded.log(batch)
    assert b.likely and b.episode.number == 9


# --- the review list

def test_results_reach_the_review_list(world):
    world.add("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", 1)
    batch = world.go()
    [row] = world.store.review_rows()
    assert (row.batch_id, row.result.episode.code, row.file.folder) == (
        batch, "S04E01", "ATLANTIC_LIGHTHOUSES_S4D1")
    assert {name: row.group[name] for name in ("tmdb_id", "show", "seasons", "folders")} == {
        "tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4],
        "folders": ["ATLANTIC_LIGHTHOUSES_S4D1"]}


def pick_first(world):
    [row] = [r for r in world.store.review_rows() if r.file.path.name == "a.mkv"]
    world.store.set_pick(row.id, Pick((Episode(4, 9, "Nine", "", None),)))
    return row


def test_picked_file_is_not_matched_or_downloaded_for(world):
    world.tmdb.overviews = False
    world.source.remaining = 0
    world.add("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", 1)
    world.go()
    before = pick_first(world)
    world.source.remaining = 100
    log = world.log(world.go())
    [row] = world.store.review_rows()
    assert world.source.fetched == [] and row.batch_id == before.batch_id
    assert "a.mkv: you chose S04E09" in log


def test_picked_file_leaves_the_rest_to_be_matched(world):
    for name, seed in (("a", 1), ("b", 2)):
        world.add(f"ATLANTIC_LIGHTHOUSES_S4D1/{name}.mkv", seed)
    world.go()
    pick_first(world)
    batch = world.go()
    rows = {r.file.path.name: r for r in world.store.review_rows()}
    assert rows["b.mkv"].batch_id == batch and rows["b.mkv"].result.strong
    assert rows["a.mkv"].pick


def test_unreadable_file_still_gets_a_review_row(world):
    world.growing = {world.add("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", 1)}
    world.go()
    [row] = world.store.review_rows()
    assert not row.result.strong and "copied" in row.result.reason


def test_picked_episode_is_kept_when_matching_fails(world):
    world.add("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", 1)
    world.go()
    pick_first(world)
    world.tmdb.broken = (7589,)
    world.go()
    [row] = world.store.review_rows()
    assert row.pick.episodes[0].code == "S04E09" and row.result.episode.code == "S04E01"


# --- continuing after the daily limit

class Clock:
    """Time that moves only when told to, and the timers waiting on it."""

    def __init__(self, monkeypatch):
        self.now, self.timers = 1_000_000.0, []
        monkeypatch.setattr("mediasleuth.runner.time.time", lambda: self.now)
        monkeypatch.setattr("mediasleuth.runner.threading.Timer", self.timer)

    def timer(self, delay, work):
        timer = SimpleNamespace(at=self.now + delay, work=work, daemon=False, live=False)
        timer.start = lambda: setattr(timer, "live", True)
        timer.cancel = lambda: setattr(timer, "live", False)
        self.timers.append(timer)
        return timer

    @property
    def live(self):
        return [t for t in self.timers if t.live]

    def pass_to(self, when, runner):
        while self.live and self.live[0].at <= when:
            timer = self.live[0]
            self.now, timer.live = timer.at, False
            timer.work()
            if runner._thread:
                runner._thread.join()
        self.now = when


@pytest.fixture
def limited(world, monkeypatch):
    """A finished batch with one Strong file, and one waiting for subtitles for an hour."""
    clock = Clock(monkeypatch)
    world.clock, world.reset = clock, clock.now + 3600
    world.store.set_setting("continue_waiting", "1")
    world.sure, world.waits = world.add(f"{D1}/a.mkv", None), world.add(f"{D1}/b.mkv", 2)
    world.screen["a.mkv"] = (ScreenLine("THE B. TEAM", 2.0),)
    world.source = FakeSource(limit=0, resets_utc=world.reset)
    world.app = world.runner()

    def start(**options):
        world.app.start(**options)
        world.app._thread.join()
    world.start = start
    return world


def kinds(world):
    return {row.file.key: row.result.reason for row in world.store.review_rows()}


def test_continue_runs_only_waiting_files(limited):
    limited.start()
    assert kinds(limited)[limited.waits] == "Waiting for subtitles"
    first = limited.store.latest_batch_id()
    limited.clock.pass_to(limited.reset + 30, limited.app)
    assert limited.store.latest_batch_id() == first  # not before the extra minute
    limited.source.remaining = 100
    limited.clock.pass_to(limited.reset + 200, limited.app)
    second = limited.store.latest_batch_id()
    assert second == first + 1 and kinds(limited)[limited.waits] != "Waiting for subtitles"
    assert {row.file.key: row.batch_id for row in limited.store.review_rows()}[limited.waits] == second
    assert "Matching 1 chosen files again" in limited.log(second)
    assert limited.clock.live == []


def test_continue_is_off_until_chosen(limited):
    limited.store.set_setting("continue_waiting", "")
    limited.start()
    assert limited.clock.live == [] and limited.app.continues_at is None
    limited.store.set_setting("continue_waiting", "1")
    limited.app.set_timer()
    assert limited.app.continues_at == limited.reset + 60
    limited.store.set_setting("continue_waiting", "")
    limited.app.set_timer()
    assert limited.clock.live == [] and limited.app.continues_at is None


def test_no_reset_time_schedules_nothing(limited):
    limited.source.resets_utc = None
    limited.start()
    assert limited.clock.live == [] and limited.app.continues_at is None


def test_nothing_waiting_schedules_nothing(limited):
    Path(limited.waits).unlink()
    limited.start()
    assert limited.clock.live == []


def test_continue_waits_when_moves_are_running(limited):
    limited.start()
    first = limited.store.latest_batch_id()
    limited.source.remaining = 100
    limited.app._busy.acquire()
    limited.clock.pass_to(limited.reset + 300, limited.app)
    assert limited.store.latest_batch_id() == first and len(limited.clock.live) == 1
    limited.app._busy.release()
    limited.clock.pass_to(limited.reset + 500, limited.app)
    assert limited.store.latest_batch_id() == first + 1


def test_a_new_go_replaces_the_timer(limited):
    limited.start()
    limited.source.resets_utc = limited.reset + 1000
    limited.start()
    assert len(limited.clock.live) == 1 and limited.app.continues_at == limited.reset + 1060


def test_reset_time_is_remembered_when_a_new_go_learns_none(limited):
    limited.start()
    limited.source.resets_utc = None
    limited.start()
    assert limited.app.continues_at == limited.reset + 60


def test_still_limited_after_continuing_does_not_loop(limited):
    limited.start()
    limited.source.resets_utc = None
    limited.clock.pass_to(limited.reset + 10_000, limited.app)
    assert limited.clock.live == [] and limited.store.latest_batch_id() == 2


def test_continue_never_moves_files(limited):
    limited.start()
    limited.source.remaining = 100
    limited.clock.pass_to(limited.reset + 200, limited.app)
    assert Path(limited.sure).exists() and Path(limited.waits).exists()
    assert limited.store.moves() == []


# --- the folder of a show the user already has

def library_world(world, files, name="Atlantic Lighthouses"):
    """A show's folder. `files` gives each file's place and the episode it really holds."""
    root = world.input.parent / "TV Shows" / name
    for place, seed in files.items():
        path = root / place
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video")
        world.dialogue[str(path)] = seed
    return root


def test_seasons_are_matched_together(world):
    root = library_world(world, {"Season 03/a.mkv": 301, "Season 04/b.mkv": 2, "Specials/c.mkv": 5})
    group = library_group(read_show(root), world.store, world.tmdb)
    assert group.ready and group.seasons == (3, 4) and len(group.files) == 2
    assert (group.title, group.tmdb_id, group.names_in) == (
        "Atlantic Lighthouses, Seasons 3, 4", 7589, str(root))


def test_without_season_folders_every_regular_season_is_used(world):
    root = library_world(world, {"a.mkv": 1})
    world.tmdb.seasons = lambda _: [{"number": n, "episodes": 9, "name": ""} for n in (0, 1, 2)]
    assert library_group(read_show(root), world.store, world.tmdb).seasons == (1, 2)


def test_show_or_season_that_is_not_found_is_not_ready(world):
    root = library_world(world, {"a.mkv": 1}, "Unknown Show")
    assert "Choose the show" in library_group(read_show(root), world.store, world.tmdb).problem
    root = library_world(world, {"Season 09/a.mkv": 1})
    group = library_group(read_show(root), world.store, world.tmdb)
    assert not group.ready and "season" in group.problem


def test_choice_does_not_clash_with_a_disc_folder(world):
    root = library_world(world, {"Season 04/a.mkv": 1})
    world.add("Atlantic Lighthouses/a.mkv", 1)
    world.store.set_choice("Atlantic Lighthouses", {"tmdb_id": 1437, "show": "Foxtail", "seasons": [1]})
    assert library_group(read_show(root), world.store, world.tmdb).tmdb_id == 7589
    world.store.set_choice(str(root), {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [2]})
    assert library_group(read_show(root), world.store, world.tmdb).seasons == (2,)
    assert [g.tmdb_id for g in world.groups()] == [1437]


def test_matching_a_show_uses_saved_clues_and_the_same_caps(world):
    root = library_world(world, {"Season 04/a.mkv": 3, "Season 04/b.mkv": 4})
    batch = world.go(names_in=root)
    [entry] = world.store.results(batch)
    assert [(r.episode.number, r.strong) for r in entry["results"]] == [(3, True), (4, True)]
    assert entry["group"]["names_in"] == str(root) and world.source.fetched == ["S04E03", "S04E04"]
    world.go(names_in=root)
    assert sorted(world.read) == ["a.mkv", "b.mkv"] and len(world.source.fetched) == 2


def test_matching_a_show_leaves_input_rows_alone(world):
    world.add(f"{D1}/x.mkv", 1)
    world.go()
    before = world.store.review_rows()
    root = library_world(world, {"Season 04/a.mkv": 3})
    world.go(names_in=root)
    rows = world.store.review_rows()
    assert before[0] in rows and len(rows) == 2
    assert {row.file.folder for row in rows} == {D1, "Season 04"}


def test_matching_writes_nothing_to_the_folder(world):
    root = library_world(world, {"Season 04/a.mkv": 3})
    before = [(p, p.stat().st_mtime_ns) for p in sorted(root.rglob("*"))]
    world.go(names_in=root)
    assert [(p, p.stat().st_mtime_ns) for p in sorted(root.rglob("*"))] == before


def test_existing_names_do_not_change_the_match(world):
    names = [f"Season 04/Atlantic Lighthouses - S04E{n:02d} - Title {n}.mkv" for n in (1, 2, 3)]
    for shift in range(3):
        root = library_world(world, {name: 1 + (n + shift) % 3 for n, name in enumerate(names)},
                             "Atlantic Lighthouses")
        for path in root.rglob("*.mkv"):  # a new file each time, so no clue is left over
            path.write_bytes(b"video" * (shift + 2))
        batch = world.go(names_in=root)
        [entry] = world.store.results(batch)
        assert [r.episode.number for r in entry["results"]] == [1 + (n + shift) % 3 for n in range(3)]


def test_a_match_of_a_show_notes_what_waits_for_the_user(world):
    name = "Season 04/Atlantic Lighthouses - S04E{0:02d} - Title {0}.mkv".format
    root = library_world(world, {name(1): 2, name(2): 1, name(3): 3})
    world.store.set_setting("names_dir", str(root))
    world.go(names_in=root)
    noted = names_waiting(world.store)
    assert (noted.show, noted.wrong, noted.unsure) == ("Atlantic Lighthouses", 2, 0)
    for number, seed in ((1, 1), (2, 2)):
        path = root / name(number)
        path.write_bytes(b"another video")
        world.dialogue[str(path)] = seed
    world.go(names_in=root)
    assert names_waiting(world.store) is None


@pytest.mark.parametrize("claimed", [False, True])
def test_the_log_says_when_a_file_keeps_its_name(world, monkeypatch, claimed):
    name, other = (f"Season 04/Atlantic Lighthouses - S04E{n:02d} - Title {n}.mkv" for n in (1, 2))
    root = library_world(world, {name: 40, other: 2})

    def weak(files, episodes, *_):
        first, second = files
        sure = episodes[0 if claimed else 1]
        return Outcome([MatchResult(first, episodes[8], False, 0.0, None, 0.0, NOTHING_COMPARED),
                        MatchResult(second, sure, True, 0.6, None, 0.0, "Dialogue matches")], [], False,
                       dict.fromkeys(files, ()))
    monkeypatch.setattr("mediasleuth.runner.match_with_downloads", weak)
    log = world.log(world.go(names_in=root))
    verdict = f"{name}: S04E09, unsure. {NOTHING_COMPARED}"
    keeps = ". The file keeps its name, because no other file claims its episode"
    assert verdict in log and log.count(keeps) == (0 if claimed else 1) and (claimed or verdict + keeps in log)
    assert [change.kept for change in show_changes(read_show(root), world.store)] == [not claimed, False]


def test_files_being_renamed_are_not_matched(world):
    root = library_world(world, {"Season 04/a.mkv": 3, "Season 04/b.mkv": 4})
    world.store.open_names = lambda: {name_key(root / "Season 04/a.mkv")}
    world.go(names_in=root)
    assert world.read == ["b.mkv"]


def test_a_folder_that_is_not_a_show_fails_with_the_reason(world):
    root = library_world(world, {"Season 04/a.mkv": 3})
    batch = world.go(names_in=root.parent)
    assert world.store.batch(batch)["status"] == "failed"
    assert "holds shows" in world.log(batch)


# --- two services

class NoneFor(FakeSource):
    """Has nothing for some episodes."""

    def __init__(self, *numbers, **options):
        super().__init__(**options)
        self.numbers = numbers

    def fetch(self, tmdb_id, episode, skip=(), named=None):
        return None if episode.number in self.numbers else super().fetch(tmdb_id, episode, skip, named)


def with_free(world, free, key=True):
    runner = Runner(world.store, lambda: world.tmdb, world.make_source, world.read_clues, lambda files: world.growing,
                    world.read_screen, world.read_speech, make_free=lambda: free, has_key=lambda: key)
    batch = world.store.start_batch()
    runner.run(batch)
    return batch


def test_a_show_matches_without_a_key(world):
    world.add(f"{D1}/a.mkv", 1)
    world.add(f"{D1}/b.mkv", 2)
    with_free(world, FakeSource(), key=False)
    assert world.logins == 0
    assert [r.result.strong for r in world.store.review_rows()] == [True, True]


def test_the_limit_of_one_service_does_not_stop_the_files_the_other_can_settle(world):
    world.tmdb = FakeTmdb(overviews=False)
    world.source = FakeSource(limit=0)
    world.add(f"{D1}/a.mkv", 1)
    world.add(f"{D1}/b.mkv", 3)
    with_free(world, NoneFor(1))
    found = {r.file.path.name: r.result for r in world.store.review_rows()}
    assert found["b.mkv"].episode.number == 3 and found["b.mkv"].reason != WAITING
    assert found["a.mkv"].reason == WAITING


def test_without_a_key_a_file_ends_unsure_and_notes_that_one_could_help(world):
    world.tmdb = FakeTmdb(overviews=False)
    world.add(f"{D1}/a.mkv", 1)
    with_free(world, NoneFor(*range(1, 16)), key=False)
    [row] = world.store.review_rows()
    assert row.result.reason != WAITING and not row.result.strong and row.group["wants_key"] and not row.group["stopped"]


def test_opensubtitles_settles_what_subvault_leaves_unsure(world):
    world.tmdb = FakeTmdb(overviews=False)
    world.add(f"{D1}/a.mkv", 3)
    world.store.save_reference(7589, "S04E03", talk(70), "Subvault wrong [x]")
    with_free(world, NoneFor(*range(1, 20)))
    [found] = [r.result for r in world.store.review_rows()]
    assert found.episode.number == 3 and "S04E03" in world.source.fetched + world.source.others


def test_subvault_is_not_asked_when_it_is_off(world):
    free = FakeSource()
    world.add(f"{D1}/a.mkv", 1)
    world.store.set_setting("use_subvault", "0")
    with_free(world, free)
    assert free.fetched == [] and world.source.fetched
