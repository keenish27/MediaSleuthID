"""Home: what is happening, the next step, and a card for each show and each movie."""

import hashlib
import re
import time
from pathlib import Path

import pytest

from helpers import words
from mediasleuth import looks
from mediasleuth.home import Ask, State, contents, length_text, opening, when
from mediasleuth.models import Move
from mediasleuth.names_waiting import NamesWaiting
from mediasleuth.opensubs import LOGIN_NEEDED
from test_movie_pages import review as films  # noqa: F401
from test_movie_pages import text
from test_review import DISC, E1, E2, E3, Review, moved, review, site  # noqa: F401  (fixtures)
from test_web import plain

QUIET = {"input_dir": "/in", "has_tmdb": True}
SEASON = Ask("Copper", "season", "Copper_D1", 4)
STATES = [  # in the order that counts
    ({"matching": (3, 9), "batch": 7}, "Matching files"),
    ({"moving": (3, 7)}, "Moving files"),
    ({"renaming": True}, "Renaming files"),
    ({"away": True}, "Can’t open the Input folder"),
    ({"open_moves": 4}, "4 approved files haven’t moved yet"),
    ({"open_fixes": True}, "Some files are only partly renamed"),
    ({"finished_away": True}, "Can’t open the Finished folder"),
    ({"has_tmdb": False}, "Add your TMDB key"),
    ({"new": 9, "last": "interrupted"}, "Matching was interrupted"),
    ({"new": 9, "last": "failed"}, "Matching stopped because of a problem"),
    ({"new": 9}, "9 new files"),
    ({"sure": 5, "unsure": 4}, "9 files are ready to review"),
    ({"asks": (SEASON,)}, "The app needs an answer from you"),
    ({"names_waiting": NamesWaiting("/s", "Foxtail", 4, 2, 0)}, "4 names to fix"),
    ({}, "No new files")]


@pytest.mark.parametrize("facts, title", STATES)
def test_opening(facts, title):
    assert opening(State(**QUIET | facts))[0].title == title


@pytest.mark.parametrize("first, second", [(a, b) for n, a in enumerate(STATES) for b in STATES[n + 1:]
                                           if not set(a[0]) & set(b[0])])
def test_first_state_that_applies_wins(first, second):
    both = first[1] == "9 new files" and "asks" in second[0]  # the title counts all of them
    assert opening(State(**QUIET | second[0] | first[0]))[0].title == ("13 new files" if both else first[1])


def test_the_other_states_become_lines_under_also_needs_you():
    shown, lines = opening(State(**QUIET, open_moves=1, open_fixes=True, finished_away=True, waiting=2, sure=1,
                                 speech="The speech model isn't installed", unreadable=("Locked",)))
    assert shown.title == "1 approved file hasn’t moved yet"
    said = [line.text for line in lines]
    assert [text.split(" ")[0] for text in said] == ["Some", "The", "2", "The", "These"]
    assert lines[0].action.to == "/fix" and "Locked" in said[-1]


@pytest.mark.parametrize("facts, sentence", [
    ({"sure": 5, "unsure": 4}, "The app is sure about 5. The other 4 need your answer."),
    ({"sure": 5, "unsure": 1}, "The app is sure about 5. The other one needs your answer."),
    ({"sure": 9}, "The app is sure about all 9."),
    ({"sure": 1}, "The app is sure about it."),
    ({"unsure": 9}, "The app isn’t sure about any of them, so all 9 need your answer."),
    ({"unsure": 1}, "The app isn’t sure about it, so it needs your answer."),
    ({"sure": 5, "chosen": 2, "unsure": 2}, "The app is sure about 5, and you’ve chosen 2. The other 2 need your answer."),
    ({"chosen": 2}, "You’ve chosen all 2.")])
def test_review_sentence(facts, sentence):
    assert opening(State(**QUIET | facts))[0].note == sentence


def buttons(**facts):
    shown = opening(State(**QUIET, **facts))[0]
    return [action.label for action in (shown.main, *shown.others) if action]


def test_the_strip_says_what_its_button_does():
    assert buttons(new=4) == ["Match all 4"] and buttons(new=1) == ["Match 1 file"]
    assert buttons(sure=9) == ["Review all 9", "Match all again"]
    assert buttons(sure=1) == ["Review 1 file", "Match again"]
    assert buttons(new=4, sure=1) == ["Match all 4", "Review 1 file"]  # matching comes first
    assert buttons(matching=(2, 4), batch=1) == ["See details"]


