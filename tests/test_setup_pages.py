"""First setup: a look, two folders, two keys, and the first visit."""

import re

import httpx
import pytest

from mediasleuth.opensubs import LOGIN_NEEDED
from test_web import KEYS, Internet, site  # noqa: F401  (site is a fixture)


def go(site, path, **data):  # noqa: F811
    return site.post(path, data=data, follow_redirects=False)


def use_suggested(site):  # noqa: F811
    return go(site, "/setup/folders", input=str(site.data / "Input"), finished=str(site.data / "Finished"))


@pytest.fixture
def tmdb(monkeypatch):
    """Change what TMDB answers: tmdb.status = 401."""
    class Answer:
        status = 200
    usual = Internet.tmdb
    monkeypatch.setattr(Internet, "tmdb", lambda self, path: (
        usual(self, path) if Answer.status == 200 else httpx.Response(Answer.status, json={})))
    return Answer


def test_first_start_opens_setup(site):  # noqa: F811
    answer = site.get("/", follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/setup"
    page = site.get("/setup").text
    assert "Step 1 of 3" in page and "Which episode is D1_t00.mkv?" in page
    assert 'aria-label="Main"' not in page and 'href="/setup/folders">Continue' in page


def test_someone_with_folders_never_sees_setup(site):  # noqa: F811
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    assert site.get("/", follow_redirects=False).status_code == 200


def test_suggested_folders_need_one_press(site):  # noqa: F811
    page = site.get("/setup/folders").text
    assert str(site.data / "Input").split("/")[-1] in page
    answer = use_suggested(site)
    assert answer.status_code == 303 and answer.headers["location"] == "/setup/keys"
    assert site.store.get_setting("input_dir") == str(site.data / "Input")
    assert site.store.get_setting("finished_dir") == str(site.data / "Finished")


@pytest.mark.parametrize("new, done", [("Input", "Input"), ("Input", "Input/Done"), ("Finished/In", "Finished")])
def test_input_and_finished_inside_each_other_save_neither(site, new, done):  # noqa: F811
    (site.data / new).mkdir(parents=True, exist_ok=True)
    (site.data / done).mkdir(parents=True, exist_ok=True)
    before = site.store.get_setting("finished_dir")
    answer = go(site, "/setup/folders", input=str(site.data / new), finished=str(site.data / done))
    assert answer.status_code == 409 and "must be separate folders" in answer.text
    assert site.store.get_setting("input_dir") is None and site.store.get_setting("finished_dir") == before


def test_finished_that_cannot_be_used_saves_neither(site):  # noqa: F811
    (site.data / "protected-folders.txt").write_text(f"{site.data / 'Keep'}\n")
    (site.data / "Keep").mkdir()
    answer = go(site, "/setup/folders", input=str(site.data / "Input"), finished=str(site.data / "Keep"))
    assert answer.status_code == 409 and "protected" in answer.text
    assert site.store.get_setting("input_dir") is None


def test_setup_folders_refuses_places_outside(site):  # noqa: F811
    assert go(site, "/setup/folders", input="/etc", finished=str(site.data / "Finished")).status_code == 403
    assert site.store.get_setting("input_dir") is None


def test_working_keys_lead_to_home(site):  # noqa: F811
    use_suggested(site)
    answer = go(site, "/setup/keys", **KEYS)
    assert answer.status_code == 303 and answer.headers["location"] == "/?ready=both"
    page = site.get("/?ready=both").text
    assert "You’re set up." in page and "Both keys work." in page
    assert "Add your first videos" in page and "The four clues it looks for" in page


def test_only_tmdb_is_enough(site):  # noqa: F811
    use_suggested(site)
    assert go(site, "/setup/keys", tmdb_key="T").headers["location"] == "/?ready=tmdb"
    assert "The TMDB key works." in site.get("/?ready=tmdb").text


def test_made_up_message_is_not_shown(site):  # noqa: F811
    use_suggested(site)
    assert "<b>x" not in site.get("/?ready=<b>x").text


def test_refused_key_stays_and_says_which(site, tmdb):  # noqa: F811
    tmdb.status = 401
    answer = go(site, "/setup/keys", tmdb_key="WRONG", os_key="K")
    assert answer.status_code == 409 and "TMDB didn’t accept this key." in answer.text
    assert 'aria-describedby="tmdb_key-problem" autofocus' in answer.text and "WRONG" not in answer.text
    assert site.app.state.keys.get("tmdb_key") is None and site.app.state.keys.get("os_key") == "K"


def test_half_a_login_is_refused(site):  # noqa: F811
    answer = go(site, "/setup/keys", tmdb_key="T", os_key="K", os_user="U")
    assert answer.status_code == 409 and "Enter both the username and the password" in answer.text


def test_service_down_keeps_the_key_and_says_it_was_not_tested(site, tmdb):  # noqa: F811
    tmdb.status = 500
    answer = go(site, "/setup/keys", tmdb_key="T")
    assert answer.status_code == 409 and "TMDB isn’t answering, so the key wasn’t tested." in answer.text
    assert "Test again" in answer.text and site.app.state.keys.get("tmdb_key") == "T"


def test_no_key_at_all_is_explained(site):  # noqa: F811
    assert "Enter your TMDB key, or press Skip for now." in go(site, "/setup/keys").text


def test_skipping_keys_leads_to_add_your_tmdb_key(site):  # noqa: F811
    use_suggested(site)
    page = site.get("/").text
    assert "Add your TMDB key" in page and "The four clues it looks for" in page


def test_setup_opened_again_changes_nothing(site):  # noqa: F811
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    names = ("input_dir", "finished_dir", "look")
    before = [site.store.get_setting(name) for name in names]
    for path in ("/setup", "/setup/folders", "/setup/keys"):
        assert site.get(path).status_code == 200
    assert [site.store.get_setting(name) for name in names] == before


def test_setup_says_keys_are_kept_until_the_app_is_closed(site):  # noqa: F811
    assert "Keys are kept until the app is closed." in site.get("/setup/keys").text


# --- does the OpenSubtitles key need a login?

def test_the_question_about_the_login_comes_with_the_optional_key(site):  # noqa: F811
    page = site.get("/setup/keys").text
    question = page.index("Can this key download without a login?")
    assert page[:question].count("<details") == page[:question].count("</details>") + 1  # only the optional key's own
    assert 'value="none"' in page and 'value="needed"' in page and "checked" not in page


def test_a_key_without_an_answer_is_asked_about(site):  # noqa: F811
    use_suggested(site)
    answer = go(site, "/setup/keys", tmdb_key="T", os_key="K")
    assert answer.status_code == 409 and "Choose one of these" in answer.text


def test_a_key_that_needs_no_login_is_enough(site):  # noqa: F811
    use_suggested(site)
    answer = go(site, "/setup/keys", tmdb_key="T", os_key="K", os_login="none")
    assert answer.status_code == 303 and answer.headers["location"] == "/?ready=both"
    assert 'value="none" checked' in site.get("/setup/keys").text


@pytest.mark.parametrize("typed", [{}, {"os_user": "U"}, {"os_password": "P"}])
def test_a_key_that_needs_a_login_is_not_used_without_one(site, typed):  # noqa: F811
    use_suggested(site)
    answer = go(site, "/setup/keys", tmdb_key="T", os_key="K", os_login="needed", **typed)
    assert answer.status_code == 409 and "Enter both your username and password" in answer.text
    assert 'value="needed" checked' in answer.text
    assert "OpenSubtitles works" not in site.post("/settings/test").text  # also after leaving setup


def test_a_key_that_needs_a_login_works_with_one(site):  # noqa: F811
    use_suggested(site)
    answer = go(site, "/setup/keys", os_login="needed", **KEYS)
    assert answer.status_code == 303 and answer.headers["location"] == "/?ready=both"


def test_no_login_needed_ignores_and_forgets_a_login(site):  # noqa: F811
    use_suggested(site)
    go(site, "/setup/keys", **KEYS)
    assert go(site, "/setup/keys", os_login="none", os_user="U").status_code == 303
    assert site.app.state.keys.get("os_user") is None and site.app.state.keys.get("os_password") is None


def test_the_question_does_not_matter_without_an_opensubtitles_key(site):  # noqa: F811
    use_suggested(site)
    assert go(site, "/setup/keys", tmdb_key="T", os_login="needed").headers["location"] == "/?ready=tmdb"


def test_a_removed_key_takes_its_answer_along(site):  # noqa: F811
    go(site, "/setup/keys", tmdb_key="T", os_key="K", os_login="none")
    assert "checked" not in go(site, "/setup/keys", forget="os_key").text


def test_a_made_up_answer_is_no_answer(site):  # noqa: F811
    answer = go(site, "/setup/keys", tmdb_key="T", os_key="K", os_login="x")
    assert answer.status_code == 409 and "Choose one of these" in answer.text


def test_settings_asks_the_same_question(site):  # noqa: F811
    form = {"section": "keys", "service": "opensubtitles", "test": "1", "os_key": "K"}
    asked = site.post("/settings", data=form)
    assert asked.status_code == 409 and "Choose one of these" in asked.text and "<h1>OpenSubtitles" in asked.text
    missing = site.post("/settings", data=form | {"os_login": "needed"})
    assert missing.status_code == 409 and "Enter both your username and password" in missing.text
    assert "OpenSubtitles accepted the key" in site.post("/settings", data=form | {"os_login": "none"}).text


def test_a_login_missing_during_matching_links_to_its_setting(site):  # noqa: F811
    page = site.show([], stopped=LOGIN_NEEDED, missing_references=["S04E01"])
    assert "OpenSubtitles refused the download" in page and 'href="/settings/opensubtitles"' in page


def field(page, name):
    return re.search(rf'<input[^>]*id="{name}"[^>]*>', page)[0]


def test_the_login_fields_are_inside_the_answer_that_needs_them(site):  # noqa: F811
    page = site.get("/setup/keys").text
    yes, no = page.split('<div class="ans">')[1:]
    assert 'value="none"' in yes and "<input" not in yes.split('value="none"')[1]
    assert 'value="needed"' in no and 'id="os_user"' in no and 'id="os_password"' in no
    assert no.index("</label>") < no.index('id="os_user"')  # a label can't hold other fields
    assert page.index("your OpenSubtitles API page", page.index("<legend>")) < page.index('value="none"')


def test_a_missing_login_is_explained_above_both_fields(site):  # noqa: F811
    page = go(site, "/setup/keys", tmdb_key="T", os_key="K", os_login="needed").text
    assert page.index('id="login-problem"') < page.index('id="os_user"') < page.index('id="os_password"')
    for name in ("os_user", "os_password"):
        assert 'aria-invalid="true"' in field(page, name) and 'login-problem"' in field(page, name)
    assert "autofocus" in field(page, "os_user") and page.count(" autofocus>") - page.count(">Keep it<") == 1


def test_only_the_missing_half_of_a_login_is_marked(site):  # noqa: F811
    page = go(site, "/setup/keys", tmdb_key="T", os_key="K", os_login="needed", os_user="U").text
    assert "autofocus" in field(page, "os_password") and 'aria-invalid="true"' in field(page, "os_password")
    assert "aria-invalid" not in field(page, "os_user") and page.count(" autofocus>") - page.count(">Keep it<") == 1


def test_a_refused_login_opens_both_fields(site):  # noqa: F811
    site.internet.login_status = 401
    in_setup = go(site, "/setup/keys", os_login="needed", **KEYS)
    in_settings = site.post("/settings", data={"section": "keys", "service": "opensubtitles", "test": "1"})
    for answer in (in_setup, in_settings):
        page = answer.text
        assert answer.status_code == 409 and page.count("accept the login") == 1
        for name in ("os_user", "os_password"):
            assert 'login-problem"' in field(page, name)
        assert "MARKERPASS" not in page and "MARKERUSER" not in page


# --- leaving and coming back, and one clear button

def test_leaving_after_choosing_a_folder_comes_back_to_that_step(site):  # noqa: F811
    go(site, "/settings", section="folder", folder=str(site.data / "Input"), back="setup")
    answer = site.get("/", follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/setup/folders"
    use_suggested(site)
    assert site.get("/", follow_redirects=False).status_code == 200


def test_seeing_setup_again_never_locks_home(site):  # noqa: F811
    use_suggested(site)
    go(site, "/settings", section="folder", folder=str(site.data / "Input"), back="setup")
    assert site.get("/", follow_redirects=False).status_code == 200


def strip_of(page):
    return page.text.split('class="bar', 1)[1].split("</section>", 1)[0]


def test_with_both_keys_the_main_button_finishes(site):  # noqa: F811
    use_suggested(site)
    go(site, "/setup/keys", **KEYS)
    page = site.get("/setup/keys")
    assert "Your TMDB key is entered" in page.text and "Skip for now" not in page.text
    assert re.search(r'<details class="sheet optkey" open>', page.text)
    assert len(re.findall(r'class="btn main"', page.text)) == 1


def test_the_main_button_saves_what_is_typed(site):  # noqa: F811
    use_suggested(site)
    page = site.get("/setup/keys").text
    assert re.search(r'<button class="btn main">Finish setup</button>', page) and "Skip for now" in page


def test_the_keys_page_says_which_key_is_needed(site):  # noqa: F811
    page = site.get("/setup/keys").text
    assert "Add your TMDB key" in page and "OpenSubtitles key (optional)" in page
    assert '<details class="sheet optkey">' in page
    assert "needs two sources" not in page
