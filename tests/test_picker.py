"""Choosing a folder: one list, and the page says what the folder is for."""

import pytest

from helpers import words
from test_web import plain, site  # noqa: F401  (fixture)


@pytest.fixture
def computer(site, tmp_path, monkeypatch):  # noqa: F811
    home, drives = tmp_path / "home", tmp_path / "Volumes"
    for folder in (home / "Movies" / "Rips", home / "Desktop", home / ".hidden", drives / "Media", drives / ".quiet"):
        folder.mkdir(parents=True)
    (drives / "Startup").symlink_to("/")
    monkeypatch.setattr("mediasleuth.web.HOME", home)
    monkeypatch.setattr("mediasleuth.web.DRIVES", drives)
    site.home = home
    return site


def test_one_list_with_only_what_exists(computer):
    page = words(computer.get("/browse?use=input"))
    order = [page.index(name) for name in ("InputSuggested", "Movies", "Desktop", "MediaDrive", "Somewhere else")]
    assert order == sorted(order)
    assert not any(name in page for name in ("Downloads", "Startup", ".quiet", "Home folder", "Other drives"))


@pytest.mark.parametrize("use, title, job", [
    ("input", "Choose your Input folder", "Where your new, unnamed videos wait."),
    ("finished", "Choose your Finished folder", "Where videos go after you approve their new names."),
    ("names", "Choose a show's folder", "one show that is already in your library")])
def test_the_page_says_what_the_folder_is_for(computer, use, title, job):
    page = words(computer.get(f"/browse?use={use}"))
    assert title in page and job in page
    assert ("Suggested" in page) == (use != "names")


def test_the_suggested_folder_is_one_click(computer):
    page = computer.get("/browse?use=input").text
    assert f'name="folder" value="{computer.data / "Input"}"' in page and "Use the suggested folder" in page
    assert "Use the suggested folder" not in computer.get("/browse?use=names").text


@pytest.mark.parametrize("use, button", [
    ("input", "Use as Input folder"), ("finished", "Use as Finished folder"), ("names", "Use this show")])
def test_the_button_names_the_job(computer, use, button):
    page = words(computer.get("/browse", params={"use": use, "path": str(computer.home / "Movies")}))
    assert button in page and "Nothing is chosen until you press the button" in page and "Rips" in page


def test_videos_in_the_folder_are_shown(computer):
    folder = computer.home / "Movies"
    for n in range(12):
        (folder / f"title_t{n:02}.mkv").write_bytes(b"x" * 2_000_000)
    (folder / "notes.txt").write_text("x")
    page = plain(computer.get("/browse", params={"path": str(folder)}).text)
    assert "12 video files" in page and "title_t00.mkv" in page and "2 more" in page and "notes.txt" not in page


# --- a library's own TV Shows folder is not the Finished folder

@pytest.fixture
def library(computer, tmp_path):
    media = tmp_path / "Volumes" / "Media"
    for name in ("TV Shows/Night Show/Season 01", "Movies"):
        (media / name).mkdir(parents=True)
    return media


def use(site, folder, **more):  # noqa: F811
    return site.post("/settings", data={"section": "finished", "folder": str(folder), **more}, follow_redirects=False)


@pytest.mark.parametrize("name", ["TV Shows", "Movies"])
def test_the_folder_above_is_offered_before_choosing_a_library_folder(computer, library, name):
    page = words(computer.get("/browse", params={"use": "finished", "path": str(library / name)}))
    assert f"The app makes its own {name} folder" in page
    assert "Use Media instead" in page and f"Use {name} anyway" in page


@pytest.mark.parametrize("name", ["TV Shows", "Movies"])
def test_a_library_folder_is_not_used_without_asking(computer, library, name):
    before = computer.store.get_setting("finished_dir")
    answer = use(computer, library / name)
    assert answer.status_code == 409 and "Use Media instead" in words(answer)
    assert computer.store.get_setting("finished_dir") == before


def test_a_library_folder_can_be_used_anyway(computer, library):
    use(computer, library / "TV Shows", sure="1")
    assert computer.store.get_setting("finished_dir") == str(library / "TV Shows")


def test_the_folder_above_is_used_at_once(computer, library):
    use(computer, library)
    assert computer.store.get_setting("finished_dir") == str(library)


def test_the_computers_own_movies_folder_is_no_library(computer):
    """Without TV Shows beside it, a folder called Movies may well be the place for both."""
    use(computer, computer.home / "Movies")
    assert computer.store.get_setting("finished_dir") == str(computer.home / "Movies")


def test_a_drive_called_tv_shows_has_no_folder_above(computer, tmp_path):
    drive = tmp_path / "Volumes" / "TV Shows"
    drive.mkdir()
    use(computer, drive)
    assert computer.store.get_setting("finished_dir") == str(drive)


def test_input_and_fix_names_are_not_asked_about_the_library(computer, library):
    for job in ("input", "names"):
        assert "instead" not in words(computer.get("/browse", params={"use": job, "path": str(library / "TV Shows")}))


def test_the_finished_chooser_says_which_folder_to_choose(computer):
    assert "Choose the folder that holds your TV Shows and Movies folders" in words(computer.get("/browse?use=finished"))
