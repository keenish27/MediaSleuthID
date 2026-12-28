"""Small things the pages say."""

from helpers import words
from mediasleuth.web import said
from test_review import DISC, E1, review, site  # noqa: F401  (fixtures)


def test_the_first_page_says_what_the_app_is(tmp_path):
    from fastapi.testclient import TestClient
    from mediasleuth.web import create_app
    page = TestClient(create_app(tmp_path), base_url="http://127.0.0.1").get("/").text
    assert "MediaSleuthID gives ripped video files their proper names. First, a login." in words(page)


def test_setup_seen_again_leads_back_to_settings(site):  # noqa: F811
    assert "Back to Settings" not in site.get("/setup").text
    site.use_input(f"{DISC}/a.mkv")
    assert '<a class="btn second" href="/settings">Back to Settings</a>' in site.get("/setup").text


def test_a_disc_folder_as_input_gets_a_hint(site):  # noqa: F811
    site.use_input(f"{DISC}/a.mkv")
    disc = site.data / "Input" / DISC
    page = site.get("/browse", params={"use": "input", "path": str(disc)}).text
    assert "This looks like one disc's folder. Input is usually the folder above it." in words(page)
    assert "Use the folder above" in page and f'name="folder" value="{disc.parent}"' in page
    for use, path in (("input", disc.parent), ("finished", disc)):
        assert "one disc's folder" not in words(site.get("/browse", params={"use": use, "path": str(path)}).text)


def test_waiting_files_are_not_said_to_wait_twice(review):  # noqa: F811
    review.add("a.mkv", None, "waiting")
    text = words(review.page())
    assert "Needs subtitles Needs subtitles" not in text and "Waiting for" not in text
    assert "The other clues didn't settle it, and the app couldn't download subtitles to compare." in text and "download limit" not in text


def test_the_apps_words_have_curly_apostrophes():
    assert said("It wasn't moved. It's in Bob's folder. The app can't.") == "It wasn’t moved. It’s in Bob's folder. The app can’t."
    assert said(None) == ""