def test_the_strip_says_which_answer_is_missing():
    shown = opening(State(**QUIET, new=5, asks=(Ask("ABBOTS", "show", "ABBOTS", 2),)))[0]
    assert shown.title == "7 new files" and shown.now == "5 files can be matched now"
    assert shown.note == "2 more need an answer on their card. Matching moves nothing."


def test_the_strip_says_what_is_done():
    shown = opening(State(**QUIET, batch=1, matching=(2, 7), doing="Reading D1/a.mkv"))[0]
    assert (shown.now, shown.note, shown.progress) == (
        "Reading subtitles", "Reading the length and subtitles of a.mkv.", None)


def test_tmdb_that_is_down_is_not_called_a_missing_season():
    shown, _ = opening(State(**QUIET, problem="TMDB isn't responding. Try again later."))
    assert shown.title == "These files can’t be matched yet" and "isn't responding" in shown.text


@pytest.mark.parametrize("seconds, said", [
    (8220, "2 h 17 min"), (7200, "2 h"), (1320, "22 min"), (3590, "1 h"), (29, "Under a minute"), (None, "")])
def test_length_text(seconds, said):
    assert length_text(seconds) == said


def test_when_says_today_and_yesterday():
    now = time.mktime((2026, 12, 25, 16, 29, 0, 0, 0, -1))
    said = [when(now - days * 86400, now) for days in (0, 1, 3, 400)]
    assert said == ["Today, 4:29 PM", "Yesterday, 4:29 PM", "Dec 22, 4:29 PM", "Nov 20, 2025, 4:29 PM"]


def went(place, code="", folder="/f"):
    from pathlib import Path
    return Move(0, 1, Path("/in/x.mkv"), Path(folder, place), 1, 1, 7, (code,) if code else (), None, "you")


ABBOTS = went("Movies/Abbots (1986)/Abbots (1986).mkv", "movie-679")
SHOW = [went(f"TV Shows/Alpha/Season 01/Alpha - S01E0{n} - T.mkv", f"S01E0{n}") for n in range(1, 6)]


@pytest.mark.parametrize("moves, said", [
    ([ABBOTS], "1 movie: Abbots (1986)"),
    ([went("Movies/Abbots (1986).mkv", "movie-679")], "1 movie: Abbots (1986)"),
    ([ABBOTS, SHOW[4]], "1 movie: Abbots (1986) · 1 episode: Alpha S01E05"),
    (SHOW, "5 episodes of Alpha, Season 1"),
    ([*SHOW, went("TV Shows/Alpha/Season 02/Alpha - S02E01 - T.mkv", "S02E01"), ABBOTS,
      went("Movies/Moth (1995).mkv", "movie-949")], "2 movies · 6 episodes of Alpha"),
    ([went(f"Movies/Moth (1995)/Moth (1995) - pt{n}.mkv", f"movie-949-pt{n}") for n in (1, 2)],
     "1 movie: Moth (1995)"),
    ([SHOW[0], went("TV Shows/Beta/Season 01/Beta - S01E01 - T.mkv", "S01E01")], "2 episodes of 2 shows"),
    ([went("Movies/Moth (1995)/Featurettes/Trailer.mkv")], "1 extra: Trailer")])
def test_contents(moves, said):
    assert contents(moves) == said


# --- the page

def cards(page):
    """Each card's title and its words."""
    found = plain(page).partition('class="jobs"')[2].partition('class="side"')[0].partition('class="alone"')[0]
    found = found.split('<li class="job')[1:]
    return {words(re.search(r"<h3[^>]*>(.*?)</h3>", card)[1]): words(card.partition(">")[2]) for card in found}


