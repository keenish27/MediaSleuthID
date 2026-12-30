"""When the subtitle download limit resets, on every page that says it."""

import re
import time

import pytest

from mediasleuth.limit import DAY_S, Reset, message, reset_of
from mediasleuth.opensubs import OpenSubs, QuotaReached
from mediasleuth.limit import LIMIT_REACHED, LIMIT_SHOWN
from mediasleuth.store import Store
from test_fix_pages import fix  # noqa: F401
from test_home import words
from test_opensubs import EPISODE, Service, connect, entry, utc
from test_review import review  # noqa: F401
from test_runner import D1, FakeSource, world  # noqa: F401
from test_web import result, site  # noqa: F401

NOW = 1_798_000_020.0  # a whole minute
OVER = "The OpenSubtitles download limit has reset. You can press Match again now."


def group(**more):
    return {"stopped": LIMIT_REACHED, "resets_at": None, **more}


def said(saved, ended=NOW, now=NOW):
    return words(message(reset_of(saved, {"finished_at": ended}), now))


@pytest.mark.parametrize("left, text", [
    (4 * 3600 + 600, "in 4 hours and 10 minutes"), (3600, "in 1 hour"), (60, "in 1 minute"), (1, "in 1 minute"),
    (2 * 3600 + 60, "in 2 hours and 1 minute"), (3600 - 1, "in 1 hour")])
def test_before_the_reset_it_says_how_long(left, text):
    assert said(group(resets_utc=NOW + left)) == f"{LIMIT_SHOWN} You can match again {text}."


def test_the_time_goes_down_and_then_it_has_reset():
    saved = group(resets_utc=NOW + 7200, resets_at="2 hours")
    assert "in 1 hour." in said(saved, now=NOW + 3600)
    assert "in 1 minute" in said(saved, now=NOW + 7199)
    assert said(saved, now=NOW + 7200) == said(saved, now=NOW + 90000) == OVER  # from the very second


def test_part_of_a_minute_is_rounded_up_so_that_nobody_is_too_early():
    saved = group(resets_utc=NOW + 59)
    assert "in 1 minute" in said(saved, now=NOW + 59) and said(saved, now=NOW + 60) == OVER


def test_the_browser_gets_the_exact_moment():
    text = message(reset_of(group(resets_utc=NOW + 3600), None), NOW)
    assert re.search(r'<time datetime="([^"]+)">in 1 hour</time>', text)[1] == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW + 3600))


def test_results_of_older_versions_get_an_estimate():
    saved = group(resets_at="16 hours and 45 minutes")
    assert "You can match again in about 16 hours and 45 minutes." in said(saved)
    assert "in about 45 minutes" in said(saved, now=NOW + 16 * 3600) and "16 hours" not in said(saved, now=NOW + 16 * 3600)
    assert said(saved, now=NOW + 17 * 3600) == OVER


@pytest.mark.parametrize("words_", [None, "", "soon", "900 hours"])
def test_without_a_known_time_it_names_none(words_):
    text = said(group(resets_at=words_))
    assert "didn't say when" in text and "Match again to try" in text and "tomorrow" not in text and "hours" not in text
    assert said(group(resets_at=words_), now=NOW + DAY_S) == OVER  # it is a daily limit
    assert "didn't say when" in words(message(reset_of(group(resets_at=words_), None), NOW))


# --- what a matching saves

def one_group(world, batch):  # noqa: F811
    return world.store.results(batch)[0]["group"]


def limited(world, **options):  # noqa: F811
    world.source = FakeSource(limit=0, **options)
    return one_group(world, world.go())


def test_a_match_saves_the_exact_time(world):  # noqa: F811
    world.add(f"{D1}/a.mkv", 2)
    at = time.time() + 5000
    assert limited(world, resets_utc=at)["resets_utc"] == at
    assert world.store.review_rows()[0].group["resets_utc"] == at


def test_matching_too_early_keeps_the_time_also_after_a_restart(world, tmp_path):  # noqa: F811
    world.add(f"{D1}/a.mkv", 2)
    at = time.time() + 5000
    limited(world, resets_utc=at)
    world.store = Store(tmp_path / "app.db")
    again = limited(world, reset_time=None)
    assert again["resets_utc"] == at and not again["resets_about"]


def older(world, ended):  # noqa: F811
    """A match by a version that saved only the service's words."""
    world.add(f"{D1}/a.mkv", 2)
    limited(world, reset_time="16 hours")
    world.store.set_setting("limit_resets", "")
    for table in ("review", "results"):
        world.store._write(f"UPDATE {table} SET grouping = json_remove(grouping, '$.resets_utc', '$.resets_about')")
    world.store._write("UPDATE batches SET finished_at = ?", ended)


def test_matching_too_early_keeps_the_estimate_of_an_older_version(world):  # noqa: F811
    ended = time.time() - 3600
    older(world, ended)
    for _ in range(2):  # the second time it is remembered
        again = limited(world, reset_time=None)
        assert again["resets_utc"] == ended + 16 * 3600 and again["resets_about"]


