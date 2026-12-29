"""The app as a package without a gateway: its own https, and a first login that isn't left open."""

import html
import http.client
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("cryptography")

from helpers import words
from mediasleuth import certificate, web
from mediasleuth.server import Server
from mediasleuth.web import create_app
from test_web import Internet, signed_in

NEW = {"username": "Alex", "password": "correct horse battery", "again": "correct horse battery"}
NOW = datetime(2030, 1, 1, tzinfo=UTC)


class Docker:
    def __init__(self, root, gateway=""):
        self.root, self.videos, self.plex = root, root / "videos", root / "library/Plex"
        for folder in (self.videos, root / "secret", self.plex / "TV Shows"):
            folder.mkdir(parents=True)
        self.app = create_app(root / "data", client=httpx.Client(transport=httpx.MockTransport(Internet())), server=Server(
            True, root / "data", self.videos, root / "secret/key", folder="Films", library=root / "library", gateway=gateway))

    def device(self, scheme="https", **more):
        return TestClient(self.app, base_url=f"{scheme}://server.local:8484", follow_redirects=False, **more)


@pytest.fixture
def docker(tmp_path):
    return Docker(tmp_path)


# --- https

def test_https_is_enough(docker):
    assert docker.device().get("/account").status_code == 200
    made = docker.device().post("/account", data=NEW, headers={"Origin": "https://server.local:8484"})
    assert made.status_code == 303 and "secure" in made.headers["set-cookie"].lower()


def test_a_false_word_from_a_proxy_isnt_believed(docker):
    false = docker.device("http", headers={"X-Forwarded-Proto": "https"})
    assert false.get("/account").status_code == 307 and false.post("/account", data=NEW).status_code == 403
    assert docker.app.state.store.account() is None


def test_a_proxy_of_the_owners_is_believed(tmp_path):
    behind = Docker(tmp_path, "proxy")
    assert behind.device("http", headers={"X-Forwarded-Proto": "https"}).get("/account").status_code == 200
    assert behind.device("http").get("/account").status_code == 307


# --- the first login

def test_after_an_hour_nobody_can_make_the_first_login(docker, monkeypatch):
    monkeypatch.setattr(web, "FIRST_LOGIN_S", 0)
    stranger = docker.device()
    for answer in (stranger.get("/account"), stranger.post("/account", data=NEW)):
        assert answer.status_code == 403 and "docker compose restart" in words(answer)
    assert docker.app.state.store.account() is None


def test_an_hour_doesnt_matter_once_there_is_a_login(docker, monkeypatch):
    signed_in(docker.app, docker.device())
    monkeypatch.setattr(web, "FIRST_LOGIN_S", 0)
    assert docker.device().get("/account").headers["location"].startswith("/signin")


def test_umbrel_has_no_such_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "FIRST_LOGIN_S", 0)
    gateway = Docker(tmp_path, "umbrel").device("http", headers={"X-Forwarded-Proto": "https"})
    assert gateway.get("/account").status_code == 200


# --- folders beside each other

def test_attached_folders_are_offered_by_name(docker):
    inside = signed_in(docker.app, docker.device())
    page = words(inside.get("/browse?use=names"))
    assert "Plex" in page and "Films" in page and "compose file" in page and "library" not in page.replace("already in your library", "")
    opened = inside.get("/browse", params={"use": "names", "path": str(docker.plex)})
    assert opened.status_code == 200 and "TV Shows" in words(opened) and str(docker.root) not in words(opened)


def test_the_place_that_holds_them_is_not_a_folder(docker):
    inside = signed_in(docker.app, docker.device())
    place = str(docker.root / "library")
    assert inside.get("/browse", params={"use": "input", "path": place}).status_code == 403
    for section in ("folder", "finished", "names"):
        assert inside.post("/settings", data={"section": section, "folder": place}).status_code == 403


def test_the_library_can_be_the_finished_folder(docker):
    inside = signed_in(docker.app, docker.device(), )
    (docker.videos / "Input").mkdir()
    sent = inside.post("/setup/folders", data={"input": str(docker.videos / "Input"), "finished": str(docker.plex)})
    assert sent.status_code == 303 and docker.app.state.store.get_setting("finished_dir") == str(docker.plex)


def test_with_a_library_beside_it_the_whole_videos_folder_can_be_input(docker):
    inside = signed_in(docker.app, docker.device())
    sent = inside.post("/setup/folders", data={"input": str(docker.videos), "finished": str(docker.plex)})
    assert sent.status_code == 303 and docker.app.state.store.get_setting("input_dir") == str(docker.videos)
    sent = inside.post("/setup/folders", data={"input": str(docker.videos), "finished": str(docker.videos / "Done")})
    assert sent.status_code in (404, 409)


