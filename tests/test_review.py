"""The review list, checking names, approving, and choosing an episode."""

import re
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from helpers import talk
from mediasleuth.models import Episode, FileClues, FixSet, MatchResult, Move, NameFix, Pick, VideoFile
from mediasleuth.mover import MARKER
from mediasleuth.opensubs import LOGIN_NEEDED
from mediasleuth.review import dialogue_lines, size_text
from mediasleuth.runner import movie_mark
from test_web import site  # noqa: F401  (site is a fixture)

E1, E2, E3 = (Episode(4, n, f"Title {n}", f"About {n}", None) for n in (1, 2, 3))
DISC = "ATLANTIC_LIGHTHOUSES_S4D1"
FOLDER = "TV Shows/Atlantic Lighthouses/Season 04"


class Review:
    def __init__(self, site):
        self.site, self.store = site, site.store
        self.input, self.finished = site.data / "Input", site.data / "Finished"
        self.store.set_setting("input_dir", str(self.input))
        site.enter_keys()

    def add(self, name, episode=E1, kind="strong", folder=DISC, content=None, minutes=30, movie=False, **group):
        if movie and movie_mark(folder, self.store) is None:
            self.store.set_choice(folder, {"kind": "movie"})
        path = self.input / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content or name.encode() * 100)
        info = path.stat()
        file = VideoFile(path, folder, info.st_size, info.st_mtime_ns)
        reason = "Waiting for subtitles" if kind == "waiting" else f"because {kind}"
        details = {"title": "Atlantic Lighthouses, Season 4", "tmdb_id": 7589, "seasons": [4],
                   "show": "Atlantic Lighthouses", "folders": [folder], "missing_references": [],
                   "stopped": None, "resets_at": None, "downloads_left": None} | (
                       {"title": "Movies", "kind": "movie", "tmdb_id": None, "seasons": [], "show": ""}
                       if movie else {}) | group
        self.store.save_review(0, details, [file], [MatchResult(
            file.key, episode, kind == "strong", 0.5, None, 0.0, reason, kind == "likely",
            duration_s=minutes * 60.0)])
        self.store.save_clues(file, FileClues(minutes * 60.0, talk(1), None, (), None))
        return next(row.id for row in self.store.review_rows() if row.file == file)

    def page(self, path="/review"):
        return self.site.get(path).text.replace("&#39;", "'")

    def form(self, html=None, tick=None, untick=(), action="/review/check"):
        """The fields a browser would send, with `tick` ticked as well or `untick` cleared."""
        html = html if html is not None else self.site.get("/review").text
        forms = html.split("<form")[1:]
        form = next((f for f in forms if f'action="{action}"' in f), None) or next(  # or the page of one file
            f for f in forms if re.search(r'action="/review/\d+/pick"', f))
        form = form.split("</form>")[0]
        data: dict[str, list[str]] = {}
        for tag in re.findall(r"<input[^>]*>", form):
            found = dict(re.findall(r'(\w+)="([^"]*)"', tag))
            if found.get("type") in ("checkbox", "radio") and " checked" not in tag:
                continue
            data.setdefault(found["name"], []).append(found.get("value", ""))
        ticks = {int(id) for id in data.get("tick", [])} | set(tick or ())
        data["tick"] = [str(id) for id in ticks - set(untick)]
        return data

    def send(self, path, data, **extra):
        response = self.site.post(path, data={**data, **extra})
        response.html = response.text.replace("&#39;", "'")
        return response

    def check(self, **ticks):
        return self.send("/review/check", self.form(**ticks))

    def approve(self, checked, **extra):
        response = self.send("/review/approve", self.form(checked.text, action="/review/approve"), **extra)
        self.site.app.state.moves.wait()
        return response

    def in_finished(self):
        return sorted(str(p.relative_to(self.finished)) for p in self.finished.rglob("*")
                      if p.is_file() and not p.name.startswith(".mediasleuth"))

    def ticked(self):
        return {int(id) for id in self.form()["tick"]}


