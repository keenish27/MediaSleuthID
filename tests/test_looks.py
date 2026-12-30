"""The three looks: which one is on, their files, and the picker."""

import json
import re
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import mediasleuth
from mediasleuth.looks import DEFAULT, LOOKS, Kit, look_of
from mediasleuth.store import Store
from mediasleuth.web import create_app
from test_web import SITE, signed_in, site  # noqa: F401  (site is a fixture)

PACKAGE = Path(mediasleuth.__file__).parent
STATIC = PACKAGE / "static"
SLUGS = [look.slug for look in LOOKS]
PAGES = ("/settings", "/settings/look", "/logs", "/browse", "/review", "/fix", "/history", "/moves", "/nothing-here")


def shown(page: str) -> str:
    """The look a page is drawn in."""
    return re.search(r"/static/([a-z-]+)/style\.css", page)[1]


def test_case_board_is_on_when_nothing_was_chosen(site):  # noqa: F811
    assert DEFAULT == "case-board" and SLUGS == ["case-board", "night-shift", "paperback"]
    assert {shown(site.get(path).text) for path in PAGES} == {"case-board"}


@pytest.mark.parametrize("value", ["", "nope", "../../app.db", "CASE-BOARD"])
def test_unknown_look_shows_the_case_board(site, value):  # noqa: F811
    site.store.set_setting("look", value)
    page = site.get("/settings").text
    assert shown(page) == "case-board" and "app.db" not in page
    assert look_of(value) == look_of(None) == LOOKS[0]


@pytest.mark.parametrize("slug", SLUGS)
def test_chosen_look_is_used_on_every_page(site, slug):  # noqa: F811
    site.store.set_setting("look", slug)
    assert {shown(site.get(path).text) for path in PAGES} == {slug}


@pytest.mark.parametrize("slug", SLUGS)
def test_every_look_has_the_same_icons_and_art(slug):
    def parts(name):
        icons = json.loads((STATIC / name / "icons.json").read_text())
        return ({kind: sorted(icons[kind]) for kind in ("icon", "sure", "clue")}, bool(icons["logo"]),
                sorted(path.name for path in (STATIC / name / "art").iterdir()))
    assert parts(slug) == parts(DEFAULT)


@pytest.mark.parametrize("slug", SLUGS)
def test_every_icon_and_picture_the_templates_name_exists(slug):
    kit = Kit(look_of(slug))
    text = "\n".join(path.read_text() for path in (PACKAGE / "templates").glob("*.html"))
    icons = set(re.findall(r'kit\.icon\("([a-z-]+)"', text))
    art = set(re.findall(r'"((?:review-|top-|obj-|scene-)[a-z-]+)"', text)) | {
        f"band-{scene}" for scene in re.findall(r'strip\("([a-z])"', text)}
    assert icons and art
    for name in icons:
        assert "<svg" in kit.icon(name)
    for name in art:
        assert (STATIC / slug / "art" / f"{name}.svg").is_file(), name


def test_nothing_from_the_made_up_shows_ships():
    made_up = re.compile("harbor|pickwell|bakery|canyon|tmdb-|poster-|^d[12]-", re.I)
    for path in (STATIC).rglob("*"):
        assert not made_up.search(path.name), path
        if path.suffix in (".svg", ".json", ".css"):
            assert not re.search("harbor|pickwell|canyon", path.read_text(), re.I), path


def test_static_files_load_nothing_from_outside():
    for path in STATIC.rglob("*"):
        if path.is_file():
            text = path.read_text("latin-1").replace("http://www.w3.org/2000/svg", "")  # some are pictures
            assert not re.search(r"https?:|data:|@import|<script|<foreignObject", text, re.I), path


def test_static_files_are_kept_and_pages_are_not(site):  # noqa: F811
    page = site.get("/settings")
    address = re.search(r'/static/case-board/style\.css\?v=\w+', page.text)[0]
    style = site.get(address)
    assert style.status_code == 200 and "text/css" in style.headers["content-type"]
    assert style.headers["cache-control"] == "max-age=31536000, immutable"
    assert page.headers["cache-control"] == "no-store"
    assert site.get("/static/case-board/art/band-b.svg").headers["content-type"].startswith("image/svg+xml")
    assert site.get("/static/none.css").headers["cache-control"] == "no-store"


def test_pages_have_no_inline_styles_or_scripts(site):  # noqa: F811
    for path in PAGES:
        response = site.get(path)
        assert not re.search(r"<style|<script|\sstyle=|\son\w+=", response.text), path
        assert "unsafe-inline" not in response.headers["content-security-policy"]
        assert "style-src 'self'" in response.headers["content-security-policy"]


