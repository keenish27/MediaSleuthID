"""Matching movies from start to finish, with made-up files and services."""

from pathlib import Path

import pytest

from helpers import talk
from mediasleuth.matching import WAITING
from mediasleuth.models import Episode, FileClues, MatchResult, Movie, Pick, Reference, ScreenLine
from mediasleuth.movies import ANOTHER_EDITION
from mediasleuth.opensubs import QuotaReached
from mediasleuth.scan import scan_input
from mediasleuth.tmdb import ServiceError
from test_runner import D1, World

HARBOR = Movie(1, "Quiet Harbor", "1999", "", 120)
MOUNTAIN = Movie(2, "Loud Mountain", "1995", "", 95)
TITLE = {HARBOR: (ScreenLine("QUIET HARBOR", 2.0),), MOUNTAIN: (ScreenLine("LOUD MOUNTAIN", 2.0),)}


class MovieSource:
    """Subtitles of each movie: talk(its number)."""

    def __init__(self):
        self.remaining, self.fetched = 20, []

    def fetch(self, tmdb_id, movie, skip=(), named=None):
        if self.remaining <= 0:
            raise QuotaReached("7 hours")
        self.remaining -= 1
        self.fetched.append(movie.title)
        return Reference(talk(tmdb_id), movie.title)


class Movies(World):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.store.set_setting("confirm_likely", "")
        self.store.set_choice("", {"kind": "movie"})
        self.store.set_choice("Films", {"kind": "movie"})
        self.minutes, self.source = {}, MovieSource()
        self.tmdb.candidates = self.candidates
        self.asked, self.down = [], ""

    def candidates(self, names):
        self.asked.append(tuple(names))
        if self.down:
            raise ServiceError(self.down)
        text = " ".join(names).lower()
        return [m for m in (HARBOR, MOUNTAIN) if m.title.split()[1].lower() in text or "both" in text]

    def film(self, name, minutes=120, screen=(), spoken=None):
        (self.input / name).parent.mkdir(parents=True, exist_ok=True)
        path = self.add(name, None)
        self.minutes[path] = minutes
        self.screen[Path(name).name] = screen
        self.speech[Path(name).name] = talk(spoken) if spoken else ""
        return path

    def read_clues(self, path):
        if str(path) not in self.minutes:
            return super().read_clues(path)
        self.read.append(path.name)
        return FileClues(self.minutes[str(path)] * 60.0, "", "No English text subtitles")

    def found(self):
        return {row.file.path.name: row.result for row in self.store.review_rows()}


@pytest.fixture
def movies(tmp_path):
    return Movies(tmp_path)


def test_movie_is_matched_by_title_and_length_without_speech_or_download(movies):
    movies.film("harbor.mkv", screen=TITLE[HARBOR])
    batch = movies.go()
    result = movies.found()["harbor.mkv"]
    assert result.strong and result.episode == HARBOR
    assert movies.steps == ["picture harbor.mkv"] and movies.source.fetched == []
    [entry] = movies.store.results(batch)
    assert (entry["group"]["title"], entry["group"]["kind"], entry["results"]) == ("Movies", "movie", [result])
    assert "harbor.mkv: Quiet Harbor (1999), strong" in movies.log(batch)
    assert "movie-1" not in movies.log(batch)


def test_unsure_movie_is_listened_to_then_confirmed_by_subtitles(movies):
    movies.film("both.mkv", spoken=1)
    batch = movies.go()
    assert movies.found()["both.mkv"].strong and movies.found()["both.mkv"].episode == HARBOR
    assert movies.steps == ["picture both.mkv", "speech both.mkv"]
    assert movies.source.fetched == ["Quiet Harbor"]
    assert "Downloaded subtitles for Quiet Harbor (1999)" in movies.log(batch)


def test_second_movie_is_tried_when_the_first_does_not_match(movies):
    movies.film("both.mkv", minutes=119, spoken=2)
    movies.go()
    assert movies.source.fetched == ["Quiet Harbor", "Loud Mountain"]
    assert movies.found()["both.mkv"].episode == MOUNTAIN


def test_folder_name_is_used_when_the_file_name_says_nothing(movies):
    movies.film("Films/Harbor/D1_t00.mkv", screen=TITLE[HARBOR])
    movies.go()
    assert movies.asked == [("D1_t00", "Harbor")]
    assert movies.found()["D1_t00.mkv"].strong


