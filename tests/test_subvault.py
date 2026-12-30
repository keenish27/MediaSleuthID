import httpx
import pytest

from helpers import talk
from mediasleuth import subvault
from mediasleuth.models import Episode, Movie, NoUsableSubtitles
from mediasleuth.subvault import BUSY, DOWN, Subvault
from mediasleuth.tmdb import USER_AGENT, ServiceError

SHOW = {"id": "show1", "name": "Atlantic Lighthouses", "tvDbId": 99, "tmdbId": 7589}
EPISODE = Episode(4, 3, "Island Takers", "", 31)


def file(id, downloads=1, **more):
    return {"subtitleId": id, "version": "DVDRip", "completed": True, "language": "English", "downloadCount": downloads} | more


def listed(number, *files, title=""):
    return {"season": 4, "number": number, "title": title, "subtitles": list(files)}


class Service:
    def __init__(self, *episodes, shows=(SHOW,), texts=None):
        self.episodes, self.shows, self.texts = episodes, shows, texts or {}
        self.asked, self.before, self.agents = [], [], set()  # before: replies used up first

    def __call__(self, request):
        path = request.url.path
        assert request.url.host == "api.subvault.tv" and request.url.scheme == "https"
        self.asked.append(path)
        self.agents.add(request.headers["User-Agent"])
        if self.before:
            return self.before.pop(0)
        if path.startswith("/shows/external/tvdb/"):
            return httpx.Response(200, json={"shows": list(self.shows)}) if self.shows else httpx.Response(404, json="none")
        if path.startswith("/shows/"):
            return httpx.Response(200, json={"episodes": list(self.episodes)})
        return httpx.Response(200, text=self.texts.get(path.split("/")[-1], talk(3)))

    @property
    def downloads(self):
        return [path.split("/")[-1] for path in self.asked if "/download/" in path]


def source(service, waits=None, tvdb=99):
    return Subvault(lambda tmdb_id: tvdb, httpx.Client(transport=httpx.MockTransport(service)),
                    (waits if waits is not None else []).append)


def titles(**by_title):
    return lambda name: [code for title, code in by_title.items() if title in name]


def test_the_most_downloaded_file_of_the_episode_comes_first():
    service = Service(listed(2, file("a", 90)), listed(3, file("b", 1), file("c", 8)))
    found = source(service).fetch(7589, EPISODE)
    assert found.srt == talk(3) and found.release == "Subvault DVDRip [c]"
    assert service.asked == ["/shows/external/tvdb/99", "/shows/show1/4/en", "/subtitles/download/c"]
    assert service.agents == {USER_AGENT}


def test_a_show_and_its_season_are_looked_up_once():
    service = Service(listed(3, file("b")), listed(4, file("c")))
    subs = source(service)
    subs.fetch(7589, EPISODE)
    subs.fetch(7589, Episode(4, 4, "Other", "", 31))
    assert len(service.asked) == 4


def test_a_version_that_is_saved_already_is_passed_over():
    service = Service(listed(3, file("b", 9), file("c", 8)))
    assert source(service).fetch(7589, EPISODE, {"Subvault DVDRip [b]"}).release == "Subvault DVDRip [c]"


@pytest.mark.parametrize("unwanted", [{"completed": False}, {"language": "French"}, {"subtitleId": "../../x"}, {"subtitleId": None}])
def test_files_that_cannot_be_used_are_not_asked_for(unwanted):
    service = Service(listed(3, file("b", **{"downloadCount": 1} | unwanted)))
    assert source(service).fetch(7589, EPISODE) is None and not service.downloads


def test_a_file_with_only_the_foreign_lines_is_passed_over_and_not_fetched_twice():
    few = "1\n00:00:01,000 --> 00:00:02,000\n[Some words in another language]\n"
    service = Service(listed(3, file("few", 9), file("whole", 1)), texts={"few": few})
    subs = source(service)
    assert subs.fetch(7589, EPISODE).release.endswith("[whole]")
    with pytest.raises(NoUsableSubtitles):
        subs.fetch(7589, EPISODE, {"Subvault DVDRip [whole]"})
    assert service.downloads == ["few", "whole"]


def test_a_title_in_the_list_counts_for_more_than_the_number():
    service = Service(listed(3, file("b"), title="Harbor Nights"), listed(9, file("c"), title="Island Takers"))
    named = titles(**{"Island Takers": "S04E03", "Harbor Nights": "S04E09"})
    assert source(service).fetch(7589, EPISODE, named=named).release.endswith("[c]")


def test_a_number_that_belongs_to_another_title_is_not_used():
    service = Service(listed(3, file("b"), title="Harbor Nights"))
    assert source(service).fetch(7589, EPISODE, named=titles(**{"Harbor Nights": "S04E09"})) is None


@pytest.mark.parametrize("shows, tvdb", [((), 99), ((SHOW | {"tmdbId": 5},), 99), ((SHOW | {"id": "a/b"},), 99), ((SHOW,), None)])
def test_a_show_it_does_not_have(shows, tvdb):
    service = Service(listed(3, file("b")), shows=shows)
    assert source(service, tvdb=tvdb).fetch(7589, EPISODE) is None
    assert not service.downloads


def test_movies_are_never_asked_for():
    service = Service()
    assert source(service).fetch(5, Movie(5, "A Movie", "2001", "", 90, ())) is None
    assert not service.asked


def test_it_waits_as_long_as_the_service_asks_and_then_goes_on():
    service, waits = Service(listed(3, file("b"))), []
    service.before = [httpx.Response(429, headers={"Retry-After": "7"})]
    assert source(service, waits).fetch(7589, EPISODE) and 7 in waits


def test_it_gives_up_when_it_is_still_limited():
    service, waits = Service(), []
    service.before = [httpx.Response(429, headers={"Retry-After": "99999"}), httpx.Response(429)]
    with pytest.raises(ServiceError, match=BUSY):
        source(service, waits).fetch(7589, EPISODE)
    assert max(waits) == subvault.LONGEST_WAIT_S


@pytest.mark.parametrize("reply", [httpx.Response(500), httpx.Response(200, text="<html>"), httpx.Response(200, json=[]),
                                   httpx.Response(302, headers={"Location": "https://example.com"})])
def test_a_reply_that_makes_no_sense_means_it_is_down(reply):
    service = Service()
    service.before = [reply]
    with pytest.raises(ServiceError, match=DOWN):
        source(service).fetch(7589, EPISODE)


def test_requests_are_a_second_apart():
    service, waits = Service(listed(3, file("b"))), []
    source(service, waits).fetch(7589, EPISODE)
    assert waits[0] == 0 and all(0.9 < wait <= 1 for wait in waits[1:])
