"""The Fix names pages: choosing a show's folder, the list, checking and approving."""

import re
import sqlite3
import threading
import unicodedata
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from helpers import newest_group, talk, words
from mediasleuth import fix_pages, mover
from mediasleuth.library import read_show
from mediasleuth.models import Episode, FileClues, MatchResult, Pick, VideoFile
from mediasleuth.mover import MARKER
from mediasleuth.opensubs import LOGIN_NEEDED
from test_web import SITE, plain, signed_in, site  # noqa: F401  (site is a fixture)

SHOW = "Atlantic Lighthouses"


def episode(code):
    season, number = int(code[1:3]), int(code[4:])
    return Episode(season, number, f"{'Title' if season == 4 else 'Older'} {number}", "", None)


def named(code, ending=".mkv"):
    return f"Season {code[1:3]}/{SHOW} - {code} - {episode(code).title}{ending}"


class Fix:
    def __init__(self, site):
        self.site, self.store = site, site.store
        self.root = site.data / "TV Shows" / SHOW
        self.root.mkdir(parents=True)
        self.store.set_setting("input_dir", str(site.data / "Input"))
        site.enter_keys()
        self.store.set_choice(str(self.root), {"tmdb_id": 7589, "show": SHOW, "seasons": [3, 4]})
        self.store.set_setting("names_dir", str(self.root))
        self.bytes = 100

    def put(self, place, content=None):
        path = self.root / place
        path.parent.mkdir(parents=True, exist_ok=True)
        self.bytes += 1
        path.write_bytes(content or f"{place} ".encode() * self.bytes)
        return path

    def add(self, place, code=None, kind="strong", reason="", missing=(), dialogue=0.5, part=None, **more):
        """A video at `place` that was matched to `code`."""
        path = self.put(place)
        info = path.stat()
        folder = "" if path.parent == self.root else path.parent.name
        file = VideoFile(path, folder, info.st_size, info.st_mtime_ns)
        group = {"title": f"{SHOW}, Seasons 3, 4", "tmdb_id": 7589, "seasons": [3, 4], "show": SHOW,
                 "folders": [folder], "missing_references": list(missing), "stopped": None, "resets_at": None,
                 "downloads_left": None, "names_in": str(self.root)}
        self.store.save_review(0, group | more, [file], [MatchResult(
            file.key, episode(code) if code else None, kind == "strong", dialogue, None, 0.0,
            reason or f"because {kind}", kind == "likely", duration_s=1800.0, part=part)])
        self.store.save_clues(file, FileClues(1800.0, talk(1), None, (), None))
        return next(row.id for row in self.store.review_rows() if row.file == file)

    def swap(self, kind="strong"):
        return (self.add(named("S04E01"), "S04E02", kind), self.add(named("S04E02"), "S04E01", kind))

    def ring(self):
        codes = ["S04E01", "S04E02", "S04E03"]
        return [self.add(named(now), then) for now, then in zip(codes, codes[1:] + codes[:1])]

    def page(self, path="/fix"):
        return self.site.get(path).text.replace("&#39;", "'").replace("&#34;", '"')

    def form(self, html=None, tick=(), untick=(), action="/fix/check"):
        """The fields a browser would send, with `tick` ticked as well or `untick` cleared."""
        html = html if html is not None else self.site.get("/fix").text
        form = next(f for f in html.split("<form")[1:] if f'action="{action}"' in f).split("</form>")[0]
        data: dict[str, list[str]] = {}
        for tag in re.findall(r"<input[^>]*>", form):
            found = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
            if found.get("type") in ("checkbox", "radio") and " checked" not in tag:
                continue
            data.setdefault(found["name"], []).append(found.get("value", ""))
        ticks = {int(id) for ids in data.get("tick", []) for id in ids.split()} | set(tick)
        data["tick"] = [str(id) for id in ticks - set(untick)]
        return data

    def send(self, path, data=None, **extra):
        response = self.site.post(path, data={**(data or {}), **extra})
        self.site.app.state.fixes.wait()
        if response.history and response.url.path == "/fix":  # it was loaded while still renaming
            response = self.site.get(str(response.url))
        response.html = response.text.replace("&#39;", "'").replace("&#34;", '"')
        return response

    def check(self, **ticks):
        return self.send("/fix/check", self.form(**ticks))

    def approve(self, checked):
        return self.send("/fix/approve", self.form(checked.text, action="/fix/approve"))

    def files(self):
        return {str(path.relative_to(self.root)): path.read_bytes() for path in self.root.rglob("*")
                if path.is_file() and path.name != MARKER}

    def ticked(self):
        return {int(id) for id in self.form()["tick"]}


