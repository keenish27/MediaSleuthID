"""TMDB: shows with their seasons and episodes, and movies."""

import logging
import time
from collections.abc import Sequence

import httpx

from .models import Credit, Episode, Movie, Show
from .names import guesses_from
from .store import Store

# httpx logs full addresses at INFO, and a TMDB address contains the key
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

USER_AGENT = "EpisodeMatcher v0.1"  # generic, so the project's name isn't sent out
BASE = "https://api.themoviedb.org/3"
CACHE_S = 7 * 86400
_ANY_AGE = 10**12
RETRY_AFTER_S = 60
MOST_FOUND = 6
MOST_CANDIDATES = 20

BAD_KEY = "TMDB didn't accept the key. Check it in Settings."
DOWN = "TMDB isn't responding. Try again later."
NO_KEY = "Enter your TMDB key in Settings."


_ROLES = {"Director": "director", "Writer": "writer", "Teleplay": "writer", "Story": "writer",
          "Screenplay": "writer"}


class ServiceError(Exception):
    """A problem with an online service. The message is safe to show."""


class NotListed(ServiceError):
    """TMDB works, but doesn't have what was asked for."""


class Tmdb:
    def __init__(self, key: str | None, store: Store, client: httpx.Client | None = None):
        self._key = key
        self._store = store
        self._client = client or httpx.Client()
        self._down_until = 0.0

    def check(self) -> None:
        self._request("/configuration", {})

    def search_show(self, query: str) -> list[dict]:
        found = self._get("/search/tv", {"query": query}).get("results", [])
        return [{"id": show["id"], "name": show["name"],
                 "year": (show.get("first_air_date") or "")[:4] or None} for show in found[:MOST_FOUND]]

    def show(self, tmdb_id: int, sure: bool = False) -> Show:
        """With `sure`, raises ServiceError if shows with the same name can't be looked up."""
        found = self._get(f"/tv/{tmdb_id}", {})
        name = found["name"]
        try:
            others = self._get("/search/tv", {"query": name}).get("results", [])
        except ServiceError:  # the page where names are checked still warns about a shared folder
            if sure:
                raise
            others = []
        shared = any(other["id"] != tmdb_id and other["name"].casefold() == name.casefold()
                     for other in others)
        return Show(tmdb_id, name, (found.get("first_air_date") or "")[:4] or None, shared)

    def saved_show(self, tmdb_id: int) -> Show | None:
        """The same, from what was looked up before. Never uses the internet."""
        try:
            return Tmdb(None, self._store, self._client).show(tmdb_id, sure=True)
        except ServiceError:
            return None

    def seasons(self, tmdb_id: int) -> list[dict]:
        return [{"number": s["season_number"], "episodes": s["episode_count"], "name": s["name"]}
                for s in self._get(f"/tv/{tmdb_id}", {}).get("seasons", [])]

    def episodes(self, tmdb_id: int, season: int) -> list[Episode]:
        return [Episode(season, e["episode_number"], e["name"], e.get("overview") or "",
                        e.get("runtime") or None, _credits(e.get("crew") or []))
                for e in self._get(f"/tv/{tmdb_id}/season/{season}", {}).get("episodes", [])]

    def tvdb_id(self, tmdb_id: int) -> int | None:
        """The show's number at TheTVDB, which other services know it by."""
        return self._get(f"/tv/{tmdb_id}/external_ids", {}).get("tvdb_id") or None

    def search_movie(self, query: str, year: str | None = None) -> list[dict]:
        """The likeliest first; with `year`, those from about then."""
        return self._search_movies(query, year)[:MOST_FOUND]

    def _search_movies(self, query: str, year: str | None) -> list[dict]:
        found = [{"id": movie["id"], "name": movie["title"], "year": _year(movie),
                  "overview": movie.get("overview") or ""}
                 for movie in self._get("/search/movie", {"query": query}).get("results", [])
                 if movie.get("id") and movie.get("title")]
        if year:  # release dates differ between countries, so a year either way counts
            found.sort(key=lambda movie: not (movie["year"] and abs(int(movie["year"]) - int(year)) <= 1))
        return found

    def movie(self, tmdb_id: int) -> Movie:
        found = self._movie(tmdb_id)
        if not found.get("title"):
            raise NotListed("TMDB has no title for that movie.")
        return Movie(tmdb_id, found["title"], _year(found), found.get("overview") or "",
                     found.get("runtime") or None, _credits((found.get("credits") or {}).get("crew") or []))

    def family(self, tmdb_id: int) -> list[int]:
        """The released movies of the series this one is in, itself included."""
        within = self._movie(tmdb_id).get("belongs_to_collection")
        if not within:
            return []
        try:
            parts = self._get(f"/collection/{within['id']}", {}).get("parts", [])
        except NotListed:
            return []
        return [part["id"] for part in parts if part.get("release_date")]

    def candidates(self, names: Sequence[str]) -> list[Movie]:
        """Movies a file with these names could be, likeliest first, with the others of their series."""
        guesses = dict.fromkeys(guesses_from(names))
        ids: dict[int, None] = {}
        for guess in guesses:  # remakes share a title, so none with the same one may be left out
            listed = self._search_movies(guess.title, guess.year)
            titles = {movie["name"].casefold() for movie in listed[:MOST_FOUND]}
            ids |= dict.fromkeys(movie["id"] for number, movie in enumerate(listed)
                                 if number < MOST_FOUND or movie["name"].casefold() in titles)
        found: dict[int, Movie] = {}

        def add(id: int) -> None:
            if id not in found and len(found) < MOST_CANDIDATES:
                try:
                    found[id] = self.movie(id)
                except NotListed:
                    pass

        for id in ids:
            add(id)
        for id in list(found):
            for other in self.family(id):
                add(other)
        return list(found.values())

    def _movie(self, tmdb_id: int) -> dict:
        return self._get(f"/movie/{tmdb_id}", {"append_to_response": "credits"})

    def _get(self, path: str, params: dict) -> dict:
        name = "tmdb:" + path + "".join(f"?{k}={v}" for k, v in params.items())
        saved = self._store.get_cached(name, CACHE_S if self._key else _ANY_AGE)
        if saved is None:
            saved = self._request(path, params)
            self._store.set_cached(name, saved)
        return saved

    def _request(self, path: str, params: dict) -> dict:
        if not self._key:
            raise ServiceError(NO_KEY)
        if not (self._key.isascii() and self._key.isprintable()):
            raise ServiceError(BAD_KEY)  # it can't even be sent
        if time.monotonic() < self._down_until:  # don't wait for a timeout once per folder
            raise ServiceError(DOWN)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self._key}"
        else:
            params = {**params, "api_key": self._key}
        try:
            response = self._client.get(BASE + path, params=params, headers=headers, timeout=30)
            status = response.status_code
            body = response.json() if status == 200 else None
        except (httpx.HTTPError, ValueError):
            self._down_until = time.monotonic() + RETRY_AFTER_S
            raise ServiceError(DOWN) from None
        if status == 401:
            raise ServiceError(BAD_KEY)
        if status == 404:
            raise NotListed("TMDB has no entry for that title.")
        if not isinstance(body, dict):
            raise ServiceError(DOWN)
        return body


def _year(movie: dict) -> str | None:
    year = str(movie.get("release_date") or "")[:4]
    return year if len(year) == 4 and year.isascii() and year.isdigit() else None


def _credits(crew: list[dict]) -> tuple[Credit, ...]:
    found = [Credit(person["name"], _ROLES[person["job"]]) for person in crew
             if person.get("job") in _ROLES and person.get("name")]
    return tuple(dict.fromkeys(found))  # someone can be listed for both story and teleplay
