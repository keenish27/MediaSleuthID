"""The app as a package on a home server: opened through a gateway, from other devices."""

import threading
from functools import partial

import httpx
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("cryptography")

from helpers import talk, words
from mediasleuth import login as login_module
from mediasleuth.models import FileClues
from mediasleuth.opensubs import OpenSubs
from mediasleuth.server import Server
from mediasleuth.web import create_app
from test_review import DISC, E1, E2, E3, FOLDER, Review
from test_web import KEYS, Internet, plain, signed_in

HOST = "umbrel.local:8484"
SECURE = {"X-Forwarded-Proto": "https"}
OPEN = f"https://{HOST}"


class Home:
    """A server with one shared folder, and browsers that come through its gateway."""

    folder = "My <test> & more"  # what the user called it

    def __init__(self, tmp_path):
        self.root = tmp_path
        self.videos = tmp_path / "videos"
        for folder in (self.videos, tmp_path / "secret"):
            folder.mkdir(exist_ok=True)
        self.start()

    def start(self):
        self.app = create_app(self.root / "data", client=httpx.Client(transport=httpx.MockTransport(Internet())),
                              server=Server(True, self.root / "data", self.videos, self.root / "secret" / "key",
                                            name="Umbrel", folder=self.folder, gateway="umbrel"))
        self.store, self.runner, self.moves = (getattr(self.app.state, name) for name in ("store", "runner", "moves"))
        self.app.state.lengths._read = lambda path: None  # these aren't real videos
        self.runner._read_screen = lambda path: ()
        self.runner._read_clues = lambda path: FileClues(100.0, talk(1), None)
        self.runner._find_growing = lambda files: set()
        self.stranger = self.device()
        self.browser = signed_in(self.app, self.device(follow_redirects=True))
        self.get, self.post = self.browser.get, self.browser.post

    def enter_keys(self):
        return self.post("/settings", data={"section": "keys", **KEYS})

    def device(self, follow_redirects=False):
        """The gateway passes requests on over http and says what the browser used."""
        return TestClient(self.app, base_url=f"http://{HOST}", headers=SECURE, follow_redirects=follow_redirects)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(login_module, "WORK", 2 ** 4)
    monkeypatch.setattr("mediasleuth.web.OpenSubs", partial(OpenSubs, sleep=lambda seconds: None))
    return Home(tmp_path)


# --- addresses

@pytest.mark.parametrize("host", [HOST, "192.168.1.20:8484", "umbrel", "[fd00::12]:8484"])
def test_other_devices_can_open_it(home, host):
    assert home.stranger.get("/signin", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "8.8.8.8:8484", "umbrel.local.evil.example"])
def test_other_websites_cant(home, host):
    assert home.stranger.get("/signin", headers={"Host": host}).status_code == 403


def test_plain_http_goes_to_https(home):
    sent = home.stranger.get("/review?open=3", headers={"X-Forwarded-Proto": "http"})
    assert sent.status_code == 307 and sent.headers["location"] == f"{OPEN}/review?open=3"
    assert "strict-transport-security" not in sent.headers  # it would cover every app on the server


def test_nothing_is_taken_over_plain_http(home):
    sent = home.browser.post("/settings", data={"section": "keys", **KEYS}, headers={"X-Forwarded-Proto": "http"})
    assert sent.status_code == 403 and home.store.sealed() is None


def test_without_a_gateway_it_counts_as_plain_http(home):
    bare = TestClient(home.app, base_url=f"http://{HOST}", follow_redirects=False)
    assert bare.get("/signin").status_code == 307 and bare.post("/signin").status_code == 403


@pytest.mark.parametrize("origin, status", [
    (OPEN, 303), (f"http://{HOST}", 403), ("https://evil.example", 403), ("null", 403), ("https://umbrel.local", 403),
    ("https://umbrel.local:2000", 403)])
def test_a_form_must_come_from_the_app_itself(home, origin, status):
    sent = home.browser.post("/look", data={"look": "paperback"}, headers={"Origin": origin}, follow_redirects=False)
    assert sent.status_code == status


