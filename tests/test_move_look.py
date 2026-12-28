"""Matching, checking names and moving: what the pages say and offer."""

import re

import re

import pytest

from helpers import words
from mediasleuth.models import Move, Pick
from test_movie_pages import VIOLET, pick, review, straight  # noqa: F401
from test_review import DISC, E1, E2, E3, FOLDER, choose, moved
from test_web import plain, site  # noqa: F401


# --- matching

def test_matching_page_can_stop_updating(site):  # noqa: F811
    batch = site.store.start_batch()
    site.store.set_progress(batch, 3, 9, "Reading D1_t00.mkv")
    page = site.get(f"/batch/{batch}?watching=1").text
    assert 'http-equiv="refresh" content="5"' in page and "<title>Matching · MediaSleuthID</title>" in page
    assert "Turn off auto-refresh" in page and "Matching carries on either way." in page
    assert "Reading the length and subtitles of D1_t00.mkv." in page and "Reading subtitles" in page and "Nothing is moved or changed." in page
    assert f'href="/batch/{batch}?watching=1&amp;still=1"' in page
    still = site.get(f"/batch/{batch}?watching=1&still=1").text
    assert "http-equiv" not in still and "Refresh now" in still and "Turn on auto-refresh" in still
    assert f'href="/batch/{batch}?watching=1"' in still


def test_a_page_that_updates_itself_may_run_its_script_and_no_other(site):  # noqa: F811
    batch = site.store.start_batch()
    running = f"/batch/{batch}?watching=1"
    page = site.get(running)
    script = re.search(r'<script src="(/static/live\.js\?v=\w+)" data-seconds="5" defer></script>', page.text)[1]
    assert "javascript" in site.get(script).headers["content-type"] and page.text.count("<script") == 1
    policy = page.headers["content-security-policy"]
    assert "script-src 'self';" in policy and "connect-src 'self';" in policy and "default-src 'none'" in policy
    assert '<noscript><meta http-equiv="refresh" content="5"></noscript>' in page.text  # without scripts, as before
    for quiet in (site.get(running + "&still=1"), site.get("/settings")):
        assert "<script" not in quiet.text and "script-src" not in quiet.headers["content-security-policy"]


def test_a_name_cant_bring_a_script(site):  # noqa: F811
    batch = site.store.start_batch()
    site.store.log(batch, '<script src="/static/live.js?x"></script>')
    page = site.get(f"/batch/{batch}?watching=1&still=1")
    assert "&lt;script" in page.text and "script-src" not in page.headers["content-security-policy"]


def test_matching_leads_to_review_by_itself(site):  # noqa: F811
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.enter_keys()
    site.post("/go")
    site.finish()
    batch = site.store.latest_batch_id()
    assert site.get(f"/batch/{batch}?watching=1").url.path == "/review"
    still = site.get(f"/batch/{batch}?watching=1&still=1")
    assert still.url.path == f"/batch/{batch}" and "Matching is finished" in still.text
    assert "Review matches" in still.text


# --- checking the names

def headings(page):
    return re.findall(r'<th colspan="4" scope="rowgroup">.*?<span>(.*?)</span></th>', plain(page), re.S)


@pytest.mark.parametrize("flat", [False, True])
def test_check_page_groups_files_by_new_folder(review, flat):  # noqa: F811
    straight(review, flat)
    review.add("b.mkv", E2)
    review.add("a.mkv", E1)
    choose(review, review.add("x.mkv", None, "unsure"), typed="Bloopers")
    review.add("m.mkv", VIOLET, folder="THE_VIOLET", movie=True)
    page = review.check().html
    assert headings(page) == ["Movies" if flat else "Movies/The Violet (1999)",
                              "TV Shows/Atlantic Lighthouses/Featurettes", FOLDER]
    text = words(page)
    assert text.index("S04E01 - Title 1.mkv") < text.index("S04E02 - Title 2.mkv")


def test_check_page_sends_the_same_fields_as_before(review):  # noqa: F811
    first, taken = review.add("a.mkv"), review.add("b.mkv", E2)
    old = review.finished / FOLDER / "Atlantic Lighthouses - S04E02 - Title 2.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"earlier")
    form = review.form(review.check().text, action="/review/approve")
    assert sorted(form["file"]) == [str(first), str(taken)]
    assert form[f"to-{first}"] == [str(old.with_name("Atlantic Lighthouses - S04E01 - Title 1.mkv"))]
    assert form[f"old-{first}"] == [""] and form[f"old-{taken}"][0].startswith("7:") and "replace" not in form