@pytest.fixture
def fix(site):  # noqa: F811
    return Fix(site)


# --- the folder

def test_choose_a_show_folder(fix):
    fix.store.set_setting("names_dir", "")
    assert 'href="/browse?use=names"' in fix.page()
    fix.put(named("S04E01"))
    browse = fix.page(f"/browse?use=names&path={fix.root}")
    assert 'value="names"' in browse
    response = fix.send("/settings", {"section": "names", "folder": str(fix.root)})
    assert response.url.path == "/fix" and str(fix.root) in words(response)
    assert "The app hasn't looked at 1 file yet" in words(response)
    assert 'href="/fix"' in fix.page("/settings")  # in the menu


def test_season_or_many_shows_explains_what_to_choose(fix):
    fix.put(named("S04E01"))
    fix.store.set_setting("names_dir", "")
    season = fix.send("/settings", {"section": "names", "folder": str(fix.root / "Season 04")})
    assert "This is one season" in season.html and "Use this show" in season.html
    many = fix.send("/settings", {"section": "names", "folder": str(fix.root.parent)})
    assert "This folder holds shows" in many.html
    assert not fix.store.get_setting("names_dir")


def no_matching(fix, monkeypatch):
    started = []
    monkeypatch.setattr(fix.site.app.state.runner, "start", lambda *a, **k: started.append(k))
    return started


def test_a_movies_folder_is_not_matched_unless_the_user_says_it_is_a_show(fix, monkeypatch):
    fix.root = fix.root.with_name("Moth (1995)")
    fix.store.set_setting("names_dir", str(fix.root))
    for part in (1, 2):
        fix.put(f"Moth (1995) {{edition-Extended Edition}} - part {part}.mkv")
    started = no_matching(fix, monkeypatch)
    text = words(fix.page())
    assert "This looks like a movie" in text and "only for TV shows" in text and "Input folder" in text
    assert "hasn't looked at" not in text and "/fix/match" not in fix.page()
    assert "This looks like a movie" in words(fix.send("/fix/match")) and not started

    assert "If it is a show, choose it" in words(fix.page("/fix/show")) and 'value="Moth"' in fix.page("/fix/show")
    fix.send("/fix/show", {"tmdb_id": "7589", "show": SHOW, "seasons": ["4"]})
    assert "looks like a movie" not in words(fix.page()) and "hasn't looked at 2 files yet" in words(fix.page())
    fix.send("/fix/match")
    assert started == [{"names_in": fix.root}]


def test_a_show_with_another_name_is_asked_about_first(fix, monkeypatch):
    fix.root = fix.root.with_name("Moth Harbor")
    fix.store.set_setting("names_dir", str(fix.root))
    fix.put("Season 04/a.mkv")
    started = no_matching(fix, monkeypatch)
    asked = fix.send("/fix/match")
    assert asked.url.path == "/fix/show" and not started
    assert f"TMDB's first answer is “{SHOW}”, which doesn't fit this folder's name" in words(asked)
    fix.send("/fix/show", {"tmdb_id": "7589", "show": SHOW, "seasons": ["4"]})
    fix.send("/fix/match")
    assert len(started) == 1