def test_an_older_estimate_that_has_passed_is_not_kept(world):  # noqa: F811
    older(world, time.time() - 17 * 3600)
    assert limited(world, reset_time=None)["resets_utc"] is None


def test_a_time_that_has_passed_is_not_kept(world):  # noqa: F811
    world.add(f"{D1}/a.mkv", 2)
    limited(world, resets_utc=time.time() - 5, reset_time=None)
    assert limited(world, reset_time=None)["resets_utc"] is None


def test_the_services_words_give_an_estimate_from_that_moment(world):  # noqa: F811
    world.add(f"{D1}/a.mkv", 2)
    saved = limited(world, reset_time="7 hours")
    assert saved["resets_about"] and saved["resets_utc"] == pytest.approx(time.time() + 7 * 3600, abs=20)
    assert limited(world, reset_time=None)["resets_utc"] == saved["resets_utc"]


def test_downloads_that_work_again_end_the_known_time(world):  # noqa: F811
    world.add(f"{D1}/a.mkv", 2)
    limited(world, resets_utc=time.time() + 5000)
    world.source = FakeSource()  # another account, say
    world.go()
    assert not world.store.get_setting("limit_resets")


def test_the_service_is_asked_for_the_time_at_login(monkeypatch):
    from test_opensubs import NOW as THEN
    monkeypatch.setattr("mediasleuth.opensubs.time.time", lambda: THEN)
    service = Service([entry(100)], remaining=0)
    service.user_reset = utc(3600)
    with pytest.raises(QuotaReached) as stop:
        connect(service).fetch(7589, EPISODE)
    assert stop.value.resets_utc == THEN + 3600 and "/download" not in service.paths()


# --- the pages

def where(answer):
    return re.search(r'<script src="(/static/clock\.js\?v=\w+)" defer></script>', answer.text)


def check_page(client, path, text, script):
    answer = client.get(path)
    assert text in words(answer.text), path
    assert bool(where(answer)) == script
    if "<script" not in answer.text:
        assert "script-src" not in answer.headers["content-security-policy"]
    if script:
        assert client.get(where(answer)[1]).status_code == 200 and "&lt;time" not in answer.text


@pytest.mark.parametrize("left, text", [(3600 * 3, "You can match again in 3 hours"), (-70, "limit has reset")])
def test_review_and_home_say_it(review, left, text):  # noqa: F811
    at = time.time() + left
    review.add("a.mkv", None, "waiting", stopped=LIMIT_REACHED, resets_at="16 hours", resets_utc=at)
    batch = review.store.start_batch()
    review.store.save_results(batch, group(title="Atlantic Lighthouses, Season 4", resets_at="16 hours", resets_utc=at,
                                           missing_references=[]), [])
    review.store.finish_batch(batch, "done")
    for path in ("/review", "/"):
        check_page(review.site, path, text, left > 0)
    assert "16 hours" not in review.page() + review.page("/")


@pytest.mark.parametrize("left, text", [(3600 * 3, "You can match again in 3 hours"), (-70, "limit has reset")])
def test_fix_names_says_it(fix, left, text):  # noqa: F811
    fix.add("Season 04/x.mkv", "S04E01")
    batch = fix.store.start_batch()
    fix.store.save_results(batch, group(title="x", names_in=str(fix.root), resets_at="16 hours",
                                        resets_utc=time.time() + left, missing_references=[]), [])
    page = fix.page()
    assert text in words(page) and "16 hours" not in page and bool(re.search("clock.js", page)) == (left > 0)


def test_the_page_of_a_match_says_it(site):  # noqa: F811
    waiting = [result(reason="Waiting for subtitles")]
    assert "You can match again in 3 hours" in words(site.show(waiting, stopped=LIMIT_REACHED, resets_utc=time.time() + 10800))
    assert "limit has reset" in words(site.show(waiting, stopped=LIMIT_REACHED, resets_utc=time.time() - 70))


def test_pages_without_such_a_time_have_no_script(site):  # noqa: F811
    for path in ("/", "/fix", "/review", "/history"):
        check_page(site, path, "", False)


def test_a_file_name_cannot_bring_in_the_script(site):  # noqa: F811
    site.enter_keys()
    site.use_input('ATLANTIC_LIGHTHOUSES_S4D1/<time datetime="x">.mkv')
    assert not where(site.get("/"))


def test_carrying_on_by_itself_has_the_same_time(review):  # noqa: F811
    review.add("a.mkv", None, "waiting")
    batch = review.store.start_batch()
    saved = group(title="Atlantic Lighthouses, Season 4", missing_references=[])
    review.store.save_results(batch, saved | {"resets_utc": time.time() + 7200}, [])
    review.site.runner.continues_at = time.time() + 7260
    page = review.page()
    assert "in 2 hours. Or leave it: the app then carries on by itself" in words(page) and page.count("<time") == 1
