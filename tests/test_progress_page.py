"""The page that follows a show from Fix names, what Home says meanwhile, and the browser tab."""

import re
import threading

import pytest

from helpers import words
from mediasleuth.library import read_show
from mediasleuth.models import FileClues
from mediasleuth.scan import scan_input
from mediasleuth.show_run import COMPARE, ShowRun, Whole
from test_web import plain, site  # noqa: F401


@pytest.fixture
def running(site):  # noqa: F811
    """A show with two seasons whose names are being checked. `running.show(whole)` sets how far it is."""
    root = site.data / "TV Shows" / "Night Show"
    for place in ("Season 01/a.mkv", "Season 01/b.mkv", "Season 02/c.mkv"):
        (root / place).parent.mkdir(parents=True, exist_ok=True)
        (root / place).write_bytes(b"video")
    site.store.set_setting("input_dir", str(site.data / "Input"))
    (site.data / "Input").mkdir(exist_ok=True)
    runner = site.app.state.runner
    batch = site.store.start_batch()
    runner.names_in = root
    runner.show = ShowRun.of(read_show(root))
    files = site.files = runner.show.files
    site.whole = Whole((files,), (False,)).start({file.key: None for file in files})
    site.read = site.whole.reached(3).know({file.key: FileClues(1.0, "", None) for file in files}).enter(0)
    site.batch = f"/batch/{batch}?watching=1&names=1"

    def show(whole):
        runner.whole = whole
        return site.get(site.batch).text
    site.show = show
    yield site
    runner.show = runner.names_in = runner.whole = None


def title(page):
    return re.search(r"<title>(.*?)</title>", page)[1]


def test_the_page_shows_the_show_and_its_parts(running):
    page = running.show(running.read.begin("screen", running.files[1:]).reached(1))
    said = words(page.replace("<", " <"))
    assert "Night Show : reading the text on screen" in said
    assert "3 files Matching now Season 2: c.mkv" in said
    assert ("Subtitles in your files Done, 3 files Text on screen File 2 of the 2 that need it Listening Only if needed "
            "Compare At the end. Downloads subtitles only if needed") in said
    assert "can finish before the bar is full" in said
    assert title(page) == "Text on screen · MediaSleuthID: Night Show"
    assert page.count('id="working"') == page.count('href="#working"') == 1
    assert page.count('aria-current="step"') == 2  # Match, and the part within it
    assert page.count("<progress") == 1 and " of 4" in said and "part " not in said


def test_no_match_is_called_right_or_wrong_before_the_end(running):
    said = words(running.show(running.read.begin("screen").begin("spoken").begin(COMPARE)))
    assert "All files together" in said and "At the end the app compares all files" in said and "Not needed" in said
    assert not re.search(r"\d+ (right|wrong|unsure)", said) and "%" not in said


def test_the_picture_is_of_the_file_it_is_busy_with(running):
    source = re.search(r'src="(/batch/\d+/picture/2\.jpg)"', running.show(running.whole.reached(2)))[1]
    assert running.get(source).headers["content-type"].startswith("image/")
    assert running.get(source.replace("/2.jpg", "/3.jpg")).status_code == 404


def test_home_leads_to_the_show_and_says_what_is_done(running):
    running.show(running.whole.reached(1))
    page = running.get("/").text
    assert "Matching Night Show" in words(page) and "Night Show: reading subtitles" in words(page)
    assert re.search(r'href="/batch/\d+\?watching=1&amp;names=1"', page) and "#working" not in page
    assert title(page) == "Subtitles · MediaSleuthID: Night Show" and "until you approve their new names" not in words(page)


def test_loading_again_or_without_auto_refresh_shows_the_same_bar(running):
    running.show(running.whole.reached(1).count_read("subtitles"))
    bars = {re.search(r"<progress [^>]*>", running.get(path).text)[0]
            for path in (running.batch, running.batch, running.batch + "&still=1", "/", "/?still=1")}
    assert len(bars) == 1


def test_there_is_no_bar_before_the_app_knows_what_to_read(running):
    for path in ("/", running.batch):
        page = running.get(path).text
        assert "<progress" not in page and "Night Show: matching has started" in words(page)


def test_auto_refresh_is_not_called_updating(running):
    for path in ("/", running.batch):
        page = words(running.get(path))
        assert "Turn off auto-refresh" in page and "carries on either way" in page
        still = words(running.get(path + ("&" if "?" in path else "?") + "still=1"))
        assert "Turn on auto-refresh" in still and "Refresh now" in still
        assert "Stop updating" not in page + still and "Update" not in page + still


