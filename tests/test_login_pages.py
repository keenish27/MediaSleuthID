"""Create your login, Sign in, and every other page closed without one."""

import re
import threading
from functools import partial
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from helpers import words
from mediasleuth import login as login_module
from mediasleuth.login_pages import own_page
from mediasleuth.opensubs import OpenSubs
from test_web import SITE, Site, result, site  # noqa: F401  (site is a fixture)

P = "correct horse battery"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(login_module, "WORK", 2 ** 4)


@pytest.fixture
def empty(tmp_path, monkeypatch):
    """A new app, without an account."""
    monkeypatch.setattr("mediasleuth.web.OpenSubs", partial(OpenSubs, sleep=lambda seconds: None))
    return Site(tmp_path, account=False)


@pytest.fixture
def ours(empty):
    """An app with an account and a password that is known. Nobody is signed in."""
    empty.store.create_account("Alex", login_module.hash_password(P))
    return empty


def create(site, username="Alex", password=P, again=P, **more):  # noqa: F811
    return site.stranger.post("/account", data={"username": username, "password": password, "again": again}, **more)


def sign_in(site, username="Alex", password=P, next="/", **more):  # noqa: F811
    return site.stranger.post("/signin", data={"username": username, "password": password, "next": next}, **more)


# --- closed

def addresses(app):
    """Every address of the app, so that a page added later is checked too."""
    found, waiting = [], list(app.routes)
    while waiting:
        route = waiting.pop()
        if (inner := getattr(route, "original_router", None)) is not None:
            waiting.extend(inner.routes)
        elif getattr(route, "methods", None):
            found += [(method, re.sub(r"\{[^}]*\}", "1", route.path)) for method in route.methods]
    return found


def test_every_address_is_closed(site):  # noqa: F811
    found = addresses(site.app)
    assert len(found) > 60 and ("POST", "/review/approve") in found and ("GET", "/input/picture") in found
    more = [("GET", "/nothing-here"), ("HEAD", "/"), ("GET", "/review?open=3"), ("GET", "/settings/"),
            ("PUT", "/settings"), ("OPTIONS", "/"), ("GET", "/STATIC/app.css"), ("GET", "/signin/x"), ("GET", "/static")]
    for method, path in found + more:
        if path == "/signin":
            continue
        answer = site.stranger.request(method, path)
        assert answer.status_code == 303, (method, path)
        assert answer.headers["location"].startswith("/signin"), (method, path)
        assert not answer.content and answer.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["/static/../settings", "/static/%2e%2e/settings", "/static/..%2fsettings", "//settings"])
def test_no_way_around(site, path):  # noqa: F811
    answer = site.stranger.get(path)
    assert answer.status_code in (303, 404) and "Input folder" not in answer.text


def test_design_files_are_open(site):  # noqa: F811
    assert site.stranger.get("/static/app.css").status_code == 200


def test_closed_form_changes_nothing(site):  # noqa: F811
    answer = site.stranger.post("/look", data={"look": "paperback"})
    assert answer.headers["location"] == "/signin?ended=1"
    assert site.store.get_setting("look") is None
    assert "You were signed out, so that button did nothing. Sign in and try again." in words(
        site.stranger.get("/signin?ended=1").text)


def test_made_up_cookie_is_refused(site):  # noqa: F811
    site.stranger.cookies.set(site.app.state.login.cookie, "x" * 43)
    assert site.stranger.get("/").status_code == 303


# --- create your login

@pytest.mark.parametrize("path", ["/", "/setup", "/settings", "/signin", "/nothing-here"])
def test_new_app_starts_with_create_your_login(empty, path):
    assert empty.stranger.get(path).headers["location"] == "/account"
    page = words(empty.stranger.get("/account").text)
    assert "Create your login" in page and "Your folders, matches and history" not in page


def test_without_an_account_forms_do_nothing(empty):
    assert empty.stranger.post("/look", data={"look": "paperback"}).headers["location"] == "/account"
    assert empty.store.get_setting("look") is None


def test_after_creating_comes_setup(empty):
    answer = create(empty)
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    assert empty.stranger.get("/").headers["location"] == "/setup"
    assert "Step 1 of 3" in empty.stranger.get("/setup").text