@pytest.fixture
def review(site):  # noqa: F811
    return Review(site)


# --- the list

def test_strong_starts_ticked_and_likely_does_not(review):
    ids = {kind: review.add(f"{kind}.mkv", episode, kind) for kind, episode in
           (("strong", E1), ("likely", E2), ("unsure", E3), ("waiting", None))}
    assert review.ticked() == {ids["strong"]}
    page = review.page()
    counts = re.sub(r"<[^>]*>", "", page.split('class="counts">')[1].split("</p>")[0])
    assert "1 Strong, 1 Likely, 1 Unsure, 1 Needs subtitles." in counts and ">4 files</span>" in page
    assert "because likely" in page and "Best guess: S04E03" in re.sub("<[^>]*>", "", page)


def test_columns_are_labelled(review):
    review.add("a.mkv")
    page = review.page()
    for label in ("Include", "Picture", "File", "Match", "How sure, and why", "Action"):
        assert label in page.split("<thead>")[1].split("</thead>")[0]


def test_ticks_are_remembered(review):
    strong, likely = review.add("a.mkv"), review.add("b.mkv", E2, "likely")
    review.check(tick={likely}, untick={strong})
    assert review.ticked() == {likely}


def test_file_without_a_guess_cannot_be_ticked(review):
    id = review.add("a.mkv", None, "unsure")
    checked = review.check(tick={id})
    assert "Select at least one" in review.page("/review") or checked.status_code == 200
    assert f"/{FOLDER}" not in checked.html and "ready to move" not in checked.html


def moved(review, id, name="Atlantic Lighthouses - S04E01 - Title 1.mkv", tmdb_id=7589):
    """Record a finished move of the episode, made earlier."""
    destination = review.finished / FOLDER / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"finished earlier")
    review.store.add_moves([Move(0, id, Path("/elsewhere/x.mkv"), destination, 1, 1, tmdb_id,
                                 ("S04E01",), None, "match")])
    review.store.update_move(review.store.moves()[-1].id, status="moved")
    return destination


def test_possible_duplicate_names_the_first_file_and_is_unticked(review):
    id = review.add("a.mkv")
    first = moved(review, id)
    page = review.page()
    assert "Possible duplicate" in page and first.name in page and review.ticked() == set()


def test_match_again_is_above_the_files(review):
    first = review.add("a.mkv")
    page = review.page()
    assert page.count(">Match again<") == 1 and page.index(">Match again<") < page.index(f'id="file-{first}"')
    review.store.start_batch()
    assert "See progress" in review.page() and "Match again" not in review.page()


def test_rejected_match_is_unticked_next_time(review):
    choose(review, review.add("a.mkv"), episode="unknown")
    assert review.ticked() == set() and "You said no to S04E01 Title 1." in review.page()
    assert review.store.history()[0]["action"] == "rejected"
    review.add("a.mkv", E2)
    assert "You said no" not in review.page()


def test_rejected_file_stays_where_it_is(review):
    choose(review, review.add("a.mkv"), episode="unknown")
    assert (review.input / DISC / "a.mkv").exists() and review.in_finished() == []


def test_other_input_folders_and_missing_files_are_not_listed(review):
    review.add("a.mkv")
    review.add("b.mkv", E2)
    (review.input / DISC / "a.mkv").unlink()
    assert "Include a.mkv" not in review.page() and "Include b.mkv" in review.page()
    (review.site.data / "Other").mkdir()
    review.store.set_setting("input_dir", str(review.site.data / "Other"))
    assert "Nothing to review" in review.page()


def test_changed_file_cannot_be_ticked(review):
    id = review.add("a.mkv")
    (review.input / DISC / "a.mkv").write_bytes(b"another video")
    assert "has changed since" in review.page() and review.ticked() == set()
    review.check(tick={id})
    assert review.store.moves() == []