def test_extra_beside_the_movie_uses_no_speech_or_download(movies):
    movies.film("Films/Harbor/t00.mkv", screen=TITLE[HARBOR])
    movies.film("Films/Harbor/t01.mkv", minutes=6, spoken=1)
    movies.go()
    assert movies.found()["t00.mkv"].strong and movies.found()["t01.mkv"].episode is None
    assert "speech t01.mkv" not in movies.steps and movies.source.fetched == []


def test_likely_movie_downloads_only_with_the_setting_on(movies):
    movies.film("harbor.mkv", minutes=140, screen=TITLE[HARBOR], spoken=1)
    movies.go()
    assert movies.found()["harbor.mkv"].likely and movies.source.fetched == []
    movies.store.set_setting("confirm_likely", "1")
    movies.go()
    assert movies.found()["harbor.mkv"].strong and movies.source.fetched == ["Quiet Harbor"]


def test_download_limit_leaves_the_movie_waiting_and_the_rest_carry_on(movies):
    movies.source.remaining = 0
    movies.film("both.mkv", spoken=1)
    movies.film("mountain.mkv", minutes=95, screen=TITLE[MOUNTAIN])
    batch = movies.go()
    assert movies.found()["both.mkv"].reason == WAITING and not movies.found()["both.mkv"].likely
    assert movies.found()["mountain.mkv"].strong
    assert movies.store.results(batch)[0]["group"]["resets_at"] == "7 hours"


def test_nameless_file_says_to_choose(movies):
    movies.film("D1_t00.mkv", screen=TITLE[HARBOR])
    movies.film("Films/Foo.mkv")
    movies.go()
    assert movies.found()["D1_t00.mkv"].reason == ("The file and folder names don't say which movie this is. "
                                                   "Choose it yourself.")
    assert movies.found()["Foo.mkv"].reason == "TMDB has no movie called “Foo”. Choose it yourself."
    assert "picture D1_t00.mkv" in movies.steps  # its text helps the user recognise it
    assert not [step for step in movies.steps if step.startswith("speech")]


def test_tmdb_down_gives_a_reason_and_the_batch_finishes(movies):
    movies.film("harbor.mkv")
    movies.down = "TMDB isn't responding. Try again later."
    batch = movies.go()
    assert movies.found()["harbor.mkv"].reason == movies.down
    assert movies.store.batch(batch)["status"] == "done"


def test_shows_and_movies_run_in_one_batch(movies):
    movies.save_both(3)
    movies.add(f"{D1}/a.mkv", 3)
    movies.film("harbor.mkv", screen=TITLE[HARBOR])
    batch = movies.go()
    assert [e["group"]["title"] for e in movies.store.results(batch)] == [
        "Atlantic Lighthouses, Season 4", "Movies"]
    assert movies.found()["a.mkv"].episode.code == "S04E03" and movies.found()["harbor.mkv"].episode == HARBOR


def test_chosen_movie_is_not_matched_again(movies):
    movies.film("harbor.mkv", screen=TITLE[HARBOR])
    movies.go()
    [row] = movies.store.review_rows()
    movies.store.set_pick(row.id, Pick((MOUNTAIN,)))
    movies.asked.clear()
    batch = movies.go()
    assert movies.asked == [] and "harbor.mkv: you chose Loud Mountain (1995)" in movies.log(batch)


def test_running_one_movie_again_leaves_the_others_as_they_are(movies):
    unsure = movies.film("both.mkv")
    movies.film("harbor.mkv", screen=TITLE[HARBOR])
    movies.film("mountain.mkv", minutes=50)
    first = movies.go()
    again = movies.go(only={unsure})
    batches = {row.file.path.name: row.batch_id for row in movies.store.review_rows()}
    assert batches == {"both.mkv": again, "harbor.mkv": first, "mountain.mkv": first}


def test_two_files_of_one_movie_name_each_other(movies):
    for name in ("harbor 1.mkv", "harbor 2.mkv"):
        movies.film(name, screen=TITLE[HARBOR])
    movies.go()
    assert {r.reason for r in movies.found().values()} == {f"Same movie as harbor 1.mkv. {ANOTHER_EDITION}",
                                                           f"Same movie as harbor 2.mkv. {ANOTHER_EDITION}"}