def test_folder_overlapping_input_is_refused_both_ways(fix):
    fix.put(named("S04E01"))
    fix.store.set_setting("input_dir", str(fix.root.parent))
    fix.store.set_setting("names_dir", "")
    assert "Input" in fix.send("/settings", {"section": "names", "folder": str(fix.root)}).html
    assert not fix.store.get_setting("names_dir")
    fix.store.set_setting("input_dir", str(fix.site.data / "Input"))
    fix.store.set_setting("names_dir", str(fix.root))
    refused = fix.send("/settings", {"section": "folder", "folder": str(fix.root.parent)})
    assert "Fix names" in refused.html.split('role="alert"')[1].split("</p>")[0]
    assert fix.store.get_setting("input_dir") == str(fix.site.data / "Input")


def test_folder_inside_finished_is_fine(fix):
    root = fix.site.data / "Finished" / "TV Shows" / SHOW
    (root / "Season 04").mkdir(parents=True)
    (root / "Season 04" / "a.mkv").write_bytes(b"x")
    fix.send("/settings", {"section": "names", "folder": str(root)})
    assert fix.store.get_setting("names_dir") == str(root)


def test_opening_and_matching_write_nothing(fix):
    fix.put(named("S04E01"))
    before = sorted(fix.root.rglob("*")), fix.files()
    fix.page()
    fix.send("/fix/match")
    fix.site.finish()
    page = fix.page()
    assert "Already right" in page and (sorted(fix.root.rglob("*")), fix.files()) == before


def test_match_opens_this_page_when_done(fix):
    fix.put(named("S04E01"))
    watching = fix.site.post("/fix/match", follow_redirects=False).headers["location"]
    fix.site.finish()
    assert fix.site.get(watching).url.path == "/fix"


def test_match_asks_for_the_show_if_it_is_not_clear(fix):
    fix.put(named("S04E01"))
    fix.store.set_choice(str(fix.root), {"tmdb_id": 7589, "show": SHOW, "seasons": []})
    assert fix.send("/fix/match").url.path == "/fix/show"


def test_choose_the_show_and_seasons(fix):
    fix.add(named("S04E01"), "S04E01")
    page = fix.page("/fix/show?q=atlantic")
    assert "Season 3" in page and str(fix.root) in plain(page)
    fix.send("/fix/show", {"tmdb_id": 7589, "show": SHOW, "seasons": [4]})
    assert fix.store.get_choice(str(fix.root))["seasons"] == [4]
    assert "Choose at least one season" in fix.send("/fix/show", {"tmdb_id": 7589, "show": SHOW}).html


def test_another_show_forgets_the_old_matches(fix):
    id = fix.add(named("S04E01"), "S04E02")
    fix.send(f"/fix/{id}/pick", fix.form(), episode="S04E03")
    fix.send("/fix/show", {"tmdb_id": 77, "show": "Another", "seasons": [4]})
    page = words(fix.page())
    assert "The app hasn't looked at 1 file yet" in page and "Title 3" not in page
    assert fix.store.review_rows()[0].pick is None


# --- the list

def test_list_groups_and_counts(fix):
    fix.swap()
    fix.add(named("S03E01"), "S03E01")
    fix.add("Season 03/x.mkv")
    fix.add("Season 03/s03e02.mkv", "S03E02")
    fix.put("Featurettes/Bloopers.mkv")
    page = words(fix.page())
    for heading in ("Names to fix (2)", "Unsure (1)", "Right episode, written differently (1)",
                    "Already right (1)", "Left alone (1)"):
        assert heading in page
    places = [page.index(text) for text in ("Names to fix (", "Unsure (", "Right episode, written",
                                            "Already right (", "Left alone (")]
    assert places == sorted(places) and "Bloopers.mkv" in page
    for label in ("Include", "Current name", "Really is", "New name", "How sure, and why"):
        assert f'<th scope="col">{label}' in fix.page()


def test_already_right_files_have_no_tick_box(fix):
    fix.add(named("S04E01"), "S04E01")
    assert 'name="tick"' not in fix.page() and "All the names are right" in fix.page()