def test_a_real_run_from_fix_names_has_its_card(site, monkeypatch):  # noqa: F811
    root = site.data / "TV Shows" / "Atlantic Lighthouses"
    (root / "Season 04").mkdir(parents=True)
    (root / "Season 04/a.mkv").write_bytes(b"video")
    site.store.set_setting("input_dir", str(site.data / "Input"))
    site.store.set_setting("names_dir", str(root))
    site.enter_keys()
    site.store.set_choice(str(root), {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4]})
    runner, go, there = site.app.state.runner, threading.Event(), threading.Event()
    read = runner._read_clues

    def slow(path):
        there.set()
        go.wait(5)
        return read(path)
    monkeypatch.setattr(runner, "_read_clues", slow)
    batch = runner.start(names_in=root)
    try:
        assert there.wait(5)
        said = words(site.get(f"/batch/{batch}?watching=1"))  # without names=1, as an old link has it
        assert "reading subtitles" in said and "Season 4: a.mkv" in said and "Nothing is renamed." in said
    finally:
        go.set()
        site.finish()
    assert runner.show is None


@pytest.mark.parametrize("status, says", [("failed", "Stopped"), ("interrupted", "Stopped")])
def test_the_tab_says_that_it_stopped(site, status, says):  # noqa: F811
    batch = site.store.start_batch()
    site.store.finish_batch(batch, status)
    assert title(site.get(f"/batch/{batch}").text) == f"{says} · MediaSleuthID"


def test_every_page_has_the_icons_and_they_need_no_login(site):  # noqa: F811
    page = site.get("/settings").text
    links = re.findall(r'<link rel="(icon|apple-touch-icon)" href="(/static/[^"]+)"', page)
    assert [rel for rel, _ in links] == ["icon", "icon", "apple-touch-icon"]
    kinds = [site.get(to).headers["content-type"] for _, to in links]
    assert "icon" in kinds[0] and kinds[1:] == ["image/svg+xml", "image/png"]


def test_files_of_input_say_the_same(site):  # noqa: F811
    site.enter_keys()
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", "ATLANTIC_LIGHTHOUSES_S4D1/b.mkv")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 2, "Reading on-screen text in ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    runner = site.app.state.runner
    files = tuple(scan_input(site.data / "Input"))
    clues = {file.key: FileClues(1.0, "", None) for file in files}
    runner.whole = Whole((files,), (False,)).start(dict.fromkeys(clues)).know(clues).enter(0).begin("screen", files)
    try:
        for path in ("/", f"/batch/{batch}?watching=1"):
            page = site.get(path).text
            assert "Season 4: reading the text on screen" in words(page) and page.count("<progress") == 1
            assert title(page) == "Text on screen · MediaSleuthID: Atlantic Lighthouses, Season 4"
        assert "File 1 of 2" in words(page) and "Only if needed" in words(page)
    finally:
        runner.whole = None


def another_show(site):  # noqa: F811
    """The user has chosen another folder on Fix names meanwhile."""
    root = site.data / "TV Shows" / "Foxtail"
    (root / "Season 01").mkdir(parents=True)
    (root / "Season 01" / "Foxtail S01E01.mkv").write_bytes(b"video")
    site.store.set_setting("names_dir", str(root))
    site.store.set_choice(str(root), {"tmdb_id": 7589, "show": "Foxtail", "seasons": [4]})
    return root


def test_it_names_the_show_being_matched_after_another_is_chosen(running):
    another_show(running)
    running.app.state.runner.show = None  # its files aren't listed yet
    said = words(running.get(running.batch))
    assert "Matching Night Show" in said and "Foxtail" not in said
    assert "The app is still matching Night Show." in words(running.get("/fix"))


def test_match_says_that_it_has_to_wait_for_the_other_show(running):
    another_show(running)
    running.enter_keys()
    answer = running.post("/fix/match")
    assert answer.status_code == 409 and answer.url.path == "/fix/match"
    assert "The app hasn't started on this show" in words(answer) and "still matching Night Show." in words(answer)
    running.app.state.runner.names_in = None  # it's Input
    assert "The app hasn't started on this show" in words(running.post("/fix/match"))
    page = running.get("/fix").text
    assert "names=1" not in page and "still matching the files in Input." in words(page)
    said = words(running.get(running.batch.replace("&names=1", "")))
    assert "Foxtail" not in said and "Nothing is moved or changed." in said


def test_the_end_leads_back_to_the_show_that_was_matched(running):
    night = running.app.state.runner.names_in
    batch = running.store.latest_batch_id()
    running.store.save_results(batch, {"title": "x", "names_in": str(night), "stopped": None, "resets_at": None,
                                       "missing_references": [], "downloads_left": None}, [])
    running.store.finish_batch(batch, "done")
    running.store.set_setting("names_dir", str(night))
    assert running.get(running.batch).url.path == "/fix"
    other = another_show(running)
    page = running.get(running.batch)
    assert page.url.path == f"/batch/{batch}" and "The names of Night Show are checked" in words(page)
    assert running.store.get_setting("names_dir") == str(other)
    form = dict(re.findall(r'<input type="hidden" name="(section|folder)" value="([^"]*)">', page.text))
    assert running.post("/settings", data=form).url.path == "/fix"
    assert running.store.get_setting("names_dir") == str(night)
