"""Subtitles numbered in another order than TMDB's, such as one number for the two stories of a half hour."""

import json

import httpx
import pytest

from helpers import another, talk, talk_words, to_srt
from mediasleuth.matching import HOLDS_TWO, halves, match_with_downloads, solve, words
from mediasleuth.models import Episode, FileClues, Reference
from mediasleuth.screen import named_episodes
from test_opensubs import Service, connect, entry
from test_runner import D1, world  # noqa: F401

TITLES = ["The Paper Boat", "Two Left Shoes", "It's a Long, Long Way", "Garden Party", "Lanterns", "Pilot",
          "The Paper Boat Returns", "Low Tide (1)", "Low Tide (2)"]
STORIES = [Episode(1, n, title, "", 11) for n, title in enumerate(TITLES, 1)]


def both(first, second):
    return to_srt(talk_words(first) + talk_words(second))


def heard(number, minutes=11):
    return FileClues(minutes * 60, talk(number), None)


@pytest.mark.parametrize(("name", "numbers"), [
    ("Show.S01E09.Two.Left.Shoes.WEBRip", [2]),
    ("Show.S01E02b.Garden.Party.1080p.WEB", [4]),
    ("Show - 1x02 - Garden Party", [4]),
    ("Show.S01E02.Its.a.Long.Long.Way_Garden.Party.WEBRip.en[sdh]", [3, 4]),
    ("Show.S01E01-E02.The Paper Boat & Two Left Shoes", [1, 2]),
    ("Show.S01E04.The.Paper.Boat.Returns", [7]),  # not the shorter title that it starts with
    ("Show.S01E02.Garden.Partying.WEBRip", []),   # part of a word
    ("Show.S01E02.WEBRip.Garden.Party", []),      # not where a title stands
    ("Garden.Party.Show.WEBRip", []),
    ("Show.S01E02.Pilot.WEBRip", []),             # too short to trust
    ("Show.S01E02.Low.Tide.WEBRip", []),          # two episodes have this title
    ("Show.S01E02.1080p.WEBRip", []),
    ("", []),
])
def test_the_title_after_the_number_names_the_episode(name, numbers):
    assert [e.number for e in named_episodes(name, STORIES)] == numbers


def test_halves_splits_at_the_middle_of_the_time():
    first, second = halves(both(1, 2))
    assert (words(first), words(second)) == (talk_words(1), talk_words(2))
    assert halves("no times here") == ("no times here", "")


def test_subtitles_count_for_the_episode_in_their_name():
    r, = solve({"a": heard(4)}, STORIES, {"S01E02": Reference(talk(4), "Show.S01E02b.Garden.Party.WEB")})
    assert r.strong and r.episode.number == 4


def test_two_stories_under_one_number_are_told_apart():
    pair = Reference(both(3, 4), "Show.S01E02.Its.a.Long.Long.Way_Garden.Party.WEB")
    a, b = solve({"a": heard(3), "b": heard(4)}, STORIES, {"S01E02": pair})
    assert (a.episode.number, b.episode.number) == (3, 4) and a.likely and b.likely


def test_a_second_version_makes_them_sure():
    r, = solve({"a": heard(4)}, STORIES, {
        "S01E02": [Reference(both(3, 4), "Show.S01E02.Its.a.Long.Long.Way_Garden.Party.WEB")],
        "S01E09": [Reference(another(4), "Show.S01E02b.Garden.Party.WEB")]})
    assert r.strong and r.episode.number == 4


def test_a_file_with_both_stories_still_says_so():
    whole = FileClues(22 * 60, both(3, 4), None)
    r, = solve({"a": whole}, STORIES, {"S01E02": Reference(both(3, 4), "Show.S01E02.Its.a.Long.Long.Way_Garden.Party.WEB")})
    assert not r.strong and not r.likely and r.reason == HOLDS_TWO


def test_an_episode_whose_subtitles_were_anothers_is_asked_for_again():
    calls = []

    def other(episode):
        calls.append(episode.number)
        return Reference(talk(2), "Show.S01E01b.Two.Left.Shoes.WEB") if episode.number == 2 else None

    def first(episode):
        assert episode.number != 2, "these are saved already"

    saved = {"S01E02": [Reference(talk(4), "Show.S01E02b.Garden.Party.WEB")]}
    outcome = match_with_downloads({"a": heard(2)}, STORIES, saved, first, fetch_other=other)
    assert outcome.results[0].strong and outcome.results[0].episode.number == 2 and calls.count(2) == 1
    assert outcome.misnumbered == {"S01E02": ("S01E04",)} and {"S01E02", "S01E04"} <= outcome.compared


def test_a_second_version_that_is_known_not_to_exist_is_not_asked_for():
    saved = {"S01E02": [Reference(talk(4), "Show.S01E02b.Garden.Party.WEB")]}
    asked = []
    match_with_downloads({"a": heard(2)}, STORIES, saved, lambda episode: None, no_others={"S01E02"},
                         fetch_other=lambda episode: asked.append(episode.code))
    assert asked == []


# --- asking OpenSubtitles