def test_likely_starts_unticked_and_ticks_are_remembered(fix):
    strong = fix.add("Season 04/a.mkv", "S04E01")
    likely = fix.add("Season 04/b.mkv", "S04E02", "likely")
    assert fix.ticked() == {strong}
    fix.check(tick={likely}, untick={strong})
    assert fix.ticked() == {likely}


def test_linked_files_are_listed_together(fix):
    fix.add("Season 03/a.mkv", "S03E01")
    fix.add(named("S04E01"), "S04E02")
    fix.add(named("S04E02"), "S04E03", "likely")
    fix.add(named("S04E03"), "S04E01")
    page = fix.page()
    assert words(page).count("Change these 3 names together") == 1 and "Each file has another one's name" in words(page)
    assert page.index("lk2") < page.index(">a</b>")


def test_choose_an_episode_here_stays_on_this_page(fix):
    id = fix.add("Season 04/x.mkv")
    opened = fix.send("/fix/open", fix.form(), open=id)
    assert opened.url.path == "/fix" and f"/fix/{id}/frame/1.jpg" in opened.html
    assert "/review/" not in opened.html
    chosen = fix.send(f"/fix/{id}/pick", fix.form(), episode="S04E02")
    assert chosen.url.path == "/fix" and "Names to fix (1)" in words(chosen)
    assert fix.ticked() == {id}
    fix.send(f"/fix/{id}/clear", fix.form())
    assert "Unsure (1)" in words(fix.page())
    assert "Choose an episode" in fix.send(f"/fix/{id}/pick", fix.form()).html


def test_picks_and_ticks_do_not_leak_between_review_and_fix(fix):
    id = fix.add("Season 04/x.mkv", "S04E01")
    assert "Nothing to review" in fix.page("/review")
    assert fix.site.post(f"/review/{id}/pick", data={"episode": "S04E02"}).status_code == 404
    fix.site.use_input("D1/a.mkv")
    file = fix.site.data / "Input/D1/a.mkv"
    info = file.stat()
    group = {"title": "x", "tmdb_id": 7589, "seasons": [4], "show": SHOW, "folders": ["D1"],
             "missing_references": [], "stopped": None, "resets_at": None, "downloads_left": None}
    video = VideoFile(file, "D1", info.st_size, info.st_mtime_ns)
    fix.store.save_review(0, group, [video], [MatchResult(video.key, episode("S04E03"), True, 0.5, None,
                                                          0.0, "r")])
    other = next(row.id for row in fix.store.review_rows() if row.file == video)
    assert "a.mkv" not in fix.page() and "x.mkv" not in fix.page("/review")
    assert fix.site.post(f"/fix/{other}/pick", data={"episode": "S04E02"}).status_code == 404
    fix.send("/fix/check", {"row": [other], "tick": [other], f"seen-{other}": "S04E03"})
    assert fix.store.review_rows() and all(row.ticked is None for row in fix.store.review_rows())


def test_leftover_temporary_file_says_how_to_get_the_name_back(fix):
    fix.put("Season 04/old name.mkv.mediasleuth-temp")
    page = fix.page()
    assert "old name.mkv.mediasleuth-temp" in page and "take .mediasleuth-temp off the end" in page


def test_a_login_that_is_missing_links_to_its_setting(fix):
    fix.add("Season 04/x.mkv", "S04E01")
    batch = fix.store.start_batch()
    fix.store.save_results(batch, {"title": "x", "names_in": str(fix.root), "stopped": LOGIN_NEEDED,
                                   "resets_at": None, "missing_references": []}, [])
    assert "OpenSubtitles refused the download" in fix.page() and 'href="/settings/opensubtitles"' in fix.page()


# --- checking and approving

def test_check_page_lists_every_name_and_renames_nothing(fix):
    fix.swap()
    fix.put(named("S04E01", ".en.srt"))
    before = fix.files()
    checked = fix.check()
    for name in (named("S04E01"), named("S04E02"), named("S04E01", ".en.srt"), named("S04E02", ".en.srt")):
        assert Path(name).name in words(checked)
    assert '<th scope="col">Old name</th>' in checked.html
    assert "Rename 2 files and 1 subtitle file<" in checked.html
    assert "it may not fit." in checked.html
    assert "only their names change" in checked.html
    assert fix.files() == before and not (fix.root / MARKER).exists() and fix.store.fix_sets() == []