def test_check_page_names_what_its_button_does(review):  # noqa: F811
    first, taken = review.add("a.mkv"), review.add("b.mkv", E2)
    old = review.finished / FOLDER / "Atlantic Lighthouses - S04E02 - Title 2.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"earlier")
    text = words(review.check())
    assert "1 file ready to move" in text and "1 name is already taken" in text
    assert "takes up space until you delete it in History" in text
    assert "Rename and move 1 file, plus any selected to replace" in text and "Back to Review" in text
    assert "Replace the selected files" in words(review.check(tick={taken}, untick={first}))


# --- moved

def test_moved_page_says_what_stayed_in_input(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    old = review.finished / FOLDER / "Atlantic Lighthouses - S04E02 - Title 2.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"earlier")
    answer = review.approve(review.check())
    page = review.page(f"/moves?{answer.url.query.decode()}")
    text = words(page)
    assert "Done. 1 file moved" in text and "a.mkv" in text and "S04E01 - Title 1.mkv" in text
    assert "TV Shows/Atlantic Lighthouses/Season 04" in text
    assert "Still in Input (1)" in text and "b.mkv" in text and "name is already taken" in text
    assert "Review the other file" in text


def test_moved_page_with_nothing_left_leads_home(review):  # noqa: F811
    review.add("a.mkv")
    review.add("m.mkv", VIOLET, folder="THE_VIOLET", movie=True)
    review.approve(review.check())
    text = words(review.page("/moves"))
    assert "Done. 2 files moved" in text and "Nothing is left to review." in text and "Back to Home" in text
    assert "Movies/The Violet (1999)" in text and "Still in Input" not in text


def test_undo_all_from_the_moved_page(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    review.approve(review.check())
    page = review.page("/moves")
    [form] = [form for form in re.findall(r"<form.*?</form>", page, re.S) if 'action="/history/undo"' in form]
    assert "Undo this move" in form
    review.send("/history/undo", {"move": re.findall(r'name="move" value="(\d+)"', form)})
    review.site.app.state.moves.wait()
    assert review.in_finished() == [] and "2 files are back in Input" in words(review.page("/moves"))


@pytest.mark.parametrize("status, says, to", [
    ("waiting", "Moving was interrupted", "/moves/continue"), ("moving", "Moving was interrupted", "/moves/continue"),
    ("copied", "Copied, but the original", "/moves/1/finish"), ("copied", "Keep both", "/moves/1/keep-both"),
    ("look", "The app can't tell what happened to this file.", "/moves/1/dismiss"),
    ("failed", "1 file didn't move", "Back to Home")])
def test_each_unfinished_state_has_its_button(review, status, says, to):  # noqa: F811
    review.store.add_moves([Move(0, 1, review.input / DISC / "a.mkv", review.finished / FOLDER / "x.mkv",
                                 1, 1, 7, (), None, "you")])
    review.store.update_move(1, status=status, reason="the reason")
    page = review.page("/moves")
    assert says in words(page) and to in page and "Done." not in page
    assert status == "waiting" or "the reason" in words(page) or status == "moving"


def test_moves_page_shows_progress_while_moving(review, monkeypatch):  # noqa: F811
    review.store.add_moves([Move(0, n, review.input / f"{n}.mkv", review.finished / f"{n}.mkv",
                                 1, 1, 7, (), None, "you") for n in (1, 2, 3)])
    for n, status in enumerate(("moved", "moving", "waiting"), 1):
        review.store.update_move(n, status=status)
    monkeypatch.setattr(review.site.app.state.moves, "running", True)
    page = review.page("/moves")
    assert "http-equiv" in page and "Moving files" in page and "<progress" in page
    assert "/moves/continue" not in page and "Moving 2 of 3: 2.mkv" in words(page)


def test_every_moved_file_is_listed_with_its_old_and_new_name(review):  # noqa: F811
    review.store.add_moves([Move(0, n, review.input / f"{n}.mkv", review.finished / f"new {n}.mkv",
                                 1, 1, 7, (), None, "you") for n in range(30)])
    for n in range(30):
        review.store.update_move(n + 1, status="moved")
    page = review.page("/moves")
    assert page.count("<tr") == 31 and "29.mkv" in page and "new 29.mkv" in page and "Undo this move" in page


def test_files_that_need_you_come_before_the_list(review):  # noqa: F811
    review.store.add_moves([Move(0, n, review.input / f"{n}.mkv", review.finished / f"{n}.mkv",
                                 1, 1, 7, (), None, "you") for n in range(3)])
    for n, status in enumerate(("moved", "look", "failed"), 1):
        review.store.update_move(n, status=status, reason="the reason")
    text = words(review.page("/moves"))
    assert text.index("Need a look (2)") < text.index("The other file") < text.index("0.mkv")
    assert "1 file moved, 2 didn't" in text