def test_existing_user_keeps_everything(empty):
    empty.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    batch = empty.store.start_batch()
    empty.store.save_results(batch, {"title": "T", "missing_references": [], "resets_at": None, "stopped": None,
                                     "downloads_left": None}, [result(str(empty.data / "Input/a.mkv"))])
    empty.store.finish_batch(batch, "done")
    kept = [name for (name,) in empty.store._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            if name not in ("account", "sessions")]

    def everything():
        return {name: [tuple(row) for row in empty.store._db.execute(f"SELECT * FROM {name}")] for name in kept}
    before = everything()
    assert "Your folders, matches and history are still here." in words(empty.stranger.get("/account").text)
    create(empty)
    assert everything() == before
    home = empty.stranger.get("/")
    assert home.status_code == 200 and "Step 1" not in home.text


@pytest.mark.parametrize("address", ["/%61ccount", "/accoun%74", "/%2561ccount"])
def test_first_login_is_only_made_at_its_plain_address(empty, address):
    """A server's gateway guards that address, and could take another spelling for another page."""
    answer = empty.stranger.post(address, data={"username": "Alex", "password": P, "again": P}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/account"
    assert empty.store.account() is None


@pytest.mark.parametrize("sent", [
    {"content": b"username=" + b"a" * 100_000, "headers": {"Content-Type": "application/x-www-form-urlencoded"}},
    {"files": {"username": ("a", b"a" * 100_000)}},
    {"content": (b"&a=" + b"a" * 1000 for _ in range(100)), "headers": {"Content-Type": "application/x-www-form-urlencoded"}},
], ids=["long field", "file", "no length given"])
def test_a_stranger_cannot_send_much(ours, sent):
    assert ours.stranger.post("/signin", **sent).status_code == 413


def test_second_account_is_refused(ours):
    assert ours.stranger.get("/account").headers["location"] == "/signin"
    assert create(ours, "Sam", "another long one", "another long one").headers["location"] == "/signin?made=1"
    assert "This app already has a login. Sign in with it." in words(ours.stranger.get("/signin?made=1").text)
    assert ours.store.account()[0] == "Alex"


def test_pressing_create_twice_still_signs_in(empty):
    """The second press arrives while the first is being answered."""
    login, real = empty.app.state.login, empty.app.state.login.create

    def slow(username, password):
        real(username, password)
        return real(username, password)
    login.create = slow
    assert create(empty).headers["location"] == "/"
    assert empty.stranger.get("/").headers["location"] == "/setup"


def test_two_people_creating_at_once(empty):
    login, real = empty.app.state.login, empty.app.state.login.create
    login.create = lambda username, password: real("Sam", "another long one") and None
    assert create(empty).headers["location"] == "/signin?made=1"
    assert empty.stranger.get("/").headers["location"] == "/signin"


@pytest.mark.parametrize("change,problem", [
    ({"username": ""}, "Enter a username."), ({"password": "short", "again": "short"}, "Use at least 10 characters."),
    ({"again": "something else"}, "The two passwords aren't the same. Type both again.")])
def test_refused_login_says_why_at_the_field(empty, change, problem):
    answer = create(empty, **change)
    assert answer.status_code == 409 and problem in words(answer.text)
    assert answer.text.count("autofocus") == 1 and 'aria-invalid="true"' in answer.text
    assert P not in answer.text and "short" not in answer.text and not empty.store.account()
    assert ('value="Alex"' in answer.text) == ("username" not in change)  # typed once is enough


def test_empty_form_is_answered_in_words(empty):
    assert empty.stranger.post("/account").status_code == 409


def test_username_is_shown_as_text(empty):
    answer = create(empty, username='<b>"x"', password="short")
    assert "<b>&#34;x" not in answer.text and "&lt;b&gt;&#34;x&#34;" in answer.text


# --- sign in

@pytest.mark.parametrize("wanted", ["/review?open=3", "/group/Night%20Show%20S1?a=b%26c", "/browse?use=input&folder=/a%5Cb"])
def test_signing_in_leads_to_the_page_asked_for(ours, wanted):
    form = ours.stranger.get(wanted).headers["location"]
    page = ours.stranger.get(form).text
    asked = re.search(r'name="next" value="([^"]*)"', page)[1].replace("&amp;", "&").replace("&#39;", "'")
    answer = sign_in(ours, next=asked)
    assert answer.status_code == 303 and answer.headers["location"] == wanted
    assert ours.stranger.get("/settings").status_code == 200


@pytest.mark.parametrize("address", [
    "//evil.example", "https://evil.example", "/\\evil.example", "/a\\b", "/%5cevil.example\n", "/\t/evil.example",
    "javascript:alert(1)", "evil", "/signout", "/signin?next=/x", "/account", ""])
def test_never_leads_to_another_site(ours, address):
    assert own_page(address) == "/"
    assert sign_in(ours, next=address).headers["location"] == "/"
    assert "evil" not in ours.stranger.get(f"/signin?next={quote(address)}").text


def test_wrong_username_and_wrong_password_look_the_same(ours):
    one, other = sign_in(ours, password="nope"), sign_in(ours, username="Samu", password=P)
    assert one.status_code == other.status_code == 409
    assert "That username and password don't match." in words(one.text)
    assert re.search(r'<input[^>]*id="password"[^>]*aria-describedby="why"[^>]*autofocus', one.text)  # read aloud
    assert one.text.replace("Alex", "Samu") == other.text and P not in other.text and "nope" not in one.text


def test_wait_is_shown(ours):
    for _ in range(5):
        sign_in(ours, password="nope")
    answer = sign_in(ours)
    assert answer.status_code == 429 and 0 < int(answer.headers["retry-after"]) <= 60
    assert "Too many wrong tries. Wait a minute, then try again." in words(answer.text)
    assert ours.stranger.get("/").status_code == 303


def test_who_is_signed_in_needs_no_form(site):  # noqa: F811
    for path in ("/signin", "/account"):
        answer = site.browser.get(path, follow_redirects=False)
        assert answer.status_code == 303 and answer.headers["location"] == "/"


def test_cookie_is_protected(ours):
    cookie = sign_in(ours).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/" in cookie
    assert f"max-age={90 * 24 * 3600}" in cookie and "secure" not in cookie


def test_cookie_is_secure_over_https(ours):
    browser = TestClient(ours.app, base_url="https://127.0.0.1:8484", follow_redirects=False)
    cookie = browser.post("/signin", data={"username": "Alex", "password": P}).headers["set-cookie"]
    assert "secure" in cookie.lower()


def test_a_visit_keeps_the_cookie_alive(site):  # noqa: F811
    assert "max-age=7776000" in site.get("/settings").headers["set-cookie"].lower()
    assert "set-cookie" not in site.get("/static/app.css").headers


@pytest.mark.parametrize("path", ["/signin", "/signout", "/account"])
def test_other_sites_cannot_use_the_forms(site, path):  # noqa: F811
    assert site.post(path, headers={"origin": "http://evil.example"}).status_code == 403
    assert site.get("/settings").status_code == 200


def test_signing_out_ends_it_on_the_server(site):  # noqa: F811
    login = site.app.state.login
    token = site.browser.cookies[login.cookie]
    answer = site.browser.post("/signout", follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/signin?out=1"
    assert f"{login.cookie}=" in answer.headers["set-cookie"] and "max-age=0" in answer.headers["set-cookie"].lower()
    assert "You're signed out." in words(site.stranger.get("/signin?out=1").text)
    site.stranger.cookies.set(login.cookie, token)
    assert site.stranger.get("/").status_code == 303


def test_password_fields_help_password_managers(ours, empty):
    page = ours.stranger.get("/signin").text
    assert 'autocomplete="username"' in page and 'autocomplete="current-password"' in page
    assert 'aria-label="Main"' not in page


# --- in Settings

def change(site, what, **data):  # noqa: F811
    return site.stranger.post(f"/settings/{what}", data=data)


@pytest.fixture
def inside(ours):
    sign_in(ours)
    return ours


def other(site):  # noqa: F811
    browser = TestClient(site.app, base_url=SITE, follow_redirects=False)
    browser.post("/signin", data={"username": "Alex", "password": P})
    assert browser.get("/settings").status_code == 200
    return browser


def test_settings_names_username_and_password_apart(inside):
    page = inside.stranger.get("/settings").text
    for what in ("username", "password"):
        assert re.search(rf'<a class="btn" href="/settings/{what}"[^>]*>Change {what}</a>', page)


def test_the_pages_never_show_a_password(inside):
    username, password = (inside.stranger.get(f"/settings/{what}") for what in ("username", "password"))
    assert username.status_code == password.status_code == 200 and P not in username.text + password.text
    assert 'value="Alex"' in username.text and 'autocomplete="new-password"' not in username.text
    assert password.text.count('autocomplete="new-password"') == 2
    assert password.text.index('id="current"') < password.text.index('id="password"')


def test_forgotten_password_is_explained_where_it_is_needed(inside, empty):
    inside_app = inside.stranger.get("/settings/password").text
    inside.stranger.post("/signout")
    for page in (inside_app, inside.stranger.get("/signin").text):
        assert "python -m mediasleuth reset-password" in page and "Forgot your" in page


def test_the_command_can_be_copied(inside):
    pages = [inside.stranger.get("/settings/password")]
    inside.stranger.post("/signout")
    pages.append(inside.stranger.get("/signin"))
    for page in pages:
        # hidden until the script runs, so that there is never a button that does nothing
        assert re.search(r'<button type="button" class="btn" data-copy="reset" hidden>Copy</button>', page.text)
        box = re.search(r'<div class="cmd">(.*?)</div>', page.text, re.S)[1]  # one outlined box holds both
        assert '<code id="reset">.venv/bin/python -m mediasleuth reset-password</code>' in box and "data-copy" in box
        script = re.search(r'<script src="(/static/copy\.js\?v=\w+)" defer></script>', page.text)[1]
        answer = inside.stranger.get(script)
        assert answer.status_code == 200 and "javascript" in answer.headers["content-type"]
        assert "script-src 'self';" in page.headers["content-security-policy"]


def test_a_refused_sign_in_can_still_copy(ours):
    answer = sign_in(ours, password="nope")
    assert "copy.js" in answer.text and "script-src 'self';" in answer.headers["content-security-policy"]


@pytest.mark.parametrize("path", ["/", "/settings", "/settings/username", "/settings/tmdb", "/history", "/fix"])
def test_no_other_page_may_run_scripts(site, path):  # noqa: F811
    page = site.get(path)
    assert "<script" not in page.text and "script-src" not in page.headers["content-security-policy"]


def test_change_the_username(inside):
    there = other(inside)
    answer = change(inside, "username", current=P, username=" Sam ")
    assert answer.status_code == 303 and answer.headers["location"] == "/settings?saved=username"
    assert "Username changed." in words(inside.stranger.get("/settings?saved=username").text)
    assert inside.store.account()[0] == "Sam" and there.get("/settings").status_code == 200
    assert sign_in(inside, username="sam").headers["location"] == "/"


def test_change_the_password(inside):
    there = other(inside)
    answer = change(inside, "password", current=P, password="another long one", again="another long one")
    assert answer.status_code == 303 and answer.headers["location"] == "/settings?saved=password"
    page = words(inside.stranger.get("/settings?saved=password").text)
    assert "Password changed. Other browsers were signed out." in page
    assert there.get("/settings").status_code == 303
    assert inside.store.account()[0] == "Alex"
    assert sign_in(inside, password=P).status_code == 409
    assert sign_in(inside, password="another long one").headers["location"] == "/"


@pytest.mark.parametrize("what,data,problem", [
    ("username", {"current": "nope", "username": "Sam"}, "That isn't your current password."),
    ("username", {"current": "", "username": "Sam"}, "That isn't your current password."),
    ("username", {"current": P, "username": ""}, "Enter a username."),
    ("username", {"current": P, "username": P.upper()}, "Your password can't be your username."),
    ("password", {"current": "nope", "password": "another long one", "again": "another long one"},
     "That isn't your current password."),
    ("password", {"current": P}, "Use at least 10 characters."),
    ("password", {"current": P, "password": "short", "again": "short"}, "Use at least 10 characters."),
    ("password", {"current": P, "password": "another long one"}, "The two passwords aren't the same."),
    ("password", {"current": P, "again": "another long one"}, "Use at least 10 characters.")])
def test_refused_change_changes_nothing(inside, what, data, problem):
    before = inside.store.account()
    answer = change(inside, what, **data)
    assert answer.status_code == 409 and problem in words(answer.text)
    assert answer.text.count("autofocus") == 1 and P not in answer.text and "another long one" not in answer.text
    assert inside.store.account() == before


@pytest.mark.parametrize("what,data", [
    ("username", {"username": "Sam"}), ("password", {"password": "another long one", "again": "another long one"})])
def test_guessing_the_current_password_waits_too(inside, what, data):
    before = inside.store.account()
    for _ in range(5):
        change(inside, what, current="nope", **data)
    answer = change(inside, what, current=P, **data)
    assert answer.status_code == 429 and "Wait a minute, then try again." in words(answer.text)
    assert 0 < int(answer.headers["retry-after"]) <= 60
    assert inside.store.account() == before and inside.stranger.get("/").status_code == 303


def test_signing_out_does_not_stop_matching(site):  # noqa: F811
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.enter_keys()
    started, go_on, usual = threading.Event(), threading.Event(), site.runner._read_clues
    site.runner._read_clues = lambda path: started.set() or go_on.wait(5) and usual(path)
    site.post("/go")
    assert started.wait(5)
    site.browser.post("/signout")
    go_on.set()
    site.finish()
    assert site.store.batch(site.store.latest_batch_id())["status"] == "done"