def test_waiting_files_show_when_the_limit_resets(review):
    review.add("a.mkv", None, "waiting")
    batch = review.store.start_batch()
    review.store.save_results(batch, {
        "title": "Atlantic Lighthouses, Season 4", "stopped": "The subtitle download limit has been "
        "reached.", "resets_at": "7 hours", "missing_references": []}, [])
    review.store.finish_batch(batch, "done")
    assert "in about 7 hours" in review.page()


def test_a_login_that_is_missing_links_to_its_setting(review):
    review.add("a.mkv", None, "waiting")
    batch = review.store.start_batch()
    review.store.save_results(batch, {"title": "Atlantic Lighthouses, Season 4", "stopped": LOGIN_NEEDED,
                                      "resets_at": None, "missing_references": []}, [])
    page = review.page()
    assert "Matching stopped before 1 file was settled." in page and "After that, press Match again." in page
    assert "OpenSubtitles refused the download" in page and "turn on anonymous downloads" in page and 'href="/settings/opensubtitles"' in review.page()


def test_page_says_when_it_will_continue(review):
    review.add("a.mkv", None, "waiting")
    batch = review.store.start_batch()
    review.store.save_results(batch, {
        "title": "Atlantic Lighthouses, Season 4", "stopped": "The subtitle download limit has been "
        "reached.", "resets_at": None, "missing_references": []}, [])
    assert "didn’t say when" in review.page() and "carries on" not in review.page()
    review.site.runner.continues_at = time.time() + 7200
    assert "the app then carries on by itself" in review.page() and "in 2 hours" in review.page()


def test_home_lists_what_needs_attention(review):
    review.add("sure.mkv")
    review.add("odd.mkv", E2, "unsure")
    page = review.page("/")
    assert "2 files are ready to review" in page and "The other one needs your answer." in page and "1 Unsure" in page


# --- checking the names

def test_check_page_lists_old_and_new_names_and_moves_nothing(review):
    review.add("a.mkv")
    page = review.check().html
    assert all(part in page for part in ("a.mkv", FOLDER, "<b>Atlantic Lighthouses - S04E01 - Title 1.mkv</b>"))
    assert "Rename and move 1 file<" in page and review.in_finished() == [] and review.store.moves() == []


def test_nothing_ticked(review):
    review.add("a.mkv", kind="likely")
    assert "Select at least one file" in review.check().html


def test_approve_moves_only_ticked_files_of_every_show(review):
    review.add("a.mkv")
    review.add("b.mkv", E2, "likely")
    review.add("c.mkv", E3, "likely", title="Atlantic Lighthouses, Season 5", folder="OTHER")
    review.approve(review.check())
    page = review.page("/moves")
    assert review.in_finished() == [f"{FOLDER}/Atlantic Lighthouses - S04E01 - Title 1.mkv"]
    assert "1 file moved" in page and {r.file.path.name for r in review.store.review_rows()} == {"b.mkv", "c.mkv"}
    assert [e["action"] for e in review.store.history()] == ["moved", "approved"]


def test_two_files_with_one_new_name_both_stay(review):
    review.add("a.mkv")
    review.add("b.mkv")
    checked = review.check()
    assert "Only one can have that name." in checked.html
    review.approve(checked)
    assert review.in_finished() == [] and review.store.moves() == []


def test_name_already_in_finished_is_shown_before_moving(review):
    old = moved(review, review.add("a.mkv"))
    row = review.store.review_rows()[0]
    checked = review.check(tick={row.id})
    assert "already taken" in checked.html and "Already in your library" in checked.html and "0 KB" in checked.html
    assert 'name="replace"' in checked.html
    page = review.approve(checked).html
    assert old.read_bytes() == b"finished earlier" and "None of these files can move" in page


