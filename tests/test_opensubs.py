import json
import time

import httpx
import pytest

from helpers import talk
from mediasleuth.matching import StopDownloads
from mediasleuth.models import Episode, Movie, NoUsableSubtitles, Reference
from mediasleuth.opensubs import LoginRefused, OpenSubs, QuotaReached
from mediasleuth.tmdb import ServiceError

EPISODE = Episode(4, 3, "Island Takers", "", 31)
SRT = talk(3) + "\n999\n00:30:01,000 --> 00:30:02,000\nCaf\u00e9\n"


def entry(file_id, downloads=10, season=4, episode=3, files=1, **flags):
    return {"id": str(file_id), "type": "subtitle", "attributes": {
        "language": "en", "download_count": downloads, "release": f"Release.{file_id}",
        "ai_translated": False, "machine_translated": False, "foreign_parts_only": False,
        "feature_details": {"feature_type": "Episode", "season_number": season,
                            "episode_number": episode},
        "files": [{"file_id": file_id + n, "cd_number": n + 1, "file_name": "x.srt"}
                  for n in range(files)]} | flags}


class Service:
    def __init__(self, entries=(), remaining=20, base_url="api.opensubtitles.com",
                 login_status=200, download=None, limited=0, link="https://dl.example/file/1",
                 files=(), reset_time="7 hours"):
        self.entries, self.remaining, self.base_url = list(entries), remaining, base_url
        self.login_status, self.download, self.limited = login_status, download, limited
        self.link, self.requests = link, []
        self.reset_utc = self.user_reset = None
        self.files, self.reset_time = list(files), reset_time  # files: replies used before SRT

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path.removeprefix("/api/v1")
        if request.url.host == "dl.example":
            if self.files:
                status, text = self.files.pop(0)
                return httpx.Response(status, text=text)
            return httpx.Response(200, content=SRT.encode())
        if path == "/login":
            return httpx.Response(self.login_status, json={
                "user": {"allowed_downloads": 20, "level": "Sub leecher"},
                "base_url": self.base_url, "token": "TOKEN", "status": self.login_status})
        if path == "/infos/user":
            return httpx.Response(200, json={"data": {
                "allowed_downloads": 20, "remaining_downloads": self.remaining,
                "downloads_count": 0, "level": "Sub leecher", "user_id": 1, "vip": False} | (
                    {"reset_time_utc": self.user_reset} if self.user_reset else {})})
        if path == "/infos/formats":
            return httpx.Response(self.login_status, json={"data": {"output_formats": ["srt"]}})
        if self.limited:
            self.limited -= 1
            return httpx.Response(429, json={"message": "Throttle limit reached"})
        if path == "/subtitles":
            return httpx.Response(200, json={"total_pages": 1, "total_count": len(self.entries),
                                             "page": 1, "data": self.entries})
        if path == "/download":
            if self.download:
                return httpx.Response(self.download[0], json=self.download[1])
            return httpx.Response(200, json={
                "link": self.link, "file_name": "x.srt", "requests": 1, "remaining": self.remaining - 1,
                "message": "", "reset_time": self.reset_time, "reset_time_utc": self.reset_utc})
        raise AssertionError(f"Unexpected request to {request.url.host}{path}")

    def paths(self):
        return [r.url.path.removeprefix("/api/v1") for r in self.requests]


def connect(service, sleep=lambda s: None):
    subs = OpenSubs("APIKEY", "USER", "PASSWORD",
                    httpx.Client(transport=httpx.MockTransport(service)), sleep)
    subs.login()
    return subs


def test_login_sets_downloads_left():
    service = Service(remaining=13)
    assert connect(service).remaining == 13
    login = service.requests[0]
    assert json.loads(login.content) == {"username": "USER", "password": "PASSWORD"}
    assert login.headers["Api-Key"] == "APIKEY"
    assert login.headers["User-Agent"] == "EpisodeMatcher v0.1"


def connect_without_login(service):
    subs = OpenSubs("APIKEY", None, None,
                    httpx.Client(transport=httpx.MockTransport(service)), lambda s: None)
    subs.login()
    return subs


