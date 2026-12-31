"""Settings: one list, and a page for each setting."""

import re
from pathlib import PurePath

import pytest

from helpers import words
from mediasleuth.names import movie_guesses, parse_folder_name
from test_web import KEYS, site  # noqa: F401  (fixture)

OPTIONS = {"movies": "movie_folders", "listening": "use_speech", "likely": "confirm_likely", "limit": "continue_waiting"}


def row(page, name):
    """What the list says a setting is, and what its button says."""
    found = next(one for one in re.findall(r"<li.*?</li>", page, re.S) if re.search(rf"<b>(\d\. )?{re.escape(name)}</b>", one))
    return words(found)


def test_the_list_shows_what_everything_is_set_to(site):  # noqa: F811
    page = site.get("/settings").text
    assert re.findall(r"<h2[^>]*>(.*?)</h2>", page) == ["Folders and names", "Matching", "Titles", "Subtitles", "Look", "Login", "Troubleshooting"]
    assert "Finished" in row(page, "Finished folder") and "Choose folder" in row(page, "Finished folder")
    assert "A folder for each movie" in row(page, "Movie filing")
    assert "On" in row(page, "Listen when there are no subtitles")
    assert "Off" in row(page, "Use subtitles to confirm Likely matches")
    assert "Carry on when the download limit resets" not in page  # it is about a key that isn't there
    assert "Needed, not entered" in row(page, "TMDB") and "Add key" in row(page, "TMDB")
    assert "tester" in row(page, "Username") and 'href="/settings/username"' in page
    assert "Signed in" in row(page, "This browser") and 'action="/signout"' in page
    assert "Open logs" in page and "See setup again" in page
    assert "<input" not in page.split("<main")[1] and ">Change<" not in page
    site.enter_keys()
    assert "Entered" in row(site.get("/settings").text, "OpenSubtitles")


@pytest.mark.parametrize("name", [*OPTIONS, "tmdb", "opensubtitles", "look"])
def test_each_setting_has_a_page_of_its_own(site, name):  # noqa: F811
    site.app.state.keys.set("os_key", "K")
    assert f'href="/settings/{name}"' in site.get("/settings").text
    page = site.get(f"/settings/{name}").text
    assert "Back to Settings" in page and page.count("<h1") == 1
    others = [field for other, field in OPTIONS.items() if other != name]
    assert not any(field in page for field in others)


@pytest.mark.parametrize("name", OPTIONS)
def test_one_setting_is_saved_and_the_others_stay(site, name):  # noqa: F811
    def now():
        return {key: site.store.get_setting(key) or "" for key in OPTIONS.values()}
    for value in ("0", "1", "0"):
        before = now()
        answer = site.post(f"/settings/{name}", data={"value": value}, follow_redirects=False)
        assert answer.status_code == 303 and answer.headers["location"] == f"/settings?saved={name}"
        after = now()
        assert {key for key in after if after[key] != before[key]} <= {OPTIONS[name]}
        assert f'value="{value}" checked' in site.get(f"/settings/{name}").text
    assert "saved." in words(site.get(f"/settings?saved={name}"))
    assert site.post(f"/settings/{name}", data={"value": "x"}).status_code == 400


def test_unknown_settings_do_not_exist(site):  # noqa: F811
    assert site.get("/settings/nope").status_code == 404
    assert site.post("/settings/nope", data={"value": "1"}).status_code == 404
    assert "<b>x" not in site.get("/settings?saved=<b>x").text


def test_a_refused_key_stays_on_its_page(site):  # noqa: F811
    site.internet.login_status = 401
    page = site.post("/settings", data={"section": "keys", "service": "opensubtitles", "test": "1", "os_key": "K",
                                        "os_user": "U", "os_password": "P"}).text
    assert "<h1>OpenSubtitles" in page and "accept the login" in page and "TMDB works" not in page


def test_a_key_that_works_leads_back_to_the_list(site):  # noqa: F811
    page = site.post("/settings", data={"section": "keys", "service": "tmdb", "test": "1",
                                        "tmdb_key": KEYS["tmdb_key"]}).text
    assert "<h1>Settings" in page and "TMDB works" in page and "OpenSubtitles works" not in page


def test_accuracy_test_only_in_test_mode(site):  # noqa: F811
    assert "Accuracy test" in site.get("/settings").text and "Fetch all" in site.get("/settings/accuracy").text


# --- names that help

def test_examples_of_names_are_true(site):  # noqa: F811
    for page in (site.get("/setup/folders").text, site.get("/settings").text):
        text = words(page)
        for name in ("Night Show S1 D1", "Night Movie (1986)", "Night Movie (1986).mkv", "DISC_1", "NEW_FOLDER",
                     "title_t00.mkv"):
            assert name in text
    show = parse_folder_name("Night Show S1 D1")
    assert (show.show, show.season) == ("Night Show", 1)
    for name in ("Night Movie (1986)", PurePath("Night Movie (1986).mkv").stem):
        guess = movie_guesses(name)[0]
        assert (guess.title, str(guess.year)) == ("Night Movie", "1986")
    assert parse_folder_name("DISC_1").season is None and movie_guesses("title_t00") == ()


def test_the_next_step_of_setup_is_at_the_top(site):  # noqa: F811
    for path, button in (("/setup", "Continue"), ("/setup/app", "Continue"), ("/setup/folders", "Use these folders"),
                         ("/setup/keys", "Finish setup")):
        page = site.get(path).text
        assert button in page.split('id="bar"')[1].split('class="w ph2"')[0], path


@pytest.mark.parametrize("user, says", [("Sam", "older opensubtitles.org is a separate one"), (
    "sam@example.com", "You entered an email address, and it wants your username")])
def test_a_refused_login_says_what_to_check(site, user, says):  # noqa: F811
    site.internet.login_status = 401
    answer = site.post("/settings", data={"section": "keys", "service": "opensubtitles", "os_key": "K", "os_user": user,
                                          "os_password": "made-up", "os_login": "needed", "test": "1"})
    assert says in words(answer.text) and "made-up" not in answer.text and user not in answer.text


def test_a_phone_does_not_change_what_is_typed_as_username(site):  # noqa: F811
    field = re.search(r'<input[^>]*name="os_user"[^>]*>', site.get("/settings/opensubtitles").text)[0]
    assert 'autocapitalize="none"' in field and 'autocorrect="off"' in field
    assert "not your email address" in site.get("/settings/opensubtitles").text