def test_subtitle_files_that_stay_are_listed_with_the_reason(fix):
    fix.add("Season 04/a.mkv", "S04E01")
    fix.put("Season 04/a.srt").write_bytes(b"")
    html = fix.check().html
    assert "a.srt" in html and "It is empty" in html


def test_blocked_ring_names_the_file_to_tick(fix):
    ids = fix.ring()
    fix.add("Season 03/a.mkv", "S03E01")
    checked = fix.check(untick={ids[2]})
    name = Path(named("S04E03")).name
    assert f"“{name}” still has a name that is needed here. Include it too" in checked.html
    assert "Rename 1 file<" in checked.html
    fix.approve(checked)
    assert (fix.root / named("S03E01")).exists() and "a.mkv" not in str(list(fix.files()))
    assert len(fix.store.fix_sets("done")) == 1


def test_nothing_ticked_says_so(fix):
    fix.swap("likely")
    response = fix.check()
    assert response.status_code == 409 and "Select at least one" in response.html


def test_approve_renames_exactly_what_was_shown(fix):
    fix.ring()
    fix.put(named("S04E01", ".en.srt"))
    fix.put(named("S04E01", ".jpg"))
    before = fix.files()
    done = fix.approve(fix.check())
    after = fix.files()
    assert done.url.path == "/fix" and "Done. 3 files renamed" in words(done) and "1 subtitle file was renamed with them." in words(done)
    assert after[named("S04E02")] == before[named("S04E01")]
    assert after[named("S04E03")] == before[named("S04E02")]
    assert after[named("S04E01")] == before[named("S04E03")]
    assert after[named("S04E02", ".en.srt")] == before[named("S04E01", ".en.srt")]
    assert after[named("S04E01", ".jpg")] == before[named("S04E01", ".jpg")]
    assert len(after) == 5 and (fix.root / MARKER).exists()
    assert "Already right (3)" in fix.page()


@pytest.mark.parametrize("change", ["name taken", "file changed", "choice changed", "subtitle added"])
def test_anything_changed_since_shows_the_page_again(fix, change):
    first = fix.add("Season 04/a.mkv", "S04E01")
    fix.add("Season 04/b.mkv", "S04E02")
    checked = fix.check()
    if change == "name taken":
        fix.put(named("S04E01"))
    elif change == "file changed":
        fix.add("Season 04/a.mkv", "S04E01")
    elif change == "choice changed":
        fix.send(f"/fix/{first}/pick", fix.form(), episode="S04E03")
    else:
        fix.put("Season 04/a.srt")
    before = fix.files()
    again = fix.approve(checked)
    assert again.status_code == 409 and "Something changed since you looked" in again.html
    assert fix.files() == before and fix.store.fix_sets() == []


def test_submitting_twice_renames_once(fix):
    fix.swap()
    checked = fix.check()
    fix.approve(checked)
    after = fix.files()
    assert fix.approve(checked).url.path == "/fix"
    assert fix.files() == after and len(fix.store.fix_sets()) == 1


def test_folder_that_cannot_be_written_to(fix):
    fix.swap()
    checked, before = fix.check(), fix.files()
    fix.root.chmod(0o500)
    try:
        refused = fix.approve(checked)
    finally:
        fix.root.chmod(0o700)
    assert "can’t save files in this folder" in refused.html and refused.status_code == 409
    assert fix.files() == before and fix.store.fix_sets() == []


def test_protected_folder_can_be_matched_but_not_renamed(fix):
    fix.swap()
    (fix.site.data / mover.PROTECTED_LIST).write_text(f"{fix.root}\n")
    assert "This folder is protected" in fix.page() and "Names to fix (2)" in words(fix.page())
    rows = fix.store.review_rows()
    checked = fix.send("/fix/check", {"row": [r.id for r in rows], "tick": [r.id for r in rows]} | {
        f"seen-{r.id}": r.result.episode.code for r in rows})
    assert "protected folder" in checked.html and 'action="/fix/approve"' not in checked.html
    assert not (fix.root / MARKER).exists()


