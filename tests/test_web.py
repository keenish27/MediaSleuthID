import json
import re
from functools import partial
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from helpers import another, summary, talk
from mediasleuth.models import (Clue, Episode, FileClues, MatchResult, Move, Pick, Replace, ScreenLine,
                                VideoFile)
from mediasleuth.mover import MARKER
from mediasleuth.opensubs import OpenSubs
from mediasleuth.limit import LIMIT_REACHED, LIMIT_SHOWN
from mediasleuth.speech import MODEL
from mediasleuth.web import create_app

SITE = "http://127.0.0.1:8484"
KEYS = {"tmdb_key": "MARKERTMDB", "os_key": "MARKERKEY",
        "os_user": "MARKERUSER", "os_password": "MARKERPASS"}
E1 = Episode(4, 1, "Flight of the Pelican", "Michael...", 32)
E2 = Episode(4, 2, "Borderline Peculiarities", "Gerald Sr...", 32)


class Internet:
    """TMDB with a 3-episode season 4, and OpenSubtitles with a download limit."""

    def __init__(self):
        self.remaining, self.downloaded, self.login_status = 20, [], 200
        self.no_show = False  # when set, TMDB knows no show at all
        self.titles = {n: f"Title {n}" for n in (1, 2, 3)}

    def __call__(self, request):
        path = request.url.path
        if request.url.host == "api.themoviedb.org":
            return self.tmdb(path)
        if request.url.host == "dl.example":
            number = int(path.strip("/"))  # from 100 up, a second version
            return httpx.Response(200, text=another(number - 100) if number > 100 else talk(number))
        path = path.removeprefix("/api/v1")
        if path == "/login":
            return httpx.Response(self.login_status, json={
                "base_url": "api.opensubtitles.com", "token": "MARKERTOKEN"})
        if path == "/infos/user":
            return httpx.Response(200, json={"data": {"remaining_downloads": self.remaining}})
        if path == "/infos/formats":
            return httpx.Response(200, json={"data": {}})
        if path == "/subtitles":
            number = int(request.url.params["episode_number"])
            return httpx.Response(200, json={"data": [{"attributes": {
                "download_count": -file_id, "release": f"R{file_id}", "files": [{"file_id": file_id}],
                "feature_details": {"season_number": 4, "episode_number": number}}}
                for file_id in (number, number + 100)]})
        number = json.loads(request.content)["file_id"]
        self.remaining -= 1
        self.downloaded.append(number)
        return httpx.Response(200, json={"link": f"https://dl.example/{number}",
                                         "remaining": self.remaining, "reset_time": "7 hours"})

    def tmdb(self, path):
        if path.endswith("/search/tv"):
            return httpx.Response(200, json={"results": [] if self.no_show else [
                {"id": 7589, "name": "Atlantic Lighthouses", "first_air_date": "2003-10-05"}]})
        if "/season/" in path:
            return httpx.Response(200, json={"episodes": [
                {"episode_number": n, "name": self.titles[n], "overview": summary(n), "runtime": None}
                if path.endswith("/4") else
                {"episode_number": n, "name": f"Older {n}", "overview": summary(n + 50),
                 "runtime": None} for n in (1, 2, 3)]})
        return httpx.Response(200, json={"name": "Atlantic Lighthouses", "first_air_date": "2003-10-05", "seasons": [
            {"season_number": n, "episode_count": 3, "name": f"Season {n}"} for n in (3, 4)]})


def signed_in(app, browser):
    """Signs a browser in without the password, whose check is slow on purpose."""
    store, login = app.state.store, app.state.login
    store.create_account("tester", "unused")
    browser.cookies.set(login.cookie, login.open())
    return browser