def link_to_another_show(page):
    return html.unescape(re.search(r'href="(/browse[^"]*)"[^>]*>Choose another show’s folder', page.text)[1])


def test_a_library_that_got_another_place_can_be_chosen_again(docker):
    """The place it had is gone, so the folder to choose from can't be opened either."""
    inside = signed_in(docker.app, docker.device())
    old = docker.videos / "plex/TV Shows/Night Show"
    old.mkdir(parents=True), (old / "a.mkv").write_bytes(b"video")
    assert inside.post("/settings", data={"section": "names", "folder": str(old)}).status_code == 303
    shutil.rmtree(docker.videos / "plex")
    fix = inside.get("/fix")
    assert words(fix).count("Connect its drive") + words(fix).count("Check that its drive") == 1
    listed = inside.get(link_to_another_show(fix))
    assert listed.status_code == 404 and "Can't open the folder Films/plex/TV Shows" in words(listed)
    assert "Choose a folder" in words(listed) and f'path={quote(str(docker.plex))}"' in listed.text.replace("%2F", "/")


def test_a_show_that_is_attached_by_itself_leads_to_all_places(docker):
    inside = signed_in(docker.app, docker.device())
    show = docker.root / "library/Night Show"
    show.mkdir(), (show / "a.mkv").write_bytes(b"video")
    assert inside.post("/settings", data={"section": "names", "folder": str(show)}).status_code == 303
    listed = inside.get(link_to_another_show(inside.get("/fix")))
    assert listed.status_code == 200 and "Night Show" in words(listed)


def test_a_forgotten_password_has_dockers_command(docker):
    signed_in(docker.app, docker.device())
    assert "docker compose exec mediasleuthid reset-password" in words(docker.device().get("/signin"))


# --- the certificate

def test_a_certificate_is_kept_and_only_the_app_can_read_it(tmp_path):
    file = tmp_path / "https.pem"
    made = certificate.ready(file, NOW).read_bytes()
    assert file.stat().st_mode & 0o777 == 0o600 and os.listdir(tmp_path) == ["https.pem"]
    assert certificate.ready(file, NOW + timedelta(days=400)).read_bytes() == made
    assert certificate.ready(file, NOW + timedelta(days=500)).read_bytes() != made


@pytest.mark.parametrize("left", [b"", b"nonsense", "half"])
def test_a_damaged_one_is_replaced(tmp_path, left):
    file = tmp_path / "https.pem"
    whole = certificate.ready(file, NOW).read_bytes()
    file.write_bytes(whole[:len(whole) // 2] if left == "half" else left)
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certificate.ready(file, NOW))


def test_a_certificate_with_another_key_is_replaced(tmp_path):
    one, other = (certificate.ready(tmp_path / name, NOW).read_bytes() for name in ("1.pem", "2.pem"))
    mark = b"-----BEGIN PRIVATE KEY-----"
    (tmp_path / "3.pem").write_bytes(one.partition(mark)[0] + mark + other.partition(mark)[2])
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certificate.ready(tmp_path / "3.pem", NOW))


# --- really started

@pytest.fixture
def running(tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    for name in ("data", "secret", "videos", "library"):
        (tmp_path / name).mkdir()
    env = os.environ | {"MEDIASLEUTH_MODE": "production", "MEDIASLEUTH_DATA": str(tmp_path / "data"),
                        "MEDIASLEUTH_VIDEOS": str(tmp_path / "videos"), "MEDIASLEUTH_KEY_FILE": str(tmp_path / "secret/key"),
                        "MEDIASLEUTH_LIBRARY": str(tmp_path / "library"), "MEDIASLEUTH_GATEWAY": "",
                        "PYTHONPATH": os.pathsep.join(sys.path)}
    # a pretend start, on another port and without the check for Docker's folders
    code = (f"import mediasleuth.__main__ as m; m.PORT = {port}; m.problems = lambda server: []; "
            "m.shutil.which = lambda tool: tool; m.main([])")
    app = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                assert app.poll() is None, app.stdout.read()
                time.sleep(0.1)
        yield port
    finally:
        app.terminate()
        app.wait(20)


def test_the_real_server_speaks_only_https(running):
    asked = http.client.HTTPSConnection("127.0.0.1", running, timeout=10, context=ssl._create_unverified_context())
    asked.request("GET", "/")
    answer = asked.getresponse()
    assert answer.status == 303 and answer.headers["location"] == "/account"
    answer.read()
    plain = http.client.HTTPConnection("127.0.0.1", running, timeout=10)
    with pytest.raises((OSError, http.client.HTTPException)):
        plain.request("GET", "/", headers={"X-Forwarded-Proto": "https"})
        plain.getresponse()