# --- unfinished work

def half_done(fix):
    """A swap that stopped after its first file, as after a power cut."""
    fix.swap()
    checked, fixes = fix.check(), fix.site.app.state.fixes
    real, calls = fixes._rename, []

    def stops(*args):
        calls.append(args)
        if len(calls) > 1:
            raise mover.MovesPaused("The drive is full")
        real(*args)
    fixes._rename = stops
    fix.approve(checked)
    fixes._rename = real


@pytest.mark.parametrize("button, right", [("finish", True), ("back", False)])
def test_half_done_offers_finish_and_put_back(fix, button, right):
    half_done(fix)
    before = sorted(fix.files().values())
    page = fix.page()
    [one] = fix.store.fix_sets("half")
    assert "0 of 2 files have their new names" in page and "mediasleuth-temp" in page
    assert f"/fix/{one.id}/finish" in page and f"/fix/{one.id}/back" in page
    assert 'action="/fix/check"' not in page and "The drive is full" in page
    fix.send(f"/fix/{one.id}/{button}")
    assert sorted(fix.files()) == [named("S04E01"), named("S04E02")]
    assert sorted(fix.files().values()) == before
    assert fix.store.fix_sets()[0].status == ("done" if right else "back")


def test_waiting_names_can_be_continued_or_cancelled(fix):
    for action, status in (("cancel", "cancelled"), ("continue", "done")):
        fix.swap()
        fix.site.app.state.fixes.start = lambda: False
        fix.approve(fix.check())
        del fix.site.app.state.fixes.start
        page = fix.page()
        assert "Continue renaming 2 files" in page and "/fix/cancel" in page
        fix.send(f"/fix/{action}")
        assert fix.store.fix_sets()[-1].status == status


def test_nothing_more_can_be_approved_while_something_is_unfinished(fix):
    fix.add("Season 03/a.mkv", "S03E01")
    checked = fix.check()
    half_done(fix)
    before = fix.files()
    refused = fix.approve(checked)
    assert refused.url.path == "/fix" and fix.files() == before


def test_refused_set_says_why(fix):
    fix.swap()
    checked, fixes = fix.check(), fix.site.app.state.fixes

    def refuse(*args):
        raise mover.MoveRefused("The file is in use")
    fixes._rename = refuse
    page = words(fix.approve(checked))
    assert "The file is in use" in page and "weren't renamed" in page


def test_home_mentions_unfinished_names(fix):
    notice = "Some files are only partly renamed"
    assert notice not in fix.page("/").replace("&#39;", "'")
    half_done(fix)
    home = fix.page("/").replace("&#39;", "'")
    assert notice in home and "Finish in Fix names" in home


def test_go_while_renaming_opens_the_fix_page(fix):
    fixes = fix.site.app.state.fixes
    fixes._busy.acquire()
    fixes.running = True
    try:
        assert fix.site.post("/go", follow_redirects=False).headers["location"] == "/fix"
    finally:
        fixes.running = False
        fixes._busy.release()


def test_page_refreshes_itself_only_while_running(fix):
    fix.swap()
    assert "http-equiv" not in fix.page()
    fix.site.app.state.fixes.running = True
    assert "http-equiv" in fix.page()


def test_folder_away_is_a_plain_message(fix):
    fix.swap()
    checked, data = fix.check(), fix.form()
    fix.root.rename(fix.root.with_name("away"))
    assert "Can’t reach the show’s folder" in fix.page()
    for path, sent in (("/fix/check", data), ("/fix/match", {}),
                       ("/fix/approve", fix.form(checked.text, action="/fix/approve"))):
        response = fix.send(path, sent)
        assert "Can’t reach the show’s folder" in response.html and response.status_code < 500
    assert not fix.root.exists() and fix.store.fix_sets() == []