def test_file_from_input_cannot_take_a_name_that_is_being_swapped(review):
    review.add("a.mkv")
    wanted = review.finished / FOLDER / "Atlantic Lighthouses - S04E01 - Title 1.mkv"
    fix = NameFix(0, wanted, wanted.with_name("other.mkv"), wanted.with_name("x.mediasleuth-temp"),
                  wanted, 1, 1, (), "match", True)
    review.store.add_fixes([FixSet(0, 0, wanted.parents[1], "", "Show", 7, (fix,))])
    checked = review.check()  # the name is free for a moment, but it is spoken for
    assert "unfinished change on the Fix names page" in checked.html
    review.approve(checked)
    assert review.store.moves() == []


def test_replace_box_is_unticked_and_only_for_taken_names(review):
    taken, free = review.add("a.mkv"), review.add("b.mkv", E2)
    moved(review, taken)
    page = review.check(tick={taken}).html
    [box] = re.findall(r'<input[^>]*name="replace"[^>]*>', page)
    assert f'value="{taken}"' in box and "checked" not in box


def test_replace_moves_only_the_ticked_file(review):
    first, second = review.add("a.mkv"), review.add("b.mkv", E2)
    old = moved(review, first)
    other = old.with_name("Atlantic Lighthouses - S04E02 - Title 2.mkv")
    other.write_bytes(b"another earlier one")
    review.approve(review.check(tick={first, second}), replace=[str(first)])
    assert old.read_bytes() == b"a.mkv" * 100 and other.read_bytes() == b"another earlier one"
    [kept] = (review.finished / ".mediasleuth-replaced").iterdir()
    assert kept.read_bytes() == b"finished earlier"
    assert "replacing the file there" in str(review.store.history())


def test_replace_is_refused_if_the_old_file_changed_meanwhile(review):
    id = review.add("a.mkv")
    old = moved(review, id)
    checked = review.check(tick={id})
    old.write_bytes(b"a newer video")
    assert "Something changed" in review.approve(checked, replace=[str(id)]).html
    assert old.read_bytes() == b"a newer video" and len(review.store.moves()) == 1


def test_two_files_cannot_both_replace_one(review):
    ids = {review.add("a.mkv"), review.add("b.mkv")}
    old = moved(review, min(ids))
    checked = review.check(tick=ids)
    assert 'name="replace"' not in checked.html
    review.approve(checked, replace=[str(id) for id in ids])
    assert old.read_bytes() == b"finished earlier"


def test_warns_when_another_show_uses_the_folder(review):
    review.add("a.mkv", E2)
    moved(review, 1, tmdb_id=99)
    assert "already holds a different show" in review.check().html


def test_approving_marks_the_input_folder(review):
    review.add("a.mkv")
    checked = review.check()
    assert not (review.input / MARKER).exists()
    review.approve(checked)
    [move] = review.store.moves()
    assert move.input_marker == (review.input / MARKER).read_text().strip()
    review.add("b.mkv", E2)
    assert MARKER not in review.page("/") + review.page()


def test_protected_input_gets_no_marker(review):
    review.add("a.mkv")
    (review.site.data / "protected-folders.txt").write_text(f"{review.input}\n")
    review.approve(review.check(), file=[str(row.id) for row in review.store.review_rows()])
    assert review.store.moves() == [] and not (review.input / MARKER).exists()


def test_input_that_cannot_be_written_to_moves_nothing(review):
    review.add("a.mkv")
    checked = review.check()
    review.input.chmod(0o500)
    try:
        answer = review.approve(checked)
    finally:
        review.input.chmod(0o700)
    assert answer.status_code == 409 and "can’t save files in the Input folder" in answer.html
    assert review.store.moves() == []


def test_changed_match_is_not_moved(review):
    id = review.add("a.mkv")
    checked = review.check()
    review.add("a.mkv", E2, content=b"a.mkv" * 100)
    row = review.store.review_rows()[0]
    review.store.set_ticked({row.id: True})
    page = review.approve(checked).html
    assert "Something changed" in page and "S04E02" in page and review.in_finished() == [] and row.id == id


