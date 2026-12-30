"""OpenSubtitles: find and download the known subtitles of an episode or movie.

Other code should rely only on models.SubtitleSource, so that another service
can be added later.
"""

import time
from collections.abc import Callable, Collection
from datetime import UTC, datetime

import httpx

from .limit import LONGEST_S
from .matching import StopDownloads, last_cue_seconds, words
from .models import Movie, NoUsableSubtitles, Reference, Title
from .tmdb import USER_AGENT, ServiceError

HOSTS = ("api.opensubtitles.com", "vip-api.opensubtitles.com")
MAX_FILE_BYTES = 5 * 1024 * 1024
RATE_LIMIT_WAIT_S = 10
MIN_WORDS = 100  # anything shorter is an error page or a stub, not an episode
MAX_PAGES = 10  # of a season's list
MAX_FILES_PER_EPISODE = 2  # each one uses a download

IN_SETTINGS = " Check it in Settings."  # left out where the login is entered
BAD_LOGIN = f"OpenSubtitles didn't accept the login.{IN_SETTINGS}"
BAD_KEY = "OpenSubtitles didn't accept the key. Check it in Settings."
LOGIN_NEEDED = ("OpenSubtitles needs a login to download with this key. Enter your username and "
                "password in Settings, or allow downloads without a login on its website.")
HOW_TO_ALLOW = ("OpenSubtitles refused the download, because your key isn't allowed to download without a login. To fix it, "
                "turn on anonymous downloads for your key on the OpenSubtitles website, or enter your username and "
                "password in Settings.")
DOWN = "OpenSubtitles isn't responding. Try again later."
NO_KEY = "Enter your OpenSubtitles key in Settings."
NO_LONGER_NEEDED = "The app can now get subtitles without an OpenSubtitles key. Press Match again."
BUSY = "OpenSubtitles is limiting requests. Try again later."


class LoginRefused(ServiceError):
    """`said` is the service's own reason, if it gave one that is safe to show."""

    STARTS = "OpenSubtitles didn't accept the login."

    def __init__(self, said: str = ""):
        super().__init__(BAD_LOGIN)
        self.said = said

    def help(self, user: str) -> str:
        """What to check when a login that was just entered isn't accepted. It never repeats the login."""
        said = f" It says: “{self.said}”." if self.said else ""
        if "@" in user:
            return (f"{self.STARTS}{said} You entered an email address, and it wants your username. "
                    "You can see it on your profile at opensubtitles.com.")
        return (f"{self.STARTS}{said} Check that you can sign in at opensubtitles.com with this "
                "username. An account from the older opensubtitles.org is a separate one.")


def _own_words(response: httpx.Response, secrets: Collection[str | None]) -> str:
    """The reason in a refusal, on one line. Empty if there is none, or if it repeats something that was sent."""
    try:
        said = response.json().get("message")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(said, str) or any(secret and secret.casefold() in said.casefold() for secret in secrets):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in said).split())[:160].rstrip(".")


def explained(stopped: str) -> str:
    """What went wrong with the downloads, and how to fix it. `stopped` is as saved with a matching."""
    return {LOGIN_NEEDED: HOW_TO_ALLOW, NO_KEY: NO_LONGER_NEEDED}.get(stopped, stopped)


class QuotaReached(StopDownloads):
    def __init__(self, reset_time: str | None = None, resets_utc: float | None = None):
        super().__init__("The OpenSubtitles download limit has been reached.")
        self.reset_time = reset_time  # in the service's words, such as "7 hours"
        self.resets_utc = resets_utc


