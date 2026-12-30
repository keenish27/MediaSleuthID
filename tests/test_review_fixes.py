"""What the designers' review of the whole app found."""

import re
from pathlib import Path

import pytest

import mediasleuth
from helpers import words
from test_fix_pages import fix, named, site  # noqa: F401
from test_history import approve_all
from test_review import E2, review  # noqa: F401

STATIC = Path(mediasleuth.__file__).parent / "static"
KEYS = {"tmdb_key": ("tmdb", "TMDB key"), "os_key": ("opensubtitles", "OpenSubtitles key"),
        "os_user": ("opensubtitles", "OpenSubtitles username"),
        "os_password": ("opensubtitles", "OpenSubtitles password")}


def lead(page):
    return words(re.search(r'<p class="lead">(.*?)</p>', page, re.S)[1])


@pytest.mark.parametrize("name", KEYS)
def test_a_key_is_removed_only_after_a_question(site, name):  # noqa: F811
    site.enter_keys()
    site.app.state.keys.set("os_user", "U")
    site.app.state.keys.set("os_password", "P")
    service, label = KEYS[name]
    for path in (f"/settings/{service}", "/setup/keys"):
        page = site.get(path).text
        [box] = re.findall(rf'<div class="askdel" id="remove-{name}" popover(.*?)</div></div>', page, re.S)
        assert f"Remove the {label}?" in words(box) and "you have to enter it again" in words(box) and "Keep it" in box
        assert page.count(f'name="forget" value="{name}"') == box.count(f'name="forget" value="{name}"') == 1
        assert re.search(rf'<button type="button"[^>]*popovertarget="remove-{name}" aria-label="Remove the {label}"', page)
    assert f"{label} removed." in site.post("/settings", data={"section": "keys", "service": service, "forget": name}).text
    assert site.app.state.keys.get(name) is None


def test_the_search_box_in_history_looks_like_the_other_fields(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    assert re.search(r'<input class="fld" type="search" id="q"', review.page("/history?q=a"))


@pytest.mark.parametrize("files, says", [
    ({"S04E01": "S04E02", "S04E02": "S04E01"}, "The files stay in * and only their names change."),
    ({"S04E01": "S04E02"}, "The file stays in * and only its name changes."),
    ({"S04E01": "S04E02", "S04E05": "S03E01"}, "The files stay inside * but 1 of them goes to another folder there."),
    ({"S04E01": "S03E02", "S04E05": "S03E01"}, "The files stay inside * but all of them go to another folder there."),
    ({"S04E01": "S03E02"}, "The file stays inside * but goes to another folder there.")])
def test_the_new_names_page_says_when_a_file_changes_folder(fix, files, says):  # noqa: F811
    for now, then in files.items():
        fix.add(named(now), then)
    page = fix.check().html
    first, last = says.split(" * ")
    assert lead(page).startswith(first) and lead(page).endswith(last)
    assert ("Goes to" in page) == ("another folder" in says)


def test_a_move_says_it_can_be_undone_later_too(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    assert "You can undo this here, or later in History. Nothing is left to review." in words(review.page("/moves"))


def test_logs_lead_to_the_results_and_to_the_log(site):  # noqa: F811
    batch = site.store.start_batch()
    site.store.log(batch, "a line")
    site.store.finish_batch(batch, "done")
    page = site.get("/logs").text
    for to, text in ((f"/batch/{batch}", "Results"), (f"/batch/{batch}/log", "Log"), (f"/batch/{batch}/log.txt", "Download")):
        assert re.search(rf'<a href="{to}" aria-label="[^"]+">{text}</a>', page)
    assert "<h1>Matching results</h1>" in site.get(f"/batch/{batch}").text
    log = site.get(f"/batch/{batch}/log").text
    assert "<h1>Log</h1>" in log and lead(log).startswith("Today, ")


@pytest.mark.parametrize("look", ["case-board", "night-shift", "paperback"])
def test_only_what_cannot_be_undone_has_a_red_button(look):
    style = (STATIC / look / "style.css").read_text()
    assert "--lamp:#f08a24" in style
    [main] = re.findall(r"\.btn\.main\{(?:background|--bb):([^;]+);", style.replace(".nd .rtop .btn.main", ""))
    assert main == "var(--lamp)"
    assert ".btn.danger.sure2{background:#b3261e" in (STATIC / "app.css").read_text()