def test_tick_on_an_old_page_does_not_approve_a_newer_match(review):
    review.add("a.mkv", kind="likely")
    old_page = review.form(tick={1})
    review.add("a.mkv", E2, "likely", content=b"a.mkv" * 100)
    assert "The match for an included file has changed." in review.send("/review/check", old_page).html
    assert review.ticked() == set()


def test_submitting_twice_moves_once(review):
    review.add("a.mkv")
    checked = review.check()
    review.approve(checked)
    assert review.approve(checked).url.path == "/moves"
    assert len(review.store.moves()) == 1 and len(review.in_finished()) == 1


def test_protected_input_cannot_be_approved(review):
    review.add("a.mkv")
    checked = review.check()
    (review.site.data / "protected-folders.txt").write_text(f"{review.input}\n")
    assert "protected folder" in review.check().html
    review.approve(checked)
    assert (review.input / DISC / "a.mkv").exists() and review.in_finished() == []


def test_approve_from_another_site_is_refused(review):
    review.add("a.mkv")
    data = review.form(review.check().text, action="/review/approve")
    for path in ("/review/approve", "/review/again", "/moves/continue", "/review/1/pick"):
        assert review.site.post(path, data=data, headers={"Origin": "https://evil.example"}
                                ).status_code == 403
    assert review.in_finished() == [] and review.store.moves() == []


def test_names_are_escaped(review):
    review.add("<b>x<b>.mkv", Episode(4, 1, "<i>T</i>", "", None))
    for html in (review.site.get("/review").text, review.check().text):
        assert "<b>x" not in html and "<i>T" not in html and "&lt;b&gt;x" in html


def test_no_finished_folder(review):
    review.add("a.mkv")
    shutil.rmtree(review.finished)
    page = review.check()
    assert page.status_code == 409 and "Can’t reach the Finished folder" in page.html
    assert not review.finished.exists()


def test_tmdb_problem_is_explained(review):
    review.add("a.mkv", tmdb_id=7589)
    review.site.post("/settings", data={"section": "forget"})
    assert "Enter your TMDB key" in review.check().html


def test_moves_page_offers_to_continue(review):
    review.add("a.mkv")
    checked = review.check()
    away = review.site.data / "away"
    review.site.app.state.moves._move = lambda *a, **k: (_ for _ in ()).throw(
        __import__("mediasleuth.mover").mover.MovesPaused("The drive went"))
    page = review.approve(checked).html
    page = review.page("/moves")
    assert "The drive went" in page and "Continue moving 1 file" in page and not away.exists()
    assert "a.mkv" not in review.page("/review")
    review.send("/moves/cancel", {})
    assert "a.mkv" in review.page("/review")


# --- choosing an episode

def choose(review, id, **fields):
    data = review.form(review.site.get(f"/review?open={id}").text)
    data.pop("episode", None), data.pop("typed", None), data.pop("next", None)
    return review.send(f"/review/{id}/pick", data, **fields)


def test_opening_a_row_keeps_the_ticks(review):
    strong, likely = review.add("a.mkv"), review.add("b.mkv", E2, "likely")
    page = review.send("/review/open", review.form(tick={likely}, untick={strong}), open=likely)
    assert page.url.path == "/review" and "Is this S04E02 Title 2?" in page.html
    assert review.ticked() == {likely}
    assert talk(1).splitlines()[2] in page.html and f"/review/{likely}/frame/4.jpg" in page.html
    offered = re.findall(r'name="episode" value="(\w+)"', page.html)
    assert offered == ["S04E02", "S04E03", "S04E01", "typed", "unknown"]  # best guess first, what another file has last


def test_pick_one_episode(review):
    id = review.add("a.mkv", kind="unsure")
    page = choose(review, id, episode="S04E03").html
    assert "Your choice" in page and "S04E03 Title 3" in page and review.ticked() == {id}
    review.approve(review.check())
    assert review.in_finished() == [f"{FOLDER}/Atlantic Lighthouses - S04E03 - Title 3.mkv"]
    assert review.store.moves()[0].chosen_by == "you"