def test_key_alone_downloads_without_login():
    service = Service([entry(100)], remaining=100)
    subs = connect_without_login(service)
    assert subs.remaining is None  # only a logged-in user can ask
    assert subs.fetch(7589, EPISODE).release == "Release.100"
    assert subs.remaining == 99
    assert "/login" not in service.paths() and "/infos/user" not in service.paths()
    assert not any("Authorization" in r.headers for r in service.requests)


def test_key_alone_is_checked_before_use():
    with pytest.raises(ServiceError, match="didn't accept the key"):
        connect_without_login(Service(login_status=403))


@pytest.mark.parametrize("status", [401, 403])
def test_refused_without_login_says_what_to_do(status):
    subs = connect_without_login(Service([entry(100)], download=(status, {"message": "no"})))
    with pytest.raises(ServiceError, match="needs a login"):
        subs.fetch(7589, EPISODE)


def test_limit_without_login_is_still_a_limit():
    subs = connect_without_login(Service([entry(100)], download=(406, {"reset_time": "7 hours"})))
    with pytest.raises(QuotaReached):
        subs.fetch(7589, EPISODE)


def test_search_parameters():
    service = Service()
    connect(service).fetch(7589, EPISODE)
    search = service.requests[-1]
    assert search.url.query == b"episode_number=3&languages=en&parent_tmdb_id=7589&season_number=4"
    assert search.headers["Authorization"] == "Bearer TOKEN"


def test_picks_most_downloaded_human_single_file():
    service = Service([
        entry(100, downloads=10), entry(200, downloads=50),
        entry(300, downloads=99, ai_translated=True),
        entry(400, downloads=99, machine_translated=True),
        entry(500, downloads=99, foreign_parts_only=True),
        entry(600, downloads=99, files=2), entry(700, downloads=99, files=0),
        entry(800, downloads=99, season=3), entry(900, downloads=99, episode=4)])
    subs = connect(service)
    assert subs.fetch(7589, EPISODE) == Reference(SRT, "Release.200")
    asked = next(r for r in service.requests if r.url.path.endswith("/download"))
    assert json.loads(asked.content) == {"file_id": 200}
    assert subs.remaining == 19


def test_no_results_returns_none_without_download():
    service = Service()
    assert connect(service).fetch(7589, EPISODE) is None
    assert "/download" not in service.paths()


def test_quota_zero_raises_before_download():
    service = Service([entry(100)], remaining=0)
    subs = connect(service)
    with pytest.raises(QuotaReached) as e:
        subs.fetch(7589, EPISODE)
    assert "/download" not in service.paths()
    assert isinstance(e.value, StopDownloads)


@pytest.mark.parametrize("status,body", [
    (406, {"message": "You have downloaded your allowed 20 subtitles", "remaining": -1,
           "reset_time": "7 hours"}),
    (403, {"message": "limit", "remaining": 0, "reset_time": "7 hours"})])
def test_download_406_is_quota(status, body):
    subs = connect(Service([entry(100)], download=(status, body)))
    with pytest.raises(QuotaReached) as e:
        subs.fetch(7589, EPISODE)
    assert e.value.reset_time == "7 hours" and subs.remaining == 0


def test_file_link_gets_no_credentials():
    service = Service([entry(100)])
    connect(service).fetch(7589, EPISODE)
    link = service.requests[-1]
    assert link.url.host == "dl.example"
    assert "Api-Key" not in link.headers and "Authorization" not in link.headers


def test_file_link_must_be_https():
    service = Service([entry(100)], link="http://dl.example/file/1")
    with pytest.raises(NoUsableSubtitles):
        connect(service).fetch(7589, EPISODE)
    assert all(r.url.host != "dl.example" for r in service.requests)


def test_oversized_file_is_refused(monkeypatch):
    monkeypatch.setattr("mediasleuth.opensubs.MAX_FILE_BYTES", 10)
    with pytest.raises(NoUsableSubtitles):
        connect(Service([entry(100)])).fetch(7589, EPISODE)