def test_the_login_is_made_and_used_over_https_only(tmp_path, home):
    home.store._write("DELETE FROM account")
    first = home.stranger.get("/review")
    assert first.status_code == 303 and first.headers["location"] == "/account"
    made = home.stranger.post("/account", headers={"Origin": OPEN}, data={
        "username": "Alex", "password": "correct horse battery", "again": "correct horse battery"})
    assert made.status_code == 303 and "secure" in made.headers["set-cookie"].lower()


# --- keys

def test_keys_survive_a_restart_and_the_pages_say_so(home):
    home.post("/settings", data={"section": "keys", **KEYS})
    home.start()
    page = words(home.get("/settings/tmdb")) + words(home.get("/settings"))
    assert "Saved on your Umbrel" in page and "until the app is closed" not in page and "Test mode" not in page
    assert not any(value in home.get("/settings/opensubtitles").text for value in KEYS.values() if len(value) > 4)


def test_lost_keys_are_explained(home):
    home.post("/settings", data={"section": "keys", **KEYS})
    (home.root / "secret" / "key").unlink()
    home.start()
    assert "Enter your keys again" in words(home.get("/settings"))


# --- folders

def choose(home, section, folder, **more):
    return home.post("/settings", data={"section": section, "folder": str(folder), **more})


def drive(home):
    """A drive whose top level is a library, with a place for new videos beside it."""
    for name in ("TV Shows", "Movies", "Input/NIGHT_SHOW_S1D1"):
        (home.videos / name).mkdir(parents=True)
    (home.videos / "Input/NIGHT_SHOW_S1D1/a.mkv").write_bytes(b"video")


def test_nothing_is_made_before_a_folder_is_chosen(home):
    home.get("/setup"), home.get("/setup/folders"), home.get("/browse?use=input"), home.get("/")
    assert list(home.videos.iterdir()) == [] and not (home.root / "data" / "Input").exists()


def test_the_suggested_folders_are_made_when_they_are_used(home):
    page = words(home.get("/setup/folders"))
    assert "My <test> & more/MediaSleuthID/Input" in page and "Videos/" not in page and str(home.videos) not in page
    own = home.videos / "MediaSleuthID"
    sent = home.post("/setup/folders", data={"input": str(own / "Input"), "finished": str(own / "Finished")})
    assert sent.url.path == "/setup/keys" and (own / "Input").is_dir() and (own / "Finished").is_dir()


def test_a_suggested_folder_can_be_looked_at_before_it_exists(home):
    page = home.get("/browse", params={"use": "input", "path": str(home.videos / "MediaSleuthID" / "Input")})
    assert page.status_code == 200 and "There are no folders in here" in page.text


def test_only_the_shared_folder_is_offered_and_opened(home):
    page = words(home.get("/browse?use=input"))
    assert "My <test> & more" in page and "Videos" not in page and "Somewhere else" not in page and "Desktop" not in page
    assert "in Umbrel" in page
    for path in ("/", "/etc", home.root / "data", home.root / "secret", home.videos / ".." / "secret"):
        assert home.get("/browse", params={"path": str(path)}).status_code == 403
    (home.videos / "way-out").symlink_to(home.root / "secret")
    assert home.get("/browse", params={"path": str(home.videos / "way-out")}).status_code == 403


def test_an_opened_folder_has_the_users_name(home):
    (home.videos / "Shows").mkdir()
    for path in (home.videos, home.videos / "Shows"):
        page = words(home.get("/browse", params={"use": "input", "path": str(path)}))
        assert "My <test> & more" in page and "videos /" not in page and "This is videos" not in page
        assert "You only see what is inside My <test> & more" in page
        assert "choose it in Umbrel's settings" in page
    assert "<test>" not in home.get("/browse", params={"path": str(home.videos)}).text


def test_setup_says_what_is_made_and_what_is_an_example(home):
    page = words(home.get("/setup/folders"))
    assert page.count("The app makes this folder:") == 2 and page.count("Example") == 2
    assert "another drive" not in page
    own = home.videos / "MediaSleuthID"
    (own / "Input").mkdir(parents=True), (own / "Finished").mkdir()
    assert "The app makes this folder:" not in words(home.get("/setup/folders"))