class Site:
    def __init__(self, tmp_path, account=True):
        self.internet = Internet()
        self.data = tmp_path / "data"
        self.app = create_app(self.data, client=httpx.Client(
            transport=httpx.MockTransport(self.internet)))
        self.store, self.runner = self.app.state.store, self.app.state.runner
        self.runner._read_screen = lambda path: ()  # the real reader is slow; see test_picture
        self.runner._read_clues = lambda path: FileClues(100.0, talk(1), None)
        self.runner._find_growing = lambda files: set()
        self.app.state.lengths._read = lambda path: None  # these aren't real videos
        self.browser = TestClient(self.app, base_url=SITE)
        self.stranger = TestClient(self.app, base_url=SITE, follow_redirects=False)  # not signed in
        if account:
            signed_in(self.app, self.browser)
        self.get, self.post = self.browser.get, self.browser.post

    def use_input(self, *names):
        folder = self.data / "Input"
        for name in names:
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(b"video")
        self.store.set_setting("input_dir", str(folder))

    def enter_keys(self):
        return self.post("/settings", data={"section": "keys", **KEYS})

    def finish(self):
        self.runner._thread.join(5)

    def show(self, results, **group):
        batch = self.store.start_batch()
        self.store.save_results(batch, {
            "title": "Atlantic Lighthouses, Season 4", "missing_references": [],
            "resets_at": None, "stopped": None, "downloads_left": None} | group, results)
        self.store.finish_batch(batch, "done")
        return self.get(f"/batch/{batch}").text


@pytest.fixture
def site(tmp_path, monkeypatch):
    # the real client leaves a second between calls
    monkeypatch.setattr("mediasleuth.web.OpenSubs", partial(OpenSubs, sleep=lambda seconds: None))
    return Site(tmp_path)


def result(key="/in/D1/a.mkv", episode=E1, strong=False, dialogue=0.0, reason="r", **more):
    return MatchResult(key, episode, strong, dialogue, None, 0.0, reason, **more)


def plain(page: str) -> str:
    """The page without the places where a long name may break."""
    return re.sub(r'<wbr>|<span class="nb">([^<]*)</span>', r"\1", page)


# --- settings

def test_settings_offer_the_apps_own_folder(site):
    page = plain(site.get("/settings").text)
    assert str(site.data / "Input") in page and "Test mode" in page
    assert (site.data / "Input").is_dir()


def test_entered_key_never_in_page(site):
    site.enter_keys()
    page = site.get("/settings/tmdb").text + site.get("/settings/opensubtitles").text
    assert page.count("Entered, until the app is closed") == 4
    for path in ("/settings", "/settings/tmdb", "/settings/opensubtitles", "/"):
        assert "MARKER" not in site.get(path).text


def test_blank_field_keeps_old_value(site):
    site.enter_keys()
    site.post("/settings", data={"section": "keys", "tmdb_key": "", "os_key": "NEW"})
    assert site.app.state.keys.get("tmdb_key") == "MARKERTMDB"
    assert site.app.state.keys.get("os_key") == "NEW"


def test_forget_keys_clears_them(site):
    site.enter_keys()
    page = site.post("/settings", data={"section": "forget"}).text
    assert "Entered" not in page and site.app.state.keys.get("os_key") is None


def test_confirm_likely_is_off_until_chosen(site):
    assert "Use subtitles to confirm Likely matches" in site.get("/settings").text
    assert site.store.get_setting("confirm_likely") != "1"
    site.post("/settings/likely", data={"value": "1"})
    assert site.store.get_setting("confirm_likely") == "1"
    site.enter_keys()  # saving something else must not switch it off
    assert site.store.get_setting("confirm_likely") == "1"
    site.post("/settings/likely", data={"value": "0"})
    assert site.store.get_setting("confirm_likely") != "1"


def test_services_can_be_tested(site):
    site.enter_keys()
    page = site.post("/settings/test").text
    assert "TMDB works" in page and "OpenSubtitles works, 20 downloads left today" in page


