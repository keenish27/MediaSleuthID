import logging

import httpx
import pytest

from mediasleuth.models import Credit, Episode, Movie
from mediasleuth.store import Store
from mediasleuth.tmdb import ServiceError, Tmdb

SEARCH = {"page": 1, "total_pages": 1, "total_results": 2, "results": [
    {"id": 7589, "name": "Atlantic Lighthouses", "original_name": "Atlantic Lighthouses",
     "first_air_date": "2003-10-05", "overview": "..."},
    {"id": 7, "name": "No Date", "original_name": "No Date", "first_air_date": "", "overview": ""}]}
SHOW = {"id": 7589, "name": "Atlantic Lighthouses", "seasons": [
    {"id": 1, "season_number": 0, "episode_count": 3, "name": "Specials"},
    {"id": 2, "season_number": 4, "episode_count": 15, "name": "Season 4"}]}
SEASON = {"id": 2, "season_number": 4, "episodes": [
    {"id": 10, "season_number": 4, "episode_number": 1, "name": "Flight of the Pelican",
     "overview": "Michael...", "runtime": 32},
    {"id": 11, "season_number": 4, "episode_number": 2, "name": "Borderline Peculiarities",
     "overview": None, "runtime": None}]}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "app.db")


class Service:
    """Stands in for the network; answers with a status and body, or an error."""

    def __init__(self, body=None, status=200, error=None):
        self.body, self.status, self.error, self.requests = body, status, error, []

    def __call__(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return httpx.Response(self.status, json=self.body)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


def test_search_maps_fields(store):
    service = Service(SEARCH)
    found = Tmdb("SECRET", store, service.client()).search_show("atlantic lighthouses")
    assert found == [{"id": 7589, "name": "Atlantic Lighthouses", "year": "2003"},
                     {"id": 7, "name": "No Date", "year": None}]
    request = service.requests[0]
    assert request.url.path == "/3/search/tv"
    assert request.url.params["query"] == "atlantic lighthouses"
    assert request.url.params["api_key"] == "SECRET"
    assert request.headers["User-Agent"] == "EpisodeMatcher v0.1"


def test_search_returns_at_most_six(store):
    body = {"results": [{"id": n, "name": str(n), "first_air_date": None} for n in range(20)]}
    assert len(Tmdb("k", store, Service(body).client()).search_show("x")) == 6


def test_seasons_maps_fields(store):
    service = Service(SHOW)
    assert Tmdb("k", store, service.client()).seasons(7589)[1] == {
        "number": 4, "episodes": 15, "name": "Season 4"}
    assert service.requests[0].url.path == "/3/tv/7589"


def test_episodes_maps_missing_runtime_to_none(store):
    service = Service(SEASON)
    episodes = Tmdb("k", store, service.client()).episodes(7589, 4)
    assert episodes == [Episode(4, 1, "Flight of the Pelican", "Michael...", 32),
                        Episode(4, 2, "Borderline Peculiarities", "", None)]
    assert service.requests[0].url.path == "/3/tv/7589/season/4"


def test_second_call_uses_cache(store):
    service = Service(SEASON)
    tmdb = Tmdb("k", store, service.client())
    assert tmdb.episodes(7589, 4) == tmdb.episodes(7589, 4)
    assert len(service.requests) == 1


def test_long_token_goes_in_header_not_url(store):
    service = Service(SEARCH)
    Tmdb("eyJabc", store, service.client()).search_show("x")
    request = service.requests[0]
    assert request.headers["Authorization"] == "Bearer eyJabc"
    assert "api_key" not in request.url.params


@pytest.mark.parametrize("status,text", [
    (401, "TMDB didn't accept the key. Check it in Settings."),
    (503, "TMDB isn't responding. Try again later.")])
def test_errors_are_plain_and_hide_key(store, status, text):
    tmdb = Tmdb("SECRET", store, Service({}, status).client())
    with pytest.raises(ServiceError) as e:
        tmdb.search_show("x")
    assert str(e.value) == text and "SECRET" not in repr(e.value) and e.value.__cause__ is None


def test_connection_error_is_plain(store):
    tmdb = Tmdb("SECRET", store, Service(error=httpx.ConnectError("api_key=SECRET")).client())
    with pytest.raises(ServiceError, match="isn't responding"):
        tmdb.search_show("x")


def test_page_that_is_not_json_is_plain(store):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(ServiceError, match="isn't responding"):
        Tmdb("k", store, client).search_show("x")


def test_without_key_old_saved_data_is_used(store, monkeypatch):
    Tmdb("k", store, Service(SEASON).client()).episodes(7589, 4)
    later = __import__("time").time() + 400 * 86400
    monkeypatch.setattr("mediasleuth.store.time.time", lambda: later)
    service = Service(SEASON)
    assert len(Tmdb(None, store, service.client()).episodes(7589, 4)) == 2
    assert service.requests == []


def test_without_key_or_saved_data_asks_for_key(store):
    with pytest.raises(ServiceError, match="Enter your TMDB key in Settings."):
        Tmdb(None, store, Service(SEARCH).client()).search_show("x")


def test_check_reports_a_bad_key(store):
    Tmdb("k", store, Service({"images": {}}).client()).check()
    with pytest.raises(ServiceError, match="didn't accept"):
        Tmdb("k", store, Service({}, 401).client()).check()


def test_key_is_not_in_the_cache_or_httpx_log(store, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    Tmdb("SECRET", store, Service(SEARCH).client()).search_show("x")
    assert "SECRET" not in caplog.text
    assert all(b"SECRET" not in p.read_bytes() for p in tmp_path.iterdir())


def test_token_with_a_curly_quote_is_plain(store):
    with pytest.raises(ServiceError, match="didn't accept the key"):
        Tmdb("eyJ\u201d", store, Service(SEARCH).client()).search_show("x")


def test_outage_is_not_waited_for_again_straight_away(store):
    service = Service(error=httpx.ConnectTimeout("slow"))
    tmdb = Tmdb("k", store, service.client())
    for query in ("a", "b", "c"):
        with pytest.raises(ServiceError, match="isn't responding"):
            tmdb.search_show(query)
    assert len(service.requests) == 1


def test_episode_credits_are_writers_and_directors(store):
    crew = [{"job": "Director", "name": "Troy Milner"}, {"job": "Writer", "name": "Jim Valence"},
            {"job": "Teleplay", "name": "Dean Lorne"}, {"job": "Story", "name": "Jim Valence"},
            {"job": "Editor", "name": "Someone Else"}]
    body = {"episodes": [{"episode_number": 1, "name": "A", "crew": crew},
                         {"episode_number": 2, "name": "B"}]}
    first, second = Tmdb("k", store, Service(body).client()).episodes(7589, 4)
    assert first.credits == (Credit("Troy Milner", "director"), Credit("Jim Valence", "writer"),
                             Credit("Dean Lorne", "writer"))
    assert second.credits == ()


class Shows:
    """A show's own page, and what a search for its name finds."""

    def __init__(self, *found):
        self.found, self.down = found, False

    def __call__(self, request):
        if self.down:
            raise httpx.ConnectError("down")
        if request.url.path.endswith("/search/tv"):
            return httpx.Response(200, json={"results": [
                {"id": id, "name": name, "first_air_date": ""} for id, name in self.found]})
        return httpx.Response(200, json={**SHOW, "first_air_date": "2003-10-05"})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


@pytest.mark.parametrize("others, shared", [
    ([], False), ([(1, "Atlantic Lighthouse")], False), ([(1, "ATLANTIC LIGHTHOUSES")], True),
    ([(n, "Other") for n in range(2, 12)] + [(1, "Atlantic Lighthouses")], True)])
def test_show_shares_its_name_only_with_an_exact_match(store, others, shared):
    service = Shows((7589, "Atlantic Lighthouses"), *others)
    show = Tmdb("k", store, service.client()).show(7589)
    assert (show.tmdb_id, show.name, show.year) == (7589, "Atlantic Lighthouses", "2003")
    assert show.shares_name is shared


def test_show_has_year_and_works_without_a_key(store):
    service = Shows((7589, "Atlantic Lighthouses"), (1, "Atlantic Lighthouses"))
    first = Tmdb("k", store, service.client()).show(7589)
    service.down = True
    assert Tmdb(None, store, service.client()).show(7589) == first


def test_show_is_still_found_when_the_search_fails(store):
    Tmdb("k", store, Service({**SHOW, "first_air_date": ""}).client()).seasons(7589)
    show = Tmdb(None, store).show(7589)  # nothing saved for the search
    assert (show.year, show.shares_name) == (None, False)


# --- movies

class Films:
    """Movies by number, as (title, date), and which collection each is in."""

    def __init__(self, films, collections=None):
        self.films, self.collections = films, collections or {}
        self.requests, self.broken = [], {}  # broken: part of an address -> status

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path.removeprefix("/3")
        for part, status in self.broken.items():
            if part in path:
                return httpx.Response(status, json={})
        if path == "/search/movie":
            wanted = request.url.params["query"].lower()
            return httpx.Response(200, json={"results": [
                self.listed(id) for id, (title, _) in self.films.items() if wanted in title.lower()]})
        id = int(path.rpartition("/")[2])
        if path.startswith("/collection/"):
            return httpx.Response(200, json={"parts": [self.listed(n) for n in self.collections[id]]})
        if id not in self.films:
            return httpx.Response(404, json={})
        within = next((n for n, films in self.collections.items() if id in films), None)
        return httpx.Response(200, json=self.listed(id) | {
            "runtime": 0, "belongs_to_collection": within and {"id": within, "name": "Set"},
            "credits": {"crew": [{"job": "Director", "name": "Dee"}, {"job": "Screenplay", "name": "Wyn"},
                                 {"job": "Editor", "name": "Ed"}]}})

    def listed(self, id):
        title, date = self.films[id]
        return {"id": id, "title": title, "release_date": date, "overview": f"About {title}"}

    def tmdb(self, store, key="k"):
        return Tmdb(key, store, httpx.Client(transport=httpx.MockTransport(self)))


RINGS = {1: ("The Fellowship", "2001-12-18"), 2: ("The Two Towers", "2002-12-18"),
         3: ("The Return", "2003-12-01"), 4: ("The Next One", "")}


def test_search_movie_puts_the_right_year_first(store):
    films = Films({n: ("Hollyhock", f"{year}-10-01") for n, year in enumerate((1978, 2007, 2018), 1)})
    tmdb = films.tmdb(store)
    assert [m["year"] for m in tmdb.search_movie("hollyhock")] == ["1978", "2007", "2018"]
    assert [m["year"] for m in tmdb.search_movie("hollyhock", "2018")] == ["2018", "1978", "2007"]
    assert [m["year"] for m in tmdb.search_movie("hollyhock", "2008")] == ["2007", "1978", "2018"]
    assert tmdb.search_movie("hollyhock")[0] == {
        "id": 1, "name": "Hollyhock", "year": "1978", "overview": "About Hollyhock"}


def test_search_movie_returns_at_most_six_and_the_right_year_among_them(store):
    films = Films({n: ("X", f"{1980 + n}-01-01") for n in range(1, 21)})
    found = films.tmdb(store).search_movie("x", "2000")
    assert len(found) == 6 and [m["year"] for m in found[:2]] == ["1999", "2000"]


def test_movie_maps_fields(store):
    films = Films({603: ("The Violet", "1999-03-31"), 5: ("Someday", "")})
    tmdb = films.tmdb(store)
    assert tmdb.movie(603) == Movie(603, "The Violet", "1999", "About The Violet", None,
                                    (Credit("Dee", "director"), Credit("Wyn", "writer")))
    assert films.requests[0].url.path == "/3/movie/603"
    assert films.requests[0].url.params["append_to_response"] == "credits"
    assert tmdb.movie(5).year is None


def test_family_leaves_out_unreleased_movies(store):
    tmdb = Films(RINGS | {9: ("Alone", "2000-01-01")}, {70: [1, 2, 3, 4]}).tmdb(store)
    assert tmdb.family(2) == [1, 2, 3] and tmdb.family(9) == []


def test_family_that_cannot_be_read_raises(store):
    """Without the sequels, a wrong match could look Strong."""
    films = Films(RINGS, {70: [1, 2, 3, 4]})
    films.broken = {"/collection": 503}
    with pytest.raises(ServiceError):
        films.tmdb(store).family(2)


def test_family_no_longer_listed_is_empty(store):
    films = Films(RINGS, {70: [1, 2, 3, 4]})
    films.broken = {"/collection": 404}
    assert films.tmdb(store).family(2) == []


def test_candidates_use_every_name_and_add_the_family(store):
    films = Films(RINGS, {70: [1, 2, 3, 4]})
    assert [m.tmdb_id for m in films.tmdb(store).candidates(["D1_t00", "THE_TWO_TOWERS"])] == [2, 1, 3]
    assert [r.url.params["query"] for r in films.requests if "search" in r.url.path] == ["THE TWO TOWERS"]


def test_candidates_of_two_names_keep_their_order(store):
    films = Films(RINGS)
    assert [m.tmdb_id for m in films.tmdb(store).candidates(["The Return", "The Fellowship"])] == [3, 1]


def test_candidates_are_at_most_twenty(store):
    films = {n: ("X", "2000-01-01") for n in range(1, 41)}
    assert len(Films(films, {70: list(films)}).tmdb(store).candidates(["X"])) == 20


def test_candidates_skip_a_movie_tmdb_no_longer_lists(store):
    films = Films(RINGS)
    films.broken = {"/movie/2": 404}
    assert [m.tmdb_id for m in films.tmdb(store).candidates(["The Two Towers", "The Return"])] == [3]


def test_candidates_raise_when_tmdb_is_down(store):
    films = Films(RINGS)
    films.broken = {"/movie/": 503}
    with pytest.raises(ServiceError, match="isn't responding"):
        films.tmdb(store).candidates(["The Two Towers"])


def test_looked_up_movie_needs_no_key_later(store):
    films = Films(RINGS, {70: [1, 2, 3, 4]})
    first = films.tmdb(store).candidates(["The Two Towers"])
    asked = len(films.requests)
    assert films.tmdb(store, None).candidates(["The Two Towers"]) == first
    assert len(films.requests) == asked


def test_every_movie_with_the_same_title_is_a_candidate(store):
    films = Films({n: ("Quiet Night", f"{1950 + n}-01-01") for n in range(1, 10)}
                  | {n: (f"Quiet Night {n}", "1990-01-01") for n in range(10, 15)})
    assert [movie.tmdb_id for movie in films.tmdb(store).candidates(["Quiet Night"])] == list(range(1, 10))
    assert len(films.tmdb(store).search_movie("quiet night")) == 6


def test_movies_with_missing_or_odd_details_are_passed_over(store):
    answers = {"/3/search/movie": {"results": [{"id": 1}, {"id": 2, "title": None}, {"title": "No id"},
                                               {"id": 3, "title": "Odd", "release_date": "soon"},
                                               {"id": 4, "title": "Fine", "release_date": "1999-01-01"}]},
               "/3/movie/3": {"id": 3}, "/3/movie/4": {"id": 4, "title": "Fine", "release_date": "??"}}
    tmdb = Tmdb("k", store, httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=answers[request.url.path]))))
    assert [(m["id"], m["year"]) for m in tmdb.search_movie("x", "1999")] == [(4, "1999"), (3, None)]
    assert [(m.tmdb_id, m.year) for m in tmdb.candidates(["Fine"])] == [(4, None)]