def test_a_disc_right_in_the_shared_folder_isnt_answered_with_the_whole_folder(home):
    (home.videos / "disc").mkdir()
    (home.videos / "disc" / "a.mkv").write_bytes(b"video")
    page = words(home.get("/browse", params={"use": "input", "path": str(home.videos / "disc")}))
    assert "1 video file in here" in page and "Use the folder above" not in page


def test_the_whole_shared_folder_cant_be_input(home):
    """Finished would have to be outside it, where the app sees nothing."""
    (home.videos / "Input").mkdir()
    for back in ("", "setup"):
        sent = home.post("/settings", data={"section": "folder", "folder": str(home.videos), "back": back})
        assert sent.status_code == (409 if back else 200) and "Choose a folder inside it" in words(sent)
    sent = home.post("/setup/folders", data={"input": str(home.videos), "finished": str(home.videos / "Done")})
    assert sent.status_code == 409 and "Choose a folder inside it" in words(sent)
    assert not home.store.get_setting("input_dir") and list(home.videos.iterdir()) == [home.videos / "Input"]


def test_input_can_stand_beside_the_library(home):
    drive(home)
    assert "Finished folder saved" in choose(home, "finished", home.videos).text
    assert "Input folder saved" in choose(home, "folder", home.videos / "Input").text


def test_the_other_order_works_too(home):
    drive(home)
    assert "Input folder saved" in choose(home, "folder", home.videos / "Input").text
    assert "Finished folder saved" in choose(home, "finished", home.videos).text


@pytest.mark.parametrize("folder", ["TV Shows", "tv shows/Night Show", "Movies", ".mediasleuth-replaced"])
def test_but_not_inside_what_the_app_files(home, folder):
    drive(home)
    (home.videos / folder).mkdir(parents=True, exist_ok=True)
    choose(home, "finished", home.videos)
    assert "separate folders" in choose(home, "folder", home.videos / folder).text


def test_finished_is_still_never_inside_input(home):
    drive(home)
    (home.videos / "Input" / "Done").mkdir()
    choose(home, "folder", home.videos / "Input")
    assert "separate folders" in choose(home, "finished", home.videos / "Input" / "Done").text


# --- a drive that is away

def test_an_empty_place_where_the_drive_was_isnt_an_empty_input(home):
    drive(home)
    choose(home, "finished", home.videos)
    choose(home, "folder", home.videos / "Input")
    home.videos.rename(home.root / "unplugged")
    (home.videos / "Input").mkdir(parents=True)
    page = words(home.get("/"))
    assert "Can't open the Input folder" in page and "No new files" not in page
    assert "Connect its drive, then restart the app in Umbrel" in page
    assert [file.name for file in home.videos.rglob("*")] == ["Input"]  # nothing was written there


def test_an_input_folder_that_is_really_empty_is_fine(home):
    drive(home)
    choose(home, "finished", home.videos)
    choose(home, "folder", home.videos / "Input")
    (home.videos / "Input/NIGHT_SHOW_S1D1/a.mkv").unlink()
    (home.videos / "Input/NIGHT_SHOW_S1D1").rmdir()
    assert "Can't open" not in words(home.get("/"))


# --- words

PAGES = ("/", "/setup", "/setup/app", "/settings/naming", "/setup/folders", "/setup/keys", "/settings", "/settings/tmdb", "/settings/opensubtitles",
         "/settings/listening", "/settings/limit", "/settings/password", "/settings/look", "/history", "/fix", "/logs",
         "/browse?use=input", "/browse?use=finished", "/browse?use=names")


def test_no_page_talks_about_a_computer_or_an_inner_path(home):
    drive(home)
    choose(home, "finished", home.videos)
    choose(home, "folder", home.videos / "Input")
    for address in PAGES:
        page = plain(home.get(address).text)
        said = words(page)
        assert "omputer" not in said and "app is closed" not in said and "time the app starts" not in said, address
        assert str(home.videos) not in said and ".venv" not in said, address


def test_the_way_back_in_is_the_servers(home):
    for page in (words(home.stranger.get("/signin")), words(home.get("/settings/password"))):
        assert "reset-password" in page and "App settings" in page and "python" not in page