class OpenSubs:
    def __init__(self, key: str, user: str | None, password: str | None,
                 client: httpx.Client | None = None, sleep=time.sleep,
                 told: Callable[[int, int | None, float | None, str | None], None] = lambda *_: None):
        """`told` hears of every change: the downloads left, the day's total, and the reset as a moment and in words."""
        self.remaining: int | None = None
        self._total: int | None = None
        self._told = told
        self._reset_time: str | None = None
        self._resets_utc: float | None = None
        self._key, self._user, self._password = key, user, password
        self._client = client or httpx.Client()
        self._file_client = client or httpx.Client()  # never given the key or token
        self._sleep = sleep
        self._host = HOSTS[0]
        self._token: str | None = None
        self._last_call = float("-inf")
        self._seasons: dict[tuple[int, int], list[dict]] = {}

    def login(self) -> None:
        """Without a username, only check the key; the service allows it fewer or more
        downloads depending on the key's own settings."""
        if not (self._key.isascii() and self._key.isprintable()):
            raise ServiceError(BAD_KEY)  # it can't even be sent
        if not self._user:
            self._body(self._call("GET", "/infos/formats"))
            return
        response = self._call("POST", "/login", json={
            "username": self._user, "password": self._password})
        if response.status_code in (400, 401):
            raise LoginRefused(_own_words(response, (self._user, self._password, self._key)))
        body = self._body(response)
        host = str(body.get("base_url", "")).removeprefix("https://").split("/")[0]
        if host not in HOSTS or not body.get("token"):
            raise ServiceError(DOWN)
        self._host, self._token = host, body["token"]
        user = self._body(self._call("GET", "/infos/user")).get("data", {})
        self.remaining = user.get("remaining_downloads")
        self._total = user.get("allowed_downloads")
        self._resets_utc = _utc_seconds(user.get("reset_time_utc"))  # not every reply has it
        self._tell(user)

    def _tell(self, reply: dict) -> None:
        if isinstance(self.remaining, int):
            self._told(self.remaining, self._total, _utc_seconds(reply.get("reset_time_utc")), reply.get("reset_time"))

    def fetch(self, tmdb_id: int, episode: Title,
              skip: Collection[str] = (), named: Callable[[str], Collection[str]] | None = None) -> Reference | None:
        """None means none exist. Raises NoUsableSubtitles when the files are no good."""
        found = self._candidates(tmdb_id, episode, skip, named)
        for chosen in found[:MAX_FILES_PER_EPISODE]:
            if self.remaining is not None and self.remaining <= 0:
                raise QuotaReached(self._reset_time, self._resets_utc)
            link = self._request_download(chosen["files"][0]["file_id"])
            srt = self._read_file(link)
            if srt and last_cue_seconds(srt) is not None and len(words(srt)) >= MIN_WORDS:
                return Reference(srt, chosen.get("release") or "")
        if found:
            raise NoUsableSubtitles
        return None

    def _candidates(self, tmdb_id: int, episode: Title, skip: Collection[str],
                    named: Callable[[str], Collection[str]] | None) -> list[dict]:
        """The files to try, best first. A title in a file's name counts for more than the number it is listed under."""
        def says(entry: dict) -> Collection[str]:
            return named(entry.get("release") or "") if named else ()

        def its_own(entries: list[dict]) -> list[dict]:
            fits = [e for e in entries if episode.code in says(e) and (e.get("release") or "") not in skip]
            return sorted(fits, key=lambda e: len(says(e)))  # one that holds only this episode comes first

        listed = self._search(tmdb_id, episode)
        silent = [e for e in listed if not says(e) and (e.get("release") or "") not in skip]
        anothers = any(says(e) for e in listed) and not any(episode.code in says(e) for e in listed)
        found = its_own(listed) + ([] if anothers else silent)
        if found or named is None or isinstance(episode, Movie):
            return found
        return its_own(self._season(tmdb_id, episode.season))

    def _season(self, tmdb_id: int, season: int) -> list[dict]:
        """Every usable entry of a season, most downloaded first. It is asked for once."""
        if (tmdb_id, season) not in self._seasons:
            found, page, pages = [], 1, 1
            while page <= min(pages, MAX_PAGES):
                # asking for page 1 by number is answered with a redirect
                body = self._body(self._call("GET", "/subtitles", params={
                    "languages": "en", **({"page": page} if page > 1 else {}),
                    "parent_tmdb_id": tmdb_id, "season_number": season}))
                found += [entry.get("attributes", {}) for entry in body.get("data", [])]
                pages, page = body.get("total_pages") or 1, page + 1
            usable = [a for a in found if self._complete(a)
                      and (a.get("feature_details") or {}).get("season_number") == season]
            self._seasons[tmdb_id, season] = sorted(usable, key=lambda a: -(a.get("download_count") or 0))
        return self._seasons[tmdb_id, season]

    def _search(self, tmdb_id: int, episode: Title) -> list[dict]:
        """Usable entries, most downloaded first."""
        # the service asks for alphabetical order, which avoids a redirect
        response = self._call("GET", "/subtitles", params={
            "languages": "en", "tmdb_id": tmdb_id, "type": "movie"} if isinstance(episode, Movie) else {
            "episode_number": episode.number, "languages": "en",
            "parent_tmdb_id": tmdb_id, "season_number": episode.season})
        found = [entry.get("attributes", {}) for entry in self._body(response).get("data", [])]
        usable = [a for a in found if self._usable(a, episode)]
        return sorted(usable, key=lambda a: -(a.get("download_count") or 0))

    @staticmethod
    def _complete(entry: dict) -> bool:
        return (not any(entry.get(flag) for flag in ("ai_translated", "machine_translated", "foreign_parts_only"))
                and len(entry.get("files") or []) == 1)

    @classmethod
    def _usable(cls, entry: dict, episode: Title) -> bool:
        details = entry.get("feature_details") or {}
        if isinstance(episode, Movie):
            right = (str(details.get("feature_type")).lower() == "movie"
                     and str(details.get("tmdb_id")) == str(episode.tmdb_id))
        else:
            right = (details.get("season_number") == episode.season
                     and details.get("episode_number") == episode.number)
        return right and cls._complete(entry)

    def _request_download(self, file_id: int) -> str:
        response = self._call("POST", "/download", json={"file_id": file_id})
        try:
            body = response.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        left = body.get("remaining")
        self._resets_utc = _utc_seconds(body.get("reset_time_utc")) or self._resets_utc
        if not self._token and isinstance(left, int) and isinstance(used := body.get("requests"), int):
            self._total = left + used  # a refused request counts too, and makes `left` -1
        # the published API doesn't say which status means "limit reached"
        if response.status_code == 406 or (
                response.status_code != 200 and isinstance(left, int) and left <= 0):
            self.remaining = 0
            self._tell(body)
            raise QuotaReached(body.get("reset_time") or self._reset_time, self._resets_utc)
        if response.status_code in (401, 403) and not self._token:
            raise ServiceError(LOGIN_NEEDED)
        link = self._body(response).get("link")
        self._reset_time = body.get("reset_time") or self._reset_time
        if isinstance(left, int):
            self.remaining = left
        elif self.remaining is not None:
            self.remaining -= 1
        self._tell(body)
        return str(link or "")

    def _read_file(self, link: str) -> str | None:
        """None means this one file is no good; ServiceError means the service is down."""
        content = b""
        try:
            for _ in range(4):  # the link, and at most three redirects
                url = httpx.URL(link)
                if url.scheme != "https":
                    return None
                with self._file_client.stream("GET", url, timeout=30,
                                              headers={"User-Agent": USER_AGENT}) as response:
                    if response.is_redirect:
                        link = str(url.join(response.headers["Location"]))
                        continue
                    if response.status_code >= 500:
                        raise ServiceError(DOWN)
                    if response.status_code != 200:
                        return None
                    for part in response.iter_bytes():
                        content += part
                        if len(content) > MAX_FILE_BYTES:
                            return None
                    return content.decode("utf-8", errors="replace")
        except httpx.InvalidURL:
            return None
        except httpx.HTTPError:
            raise ServiceError(DOWN) from None
        return None

    def _call(self, method: str, path: str, **options) -> httpx.Response:
        response = self._send(method, path, **options)
        if response.status_code == 429:
            self._sleep(RATE_LIMIT_WAIT_S)
            self._last_call = float("-inf")
            response = self._send(method, path, **options)
            if response.status_code == 429:
                raise ServiceError(BUSY)
        return response

    def _send(self, method: str, path: str, **options) -> httpx.Response:
        wait = 1 - (time.monotonic() - self._last_call)
        if wait > 0:
            self._sleep(wait)
        self._last_call = time.monotonic()
        headers = {"Api-Key": self._key, "User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            return self._client.request(
                method, f"https://{self._host}/api/v1{path}", headers=headers, timeout=30,
                follow_redirects=False, **options)
        except httpx.HTTPError:
            raise ServiceError(DOWN) from None

    @staticmethod
    def _body(response: httpx.Response) -> dict:
        if response.status_code in (401, 403):
            raise ServiceError(BAD_KEY)
        try:
            body = response.json() if response.status_code == 200 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ServiceError(DOWN)
        return body


def _utc_seconds(text: object) -> float | None:
    """When the limit resets, or None if the reply gives no time that makes sense."""
    try:
        when = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    seconds = (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()
    return seconds if 0 < seconds - time.time() <= LONGEST_S else None