def test_second_run_reads_and_downloads_nothing_again(movies):
    movies.film("both.mkv", spoken=1)
    movies.go()
    before = movies.found()
    movies.steps.clear(), movies.source.fetched.clear()
    movies.go()
    assert movies.found() == before and movies.steps == movies.source.fetched == []


def test_unreadable_picture_is_tried_again_next_time(movies):
    movies.film("harbor.mkv", screen="fail: no picture")
    movies.go()
    assert not movies.found()["harbor.mkv"].strong
    movies.screen["harbor.mkv"] = TITLE[HARBOR]
    movies.go()
    assert movies.found()["harbor.mkv"].strong


def test_speech_can_be_turned_off(movies):
    movies.store.set_setting("use_speech", "0")
    movies.film("both.mkv", spoken=1)
    movies.go()
    assert movies.steps == ["picture both.mkv"] and movies.source.fetched == []


def test_not_compared_belongs_to_each_file(movies):
    movies.film("both.mkv", spoken=1)
    movies.film("mountain.mkv", minutes=100, screen=TITLE[MOUNTAIN])
    movies.go()
    missing = {row.file.path.name: row.group["missing_references"] for row in movies.store.review_rows()}
    assert missing == {"both.mkv": ["Loud Mountain (1995)"], "mountain.mkv": ["Loud Mountain (1995)"]}


def test_file_still_being_copied_is_skipped(movies):
    movies.growing = {movies.film("harbor.mkv", screen=TITLE[HARBOR])}
    movies.go()
    assert movies.found()["harbor.mkv"].reason.startswith("Skipped: still being copied") and movies.steps == []


def test_running_one_again_while_tmdb_is_down_keeps_the_other_matches(movies):
    unsure = movies.film("both.mkv")
    movies.film("harbor.mkv", screen=TITLE[HARBOR])
    movies.go()
    movies.down = "TMDB isn't responding. Try again later."
    movies.go(only={unsure})
    assert movies.found()["harbor.mkv"].strong and movies.found()["both.mkv"].reason == movies.down


def test_running_one_of_two_copies_again_still_names_the_other(movies):
    first, _ = (movies.film(f"harbor {n}.mkv", screen=TITLE[HARBOR]) for n in (1, 2))
    movies.go()
    movies.go(only={first})
    assert {r.reason for r in movies.found().values()} == {f"Same movie as harbor 1.mkv. {ANOTHER_EDITION}",
                                                           f"Same movie as harbor 2.mkv. {ANOTHER_EDITION}"}


def test_episode_chosen_before_the_folder_was_marked_is_dropped(movies):
    movies.store.clear_choice("Films")
    movies.film("Films/harbor.mkv", screen=TITLE[HARBOR])
    file = scan_input(movies.input)[0]
    movies.store.save_review(0, {"title": "Show", "tmdb_id": 7, "seasons": [1], "missing_references": []},
                             [file], [MatchResult(file.key, None, False, 0.0, None, 0.0, "r")])
    [row] = movies.store.review_rows()
    movies.store.set_pick(row.id, Pick((Episode(1, 1, "One", "", None),)))
    movies.store.set_choice("Films", {"kind": "movie"})
    batch = movies.go()
    [row] = movies.store.review_rows()
    assert row.pick is None and row.result.strong and row.result.episode == HARBOR
    assert row.group["kind"] == "movie" and "you chose" not in movies.log(batch)


def test_part_of_a_movie_is_never_matched_as_the_whole_or_by_its_length(movies):
    movies.film("Films/both (1999) - part 1.mkv", minutes=95, screen=TITLE[HARBOR], spoken=1)
    movies.film("Films/both (1999) - part 2.mkv", minutes=95, spoken=1)
    movies.go()
    one, two = (movies.found()[f"both (1999) - part {n}.mkv"] for n in (1, 2))
    assert one.episode == two.episode == HARBOR  # not the one that is 95 minutes long
    assert not any((one.strong, one.likely, two.strong, two.likely))
    assert "part 1" in one.reason and "part 2" in two.reason
    assert one.duration_s == 95 * 60
    assert movies.source.fetched == [] and not any("speech" in step for step in movies.steps)


def test_two_editions_of_a_movie_are_both_matched(movies):
    movies.film("Films/harbor.mkv", screen=TITLE[HARBOR])
    movies.film("Films/harbor {edition-Long Cut}.mkv", screen=TITLE[HARBOR])
    movies.go()
    assert [result.strong for result in movies.found().values()] == [True, True]