# --- the whole way back after a restore

def test_after_a_restore_everything_but_the_keys_is_there(home):
    from mediasleuth.copies import Copies, put_back
    drive(home)
    choose(home, "finished", home.videos)
    choose(home, "folder", home.videos / "Input")
    home.post("/settings", data={"section": "keys", **KEYS})
    data = home.root / "data"
    made = Copies(home.store, data / "copies").save()
    assert not any(value.encode() in made.read_bytes() for value in KEYS.values())
    for name in ("app.db", "app.db-wal", "app.db-shm"):
        (data / name).unlink(missing_ok=True)
    (home.root / "secret" / "key").unlink()  # the package leaves it out of backups
    put_back(data)
    home.start()
    page = words(home.get("/settings"))
    assert "My <test> & more/Input" in page and "Enter your keys again" in page
    assert home.store.account()[0] == "tester"


# --- moving, and two devices at once

@pytest.fixture
def ready(home):
    """Three matches to approve, with Input beside the library."""
    drive(home)
    home.data = home.root / "data"
    choose(home, "finished", home.videos)
    choose(home, "folder", home.videos / "Input")
    review = Review(home)
    review.input, review.finished = home.videos / "Input", home.videos
    home.store.set_setting("input_dir", str(review.input))
    review.ids = [review.add(f"{n}.mkv", episode) for n, episode in enumerate((E1, E2, E3), 1)]
    return review


def test_a_whole_move_and_its_undo(ready, home):
    checked = ready.check()
    assert str(home.videos) not in words(checked)
    ready.approve(checked)
    names = sorted(path.name for path in (home.videos / FOLDER).iterdir())
    assert len(names) == 3 and names[0].startswith("Atlantic Lighthouses - S04E01")
    for address in ("/moves", "/history"):
        assert str(home.videos) not in words(home.get(address)), address
    assert home.moves.undo([move.id for move in home.store.moves("moved")])
    home.moves.wait()
    assert len(list((home.videos / "Input" / DISC).glob("*.mkv"))) == 3


def at_once(*calls):
    """Runs these at the same moment and returns what each gave."""
    gate, found = threading.Barrier(len(calls)), [None] * len(calls)

    def run(n, call):
        gate.wait()
        found[n] = call()
    threads = [threading.Thread(target=run, args=(n, call)) for n, call in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert None not in found
    return found


def test_two_devices_approving_the_same_files_move_each_once(ready, home):
    form = ready.form(ready.check().text, action="/review/approve")
    phone, laptop = (signed_in(home.app, home.device()) for _ in range(2))
    answers = at_once(*(lambda one=one: one.post("/review/approve", data=form) for one in (phone, laptop)))
    home.moves.wait()
    assert all(answer.status_code in (200, 303, 409) for answer in answers)
    assert [move.status for move in home.store.moves()] == ["moved"] * 3
    assert len(list((home.videos / FOLDER).iterdir())) == 3


def test_two_devices_can_choose_and_match_at_once(ready, home):
    phone, laptop = (signed_in(home.app, home.device()) for _ in range(2))
    answers = at_once(lambda: phone.post("/go"), lambda: laptop.post("/go"),
                      lambda: phone.post("/look", data={"look": "paperback"}), lambda: laptop.get("/review"))
    home.runner._thread.join(10)
    assert all(answer.status_code < 400 for answer in answers)
    assert len(home.store.batches()) == 1


def test_signing_out_on_one_device_leaves_the_other(home):
    phone, laptop = (signed_in(home.app, home.device()) for _ in range(2))
    phone.post("/signout")
    assert phone.get("/settings").status_code == 303 and laptop.get("/settings").status_code == 200


def test_review_and_home_mean_the_same_input_folder(home):
    home.data = home.root / "data"
    review = Review(home)
    review.input = home.videos / "MediaSleuthID" / "Input"  # what the app suggests on a server
    home.store.set_setting("input_dir", str(review.input))
    review.add("a.mkv", E1)
    assert "a.mkv" in home.get("/review").text
    home.store._write("DELETE FROM settings WHERE name = 'input_dir'")
    assert "a.mkv" in home.get("/review").text