def test_redirect_never_takes_the_key_elsewhere():
    seen = []

    def redirecting(request):
        seen.append(request.url.host)
        if request.url.path.endswith("/login"):
            return httpx.Response(302, headers={"Location": "https://evil.example/login"})
        raise AssertionError("followed")
    subs = OpenSubs("APIKEY", "USER", "PASSWORD",
                    httpx.Client(transport=httpx.MockTransport(redirecting)), lambda s: None)
    with pytest.raises(ServiceError):
        subs.login()
    assert seen == ["api.opensubtitles.com"]


def test_vip_base_url_is_used():
    service = Service(base_url="vip-api.opensubtitles.com")
    connect(service).fetch(7589, EPISODE)
    assert service.requests[-1].url.host == "vip-api.opensubtitles.com"


def test_unknown_base_url_rejected():
    service = Service(base_url="evil.example")
    with pytest.raises(ServiceError):
        connect(service)
    assert len(service.requests) == 1


def test_bad_login_is_not_retried():
    service = Service(login_status=401)
    with pytest.raises(ServiceError) as e:
        connect(service)
    assert str(e.value) == "OpenSubtitles didn't accept the login. Check it in Settings."
    assert len(service.requests) == 1


@pytest.mark.parametrize("reply, said", [
    ({"message": "Error, invalid username/password."}, "Error, invalid username/password"),
    ({"message": "No\nsuch\x00 user"}, "No such user"), ({"message": "x" * 999}, "x" * 160),
    ({"message": "SAM is unknown"}, ""), ({"message": "secret-1 is wrong"}, ""), ({"message": "Key K-77 is off"}, ""),
    ({"message": 5}, ""), ({}, ""), ([], "")])
def test_a_refusal_keeps_the_services_reason_but_nothing_that_was_sent(reply, said):
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(401, json=reply)))
    with pytest.raises(LoginRefused) as e:
        OpenSubs("K-77", "Sam", "secret-1", client=client, sleep=lambda s: None).login()
    assert e.value.said == said and str(e.value) == "OpenSubtitles didn't accept the login. Check it in Settings."


def test_bad_api_key_says_so():
    service = Service(login_status=403)
    with pytest.raises(ServiceError, match="didn't accept the key"):
        connect(service)


def test_429_waits_once_then_stops():
    service, slept = Service([entry(100)], limited=5), []
    subs = connect(service)
    subs._sleep = slept.append
    subs._last_call = float("-inf")  # so only the 429 wait is counted
    with pytest.raises(ServiceError):
        subs.fetch(7589, EPISODE)
    assert len(slept) == 1 and service.paths().count("/subtitles") == 2


def test_429_then_success_carries_on():
    subs = connect(Service([entry(100)], limited=1))
    assert subs.fetch(7589, EPISODE).release == "Release.100"


def test_calls_are_spaced_out():
    slept = []
    connect(Service(), slept.append)  # login, then /infos/user
    assert len(slept) == 1 and 0.5 < slept[0] <= 1


def test_connection_error_hides_details():
    def broken(request):
        raise httpx.ConnectError("PASSWORD APIKEY")
    subs = OpenSubs("APIKEY", "USER", "PASSWORD",
                    httpx.Client(transport=httpx.MockTransport(broken)), lambda s: None)
    with pytest.raises(ServiceError) as e:
        subs.login()
    assert str(e.value) == "OpenSubtitles isn't responding. Try again later."
    assert e.value.__cause__ is None and "PASSWORD" not in repr(subs) + repr(e.value)


BAD_FILES = [(404, "gone"), (200, ""), (200, "<html>try later</html>"),
             (200, "1\n00:00:01,000 --> 00:00:02,000\nToo short\n")]


@pytest.mark.parametrize("bad", BAD_FILES)
def test_unusable_file_falls_back_to_the_next_best(bad):
    service = Service([entry(100, downloads=50), entry(200, downloads=10)], files=[bad])
    assert connect(service).fetch(7589, EPISODE) == Reference(SRT, "Release.200")


def test_two_unusable_files_give_up_on_that_episode_only():
    service = Service([entry(n) for n in (100, 200, 300)], files=BAD_FILES[:2])
    subs = connect(service)
    with pytest.raises(NoUsableSubtitles) as e:
        subs.fetch(7589, EPISODE)
    assert not isinstance(e.value, (ServiceError, StopDownloads))
    assert service.paths().count("/download") == 2