def test_pick_two_neighbouring_episodes(review):
    id = review.add("a.mkv", kind="unsure")
    choose(review, id, episode="S04E02", next="1")
    assert "S04E02-E03 - Title 2 + Title 3.mkv" in review.check().html
    assert "no next episode" in choose(review, id, episode="S04E03", next="1").html


def test_parts_of_an_episode_move_beside_each_other(review):
    for part in (1, 2):
        choose(review, review.add(f"{part}.mkv", kind="unsure"), episode="S04E02", split="1", part=str(part))
    assert ", part 1" in review.page("/review")
    checked = review.check()
    assert "same name" not in checked.html
    review.approve(checked)
    assert review.in_finished() == [f"{FOLDER}/Atlantic Lighthouses - S04E02 - pt{n}.mkv" for n in (1, 2)]


def test_typed_name(review):
    id = review.add("a.mkv", None, "unsure")
    choose(review, id, typed=" Bloopers.mkv ")
    review.approve(review.check())
    assert review.in_finished() == ["TV Shows/Atlantic Lighthouses/Featurettes/Bloopers.mkv"]


@pytest.mark.parametrize("fields, says", [
    ({}, "Choose an episode, or type"), ({"episode": "typed"}, "or type a name"),
    ({"episode": "S04E01", "typed": "x"}, "not both"), ({"typed": "???"}, "at least one letter"),
    ({"episode": "S03E01"}, "isn’t in the seasons"), ({"episode": "../x"}, "isn’t in the seasons")])
def test_bad_choices_are_explained(review, fields, says):
    id = review.add("a.mkv")
    response = choose(review, id, **fields)
    assert response.status_code == 400 and says in response.html
    assert review.store.review_rows()[0].pick is None


def test_approved_episodes_are_labelled(review):
    id = review.add("a.mkv", E2)
    moved(review, id)
    page = review.page(f"/review?open={id}")
    assert "You already have this one" in page.split('value="S04E01"')[1].split("</label>")[0]


def test_clear_brings_the_match_back(review):
    id = review.add("a.mkv", kind="likely")
    choose(review, id, episode="S04E03")
    page = review.send(f"/review/{id}/clear", review.form()).html
    assert "Your choice" not in page and "Title 1" in page and review.ticked() == set()


def test_pick_is_logged_as_the_users(review):
    choose(review, review.add("a.mkv"), episode="S04E03")
    [event] = review.store.history()
    assert (event["action"], event["detail"]) == ("chosen", "You chose S04E03")


def test_show_page_for_a_moved_file_is_plain(review):
    id = review.add("a.mkv")
    review.approve(review.check())
    assert review.site.get(f"/review/{id}/frame/1.jpg").status_code == 404
    assert review.site.post(f"/review/{id}/pick", data={"episode": "S04E01"}).status_code == 404


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    path = tmp_path_factory.mktemp("video") / "v.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=1280x720:d=3:r=5",
                    str(path)], check=True)
    return path.read_bytes()


def test_frames(review, video):
    good, bad = review.add("a.mkv", content=video), review.add("b.mkv", E2)
    with review.store._transaction() as db:
        db.execute("UPDATE review SET result = replace(result, '1800.0', '3.0')")
    picture = review.site.get(f"/review/{good}/frame/2.jpg")
    assert picture.headers["content-type"] == "image/jpeg" and picture.content[:2] == b"\xff\xd8"
    assert "img-src 'self'" in picture.headers["content-security-policy"]
    for path in (f"{bad}/frame/1", f"{good}/frame/0", f"{good}/frame/5", "999/frame/1"):
        assert review.site.get(f"/review/{path}.jpg").status_code == 404


# --- running chosen files again