def test_opensubtitles_works_with_only_a_key(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/D1_t00.mkv")
    site.post("/settings", data={"section": "keys", "tmdb_key": "T", "os_key": "K"})
    assert "OpenSubtitles key" not in site.get("/").text
    page = site.post("/settings/test").text
    assert "OpenSubtitles accepted the key" in page and "unknown" not in page


def test_half_a_login_is_explained(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/D1_t00.mkv")
    site.post("/settings", data={"section": "keys", "tmdb_key": "T", "os_key": "K", "os_user": "U"})
    for page in (site.get("/").text, site.post("/settings/test").text):
        assert "both the OpenSubtitles username and password" in page


def test_failed_service_test_says_which(site):
    site.enter_keys()
    site.internet.login_status = 401
    page = site.post("/settings/test").text
    assert "TMDB works" in page and "OpenSubtitles didn&#39;t accept the login" in page


def test_removing_one_key_keeps_the_others(site):
    site.enter_keys()
    page = site.post("/settings", data={"section": "keys", "test": "1", "forget": "os_key"}).text
    assert site.app.state.keys.get("os_key") is None and site.app.state.keys.get("tmdb_key") == "MARKERTMDB"
    assert "OpenSubtitles key removed." in page


def test_unknown_key_name_removes_nothing(site):
    site.enter_keys()
    assert site.post("/settings", data={"section": "keys", "forget": "all"}).status_code == 400
    assert site.app.state.keys.get("tmdb_key")


def test_keys_are_saved_and_tested_with_one_button(site):
    page = site.post("/settings", data={"section": "keys", "test": "1", **KEYS}).text
    assert "Works:</strong> TMDB works" in page and "20 downloads left today" in page


def test_keys_are_never_in_any_page(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.internet.login_status = 401
    pages = [site.post("/settings", data={"section": "keys", "test": "1", **KEYS}).text,
             site.post("/setup/keys", data=KEYS).text]
    site.internet.login_status = 200
    pages += [site.post("/settings", data={"section": "keys", "tmdb_key": "MARKERNEW"}).text]
    pages += [site.get(path).text for path in ("/", "/settings", "/settings/tmdb", "/settings/opensubtitles", "/setup", "/setup/app", "/settings/naming", "/setup/folders", "/setup/keys",
                                               "/fix", "/history", "/review")]
    assert not [page for page in pages if "MARKER" in page]


# --- choosing a folder

def test_folder_chooser_links_every_part_it_may_open(site):
    folder = site.data / "Input" / "Rips"
    folder.mkdir()
    page = site.get("/browse", params={"path": str(folder)}).text
    crumbs = re.search(r'<nav class="crumbs".*?</nav>', page, re.S)[0]
    linked = [unquote(path) for path in re.findall(r"path=([^\"]+)", crumbs)]
    assert linked[-2:] == [str(site.data), str(site.data / "Input")]
    assert "/" not in linked and "/private" not in linked  # the app may not open these
    assert all(site.get("/browse", params={"path": path}).status_code == 200 for path in linked)


def test_first_view_names_the_places(site):
    page = site.get("/browse").text
    assert "Choose a folder" in page and "Suggested." in page and "Somewhere else on this computer" in page


def test_folder_chosen_from_setup_returns_to_setup(site):
    folder = site.data / "Input" / "Rips"
    (folder / "x").mkdir(parents=True)
    page = site.get("/browse", params={"path": str(folder), "back": "setup"}).text
    assert 'name="back" value="setup"' in page and 'href="/setup/folders">Cancel' in page
    answer = site.post("/settings", data={"section": "folder", "folder": str(folder), "back": "setup"},
                       follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/setup/folders"
    answer = site.post("/settings", data={"section": "finished", "folder": str(folder / "x"), "back": "setup"})
    assert answer.status_code == 409 and 'href="/setup/folders">Cancel' in answer.text  # and the reason, on the chooser


def test_chosen_folder_is_saved(site):
    folder = site.data / "Input" / "Rips"
    folder.mkdir()
    assert "Rips" in site.get("/browse", params={"path": folder.parent}).text
    site.post("/settings", data={"section": "folder", "folder": str(folder)})
    assert site.store.get_setting("input_dir") == str(folder)


def test_speech_setting_and_missing_model_notice(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    page = site.get("/settings/listening").text
    assert 'value="1" checked' in page and "The speech model isn’t installed" in page
    assert "The speech model isn’t installed" in site.get("/").text
    page = site.post("/settings/listening", data={"value": "0"}).text
    assert site.store.get_setting("use_speech") == "0"
    assert "speech model isn" not in page + site.get("/").text
    site.post("/settings/listening", data={"value": "1"})
    model = site.data / "models" / MODEL
    model.mkdir(parents=True)
    (model / "model.bin").write_bytes(b"fake")
    assert "speech model isn" not in site.get("/settings").text + site.get("/").text


def test_speech_reader_gets_the_apps_model(site, monkeypatch):
    seen = []
    monkeypatch.setattr("mediasleuth.web.read_speech", lambda *a: seen.append(a) or "")
    site.runner._read_speech(Path("/in/a.mkv"))
    assert seen == [(Path("/in/a.mkv"), site.data / "models" / MODEL)]


def test_browse_refuses_outside_allowed_folders(site):
    link = site.data / "Input" / "link"
    link.symlink_to("/etc")
    for path in ("/etc", str(link), str(site.data / ".." / "..")):
        assert site.get("/browse", params={"path": path}).status_code == 403
        assert site.post("/settings", data={"section": "folder", "folder": path}).status_code == 403


def test_browse_unreachable_folder_is_plain(site):
    response = site.get("/browse", params={"path": str(site.data / "gone")})
    assert response.status_code == 404 and "Can’t open" in response.text


# --- home and groups

def test_home_lists_groups_and_warns_about_missing_keys(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv", "loose.mkv")
    page = site.get("/").text
    assert "Add your TMDB key" in page
    site.enter_keys()
    page = site.get("/").text
    assert "Atlantic Lighthouses, Season 4" in page and "1 file isn’t in a folder" in page


def test_missing_input_says_cannot_reach(site):
    site.store.set_setting("input_dir", str(site.data / "gone"))
    page = site.get("/").text
    assert "Can’t open the Input folder" in page
    assert "No new videos" not in page and "No video files" not in page


def test_choosing_show_and_season(site):
    site.use_input("ASHTON_FAM_VOL1_D1A/a.mkv")
    site.enter_keys()
    page = site.get("/group/ASHTON_FAM_VOL1_D1A", params={"q": "atlantic"}).text
    assert "Atlantic Lighthouses" in page and "Season 4" in page
    site.post("/group/ASHTON_FAM_VOL1_D1A", data={
        "tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [3, 4]})
    assert site.store.get_choice("ASHTON_FAM_VOL1_D1A") == {
        "tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [3, 4]}
    assert site.store.get_cached("tmdb:/tv/7589/season/3", 100) is not None
    assert "Atlantic Lighthouses, Seasons 3, 4" in site.get("/").text


def test_choosing_a_show_saves_every_season(site):
    site.use_input("ASHTON_FAM_VOL1_D1A/a.mkv")
    site.enter_keys()
    site.post("/group/ASHTON_FAM_VOL1_D1A", data={
        "tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [3]})
    assert site.store.get_cached("tmdb:/tv/7589/season/4", 100) is not None  # to judge credits


def test_choosing_no_season_is_explained(site):
    site.use_input("ASHTON_FAM_VOL1_D1A/a.mkv")
    site.enter_keys()
    page = site.post("/group/ASHTON_FAM_VOL1_D1A", data={"tmdb_id": 7589, "show": "X"}).text
    assert "Choose at least one season" in page
    assert site.store.get_choice("ASHTON_FAM_VOL1_D1A") is None


def test_unknown_group_is_404(site):
    site.use_input()
    assert site.get("/group/nothing").status_code == 404


# --- batches

def test_go_opens_batch(site):
    site.store.set_setting("confirm_likely", "1")
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.enter_keys()
    response = site.post("/go", follow_redirects=False)
    batch = site.store.latest_batch_id()
    assert response.status_code == 303 and response.headers["location"] == "/"
    site.finish()
    page = site.get(f"/batch/{batch}").text
    assert "S04E01" in page and "Strong" in page and 'http-equiv="refresh"' not in page
    assert f'href="/batch/{batch}/log">Open the log</a>' in page and 'href="/logs">Back to Logs</a>' in page
    assert site.get(f"/batch/{batch}?watching=1").url.path == "/review"
    log = site.get(f"/batch/{batch}/log.txt")
    assert "Finished" in log.text and "attachment" in log.headers["content-disposition"]
    assert "Finished" in site.get(f"/batch/{batch}/log").text


def test_running_batch_shows_progress_and_refreshes(site):
    batch = site.store.start_batch()
    site.store.set_progress(batch, 3, 15, "Reading D1_t00.mkv")
    page = site.get(f"/batch/{batch}").text
    assert 'http-equiv="refresh" content="5"' in page and "subtitles of D1_t00.mkv" in page
    assert "Reading subtitles" in page


@pytest.mark.parametrize("status,text", [("interrupted", "Matching was interrupted"), ("failed", "Can't reach")])
def test_unfinished_batch_says_why(site, status, text):
    batch = site.store.start_batch()
    site.store.log(batch, "Can't reach the Input folder: /x")
    site.store.finish_batch(batch, status)
    assert text in site.get(f"/batch/{batch}").text.replace("&#39;", "'")


def test_fetch_all_stops_at_limit_and_resumes(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.enter_keys()
    site.internet.remaining = 2
    page = site.post("/test/fetch-all")
    site.finish()
    page = site.get(page.url.path).text
    assert site.internet.downloaded == [1, 2] and LIMIT_SHOWN in page and "S04E03" in page
    site.internet.remaining = 5
    page = site.post("/test/fetch-all")
    site.finish()
    assert site.internet.downloaded == [1, 2, 3]
    assert "All episodes have subtitles" in site.get(page.url.path).text


def test_results_show_scores_and_reasons(site):
    page = site.show([result("/in/D1/a.mkv", strong=True, dialogue=0.93),
                      result("/in/D1/b.mkv", E2, reason="Two episodes scored too close together")])
    assert "Unsure" in page and "too close together" in page and "93%" in page


def test_likely_is_labelled(site):
    page = site.show([result(likely=True, reason="Credits fit this episode. Not confirmed.")])
    assert "Likely" in page and "Credits fit this episode. Not confirmed." in page


@pytest.mark.parametrize("resets_at,text", [("7 hours", "in about 7 hours"), (None, "didn’t say when")])
def test_waiting_is_not_shown_as_unsure(site, resets_at, text):
    page = site.show([result(reason="Waiting for subtitles")],
                     resets_at=resets_at, stopped=LIMIT_REACHED)
    assert "Needs subtitles" in page and "Waiting for" not in page and text in page and "Unsure" not in page


def test_waiting_for_a_login_does_not_say_tomorrow(site):
    page = site.show([result(reason="Waiting for subtitles")],
                     stopped="Enter your OpenSubtitles details in Settings.")
    assert "Enter your OpenSubtitles details" in page and "tomorrow" not in page


def test_used_up_limit_is_not_mentioned_when_nothing_waits(site):
    page = site.show([result(strong=True)], stopped=LIMIT_REACHED, missing_references=["S04E07"])
    assert LIMIT_REACHED not in page


def test_evidence_lists_runner_up_and_episodes_not_compared(site):
    r = MatchResult("/in/D1/a.mkv", E1, True, 0.9, E2, 0.12, "Dialogue matches")
    page = site.show([r], missing_references=["S04E07"])
    assert "Borderline Peculiarities" in page and "12%" in page and "S04E07" in page


TITLE = Clue("title", "S04E01", "“Flight of the Pelican” is on screen", True)
CREDITS = Clue("credits", "S04E02", "Written by A; directed by B", True)
SUMMARY = Clue("summary", "S04E01", "62% of the summary's words are spoken", False)
LENGTH = Clue("length", "S04E01", "32 minutes; TMDB says 32", False)


def test_row_says_which_clue_decided(site):
    assert "Strong: title card" in site.show([result(strong=True, clues=(TITLE, SUMMARY))])
    assert "Strong: dialogue and length" in site.show([result(strong=True, clues=(SUMMARY, LENGTH))])
    assert "Likely: dialogue" in site.show([result(likely=True, clues=(SUMMARY,))])


def test_evidence_lists_every_clue(site):
    page = site.show([result(strong=True, clues=(TITLE, SUMMARY), duration_s=31.4 * 60)])
    assert "Flight of the Pelican” is on screen" in page and "62% of the summary" in page
    assert "31 minutes. TMDB says 32 for S04E01" in page


def test_length_is_shown_without_tmdb_length(site):
    unknown = Episode(4, 1, "Flight of the Pelican", "", None)
    page = site.show([result(episode=unknown, duration_s=1900.0)])
    assert "32 minutes. TMDB doesn&#39;t say for S04E01" in page
    assert "32 minutes" in site.show([result(episode=None, duration_s=1900.0)])


def test_disagreeing_clues_are_both_shown(site):
    page = site.show([result(reason="The clues disagree", clues=(TITLE, CREDITS))])
    assert "S04E01: “Flight" in page and "S04E02: Written by A" in page
    assert "Unsure:" not in page


def test_no_subtitles_is_not_shown_as_a_fault(site):
    site.runner._read_clues = lambda path: FileClues(100.0, "", "No English text subtitles")
    site.runner._read_screen = lambda path: (ScreenLine("FOG SIGNAL", 2.0),)
    site.internet.titles[1] = "Fog Signal"
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.enter_keys()
    site.post("/go")
    site.finish()
    page = site.get(f"/batch/{site.store.latest_batch_id()}").text
    assert "Strong: title card" in page and "No English text subtitles" not in page


def test_unknown_batch_is_404(site):
    for path in ("/batch/99", "/batch/99/log", "/batch/99/log.txt"):
        assert site.get(path).status_code == 404


# --- safety

def test_file_names_are_escaped(site):
    page = site.show([result("/in/D1/<b>x<b>.mkv")])
    assert "&lt;b&gt;x" in page and "<b>x" not in page


def test_screen_text_is_escaped(site):
    page = site.show([result(clues=(Clue("title", "S04E01", "<i>x</i>", True),))])
    assert "&lt;i&gt;x" in page and "<i>x" not in page


def test_other_site_cannot_post(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    for origin in ("https://evil.example", "null", "http://127.0.0.1:9999"):
        assert site.post("/go", headers={"Origin": origin}).status_code == 403
    assert site.post("/go", headers={"Host": "evil.example"}).status_code == 403
    assert site.get("/settings", headers={"Host": "evil.example:8484"}).status_code == 403
    assert site.store.latest_batch_id() is None
    assert site.get("/settings", headers={"Host": "localhost:8484"}).status_code == 200
    assert site.post("/go", headers={"Origin": SITE}).status_code == 200
    site.finish()


def test_bad_addresses_get_a_plain_page(site):
    for path in ("/batch/abc", "/browse?path=%00"):
        response = site.get(path)
        assert response.status_code == 400 and "That didn’t work" in response.text


def test_unreadable_folder_is_shown(site):
    site.use_input("Locked/a.mkv")
    (site.data / "Input" / "Locked").chmod(0)
    try:
        page = site.get("/").text
    finally:
        (site.data / "Input" / "Locked").chmod(0o700)
    assert "These couldn’t be read" in page and "Locked" in page


def test_limit_reached_part_way_shows_the_reset_time(site):
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.enter_keys()
    site.internet.remaining = 1
    page = site.post("/test/fetch-all")
    site.finish()
    assert "in about 7 hours" in site.get(page.url.path).text


# --- the Finished folder

def save_folder(site, kind, folder):
    return site.post("/settings", data={"section": kind, "folder": str(folder)}).text


def test_finished_defaults_to_the_apps_own_folder(site):
    folder = site.data / "Finished"
    assert site.store.get_setting("finished_dir") == str(folder) and str(folder) in plain(site.get("/settings").text)
    assert (folder / MARKER).read_text().strip() == site.store.get_setting("finished_marker")


def test_choosing_finished_writes_the_marker(site):
    folder = site.data / "Library"
    folder.mkdir()
    browse = site.get("/browse", params={"path": str(folder), "use": "finished"}).text
    assert "Choose your Finished folder" in browse and 'value="finished"' in browse
    assert "saved" in save_folder(site, "finished", folder)
    assert site.store.get_setting("finished_dir") == str(folder)
    assert (folder / MARKER).read_text().strip() == site.store.get_setting("finished_marker")


@pytest.mark.parametrize("finished, input_", [("A", "A"), ("A/B", "A"), ("A", "A/B"), ("link", "A")])
def test_finished_and_input_cannot_overlap(site, finished, input_):
    (site.data / "A" / "B").mkdir(parents=True)
    (site.data / "Other").mkdir()
    (site.data / "link").symlink_to(site.data / "A")
    save_folder(site, "folder", site.data / input_)
    assert "separate" in save_folder(site, "finished", site.data / finished)
    assert site.store.get_setting("finished_dir") == str(site.data / "Finished")
    save_folder(site, "folder", site.data / "Other")
    save_folder(site, "finished", site.data / finished)
    assert "separate" in save_folder(site, "folder", site.data / input_)
    assert site.store.get_setting("input_dir") == str(site.data / "Other")


def test_finished_must_be_writable(site):
    folder = site.data / "Locked"
    folder.mkdir(mode=0o500)
    assert "save files in" in save_folder(site, "finished", folder)
    assert site.store.get_setting("finished_dir") == str(site.data / "Finished")


def test_finished_cannot_be_protected(site):
    folder = site.data / "Keep"
    folder.mkdir()
    (site.data / "protected-folders.txt").write_text(f"{folder}\n")
    assert "protected" in save_folder(site, "finished", folder)
    assert list(folder.iterdir()) == []


def test_finished_outside_allowed_places_is_refused(site):
    response = site.post("/settings", data={"section": "finished", "folder": "/etc"})
    assert response.status_code == 403


def test_finished_cannot_change_while_moves_wait(site):
    folder = site.data / "Library"
    folder.mkdir()
    site.store.add_moves([Move(0, 1, Path("/in/a.mkv"), Path("/out/a.mkv"), 1, 1, 7, (), None, "you")])
    assert "waiting" in save_folder(site, "finished", folder)
    assert site.store.get_setting("finished_dir") == str(site.data / "Finished")


def test_settings_says_when_input_is_protected(site):
    site.use_input("D1/a.mkv")
    assert "can’t move anything" not in site.get("/settings").text
    (site.data / "protected-folders.txt").write_text(f"{site.data / 'Input'}\n")
    assert "can’t move anything" in site.get("/settings").text


def test_continue_setting_is_off_at_first(site):
    assert 'value="0" checked' in site.get("/settings/limit").text
    site.post("/settings/limit", data={"value": "1"})
    assert 'value="1" checked' in site.get("/settings/limit").text