def test_slow_folder_does_not_hold_up_home(fix, monkeypatch):
    fix.swap()
    reading, go_on = threading.Event(), threading.Event()

    def slow(root):
        reading.set()
        assert go_on.wait(10)
        return read_show(root)
    monkeypatch.setattr(fix_pages, "read_show", slow)
    data = {"row": ["1"]}
    with TestClient(fix.site.app, base_url=SITE) as browser:  # one main loop for every request
        signed_in(fix.site.app, browser)
        for ask in (lambda: browser.get("/fix"), lambda: browser.post("/fix/check", data=data)):
            reading.clear()
            go_on.clear()
            answers = []
            waiting = threading.Thread(target=lambda: answers.append(ask()))
            waiting.start()
            assert reading.wait(5)
            other = threading.Thread(target=lambda: answers.append(browser.get("/settings")))
            other.start()
            other.join(3)
            first = len(answers)
            go_on.set()
            waiting.join(10)
            other.join(10)
            assert first == 1 and len(answers) == 2


def test_from_another_site_is_refused(fix):
    fix.swap()
    before = fix.files()
    for path in ("/fix/approve", "/fix/match", "/fix/continue", "/fix/check"):
        assert fix.site.post(path, headers={"origin": "http://evil.example"}).status_code == 403
    assert fix.files() == before


def test_names_are_escaped(fix):
    fix.add("Season 04/<b>x&y.mkv", "S04E01")
    html = fix.site.get("/fix").text + fix.check().text
    assert "<b>x&y" not in html and "&lt;b&gt;x&amp;y" in html


def test_notes_that_cannot_be_saved_rename_nothing(fix):
    fix.swap()
    checked, before = fix.check(), fix.files()

    def full(sets):
        raise sqlite3.OperationalError("disk full")
    fix.store.add_fixes = full
    assert "can’t save its notes" in fix.approve(checked).html
    assert fix.files() == before


# --- found in the review

def test_undoing_the_older_of_two_changes_first(fix):
    fix.add(named("S04E01"), "S04E02")
    fix.approve(fix.check())
    [row] = fix.store.review_rows()
    fix.send(f"/fix/{row.id}/pick", fix.form(), episode="S04E03")
    fix.approve(fix.check(tick=[row.id]))
    assert list(fix.files()) == [named("S04E03")]
    older, newer = (one.id for one in fix.store.fix_sets())
    fix.send("/history/undo-names", {"set": older})
    assert list(fix.files()) == [named("S04E03")] and fix.store.fix_sets()[0].status == "done"
    page = fix.page(f"/history?open=n{fix.store.fix_sets()[0].approval}")
    assert "Its name was changed again later. Undo that first" in page
    fix.send("/history/undo-names", {"set": newer})
    fix.send("/history/undo-names", {"set": older})
    assert list(fix.files()) == [named("S04E01")]


def test_match_and_choice_stay_when_the_drive_spells_accents_differently(fix):
    """Mac OS Extended lists é as two characters, whichever way it was written."""
    fixes = fix.site.app.state.fixes
    fixes._rename = lambda start, end, *rest: mover.rename(
        start, end.with_name(unicodedata.normalize("NFD", end.name)), *rest)
    id = fix.add("Season 04/a.mkv", "S04E01")
    fix.store.set_pick(id, Pick((Episode(4, 1, "Consommé", "", None),)))
    fix.approve(fix.check(tick=[id]))
    [name] = [path.name for path in fix.root.rglob("*.mkv")]
    assert name != unicodedata.normalize("NFC", name)
    if not next(fix.root.rglob("*.mkv")).with_name(unicodedata.normalize("NFC", name)).exists():
        pytest.skip("this disk treats the two spellings as different names")
    page = fix.page()
    assert "Already right (1)" in page and "hasn’t looked at" not in page
    fix.send("/history/undo-names", {"set": fix.store.fix_sets()[0].id})
    [row] = fix.store.review_rows()
    assert list(fix.files()) == ["Season 04/a.mkv"] and row.pick and "hasn’t looked at" not in fix.page()


