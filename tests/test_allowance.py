"""How many OpenSubtitles downloads are left, on Home and in Settings."""

import json
import re
import time

import httpx
import pytest

from mediasleuth.allowance import Allowance
from mediasleuth.keys import NO_LOGIN, Keys
from mediasleuth.opensubs import OpenSubs, QuotaReached
from mediasleuth.store import Store
from mediasleuth.tmdb import ServiceError
from test_home import words
from test_opensubs import EPISODE, Service, entry
from test_web import site  # noqa: F401

NOW = 1_798_000_020.0
HOUR = 3600
UNKNOWN = "You'll see how many OpenSubtitles downloads are left after the first one."


class World:
    def __init__(self, folder, monkeypatch):
        self.now, self.signed_in, self.error = NOW, 0, None
        monkeypatch.setattr("mediasleuth.allowance.time.time", lambda: self.now)
        monkeypatch.setattr("mediasleuth.allowance.time.monotonic", lambda: self.now)
        monkeypatch.setattr("mediasleuth.allowance.Thread", lambda target, daemon: type("", (), {"start": lambda _: target()})())
        self.store, self.keys = Store(folder / "app.db"), Keys()
        self.left = Allowance(self.store, self.keys, self.sign_in)
        self.keys.on_other_account = self.left.forget
        self.keys.set("os_key", "MADE-UP")

    def sign_in(self):
        self.signed_in += 1
        if self.error:
            raise ServiceError(self.error)
        self.left.learn(97, 100, None, None)

    def login(self):
        self.keys.set("os_user", "sam")
        self.keys.set("os_password", "made-up")

    def said(self, later=0):
        self.now += later
        return words(self.left.note().text)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_without_a_key_there_is_nothing_to_say(world):
    world.keys.forget("os_key")
    assert world.left.note() is None


def test_a_key_alone_learns_it_from_a_download_and_shows_its_age(world):
    assert world.said() == UNKNOWN and not world.left.note().can_check
    world.left.learn(98, 100, NOW + 5 * HOUR, "5 hours")
    assert world.said() == "98 of 100 OpenSubtitles downloads left, as of 1 minute ago. Resets in 5 hours."
    assert world.said(2 * HOUR + 600) == "98 of 100 OpenSubtitles downloads left, as of 2 hours ago. Resets in 2 hours and 50 minutes."
    assert not world.left.note().low and not world.left.note().can_check


def test_after_the_reset_it_says_what_there_should_be(world):
    world.left.learn(3, 100, NOW + HOUR, None)
    assert world.said(HOUR) == "Your OpenSubtitles downloads have reset. You should have about 100."
    assert not world.left.note().low
    world.left.learn(3, None, NOW + 2 * HOUR, None)
    assert world.said(HOUR) == "Your OpenSubtitles downloads have reset."


def test_without_a_reset_time_it_names_none_and_lasts_a_day(world):
    world.left.learn(60, 100, None, None)
    assert world.said(23 * HOUR) == "60 of 100 OpenSubtitles downloads left, as of 23 hours ago."
    assert "have reset" in world.said(HOUR)


def test_the_services_words_give_an_estimate(world):
    world.left.learn(60, 100, None, "7 hours")
    assert world.said().endswith("Resets in about 7 hours.") and "data-about" in world.left.note().text


@pytest.mark.parametrize("left, total, low", [(21, 100, False), (20, 100, True), (4, 20, True), (6, None, False), (5, None, True), (1, 5, True)])
def test_few_left_stands_out_in_words_too(world, left, total, low):
    world.left.learn(left, total, None, None)
    assert world.left.note().low is low and world.said().startswith("Only ") is low


def test_none_left(world):
    world.left.learn(-1, 100, NOW + HOUR, None)
    assert world.said() == "No OpenSubtitles downloads left today. Resets in 1 hour." and world.left.note().low


def test_one_left_without_a_total(world):
    world.left.learn(1, None, None, None)
    assert world.said().startswith("Only 1 OpenSubtitles download left,")


def test_a_reply_without_a_reset_keeps_the_known_one_until_it_has_passed(world):
    world.left.learn(98, 100, NOW + 5 * HOUR, None)
    world.left.learn(97, None, None, None)
    assert world.said() == "97 of 100 OpenSubtitles downloads left, as of 1 minute ago. Resets in 5 hours."
    world.now += 6 * HOUR
    world.left.learn(99, 100, None, None)
    assert "Resets" not in world.said()


def test_with_a_login_home_asks_at_most_once_an_hour(world):
    world.login()
    assert world.said() == "OpenSubtitles downloads left: not checked yet." and world.left.note().can_check
    world.left.check_soon()
    assert world.said() == "97 of 100 OpenSubtitles downloads left today, checked 1 minute ago."
    world.now += HOUR - 1
    world.left.check_soon()
    assert world.signed_in == 1
    world.now += 1
    world.error = "OpenSubtitles isn't responding."
    world.left.check_soon()
    world.left.check_soon()
    assert world.signed_in == 2  # a failure waits an hour too
    assert world.said() == "97 of 100 OpenSubtitles downloads left, checked 1 hour ago."


def test_a_key_alone_never_signs_in_by_itself(world):
    world.left.check_soon()
    assert not world.signed_in