def rerun(review, id, **extra):
    response = review.send("/review/rerun", review.form(), only=id, **extra)
    if review.site.runner._thread:
        review.site.finish()
    return response


def test_rerun_covers_only_that_file(review):
    chosen, other = review.add("a.mkv", E3, "unsure"), review.add("b.mkv", E2, "likely")
    before = {row.id: row for row in review.store.review_rows()}
    rerun(review, chosen, anyway="1")
    after = {row.id: row for row in review.store.review_rows()}
    assert after[chosen].batch_id != before[chosen].batch_id and after[other] == before[other]
    assert after[chosen].result.episode.code == "S04E01"  # what its dialogue says
    batch = review.store.latest_batch_id()
    assert "Matching 1 chosen files again" in "\n".join(review.store.read_log(batch))


def test_rerun_uses_the_seasons_strong_files(review):
    chosen, strong = review.add("a.mkv", E3, "unsure"), review.add("b.mkv", E1)
    before = {row.id: row for row in review.store.review_rows()}
    rerun(review, chosen, anyway="1")
    after = {row.id: row for row in review.store.review_rows()}
    assert not after[chosen].result.strong  # b.mkv says the same thing, so neither is sure
    assert before[strong].result.strong and not after[strong].result.strong
    assert review.ticked() == set()
    assert "Same episode as" in after[strong].result.reason


def test_rerun_leaves_other_strong_files_alone(review):
    chosen, strong = review.add("a.mkv", E3, "unsure"), review.add("b.mkv", E2)
    row = next(r for r in review.store.review_rows() if r.id == strong)
    review.store.save_clues(row.file, FileClues(1800.0, talk(2), None, (), None))
    review.store.save_reference(7589, "S04E02", talk(2), "saved")
    rerun(review, chosen, anyway="1")
    assert next(r for r in review.store.review_rows() if r.id == strong).result == row.result


def test_rerun_says_when_nothing_changed(review):
    id = review.add("a.mkv", kind="unsure")
    page = rerun(review, id).html
    assert "Nothing has changed" in page and review.store.latest_batch_id() is None
    review.store.set_choice(DISC, {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [3, 4]})
    assert "Nothing has changed" not in rerun(review, id).html
    assert review.store.latest_batch_id() is not None


def test_rerun_leaves_the_users_choice_alone(review):
    id = review.add("a.mkv")
    choose(review, id, episode="S04E03")
    assert "Your own choices are final" in rerun(review, id).html


# --- small parts

def test_dialogue_lines_leave_out_numbers_and_times():
    srt = "1\n00:00:01,000 --> 00:00:02,000\n<i>Hello</i> there\n\n2\n00:00:03,000 --> 00:00:04,000\n42 men\n"
    assert dialogue_lines(srt) == ["Hello there", "42 men"]
    assert len(dialogue_lines(srt * 100)) == 40