def test_a_folder_that_is_gone_for_good_can_be_let_go(fix):
    half_done(fix)
    [one] = fix.store.fix_sets("half")
    (fix.root / MARKER).unlink()
    before = fix.files()
    page = fix.page()
    [ask] = re.findall(rf'<div class="askdel" id="forget-{one.id}" popover(.*?)</form></div>', page, re.S)  # it asks first
    assert "Stop keeping track of" in page and f'action="/fix/{one.id}/forget"' in ask and page.count("/forget") == 1
    assert "can’t be undone" in ask and "danger sure2" in ask and "<svg" in ask and "Keep track" in ask
    assert page.count(f'popovertarget="forget-{one.id}"') == 2
    fix.send(f"/fix/{one.id}/forget")
    page = fix.page()
    assert fix.files() == before and "Only partly renamed" not in page and "Names to fix" in page or "Match" in page
    assert "No longer tracked" in newest_group(fix)


def test_an_interrupted_set_can_be_let_go_too(fix):
    half_done(fix)
    [one] = fix.store.fix_sets("half")
    fix.store.update_fix(one.id, "working")
    page = fix.page()
    assert f"/fix/{one.id}/forget" in page and "mediasleuth-temp" in page


@pytest.mark.parametrize("link", ["Season 3", "Season 03", "s3"])
def test_a_season_that_is_a_link_gets_no_second_folder(fix, link):
    fix.add("Season 04/a.mkv", "S03E02")
    elsewhere = fix.site.data / "elsewhere"
    elsewhere.mkdir()
    (fix.root / link).symlink_to(elsewhere)
    checked = fix.check()
    assert f"“{link}” isn't a folder the app can use" in checked.html
    assert "/fix/approve" not in checked.html or "Rename 1 file<" not in checked.html
    assert not list(elsewhere.iterdir())


# --- by the user's own pattern

def own(fix, pattern):
    answer = fix.site.post("/settings/naming/pattern", data={"episode": pattern, "movie": "{title}"}, follow_redirects=False)
    assert answer.status_code == 303


def test_a_new_pattern_offers_new_names_without_choosing_them(fix):
    right, wrong = fix.add(named("S04E01"), "S04E01"), fix.add(named("S04E02"), "S04E03")
    assert "Right episode, written differently" not in fix.page()
    own(fix, "{show}/Season {season}/{code} {title} [{tmdb}]")
    page = fix.page()
    assert "Right episode, written differently" in page and "don’t follow your naming pattern" in page
    assert fix.ticked() == {wrong}
    fix.approve(fix.check(tick=[right]))
    assert set(fix.files()) == {"Season 04/S04E01 Title 1 [7589].mkv", "Season 04/S04E03 Title 3 [7589].mkv"}


def test_going_back_to_plex_offers_the_usual_names_again(fix):
    own(fix, "{show}/Season {season}/{code} {title}")
    id = fix.add("Season 04/S04E01 Title 1.mkv", "S04E01")
    assert "written differently" not in fix.page()
    fix.site.post("/settings/naming", data={"value": "plex"})
    fix.approve(fix.check(tick=[id]))
    assert set(fix.files()) == {named("S04E01")}


def test_a_show_without_season_folders_stays_without_them(fix):
    own(fix, "{show}/{code}")
    id = fix.add("x S04E01.mkv", "S04E01")
    fix.approve(fix.check(tick=[id]))
    assert set(fix.files()) == {"S04E01.mkv"}


def test_parts_with_another_pattern_are_not_wrong(fix):
    own(fix, "{show}/Season {season}/{code}")
    ids = [fix.add(f"Season 04/{SHOW} - S04E01 - pt{n}.mkv", "S04E01", part=n) for n in (1, 2)]
    assert "written differently" in fix.page() and fix.ticked() == set()
    fix.approve(fix.check(tick=ids))
    assert set(fix.files()) == {"Season 04/S04E01 - pt1.mkv", "Season 04/S04E01 - pt2.mkv"}