def test_static_cannot_leave_its_folder(site):  # noqa: F811
    for path in ("/static/%2e%2e/web.py", "/static/case-board/..%2f..%2f..%2fweb.py", "/static//etc/hosts"):
        assert site.get(path).status_code == 404, path


def test_other_sites_cannot_load_static_files(site):  # noqa: F811
    client = TestClient(site.app, base_url="http://evil.example")
    assert client.get("/static/case-board/style.css").status_code == 403


def test_installed_package_holds_the_looks():
    project = tomllib.loads((PACKAGE.parents[1] / "pyproject.toml").read_text())
    globs = project["tool"]["setuptools"]["package-data"]["mediasleuth"]
    covered = {path for glob in globs for path in PACKAGE.glob(glob)}
    assert {path for path in STATIC.rglob("*") if path.is_file()} <= covered


def test_database_without_a_look_still_opens(tmp_path):
    Store(tmp_path / "app.db").set_setting("use_speech", "0")
    store = Store(tmp_path / "app.db")
    assert store.get_setting("look") is None and store.get_setting("use_speech") == "0"


def test_menu_marks_the_page_you_are_on(site):  # noqa: F811
    for path, name in (("/settings", "Settings"), ("/history", "History"), ("/fix", "Fix names"),
                       ("/review", "Home")):
        current = re.findall(r'aria-current="page"[^>]*>(.*?)</a>', site.get(path).text, re.S)
        assert [re.sub(r"<[^>]+>", "", one).strip() for one in current] == [name], path


def test_long_names_may_break_and_stay_text():
    kit = Kit(LOOKS[0])
    assert str(kit.name("A_B<i>.mkv")) == "A_<wbr>B&lt;i&gt;.mkv"
    path = "/Volumes/A/TV Shows/Moth/Season 1/A_B.mkv"
    assert '<span class="nb">Season 1</span>' in kit.name(path)
    assert re.sub(r"<[^>]+>", "", kit.name(path)) == path  # so a copied path still works


# --- the picker

def test_choosing_a_look_changes_the_page_at_once(site):  # noqa: F811
    answer = site.post("/look", data={"look": "paperback", "back": "settings"}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/settings/look"
    assert shown(site.get("/settings").text) == "paperback"


def test_choosing_a_look_in_setup_stays_there(site):  # noqa: F811
    for back, to in (("setup", "/setup"), ("https://evil.example", "/settings/look")):
        answer = site.post("/look", data={"look": "night-shift", "back": back}, follow_redirects=False)
        assert answer.headers["location"] == to


def test_look_in_use_has_no_button(site):  # noqa: F811
    site.store.set_setting("look", "night-shift")
    page = site.get("/settings/look").text
    assert re.findall(r'name="look" value="([a-z-]+)"', page) == ["case-board", "paperback"]
    assert page.count("In use") == 1


def test_unknown_look_is_refused_and_nothing_changes(site):  # noqa: F811
    site.store.set_setting("look", "paperback")
    assert site.post("/look", data={"look": "../x"}).status_code == 400
    assert site.store.get_setting("look") == "paperback"


def test_look_survives_a_restart(site):  # noqa: F811
    site.post("/look", data={"look": "paperback"})
    app = create_app(site.data)
    assert shown(signed_in(app, TestClient(app, base_url=SITE)).get("/settings").text) == "paperback"


def test_another_website_cannot_change_the_look(site):  # noqa: F811
    answer = site.post("/look", data={"look": "paperback"}, headers={"origin": "https://evil.example"})
    assert answer.status_code == 403 and site.store.get_setting("look") is None


def test_long_names_may_break_anywhere():
    assert "body{overflow-wrap:anywhere}" in (STATIC / "app.css").read_text()


def test_no_outline_on_what_only_the_page_can_focus():
    assert '[tabindex="-1"]:focus{outline:none}' in (STATIC / "app.css").read_text()


@pytest.mark.parametrize("look", ["case-board", "night-shift", "paperback"])
def test_pages_say_which_look_they_wear(site, look):  # noqa: F811
    """app.css draws the box around commands and paths differently in each."""
    site.store.set_setting("look", look)
    assert f'<html lang="en" data-look="{look}">' in site.get("/settings").text
    assert f'[data-look="{look}"]' in site.get("/static/app.css").text


@pytest.mark.parametrize("slug", SLUGS)
@pytest.mark.parametrize("name", ["top-empty", "top-hist-empty", "top-lost"])
def test_the_empty_scenes_have_a_dark_version_that_is_well_formed(slug, name):
    from xml.etree import ElementTree
    for path in (f"{name}.svg", f"{name}-dark.svg"):
        assert ElementTree.parse(STATIC / slug / "art" / path).getroot().tag.endswith("svg")