def test_size_text():
    assert [size_text(n) for n in (5000, 5 * 1024**2, 3 * 1024**3 // 2)] == ["5 KB", "5 MB", "1.50 GB"]


# --- details of the page

def first_button(html, action="/review/check"):
    form = next(f for f in html.split("<form")[1:] if f'action="{action}"' in f)
    return re.search(r"<button[^>]*>", form)[0]


def test_enter_key_uses_the_typed_name_or_only_opens_the_check_page(review):
    id = review.add("a.mkv")
    assert "formaction" not in first_button(review.page(f"/review?open={id}"), f"/review/{id}/pick")
    choose(review, id, episode="S04E03")
    assert "formaction" not in first_button(review.page())


def test_unticked_unsure_file_has_no_new_name(review):
    review.add("a.mkv")
    review.add("odd.mkv", E2, "unsure")
    page = review.check().html
    assert "odd.mkv" not in page and "S04E02" not in page


def test_problem_with_finished_links_to_settings(review):
    review.add("a.mkv")
    shutil.rmtree(review.finished)
    assert '<a href="/settings">Settings</a>' in review.check().html.split("<main")[1]


def test_frame_of_a_missing_file_is_a_plain_404(review):
    id = review.add("a.mkv")
    (review.input / DISC / "a.mkv").unlink()
    assert review.site.get(f"/review/{id}/frame/1.jpg").status_code == 404


def test_name_promised_to_a_waiting_file_is_explained(review):
    id = review.add("a.mkv")
    earlier = review.finished / FOLDER / "Atlantic Lighthouses - S04E01 - Title 1.mkv"
    review.store.add_moves([Move(0, 99, review.input / "x" / "x.mkv", earlier, 1, 1, 7589, (), None, "you")])
    checked = review.check(tick={id})
    assert "still waiting to get this name" in checked.html and "ready to move" not in checked.html


def test_continue_while_matching_says_why_not(review):
    review.add("a.mkv")
    checked = review.check()
    with review.site.app.state.moves._busy:
        page = review.send("/review/approve", review.form(checked.text, action="/review/approve"))
        assert "busy with something else" in page.html and "Continue moving 1 file" in page.html
        assert "busy with something else" in review.send("/moves/continue", {}).html
        assert "busy with something else" in review.send("/moves/cancel", {}).html
    assert review.store.moves()[0].status == "waiting"


def test_locked_original_offers_finish_and_keep_both(review):
    id = review.add("a.mkv")
    moved(review, id)
    review.store.update_move(1, status="copied", reason="It may be locked")
    page = review.page("/moves")
    assert "/moves/1/finish" in page and "/moves/1/keep-both" in page


def test_input_that_is_away_is_not_called_empty(review):
    review.add("a.mkv")
    away = review.site.data / "Input"
    away.rename(away.with_name("away"))
    page = review.site.get("/review").text
    assert "open the Input folder" in page and "Nothing to review" not in page
    away.mkdir()
    assert "Nothing to review" in review.site.get("/review").text


OTHER = {"tmdb_id": 99, "show": "Other Show", "seasons": [1]}


def test_buttons_work_with_hundreds_of_files(review):
    for n in range(400):
        review.add(f"f{n}.mkv", Episode(4, n + 1, "T", "", None))
    form = review.form()
    assert len(form["tick"]) == 400
    assert "Too many" not in review.send("/review/open", form, open=1).html
    checked = review.send("/review/check", form)
    assert checked.status_code == 200 and "Rename and move 400 files" in checked.html


@pytest.mark.parametrize("choice", [OTHER, {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [3]}])
def test_match_for_another_show_or_season_is_out_of_date(review, choice):
    id = review.add("a.mkv")
    old_page = review.form(tick=[id])
    review.store.set_choice(DISC, choice)
    assert review.ticked() == set() and "You changed its show or season" in review.page()
    assert "ready to move" not in review.send("/review/check", old_page).html
    review.send("/review/approve", {"file": id})
    assert review.store.moves() == []


def test_same_show_and_season_chosen_by_hand_keeps_the_match(review):
    id = review.add("a.mkv")
    review.store.set_choice(DISC, {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4]})
    assert review.ticked() == {id}


def test_own_choice_goes_with_the_show_but_not_with_its_seasons(review):
    id = review.add("a.mkv")
    review.store.set_pick(id, Pick((E2,)))
    address = f"/group/{DISC}"
    review.site.post(address, data={"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [3, 4]})
    assert review.store.review_rows()[0].pick and review.ticked() == {id}
    review.site.post(address, data={"tmdb_id": 99, "show": "Other Show", "seasons": [1]})
    assert review.store.review_rows()[0].pick is None and review.ticked() == set()


def test_no_file_is_asked_about_while_the_drive_is_away(review, monkeypatch):
    review.add("a.mkv")
    review.input.rename(review.input.with_name("Away"))
    asked = []
    monkeypatch.setattr("mediasleuth.review.current", lambda row: asked.append(row))
    assert "a.mkv" in review.page() and asked == []
