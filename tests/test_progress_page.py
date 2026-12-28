"""The page that follows a show from Fix names, what Home says meanwhile, and the browser tab."""

import re
import threading

import pytest

from helpers import words
from mediasleuth.library import read_show
from mediasleuth.show_run import COMPARE, ShowRun, Whole
from test_web import plain, site  # noqa: F401


@pytest.fixture
def running(site):  # noqa: F811
    """A show with two seasons whose names are being checked. `running.show(run)` sets how far it is."""
    root = site.data / "TV Shows" / "Night Show"
    for place in ("Season 01/a.mkv", "Season 01/b.mkv", "Season 02/c.mkv"):
        (root / place).parent.mkdir(parents=True, exist_ok=True)
        (root / place).write_bytes(b"video")
    site.store.set_setting("input_dir", str(site.data / "Input"))
    (site.data / "Input").mkdir(exist_ok=True)
    runner = site.app.state.runner
    batch = site.store.start_batch()
    runner.names_in = root
    site.run = ShowRun.of(read_show(root), True)
    site.batch = f"/batch/{batch}?watching=1&names=1"

    def show(run):
        runner.show = run
        return site.get(site.batch).text
    site.show = show
    yield site
    runner.show = runner.names_in = None


def title(page):
    return re.search(r"<title>(.*?)</title>", page)[1]


def test_the_page_shows_the_show_its_steps_and_its_seasons(running):
    run = running.run
    page = running.show(run.begin("subtitles", run.files).at(3).begin("screen", run.files[1:]).at(1))
    said = words(page.replace("<", " <"))
    assert "Night Show : part 2 of 4, text on screen, file 2 of 2" in said
    assert "3 files Matching now Reading the text on screen c.mkv" in said
    assert "Subtitles Done, 3 files Text on screen Now Listening Only if needed Compare At the end" in said
    assert "In part 2 of 4, text on screen: Season 1 Done Season 2 File 1 of 1" in said
    assert "The bar is for the whole match. Each part counts its own files" in said
    assert title(page) == "Part 2: 2/2 MediaSleuthID: Night Show"
    assert page.count('id="working"') == page.count('href="#working"') == 1
    assert page.count('aria-current="step"') == 2  # Match, and the step within it


def test_no_match_is_called_right_or_wrong_before_the_end(running):
    said = words(running.show(running.run.begin(COMPARE)))
    assert "All files together" in said and "At the end the app compares all files" in said
    assert not re.search(r"\d+ (right|wrong|unsure)", said) and "%" not in said


def test_downloads_are_shown(running):
    page = running.show(running.run.begin(COMPARE).fetching(True, got=12))
    assert "part 4 of 4, getting subtitles, 12 so far" in words(page)
    assert title(page) == "Part 4 · MediaSleuthID: Night Show"
    assert re.search(r'<progress value="150\d" max="2000"', page)  # three of the four steps are behind it


def test_the_picture_is_of_the_file_it_is_busy_with(running):
    run = running.run.begin("subtitles", running.run.files).at(2)
    source = re.search(r'src="(/batch/\d+/picture/2\.jpg)"', running.show(run))[1]
    assert running.get(source).headers["content-type"].startswith("image/")
    assert running.get(source.replace("/2.jpg", "/3.jpg")).status_code == 404
    running.show(None)
    assert running.get(source).status_code == 404  # only while it is matched


def test_home_leads_to_the_show_and_says_how_far_it_is(running):
    run = running.run
    running.show(run.begin("subtitles", run.files).at(1))
    page = running.get("/").text
    assert "Matching Night Show" in words(page) and "part 1 of 4, subtitles, file 2 of 3" in words(page)
    assert re.search(r'href="/batch/\d+\?watching=1&amp;names=1"', page) and "#working" not in page
    assert title(page) == "Part 1: 2/3 MediaSleuthID: Night Show"
    assert "until you approve their new names" not in words(page)


def test_auto_refresh_is_not_called_updating(running):
    for path in ("/", running.batch):
        page = words(running.get(path))
        assert "Turn off auto-refresh" in page and "carries on either way" in page
        still = words(running.get(path + ("&" if "?" in path else "?") + "still=1"))
        assert "Turn on auto-refresh" in still and "Refresh now" in still
        assert "Stop updating" not in page + still and "Update" not in page + still


def test_the_step_page_before_the_app_knows_the_files(running):
    page = running.show(None)
    assert "Matching Night Show" in words(page) or "Matching" in words(page)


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
        assert "Reading lengths and subtitles a.mkv" in said and "Nothing is renamed." in said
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


def test_files_of_input_say_the_step_as_well(site):  # noqa: F811
    site.enter_keys()
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", "ATLANTIC_LIGHTHOUSES_S4D1/b.mkv")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 2, "Reading on-screen text in ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    runner = site.app.state.runner
    runner.whole = Whole((False,)).at(1, 2).enter(0).at(0, 2)
    try:
        for path in ("/", f"/batch/{batch}?watching=1"):
            page = site.get(path).text
            assert "Season 4: part 2 of 4, text on screen, file 1 of 2" in words(page)
            assert title(page) == "Part 2: 1/2 MediaSleuthID: Atlantic Lighthouses, Season 4"
    finally:
        runner.whole = None
