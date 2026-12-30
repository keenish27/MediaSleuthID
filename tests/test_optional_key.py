"""TV shows need no OpenSubtitles key, so a missing one is only mentioned where it could help."""

import re

import pytest

from helpers import talk, words
from mediasleuth import opensubs, subvault
from mediasleuth.models import Reference
from test_fix_pages import fix, named  # noqa: F401  (fixture)
from test_review import DISC, E1, E2, review  # noqa: F401  (fixture)
from test_settings_pages import row
from test_web import site  # noqa: F401  (fixture)

@pytest.fixture
def no_key(review):  # noqa: F811
    review.site.app.state.keys.forget("os_key")
    return review


HINT = "A free OpenSubtitles key may help with"


def test_home_never_asks_for_it(site):  # noqa: F811
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.app.state.keys.set("tmdb_key", "T")
    assert "OpenSubtitles" not in words(site.get("/").text)


def test_review_mentions_it_once_beside_the_files_it_could_help(no_key):
    review = no_key  # noqa: F811
    for name in ("a.mkv", "b.mkv"):
        review.add(name, None, "unsure", folder=DISC, wants_key=True)
    review.add("c.mkv", E1, wants_key=True)
    page = words(review.page())
    assert page.count(HINT) == 1 and f"{HINT} the 2 Unsure files. Add a key, then match again." in page


@pytest.mark.parametrize("kind, wants, key", [("strong", True, ""), ("unsure", False, ""), ("unsure", True, "K")])
def test_review_says_nothing_when_it_would_not_help(no_key, kind, wants, key):
    review = no_key  # noqa: F811
    review.add("a.mkv", E1, kind, wants_key=wants)
    if key:
        review.site.app.state.keys.set("os_key", key)
    assert HINT not in words(review.page())


@pytest.mark.parametrize("stopped", [subvault.DOWN, opensubs.DOWN])
def test_home_and_review_say_which_service_is_down(review, stopped):  # noqa: F811
    review.add("a.mkv", None, "waiting", stopped=stopped)
    home = words(review.page("/"))
    assert stopped in home.replace("\u2019", "'") and "can go on now" not in home


def test_a_match_from_before_it_was_optional_can_be_matched_again(review):  # noqa: F811
    assert opensubs.explained("Enter your OpenSubtitles key in Settings.") == opensubs.NO_LONGER_NEEDED
    review.add("a.mkv", None, "waiting", stopped="Enter your OpenSubtitles key in Settings.")
    assert "1 file can go on now" in words(review.page("/"))


def test_settings_show_the_order_and_no_problem(site):  # noqa: F811
    page = site.get("/settings").text
    first, second = row(page, "Subvault"), row(page, "OpenSubtitles")
    assert "On" in first and "No key needed" in first and "Add key" not in first
    assert "Optional, not added" in second and "Add key" in second
    assert "<svg" not in re.search(r"<li><span><b>2\. OpenSubtitles.*?</li>", page, re.S)[0]
    assert "never file names" in page


def test_the_keys_are_tested_without_the_optional_one(site):  # noqa: F811
    site.app.state.keys.set("tmdb_key", "T")
    page = site.post("/settings/test").text
    assert "TMDB works" in page and "Problem" not in page


def test_its_page_without_a_key_does_not_break(site):  # noqa: F811
    answer = site.post("/settings", data={"section": "keys", "service": "opensubtitles", "test": "1"})
    assert answer.status_code == 409 and "Enter your OpenSubtitles key" in answer.text


@pytest.mark.parametrize("releases, says", [
    (["Subvault DVDRip [x]"], "Subvault"), (["Some.Release"], "OpenSubtitles"),
    (["Some.Release", "Subvault [x]"], "Subvault, OpenSubtitles")])
def test_the_details_say_where_the_subtitles_came_from(review, releases, says):  # noqa: F811
    review.add("a.mkv", E1)
    for release in releases:
        review.store.save_reference(7589, E1.code, talk(1) + release, release)
    [item] = review.store.review_rows()
    page = review.page(f"/review?open={item.id}")
    assert f"<dt>Subtitles from</dt><dd>{says}</dd>" in page


def test_the_optional_key_opens_when_something_in_it_is_wrong(site):  # noqa: F811
    folded = '<details class="sheet optkey">'
    assert folded in site.get("/setup/keys").text
    page = site.post("/setup/keys", data={"tmdb_key": "T", "os_key": "K"}).text
    assert folded not in page and '<details class="sheet optkey" open>' in page and "Choose one of these" in page


def test_fix_names_mentions_it_too(fix):  # noqa: F811
    fix.add(named("S04E01"), None, "unsure", wants_key=True)
    assert HINT not in words(fix.page())
    fix.site.app.state.keys.forget("os_key")
    assert f"{HINT} the Unsure file." in words(fix.page())


def test_subvault_can_be_turned_off(site):  # noqa: F811
    assert 'href="/settings/subvault"' in site.get("/settings").text
    page = site.post("/settings/subvault", data={"value": "0"}).text
    assert "Off" in row(page, "Subvault") and "TV shows get no new subtitles without it or a key" in row(page, "Subvault")
    assert "asks Subvault" not in page and "Now: Off" in site.get("/settings/subvault").text
    site.app.state.keys.set("os_key", "K")
    assert "get no new subtitles" not in site.get("/settings").text
    assert "still get subtitles from Subvault" not in site.get("/settings/opensubtitles").text