class Listed(Service):
    """Answers for one episode number, or for a season a page at a time."""

    def __call__(self, request):
        if not request.url.path.endswith("/subtitles"):
            return super().__call__(request)
        self.requests.append(request)
        asked, page = request.url.params, int(request.url.params.get("page", 1))
        if asked.get("page") == "1" or list(asked) != sorted(asked):  # as the real service does
            return httpx.Response(301, headers={"Location": "/api/v1/subtitles"})
        found = [e for e in self.entries if "episode_number" not in asked
                 or e["attributes"]["feature_details"]["episode_number"] == int(asked["episode_number"])]
        shown = found[(page - 1) * 2:page * 2] if "episode_number" not in asked else found
        return httpx.Response(200, json={"total_pages": (len(found) + 1) // 2, "page": page, "data": shown})

    def downloaded(self):
        return [json.loads(r.content)["file_id"] for r in self.requests if r.url.path.endswith("/download")]

    def searches(self):
        return [r for r in self.requests if r.url.path.endswith("/subtitles")]


def listed(file_id, number, release, downloads=10):
    return entry(file_id, downloads, season=1, episode=number, release=release)


def named(release):
    return frozenset(e.code for e in named_episodes(release, STORIES))


def test_the_season_is_searched_by_title_when_the_number_is_anothers():
    service = Listed([listed(1, 2, "Show.S01E02b.Garden.Party.WEB", 90), listed(2, 2, "Show.S01E02.WEB", 80),
                      listed(3, 1, "Show.S01E01.WEB"), listed(4, 1, "Show.S01E01b.Two.Left.Shoes.WEB")])
    found = connect(service).fetch(7, STORIES[1], (), named)
    assert found.release == "Show.S01E01b.Two.Left.Shoes.WEB" and service.downloaded() == [4]


def test_nothing_is_downloaded_when_no_name_fits():
    service = Listed([listed(1, 2, "Show.S01E02b.Garden.Party.WEB")])
    assert connect(service).fetch(7, STORIES[1], (), named) is None and service.downloaded() == []


def test_the_right_title_comes_before_more_popular_files():
    service = Listed([listed(1, 2, "Show.S01E02.WEB", 90), listed(2, 2, "Show.S01E02.Two.Left.Shoes.WEB", 5)])
    assert connect(service).fetch(7, STORIES[1], (), named) and service.downloaded() == [2]
    assert len(service.searches()) == 1


def test_names_without_a_title_are_used_as_before():
    service = Listed([listed(1, 2, "Show.S01E02.WEB", 5), listed(2, 2, "Show.S01E02.HDTV", 90)])
    assert connect(service).fetch(7, STORIES[1], (), named) and service.downloaded() == [2]
    assert len(service.searches()) == 1


def test_every_page_of_a_season_is_read():
    service = Listed([listed(1, 2, "Show.S01E02b.Garden.Party.WEB"), listed(2, 5, "Show.S01E05.WEB"),
                      listed(3, 6, "Show.S01E06.WEB"), listed(4, 7, "Show.S01E07.Two.Left.Shoes.WEB")])
    assert connect(service).fetch(7, STORIES[1], (), named) and service.downloaded() == [4]
    assert [r.url.params.get("page") for r in service.searches()] == [None, None, "2"]


def test_a_season_is_listed_once():
    service = Listed([listed(1, 1, "Show.S01E01.Two.Left.Shoes.WEB"), listed(2, 5, "Show.S01E05.Garden.Party.WEB")])
    source = connect(service)
    assert source.fetch(7, STORIES[1], (), named) and source.fetch(7, STORIES[3], (), named)
    assert len([r for r in service.searches() if "episode_number" not in r.url.params]) == 1


# --- through the app

def paired(world, asked):  # noqa: F811
    """A source that has the season's episodes two to a file, and finds them by title."""
    def fetch(tmdb_id, episode, skip=(), named=None):
        asked.append(episode.code)
        first = episode.number - (episode.number + 1) % 2
        release = f"Show.S04E{first // 2 + 1:02d}.Title.{first}_Title.{first + 1}.WEB"
        return None if release in skip else Reference(both(first, first + 1), release)
    world.source.fetch = fetch


def test_the_app_uses_both_halves_and_never_asks_twice(world):  # noqa: F811
    asked = []
    paired(world, asked)
    world.add(f"{D1}/a.mkv", 3)
    world.add(f"{D1}/b.mkv", 4)
    batch = world.go()
    a, b = world.store.results(batch)[0]["results"]
    assert (a.episode.number, b.episode.number) == (3, 4)
    assert a.strong and b.strong  # their summaries fit too
    assert asked == ["S04E03"] and "different cut" not in world.log(batch)
    world.go()
    assert asked == ["S04E03"]


def test_getting_every_subtitle_gets_each_file_once(world):  # noqa: F811
    asked = []
    paired(world, asked)
    world.add(f"{D1}/a.mkv", 3)
    batch = world.go(fetch_all=True)
    assert asked == [f"S04E{n:02d}" for n in range(1, 16, 2)]
    assert world.store.results(batch)[0]["group"]["missing_references"] == []


def test_saved_subtitles_named_as_another_episode_are_used_for_it(world):  # noqa: F811
    world.store.save_reference(7589, "S04E09", talk(3), "Show.S04E09.Title.3.WEB")
    world.add(f"{D1}/a.mkv", 3)
    batch = world.go()
    [result] = world.store.results(batch)[0]["results"]
    assert result.strong and result.episode.number == 3 and world.source.fetched == []
    assert "S04E09: some subtitles listed for it are named as S04E03, so they were compared as that" in world.log(batch)