def test_file_server_being_down_is_not_a_bad_file():
    with pytest.raises(ServiceError):
        connect(Service([entry(100)], files=[(503, "")])).fetch(7589, EPISODE)


def test_reset_time_is_remembered_from_the_last_download():
    subs = connect(Service([entry(100)], remaining=1))
    subs.fetch(7589, EPISODE)
    with pytest.raises(QuotaReached) as e:
        subs.fetch(7589, EPISODE)
    assert subs.remaining == 0 and e.value.reset_time == "7 hours"


def test_key_with_a_curly_quote_is_plain():
    subs = OpenSubs("KEY\u201d", "USER", "PASSWORD",
                    httpx.Client(transport=httpx.MockTransport(Service())), lambda s: None)
    with pytest.raises(ServiceError, match="didn't accept the key"):
        subs.login()


def test_versions_already_held_are_skipped():
    service = Service([entry(100, downloads=50), entry(200, downloads=10)])
    subs = connect(service)
    assert subs.fetch(7589, EPISODE, {"Release.100"}).release == "Release.200"
    assert subs.fetch(7589, EPISODE, {"Release.100", "Release.200"}) is None


# --- when the limit resets

NOW = 1_798_000_000.0


def limit_with(monkeypatch, **reply):
    monkeypatch.setattr("mediasleuth.opensubs.time.time", lambda: NOW)
    subs = connect(Service([entry(100)], download=(406, {"remaining": 0, **reply})))
    with pytest.raises(QuotaReached) as e:
        subs.fetch(7589, EPISODE)
    return e.value.resets_utc


def utc(offset_s, style="%Y-%m-%dT%H:%M:%SZ"):
    return time.strftime(style, time.gmtime(NOW + offset_s))


@pytest.mark.parametrize("style", ["%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.000Z",
                                   "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S+00:00"])
def test_reset_time_is_read_as_utc(monkeypatch, style):
    assert limit_with(monkeypatch, reset_time_utc=utc(3600, style)) == NOW + 3600


@pytest.mark.parametrize("value", [None, "", "soon", 5, ["x"], utc(-60), utc(27 * 3600)])
def test_missing_or_odd_reset_time_is_not_used(monkeypatch, value):
    assert limit_with(monkeypatch, reset_time_utc=value) is None


def test_reset_time_from_the_last_download_is_kept(monkeypatch):
    monkeypatch.setattr("mediasleuth.opensubs.time.time", lambda: NOW)
    service = Service([entry(100)], remaining=1)
    service.reset_utc = utc(3600)
    subs = connect(service)
    subs.fetch(7589, EPISODE)
    with pytest.raises(QuotaReached) as e:
        subs.fetch(7589, EPISODE)
    assert e.value.resets_utc == NOW + 3600


# --- movies

VIOLET = Movie(603, "The Violet", "1999", "", 136)


def film(file_id, tmdb_id=603, kind="Movie", **more):
    found = entry(file_id, **more)
    found["attributes"]["feature_details"] = {"feature_type": kind, "tmdb_id": tmdb_id, "title": "The Violet"}
    return found


def test_movie_is_asked_for_by_its_own_number():
    service = Service([film(1)])
    subs = OpenSubs("K", None, None, httpx.Client(transport=httpx.MockTransport(service)), lambda s: None)
    assert subs.fetch(603, VIOLET) == Reference(SRT, "Release.1")
    asked = next(r for r in service.requests if r.url.path.endswith("/subtitles"))
    assert str(asked.url).split("?")[1] == "languages=en&tmdb_id=603&type=movie"


def test_entries_for_an_episode_or_another_movie_are_ignored():
    service = Service([film(1, 604), film(2, kind="Episode"), entry(3), film(4, files=2),
                       film(5, kind="movie", downloads=1)])
    subs = OpenSubs("K", None, None, httpx.Client(transport=httpx.MockTransport(service)), lambda s: None)
    assert subs.fetch(603, VIOLET).release == "Release.5"