def test_match_button_of_a_show_matches_only_its_files(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    page = site.get("/").text
    assert list(cards(page)) == ["Atlantic Lighthouses, Season 3", "Atlantic Lighthouses, Season 4"]
    answer = site.post("/go", data={"folder": [DISC]}, follow_redirects=False)
    assert answer.headers["location"] == "/"  # progress shows on Home
    site.finish()
    assert [row.file.folder for row in site.store.review_rows()] == [DISC]


def test_match_button_with_an_unknown_folder_matches_nothing(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv")
    for data in ({"folder": ["nothing"]}, {"file": ["nothing.mkv"]}):
        answer = site.post("/go", data=data, follow_redirects=False)
        assert answer.headers["location"] == "/" and site.store.latest_batch_id() is None


def test_match_all_leaves_out_what_is_on_review(review):  # noqa: F811
    review.site.enter_keys()
    review.add("a.mkv", E1, "strong")
    (review.input / DISC / "d.mkv").write_bytes(b"new")
    assert 'name="new" value="1"' in review.page("/")
    review.site.post("/go", data={"new": "1"})
    review.site.finish()
    assert review.site.runner.only == {str(review.input / DISC / "d.mkv")}


def test_card_with_new_and_matched_files_offers_both(review):  # noqa: F811
    for name, episode, kind in (("a.mkv", E1, "strong"), ("b.mkv", E2, "likely"), ("c.mkv", E3, "unsure")):
        review.add(name, episode, kind)
    page = review.page("/")
    [card] = cards(page).values()
    assert all(f"1 {kind}" in card for kind in ("Strong", "Likely", "Unsure")) and "Review 3" in card
    assert "Match again" in card and 'href="/review#show-1"' in page and 'id="show-1"' in review.page()
    (review.input / DISC / "d.mkv").write_bytes(b"new")
    [card] = cards(review.page("/")).values()
    assert "3 ready to review, 1 still to match" in card
    assert card.index("Match") < card.index("Review 3") and "Match again" not in card


def test_each_movie_has_its_own_card(site):  # noqa: F811
    site.enter_keys()
    site.use_input("Films/Moth/a.mkv", "Films/Abbot (1979).mkv", "Films/Glasshouse CD1.mkv", "Films/Glasshouse CD2.mkv",
                   f"{DISC}/a.mkv")
    site.store.set_choice("Films", {"kind": "movie"})
    found = cards(site.get("/").text)
    assert set(found) == {"Atlantic Lighthouses, Season 4", "Abbot (1979)", "Glasshouse", "Moth"}
    assert "2 files" in found["Glasshouse"] and "Movie. Not matched yet." in found["Moth"]


def test_match_button_of_a_movie_matches_only_that_movie(site):  # noqa: F811
    site.enter_keys()
    site.use_input("Moth.mkv", "Abbot.mkv")
    site.store.set_choice("", {"kind": "movie"})
    page = site.get("/").text
    assert 'name="file" value="Moth.mkv"' in page
    site.post("/go", data={"file": ["Moth.mkv"]})
    site.finish()
    assert [row.file.path.name for row in site.store.review_rows()] == ["Moth.mkv"]


def test_loose_files_can_be_marked_as_movies_from_home(site):  # noqa: F811
    site.use_input("Moth.mkv")
    page = site.get("/").text
    assert "1 file isn’t in a folder" in page and 'action="/group/"' in page and "Is this a movie?" in page
    site.post("/group/", data={"kind": "movie"})
    assert list(cards(site.get("/").text)) == ["Moth"]


def test_a_folder_the_app_cannot_place_asks_movie_or_show(site):  # noqa: F811
    site.internet.no_show = True
    site.enter_keys()
    site.use_input("ABBOTS/a.mkv", "ABBOTS/b.mkv")
    page = plain(site.get("/").text)
    card = cards(page)["ABBOTS"]
    assert "Is this a movie or a show?" in card and "No show on TMDB is called ABBOTS." in card
    assert 'aria-label="Movie: ABBOTS"' in page and 'href="/group/ABBOTS#show"' in page


def test_a_movie_of_that_name_is_suggested(films):  # noqa: F811
    films.site.internet.no_show = True
    films.site.enter_keys()
    films.site.use_input("MOTH/a.mkv", "THE_VIOLET_REVOLUTIONS_DISC/a.mkv")
    found = cards(films.page("/"))
    assert "No show has this name, but there is a movie: Moth (1995)." in found["MOTH"]
    assert "there is a movie" not in found["THE_VIOLET_REVOLUTIONS_DISC"]


def test_a_folder_without_a_season_asks_for_it(site):  # noqa: F811
    site.enter_keys()
    site.use_input("ATLANTIC_LIGHTHOUSES/a.mkv")
    card = cards(site.get("/").text)["Atlantic Lighthouses"]
    assert "Which season is this?" in card and "Choose season" in card and "It's a movie" in card


def test_after_movie_the_card_stays_and_says_so(site):  # noqa: F811
    site.internet.no_show = True
    site.enter_keys()
    site.use_input("AAA/a.mkv", "ABBOTS/a.mkv", f"{DISC}/a.mkv", "ZZZ/a.mkv")
    order = list(cards(site.get("/").text))
    answer = site.post("/group/ABBOTS", data={"kind": "movie"}, follow_redirects=False)
    assert answer.headers["location"] == "/?answered=ABBOTS#c-ABBOTS"
    page = site.get("/?answered=ABBOTS").text
    assert list(cards(page)) == order and 'id="c-ABBOTS"' in page
    card = cards(page)["ABBOTS"]
    assert "Movie. Not matched yet." in card and "Got it. Press Match to find out which movie it is." in card
    assert "Not a movie?" in card and "Got it" not in cards(site.get("/").text)["ABBOTS"]
    site.post("/group/ABBOTS", data={"kind": "none"})
    assert "Is this a movie or a show?" in cards(site.get("/").text)["ABBOTS"]


def test_a_card_lists_its_files_with_length_and_size(review):  # noqa: F811
    id = review.add("a.mkv", E1)
    [card] = cards(review.page("/")).values()
    assert "a.mkv" in card and "KB" in card and f"/input/picture?file={DISC}/a.mkv" in plain(review.page("/"))


def test_lengths_are_read_once_and_kept(site):  # noqa: F811
    read = []
    site.app.state.lengths._read = lambda path: read.append(path.name) or 1320.0
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv")
    for _ in range(3):
        site.get("/")
        site.app.state.lengths.wait()
    assert read == ["a.mkv"] and "22 min" in site.get("/").text


@pytest.mark.parametrize("name", ["../app.db", "/etc/passwd", "", "D1/notes.txt", "D1/gone.mkv"])
def test_pictures_only_come_from_videos_in_input(site, name):  # noqa: F811
    site.use_input("D1/a.mkv")
    (site.data / "Input" / "D1" / "notes.txt").write_text("x")
    assert site.get("/input/picture", params={"file": name}).status_code == 404


def test_a_video_that_cannot_be_read_has_a_plain_picture(site):  # noqa: F811
    site.use_input("D1/a.mkv")
    answer = site.get("/input/picture", params={"file": "D1/a.mkv"})
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/svg+xml"
    assert answer.headers["cache-control"] == "no-store"  # it may be readable next time


def test_a_link_out_of_input_has_no_picture(site, tmp_path):  # noqa: F811
    (tmp_path / "secret.mkv").write_bytes(b"x")
    site.use_input("D1/a.mkv")
    (site.data / "Input" / "D1" / "b.mkv").symlink_to(tmp_path / "secret.mkv")
    assert site.get("/input/picture", params={"file": "D1/b.mkv"}).status_code == 404


def test_progress_shows_on_home_and_on_the_cards(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 2, f"Reading {DISC}/a.mkv")
    page = site.get("/").text
    found = cards(page)
    assert "Season 4: reading subtitles" in words(page) and 'http-equiv="refresh" content="5"' in page
    assert "Matching now" in found["Atlantic Lighthouses, Season 4"]
    assert "Waiting its turn." in found["Atlantic Lighthouses, Season 3"]
    assert 'action="/go"' not in page and 'http-equiv="refresh"' not in site.get("/?still=1").text


@pytest.mark.parametrize("label, says", [
    ("Looking up {}", "Looking it up on TMDB."), ("Reading {}", "Reading its length and subtitles."),
    ("Reading on-screen text in {}", "Reading the text on screen."),
    ("Listening to {}", "Listening to what is said."),
    ("Comparing movies", "Comparing movies."), ("Checking for files still being copied", "Checking for files still being copied.")])
def test_one_file_says_what_is_done_with_it(site, label, says):  # noqa: F811
    """A bar for one file would be empty until the end, and look stuck."""
    site.enter_keys()
    site.use_input("NIGHT_MOVIE/title_t00.mkv", f"{DISC}/a.mkv")
    site.store.set_choice("NIGHT_MOVIE", {"kind": "movie"})
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 1, label.format("NIGHT_MOVIE/title_t00.mkv"))
    site.runner.only = {str(site.data / "Input" / "NIGHT_MOVIE" / "title_t00.mkv")}
    page = site.get("/").text
    title, card = next((name, text) for name, text in cards(page).items() if "Atlantic" not in name)
    assert f"Matching {title}" in words(re.search(r"<h1>.*?</h1>", page)[0])
    assert "Matching now" in card and says in card
    assert "<progress" not in page and "1 of 1" not in words(page)
    assert "stay in this list until you approve their new names" in words(page)
    details = site.get(f"/batch/{batch}?watching=1").text
    assert "<progress" not in details
    assert f"Matching {title}" in words(re.search(r"<h1>.*?</h1>", details)[0]) and says in words(details)
    assert "NIGHT_MOVIE" in details.partition('class="poster"')[2][:200] and "Atlantic" not in details


def test_details_show_everything_in_a_large_match(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 2, f"Reading {DISC}/a.mkv")
    page = words(site.get(f"/batch/{batch}?watching=1"))
    assert "Matching Atlantic Lighthouses, Season 4" in page and "Season 4: reading subtitles" in page
    for path in ("/", f"/batch/{batch}?watching=1"):  # the pages and their titles say the same
        shown = words(site.get(path))
        assert "Season 4: reading subtitles" in shown and "Matching · MediaSleuthID: Atlantic Lighthouses, Season 4" in shown and "0 of 2" not in shown
    assert "Atlantic Lighthouses, Season 3 Waiting its turn." in page and "Season 4 Matching now" in page


def test_details_say_which_show_has_its_names_checked(site):  # noqa: F811
    site.app.state.runner.names_in = Path("/somewhere/Night Show")
    batch = site.store.start_batch()
    assert "Matching Night Show" in words(site.get(f"/batch/{batch}?watching=1&names=1"))


@pytest.mark.parametrize("label, says", [
    ("Reading {}", "Reading the length and subtitles of b.mkv."),
    ("Reading on-screen text in {}", "Reading the text on screen in b.mkv."),
    ("Listening to {}", "Listening to what is said in b.mkv."),
    ("Doing something new to {}", f"Doing something new to {DISC}/b.mkv.")])
def test_a_card_with_more_files_says_which_one(site, label, says):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", f"{DISC}/b.mkv")
    site.store.set_progress(site.store.start_batch(), 1, 2, label.format(f"{DISC}/b.mkv"))
    page = site.get("/").text
    assert says in cards(page)["Atlantic Lighthouses, Season 4"]


def test_files_left_out_of_the_running_match_are_not_called_waiting(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    site.store.set_progress(site.store.start_batch(), 0, 1, f"Reading {DISC}/a.mkv")
    site.runner.only = {str(site.data / "Input" / DISC / "a.mkv")}
    assert "Not matched yet." in cards(site.get("/").text)["Atlantic Lighthouses, Season 3"]


def test_files_without_a_hint_are_explained(site):  # noqa: F811
    site.use_input("D1_t00.mkv")
    site.store.set_choice("", {"kind": "movie"})
    page = site.get("/").text
    assert "The name gives no hint" in page and "Names that help" in page


def test_solved_lately_leaves_out_what_was_undone(review):  # noqa: F811
    review.add("a.mkv")
    assert "Solved lately" not in review.page("/")
    review.approve(review.check())
    page = words(review.page("/"))
    assert "Solved lately" in page and "Moved 1 file" in page and "1 episode: Atlantic Lighthouses S04E01" in page
    assert "Today, " in page
    review.site.post("/history/undo", data={"move": [review.store.moves()[0].id]})
    review.site.app.state.moves.wait()
    assert "Solved lately" not in review.page("/")


def test_solved_lately_is_gone_after_clear_history(review):  # noqa: F811
    review.add("a.mkv")
    review.approve(review.check())
    review.site.post("/history/clear")
    assert "Solved lately" not in review.page("/")


def test_home_only_reads(site):  # noqa: F811
    def state():
        return {str(path): (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest()
                            if path.is_file() else "") for folder in ("Input", "Finished")
                for path in [site.data / folder, *(site.data / folder).rglob("*")]}
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "loose.mkv")
    before = state()
    site.get("/")
    assert state() == before


def test_odd_names_are_shown_as_text(site):  # noqa: F811
    site.enter_keys()
    odd = '"<b>bold<b>\' ' + "x" * 200
    site.use_input(f"{odd}/a.mkv")
    page = site.get("/").text
    assert "<b>bold" not in page and "&lt;b&gt;bold" in page


def test_drive_away_offers_the_saved_matches(review):  # noqa: F811
    review.add("a.mkv")
    review.input.rename(review.input.with_name("Away"))
    page = text(review.site.get("/"))
    assert "Can't open the Input folder" in page and "Try again" in page and 'href="/review"' in page
    assert 'class="jobs"' not in page


def test_files_that_need_an_answer_are_counted_on_top():
    loose = Ask("1 file", "loose", "", 1)
    shown = opening(State(**QUIET, new=1, asks=(loose,)))[0]
    assert (shown.title, shown.now) == ("2 new files", "1 file can be matched now")
    assert shown.note == "1 more needs an answer on its card. Matching moves nothing."
    only = opening(State(**QUIET, asks=(SEASON, SEASON)))[0]
    assert "2 folders need an answer from you" in only.now
    assert "2 cards need an answer from you" in opening(State(**QUIET, asks=(SEASON, loose)))[0].now


@pytest.mark.parametrize("answer", [{"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [3]}, {"kind": "movie"}])
def test_after_a_changed_answer_the_old_match_no_longer_counts(review, monkeypatch, answer):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    after = review.site.post(f"/group/{DISC}", data=answer, follow_redirects=False)
    page = review.page(after.headers["location"].split("#")[0])
    [card] = cards(page).values()
    assert "Strong" not in card and "Got it. Press Match" in card and "sure about" not in page
    started = []
    monkeypatch.setattr(review.site.app.state.runner, "start", lambda **how: started.append(how["only"]) or 1)
    review.site.post("/go", data={"new": "1"})
    assert [len(one) for one in started] == [2]


def test_drive_away_counts_each_file_once(review):  # noqa: F811
    for name, episode in (("a.mkv", E1), ("b.mkv", E2), ("c.mkv", E3)):
        review.add(name, episode)
    review.input.rename(review.input.with_name("Away"))
    assert re.findall(r"Review (?:all )?\d+", words(review.page("/"))) == ["Review all 3"]


# --- waiting for subtitles

def test_a_missing_login_is_not_called_a_limit():
    shown, lines = opening(State(**QUIET, waiting=2, keys="Your key needs a login."))
    assert shown.title == "2 files need subtitles" and shown.now == "They need your OpenSubtitles login"
    assert shown.main.to == "/settings/opensubtitles" and "limit" not in shown.text + shown.note
    assert not lines  # not said twice
    lines = opening(State(**QUIET, new=1, waiting=1, keys="Your key needs a login."))[1]
    assert [line.text for line in lines] == ["1 file needs subtitles. It needs your OpenSubtitles login."]


def test_a_refused_download_is_not_said_to_go_on():
    """The user said the key needs no login, and OpenSubtitles said it does."""
    shown, _ = opening(State(**QUIET, waiting=1, refused=True))
    assert shown.title == "1 file needs subtitles" and "stopped" in shown.text and "refused the download" in shown.now
    assert "anonymous downloads" in shown.note and shown.main.to == "/settings/opensubtitles"
    assert "Match again" in [action.label for action in shown.others]


def test_after_the_login_waiting_files_can_go_on():
    shown, _ = opening(State(**QUIET, waiting=2))
    assert shown.title == "2 files can go on now" and shown.main.label == "Match again"
    [line] = opening(State(**QUIET, new=1, waiting=1))[1]
    assert line.text == "1 file can go on now." and line.action.post and line.action.to == "/go"


def test_a_limit_is_named_only_when_there_was_one():
    shown, _ = opening(State(**QUIET, waiting=2, limit=True, resets="You can match again in 5 hours."))
    assert shown.title == "2 files need subtitles" and shown.now == "You can match again in 5 hours."
    assert shown.note == "The OpenSubtitles download limit was reached."
    shown, _ = opening(State(**QUIET, waiting=2, limit_over=True))
    assert shown.title == "2 files can go on now" and shown.now == "The OpenSubtitles limit has reset"
    [line] = opening(State(**QUIET, new=1, waiting=1, limit_over=True))[1]
    assert line.text == "1 file can go on now, because the OpenSubtitles limit has reset."


@pytest.mark.parametrize("stopped, hours, said", [
    ("The subtitle download limit has been reached.", 0, "You can match again in about 5 hours."),
    ("The subtitle download limit has been reached.", 30, "1 file can go on now"),
    (LOGIN_NEEDED, 0, "OpenSubtitles refused the download"),
    ("Your OpenSubtitles key needs a login.", 0, "1 file can go on now")])
def test_home_knows_why_files_wait(review, stopped, hours, said):  # noqa: F811
    for name in ("os_user", "os_password") if stopped == LOGIN_NEEDED else ():
        review.site.app.state.keys.forget(name)
    batch = review.store.start_batch()
    review.store.finish_batch(batch, "done")
    then = time.time() - hours * 3600
    review.store._write("UPDATE batches SET started_at = ?, finished_at = ? WHERE id = ?", then, then, batch)
    review.add("a.mkv", None, "waiting", stopped=stopped, resets_at="5 hours")
    review.store._write("UPDATE review SET batch_id = ?", batch)
    assert said in words(review.page("/"))


def test_waiting_files_are_not_counted_as_ready(review):  # noqa: F811
    for name, episode, kind in (("a.mkv", E1, "strong"), ("b.mkv", E2, "likely"), ("c.mkv", None, "waiting")):
        review.add(name, episode, kind)
    page = review.page("/")
    [card] = cards(page).values()
    assert "Review 2" in card and "1 Needs" in card and "Review all 2" in words(page)
    (review.input / DISC / "d.mkv").write_bytes(b"new")
    assert "2 ready to review, 1 needs subtitles, 1 still to match" in " ".join(cards(review.page("/")).values())


def test_refresh_is_offered_once(site):  # noqa: F811
    """In the bar when nothing is new, and beside the list otherwise."""
    site.enter_keys()
    site.use_input("holiday.mkv")
    assert site.get("/").text.count("Refresh</a>") == 1
    site.post("/group/", data={"kind": "alone"})
    page = site.get("/").text
    assert page.count("Refresh</a>") == 1 and "Add files, then press Refresh" in words(page)


# --- files that are left alone

def test_a_home_video_can_be_left_alone(site):  # noqa: F811
    site.enter_keys()
    site.use_input("holiday.mkv")
    page = site.get("/").text
    assert "Leave it alone" in cards(page)["1 file isn't in a folder"]
    site.post("/group/", data={"kind": "alone"})
    page = site.get("/").text
    assert "Is this a movie?" not in page and "No new files" in words(page)
    assert "1 file left alone" in words(page) and "holiday.mkv" in page and "Ask about it again" in page
    assert (site.data / "Input" / "holiday.mkv").exists()
    site.post("/group/", data={"kind": "ask"})
    assert "Is this a movie?" in site.get("/").text


def test_a_new_file_beside_one_left_alone_is_asked_about(site):  # noqa: F811
    site.enter_keys()
    site.use_input("holiday.mkv")
    site.post("/group/", data={"kind": "alone"})
    site.use_input("Moth.mkv")
    page = site.get("/").text
    card = cards(page)["1 file isn't in a folder"]
    assert "Moth.mkv" in card and "holiday.mkv" not in card
    site.post("/group/", data={"kind": "alone"})
    assert "2 files left alone" in words(site.get("/").text)


def test_a_folder_can_be_left_alone_and_is_not_matched(site):  # noqa: F811
    site.internet.no_show = True
    site.enter_keys()
    site.use_input("HOLIDAY/a.mkv", f"{DISC}/a.mkv")
    site.store.set_choice(DISC, {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4]})
    assert "Leave it alone" in cards(site.get("/").text)["HOLIDAY"]
    site.post("/group/HOLIDAY", data={"kind": "alone"})
    site.internet.no_show = False
    page = site.get("/").text
    assert "HOLIDAY" not in cards(page) and "Match 1 file" in words(page)
    site.post("/go")
    site.finish()
    assert [row.file.folder for row in site.store.review_rows()] == [DISC]
    assert site.get("/group/HOLIDAY").status_code == 200


# --- the order of the cards, and where to go from an empty page

def headings(page):
    return [words(found) for found in re.findall(r'<h3 class="jg"[^>]*>(.*?)</h3>', page)]


def test_cards_that_need_an_answer_come_first(review):  # noqa: F811
    review.add("a.mkv")
    review.site.use_input("ZZZ.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    page = review.page("/")
    assert headings(page) == ["Need an answer from you (1)", "Ready to match (1)", "Ready to review (1)"]
    assert list(cards(page)) == ["1 file isn't in a folder", "Atlantic Lighthouses, Season 3",
                                 "Atlantic Lighthouses, Season 4"]


def test_cards_keep_their_order_while_matching(review):  # noqa: F811
    review.add("a.mkv", folder="ATLANTIC_LIGHTHOUSES_S3D1", title="Atlantic Lighthouses, Season 3", seasons=[3])
    review.site.use_input(f"{DISC}/b.mkv")
    names = ["Atlantic Lighthouses, Season 3", "Atlantic Lighthouses, Season 4"]
    assert list(cards(review.page("/"))) == names[::-1]
    review.store.set_progress(review.store.start_batch(), 0, 1, "Reading x")
    page = review.page("/")
    assert headings(page) == [] and list(cards(page)) == names


def test_links_on_a_card_stand_in_one_row(review):  # noqa: F811
    review.add("Moth.mkv", None, "unsure", folder="MOTH", movie=True)
    page = review.page("/")
    assert '<div class="quiet">' in page and '<p class="quiet">' not in page


def test_an_empty_home_offers_another_folder():
    shown, _ = opening(State(**QUIET))
    assert ("Choose another folder", "/browse?use=input") in [(one.label, one.to) for one in shown.others]


def test_a_new_input_folder_says_what_stays_behind(site, tmp_path):  # noqa: F811
    site.use_input("D1/a.mkv", "D1/b.mkv")
    (new := site.data / "Other").mkdir()
    page = words(plain(site.post("/settings", data={"section": "folder", "folder": str(new)}).text))
    assert "Input folder saved. 2 files are still in the old folder" in page and "Choose it again to go on with them." in page
    page = words(site.post("/settings", data={"section": "folder", "folder": str(new)}).text)
    assert "still in the old folder" not in page


def test_a_step_that_names_no_file_still_says_which_show(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 2, 22, "Downloading subtitles for S04E03")
    site.runner.now = {str(site.data / "Input" / DISC / "a.mkv")}
    for path in ("/", f"/batch/{batch}?watching=1"):
        page = site.get(path).text
        assert "Matching Atlantic Lighthouses, Season 4" in words(page) and "Season 4: comparing, and getting subtitles if needed" in words(page)
        assert "Matching now Downloading subtitles for S04E03." in words(page) and "Season 3 Waiting its turn." in words(page)


def test_only_the_show_being_matched_is_marked(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 1, f"Reading {DISC}/a.mkv")
    for path in ("/", f"/batch/{batch}?watching=1"):
        marked = [card for card in site.get(path).text.split('<li class="job')[1:] if card.startswith(" j-show busy")]
        assert len(marked) == 1 and "Season 4" in marked[0] and "Matching now" in marked[0]
    site.store.finish_batch(batch, "done")
    assert "busy" not in re.sub(r"<script.*?</script>", "", site.get("/").text)


def test_everything_can_be_matched_again_from_home(review):  # noqa: F811
    review.add("a.mkv", E1, "strong")
    review.add("b.mkv", E2)
    page = review.page("/")
    form = re.search(r'<form method="post" action="/go">((?:(?!</form>).)*)Match all again</button>', page, re.S)
    assert form and 'type="hidden"' not in form[1]  # not only some folders, or only new files


def test_own_choices_alone_leave_nothing_to_match_again():
    assert buttons(chosen=3) == ["Review all 3"]
    assert buttons(chosen=3, sure=1, unsure=1)[1:] == ["Match all again"]


def test_the_strip_leads_to_the_card(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", "ATLANTIC_LIGHTHOUSES_S3D1/b.mkv")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 1, f"Listening to {DISC}/a.mkv")
    for path in ("/", f"/batch/{batch}?watching=1"):
        page = site.get(path).text
        assert re.search(r'<a class="about" href="#working">.*?Season.4.*?</a>: listening to what is said', page), path
        assert page.count('id="working"') == page.count('class="glass"') == 1 and " waits" in page
        assert words(page).count("This can take a few minutes.") == 1  # in the strip, not on the card too


def test_names_that_are_checked_have_no_card_to_lead_to(site):  # noqa: F811
    site.app.state.runner.names_in = Path("/somewhere/Night Show")
    batch = site.store.start_batch()
    site.store.set_progress(batch, 0, 2, "Reading a.mkv")
    page = site.get(f"/batch/{batch}?watching=1&names=1").text
    assert "#working" not in page and "Night Show: reading subtitles" in words(page)


def test_a_narrow_screen_says_what_is_being_done():
    css = looks.Path(looks.__file__).with_name("static").joinpath("app.css").read_text()
    assert not re.search(r"\.now1>span\{[^}]*display:none", css)