def test_a_check_that_the_user_asked_for_says_why_it_failed(world):
    world.login()
    world.left.check()
    world.error = "OpenSubtitles isn't responding."
    world.left.check()
    assert world.said().endswith("ago. OpenSubtitles isn't responding.")
    world.error = None
    world.left.check()
    assert "responding" not in world.said()


def test_another_key_or_login_forgets_the_number(world):
    def known():
        world.left.learn(98, 100, None, None)
        world.store.set_setting("limit_resets", "[1, false]")

    known()
    world.keys.set("os_key", "MADE-UP")
    assert "98" in world.said()  # the same key again
    world.keys.set("os_key", "ANOTHER")
    assert world.said() == UNKNOWN and not world.store.get_setting("limit_resets")
    known()
    world.login()
    assert "not checked yet" in world.said()
    known()
    world.keys.answer(NO_LOGIN)
    assert world.said() == UNKNOWN


# --- what OpenSubtitles says

def told_by(service, user=None):
    told = []
    subs = OpenSubs("K", user, user and "made-up", httpx.Client(transport=httpx.MockTransport(service)), lambda s: None,
                    lambda *said: told.append(said))
    subs.login()
    return subs, told


def test_a_login_tells_the_number_without_a_download():
    service = Service(remaining=13)
    assert told_by(service, "sam")[1] == [(13, 20, None, None)] and "/download" not in service.paths()


def test_a_key_alone_adds_up_the_total_from_the_reply():
    subs, told = told_by(Service([entry(100)], download=(200, {
        "link": "https://dl.example/1", "requests": 3, "remaining": 97, "reset_time": "7 hours"})))
    assert not told
    subs.fetch(7589, EPISODE)
    assert told == [(97, 100, None, "7 hours")]


def test_a_reached_limit_is_told_too():
    subs, told = told_by(Service([entry(100)], download=(406, {"requests": 101, "remaining": -1, "reset_time": "7 hours"})))
    with pytest.raises(QuotaReached):
        subs.fetch(7589, EPISODE)
    assert told == [(0, 100, None, "7 hours")]


# --- the pages

def line(page):
    found = re.search(r'<div class="auto left">(.*?)</div>', page, re.S)
    return words(found[1]) if found else None


@pytest.fixture
def home(site):  # noqa: F811
    site.use_input("Atlantic Lighthouses S4 D1/a.mkv")
    return site


def with_key(site):  # noqa: F811
    site.app.state.keys.set("os_key", "MARKERKEY")
    site.app.state.keys.answer(NO_LOGIN)


def save(site, login=False, **more):  # noqa: F811
    site.store.set_setting("downloads_left", json.dumps({
        "left": 98, "total": 100, "at": time.time(), "resets": time.time() + 7200, "about": False, "login": login} | more))


def test_home_says_it_above_the_files(home):
    assert line(home.get("/").text) is None
    with_key(home)
    assert line(home.get("/").text) == UNKNOWN
    save(home)
    page = home.get("/").text
    assert line(page).startswith("98 of 100 OpenSubtitles downloads left") and "Check now" not in page and "clock.js" in page
    assert page.index('id="new"') < page.index("98 of 100") < page.index('class="jobs"')


def test_few_left_is_no_alarm(home):
    with_key(home)
    save(home, left=3)
    assert "<svg" not in re.search(r'<div class="auto left">.*?</div>', home.get("/").text, re.S)[0]


def test_a_login_is_checked_in_the_background_and_the_page_follows(home, monkeypatch):
    home.enter_keys()
    home.store.set_setting("downloads_left", "")
    waiting = []
    monkeypatch.setattr("mediasleuth.allowance.Thread",
                        lambda target, daemon: type("", (), {"start": lambda _: waiting.append(target)})())
    page = home.get("/").text
    assert "not checked yet" in line(page) and "live.js" in page and len(waiting) == 1
    waiting[0]()
    page = home.get("/").text
    assert line(page).startswith("20 OpenSubtitles downloads left today") and "live.js" not in page and len(waiting) == 1
    assert home.internet.downloaded == []


def test_check_now_goes_back_to_where_it_was_pressed(home):
    home.enter_keys()
    home.internet.remaining = 7
    for data, back in (({}, "/#new"), ({"back": "settings"}, "/settings#keys")):
        assert home.browser.post("/downloads/check", data=data, follow_redirects=False).headers["location"] == back
    assert "7 OpenSubtitles downloads left today" in home.get("/settings").text
    assert home.stranger.post("/downloads/check").headers.get("location") != "/#new"


def test_settings_says_it_beside_the_key(home):
    assert "OpenSubtitles downloads" not in home.get("/settings").text
    with_key(home)
    save(home)
    page = home.get("/settings").text
    assert "98 of 100 OpenSubtitles downloads left" in page and "Check now" not in page
    assert "different with and without a login" in home.get("/settings/opensubtitles").text


def test_a_match_saves_the_number(home):
    with_key(home)
    home.runner._make_source().fetch(7589, EPISODE)  # as a match does
    assert json.loads(home.store.get_setting("downloads_left"))["left"] == home.internet.remaining == 19
    assert "OpenSubtitles downloads left" in line(home.get("/").text)
