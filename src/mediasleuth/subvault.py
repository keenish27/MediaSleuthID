"""Subvault, formerly Gestdown: subtitles of TV shows, without a key or an account. It has no movies.

Its episode numbers and files can belong to another order, so what it returns is checked like any other subtitles.
"""

import time
from collections.abc import Callable, Collection

import httpx

from .matching import last_cue_seconds, words
from .models import Movie, NoUsableSubtitles, Reference, Title
from .opensubs import MAX_FILE_BYTES, MIN_WORDS
from .tmdb import USER_AGENT, ServiceError

BASE = "https://api.subvault.tv"
NAME = "Subvault"  # begins the names of its saved releases
DOWN = "Subvault isn't responding. Try again later."
BUSY = "Subvault is limiting requests. Try again later."
PAUSE_S = 1
RATE_LIMIT_WAIT_S = 10
LONGEST_WAIT_S = 60
MAX_FILES_PER_EPISODE = 6  # some hold only the lines in a foreign language


class Subvault:
    remaining = None

    def __init__(self, tvdb_id: Callable[[int], int | None], client: httpx.Client | None = None, sleep=time.sleep):
        self._tvdb_id = tvdb_id
        self._client = client or httpx.Client()
        self._sleep = sleep
        self._last_call = float("-inf")
        self._shows: dict[int, str | None] = {}
        self._seasons: dict[tuple[int, int], list[dict]] = {}
        self._no_good: set[str] = set()

    def fetch(self, tmdb_id: int, episode: Title, skip: Collection[str] = (),
              named: Callable[[str], Collection[str]] | None = None) -> Reference | None:
        """None means none exist. Raises NoUsableSubtitles when the files are no good."""
        if isinstance(episode, Movie):
            return None
        found = [entry for entry in self._files(tmdb_id, episode, named) if _release(entry) not in skip]
        for entry in [e for e in found if e["subtitleId"] not in self._no_good][:MAX_FILES_PER_EPISODE]:
            srt = self._text(entry["subtitleId"])
            if srt and last_cue_seconds(srt) is not None and len(words(srt)) >= MIN_WORDS:
                return Reference(srt, _release(entry))
            self._no_good.add(entry["subtitleId"])
        if found:
            raise NoUsableSubtitles
        return None

    def _files(self, tmdb_id: int, episode: Title, named: Callable[[str], Collection[str]] | None) -> list[dict]:
        """Most downloaded first. An episode's title in the list counts for more than its number."""
        def says(listed: dict) -> list[str]:
            return list(named(f"S{episode.season:02d}E{listed['number']:02d} {listed.get('title') or ''}")) if named else []

        season = self._season(tmdb_id, episode.season)
        chosen = ([e for e in season if says(e) == [episode.code]]
                  or [e for e in season if e["number"] == episode.number and not says(e)])
        files = [file for listed in chosen for file in listed.get("subtitles") or []
                 if file.get("completed") and file.get("language") == "English" and _plain_id(file.get("subtitleId"))]
        return sorted(files, key=lambda file: -(file.get("downloadCount") or 0))

    def _season(self, tmdb_id: int, season: int) -> list[dict]:
        if (tmdb_id, season) not in self._seasons:
            show = self._show(tmdb_id)
            body = self._json(f"/shows/{show}/{season}/en") if show else {}
            self._seasons[tmdb_id, season] = [e for e in body.get("episodes") or [] if isinstance(e.get("number"), int)]
        return self._seasons[tmdb_id, season]

    def _show(self, tmdb_id: int) -> str | None:
        if tmdb_id not in self._shows:
            tvdb_id = self._tvdb_id(tmdb_id)
            listed = self._json(f"/shows/external/tvdb/{tvdb_id}").get("shows") or [] if tvdb_id else []
            self._shows[tmdb_id] = next((show["id"] for show in listed if _plain_id(show.get("id"))
                                         and show.get("tmdbId") in (None, tmdb_id)), None)
        return self._shows[tmdb_id]

    def _json(self, path: str) -> dict:
        """Empty when the service doesn't have it."""
        status, content = self._get(path)
        if status == 404:
            return {}
        try:
            body = httpx.Response(status, content=content).json() if status == 200 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ServiceError(DOWN)
        return body

    def _text(self, subtitle_id: str) -> str | None:
        """None means this one file is no good."""
        status, content = self._get(f"/subtitles/download/{subtitle_id}")
        if status >= 500:
            raise ServiceError(DOWN)
        return content.decode("utf-8", errors="replace") if status == 200 else None

    def _get(self, path: str) -> tuple[int, bytes]:
        for wait_again in (True, False):
            self._sleep(max(0.0, PAUSE_S - (time.monotonic() - self._last_call)))
            self._last_call = time.monotonic()
            content = b""
            try:
                with self._client.stream("GET", BASE + path, timeout=30, follow_redirects=False,
                                         headers={"User-Agent": USER_AGENT}) as response:
                    if response.status_code != 429:
                        for part in response.iter_bytes():
                            content += part
                            if len(content) > MAX_FILE_BYTES:
                                return 413, b""
                        return response.status_code, content
                    asked = response.headers.get("Retry-After", "")
            except httpx.HTTPError:
                raise ServiceError(DOWN) from None
            if wait_again:
                self._sleep(min(int(asked), LONGEST_WAIT_S) if asked.isascii() and asked.isdigit() else RATE_LIMIT_WAIT_S)
        raise ServiceError(BUSY)


def _release(entry: dict) -> str:
    """Many versions share a name, so the id tells them apart."""
    return f"{NAME} {' '.join(str(entry.get('version') or '').split())} [{entry['subtitleId']}]".replace("  ", " ")


def _plain_id(value: object) -> bool:
    """Ids become part of an address, so nothing else may be in them."""
    return isinstance(value, str) and value.replace("-", "").isalnum() and value.isascii()
