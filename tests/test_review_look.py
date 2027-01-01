"""How Review sorts files into cards and rows, what it says, and answering for one file."""

import re
import shutil
from dataclasses import replace

import pytest

from helpers import words
from mediasleuth.models import Clue, Credit, FileClues, MatchResult, Movie, Pick, ScreenLine
from mediasleuth.movies import _MUCH_SHORTER
from mediasleuth.review import clue_lines
from test_fix_pages import fix  # noqa: F401  (fixtures)
from test_movie_pages import MOTH, VIOLET, pick, review  # noqa: F401
from test_review import DISC, E1, E2, E3, FOLDER, Review, choose, moved
from test_web import plain, site  # noqa: F401


def show(page):
    return plain(getattr(page, "html", page)).replace("’", "'")


def part(page, heading):
    """The section with this heading, up to the next one."""
    found = re.search(rf"<section[^>]*>(?:(?!</section>).)*?<h2[^>]*>{heading}\b.*?</section>", page, re.S)
    return found[0] if found else ""


def about(page, id):
    """One file's card, row or open panel."""
    return re.split(r'id="(?:file-\d+|bar)"', page.split(f'id="file-{id}"')[1])[0]


def with_clues(review, id, *clues, runner_up=None, **more):
    row = next(row for row in review.store.review_rows() if row.id == id)
    old = row.result
    review.store.save_review(0, row.group, [row.file], [MatchResult(
        old.file_key, old.episode, old.strong, 0.4, runner_up, 0.3 if runner_up else 0.0, old.reason, old.likely,
        clues, old.duration_s)])


# --- the list

def rows_of(page):
    return re.findall(r'<tr id="file-(\d+)"', page)


def test_every_file_is_a_row_in_one_table(review):  # noqa: F811
    ids = {kind: review.add(f"{kind}.mkv", episode, kind) for kind, episode in
           (("strong", E1), ("unsure", E3), ("likely", E2), ("waiting", None))}
    none = review.add("none.mkv", None, "unsure")
    page = review.page()
    assert page.count("<table") == 1
    assert rows_of(page) == [str(id) for id in (ids["likely"], ids["unsure"], none, ids["strong"], ids["waiting"])]
    text = words(about(page, none))
    assert "No guess yet" in text and "Choose episode" in text and "Not included, stays in Input" in text


def test_rows_keep_their_place_when_something_is_chosen_or_cleared(review):  # noqa: F811
    ids = [review.add("a.mkv"), review.add("b.mkv", E2, "likely"), review.add("c.mkv", E3, "unsure")]
    before = rows_of(review.page())
    review.send("/review/open", review.form(untick={ids[0]}), open=0)
    choose(review, ids[2], episode="S04E03")
    assert rows_of(review.page()) == before


def test_strip_says_what_to_do_and_leads_to_the_new_names(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2, "likely")
    strip = page_strip(review.page())
    assert "of 2 files included" in strip and "Nothing is renamed yet." in strip and "Next: see new names" in strip
    assert "Include at least one file" in strip


def page_strip(page):
    return words(page.split('id="bar"')[1].split("</form>")[0])


@pytest.mark.parametrize("kind", ["unsure", "waiting"])
def test_unsure_file_cannot_be_included(review, kind):  # noqa: F811
    id = review.add("a.mkv", E2, kind)
    page = review.page()
    assert 'name="tick"' not in page and "Choose episode" in about(page, id)
    assert "Best guess: S04E02" in words(about(page, id))


def test_possible_duplicate_is_not_included_and_says_why(review):  # noqa: F811
    id = review.add("a.mkv")
    moved(review, id)
    text = about(review.page(), id)
    assert "Possible duplicate" in text and 'name="tick"' in text and " checked" not in text


def test_the_reason_stands_beside_how_sure(review):  # noqa: F811
    id = review.add("a.mkv", kind="likely")
    with_clues(review, id, Clue("summary", "S04E01", "67% of the summary's words are spoken", False))
    assert "Likely 67% of the words in this episode's summary are spoken." in show(words(about(review.page(), id)))


def test_movies_use_the_same_table(review):  # noqa: F811
    id = review.add("m.mkv", VIOLET, "likely", folder="THE_VIOLET", movie=True)
    row = about(review.page(), id)
    assert "The Violet (1999)" in row and "movie-603" not in re.sub(r"<input[^>]*>", "", row) and 'name="tick"' in row
    odd = review.add("n.mkv", None, "unsure", folder="THE_VIOLET", movie=True)
    assert "Choose movie" in about(review.page(), odd)


def test_edit_match_opens_a_page_with_only_that_file(review):  # noqa: F811
    id, other = review.add("a.mkv", kind="likely"), review.add("b.mkv", E2)
    page = review.send("/review/open", review.form(), open=id)
    text = words(page)
    assert "Is this S04E01 Title 1?" in text and f"a.mkv, from {DISC}" in text and text.count("b.mkv") == 1  # as the one that has S04E02
    assert "Yes, it's S04E01 Title 1" in text and "No, it's another episode" in text and "It's something else" in text
    assert f'href="/review#file-{id}"' in page.html and "This doesn't rename the file yet." in text
    assert "Save match" in page_strip(page.html)


def test_two_episodes_in_one_video_are_explained(review):  # noqa: F811
    text = words(review.page(f"/review?open={review.add('a.mkv')}"))
    assert "This video has two episodes in it" in text and "Common with hour-long premieres and finales." in text
    assert "such as S04E01-E02" in text


def test_a_second_guess_is_offered_beside_the_first(review):  # noqa: F811
    id = review.add("a.mkv", E1, "unsure")
    with_clues(review, id, Clue("summary", "S04E02", "x", False), runner_up=E2)
    page = review.page(f"/review?open={id}")
    assert "It's S04E02 Title 2" in words(page) and "the other 1 episode" in words(page).lower()


def test_a_file_without_a_guess_opens_with_the_list(review):  # noqa: F811
    page = review.page(f"/review?open={review.add('a.mkv', None, 'unsure')}")
    assert "Which episode is this?" in words(page) and re.search(r'<details class="pick1 eps" open', page)


def test_the_choice_made_earlier_is_the_question(review):  # noqa: F811
    id = review.add("a.mkv")
    choose(review, id, episode="S04E03")
    page = review.page(f"/review?open={id}")
    assert "Is this S04E03 Title 3?" in words(page) and "Undo my choice" in page
    assert re.findall(r'name="episode" value="(\w+)" checked', page) == ["S04E03"]


def test_an_episode_folder_can_be_said_to_hold_movies(review):  # noqa: F811
    page = review.page(f"/review?open={review.add('a.mkv')}")
    assert f'href="/group/{DISC}"' in page.split("something else")[1]


def test_a_file_that_is_gone_leads_back_to_the_list(review):  # noqa: F811
    review.add("a.mkv")
    page = review.page("/review?open=999")
    assert "Review matches" in words(page) and "a.mkv" in page


def test_a_sent_tick_for_an_unsure_file_is_ignored(review):  # noqa: F811
    id = review.add("a.mkv", E2, "unsure")
    checked = review.check(tick={id})
    assert "S04E02 - Title 2.mkv" not in checked.html and review.store.moves() == []


def test_ticks_in_two_shows_go_to_the_check_page_together(review):  # noqa: F811
    review.add("a.mkv")
    review.add("m.mkv", VIOLET, folder="THE_VIOLET", movie=True)
    page = plain(review.check().html)
    assert "S04E01 - Title 1.mkv" in page and "The Violet (1999).mkv" in page


def test_every_button_keeps_the_ticks(review, monkeypatch):  # noqa: F811
    strong, likely, third = review.add("a.mkv"), review.add("b.mkv", E2, "likely"), review.add("c.mkv", E3, "likely")
    monkeypatch.setattr(review.site.runner, "start", lambda **k: None)
    for path, extra in (("/review/open", {"open": third}), ("/review/again", {}), ("/review/check", {}),
                        (f"/review/{third}/pick", {"episode": "S04E03"}), (f"/review/{third}/clear", {})):
        review.store.set_ticked({strong: None, likely: None})
        review.send(path, review.form(tick={likely}, untick={strong}), **extra)
        assert review.ticked() - {third} == {likely}, path


def test_match_again_keeps_your_own_choices(review):  # noqa: F811
    id = review.add("a.mkv", kind="unsure")
    choose(review, id, episode="S04E03")
    review.send("/review/again", review.form())
    review.site.finish()
    [row] = review.store.review_rows()
    assert row.pick.codes == ("S04E03",)


def test_match_again_starts_a_match(review):  # noqa: F811
    review.add("a.mkv", kind="unsure")
    answer = review.send("/review/again", review.form())
    review.site.finish()
    assert answer.url.path.startswith(("/batch/", "/review")) and review.store.latest_batch_id()


def test_review_with_input_away_shows_matches_and_offers_nothing(review):  # noqa: F811
    strong, likely = review.add("a.mkv"), review.add("b.mkv", E2, "likely")
    review.site.app.state.pictures._save(review.site.app.state.pictures._at(
        *(lambda f: (f.path, f.size, f.mtime_ns))(review.store.review_rows()[0].file), 2), b"\xff\xd8saved")
    review.input.rename(review.input.with_name("Gone"))
    page = review.page()
    assert "Can't open the Input folder, so these files can't move now." in show(page)
    assert "a.mkv" in plain(page) and "b.mkv" in plain(page) and "Off until the Input folder is back." in page
    boxes = re.findall(r'<input type="checkbox"[^>]*>', page)
    assert len(boxes) == 2 and all(" disabled" in box for box in boxes)
    assert re.search(r"<button[^>]*disabled[^>]*>Next: see new names", page)
    assert review.site.get(f"/review/{strong}/frame/2.jpg").content == b"\xff\xd8saved"
    review.input.with_name("Gone").rename(review.input)
    assert review.ticked() == {strong}


def test_opening_a_file_while_input_is_away_loses_no_ticks(review):  # noqa: F811
    strong, likely = review.add("a.mkv"), review.add("b.mkv", E2, "likely")
    review.send("/review/open", review.form(tick={likely}), open=0)
    review.input.rename(review.input.with_name("Gone"))
    review.send("/review/open", review.form(), open=strong)
    review.input.with_name("Gone").rename(review.input)
    assert review.ticked() == {strong, likely}


def test_files_that_are_gone_are_named(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    (review.input / DISC / "a.mkv").unlink()
    page = re.sub(r"<[^>]*>", "", show(review.page()))
    assert "1 file is no longer in Input: a.mkv." in page and "b.mkv" in page


def test_counts_beside_the_show_lead_to_the_first_of_each(review):  # noqa: F811
    likely, first = review.add("b.mkv", E2, "likely"), review.add("a.mkv")
    page = review.page()
    assert f'<a href="#file-{first}">1 Strong</a>' in page and f'<a href="#file-{likely}">1 Likely</a>' in page


def test_nothing_to_review_leads_home(review):  # noqa: F811
    page = show(review.page())
    assert "Nothing to review" in page and "Go to Home" in page


# --- one file

TALK = "1\n00:00:01,000 --> 00:00:02,000\nWe should talk.\n"
TWO = [replace(e, title=title, credits=(Credit(writer, "writer"), Credit("Ann Field", "director")))
       for e, title, writer in ((E1, "The Lost Key", "Bo Marsh"), (E2, "Night Train", "Cy Dunn"))]


def says(kind, result=None, screen=(), missing=(), movie=False, **clues):
    shown = tuple(ScreenLine(text, 1.0) for text in screen) if screen is not None else None
    file = FileClues(1920, clues.get("dialogue", TALK), None, shown, clues.get("spoken"))
    result = result or MatchResult("a", None, False, 0.0, None, 0.0, "", duration_s=1920)
    return {name: text for name, _, _, text in clue_lines(result, file, () if movie else TWO, missing, movie)}[kind]


def test_clues_say_what_was_found():
    result = MatchResult("a", E1, True, 0.6, None, 0.0, "", clues=(
        Clue("title", "S04E01", "“Title 1” is on screen", True), Clue("credits", "S04E02", "Only these names", False)),
        duration_s=1920)
    assert [(kind, state) for kind, _, state, _ in clue_lines(result, None)] == [
        ("title-card", "full"), ("credits", "cross"), ("what-is-said", "none"), ("length", "none")]
    texts = [text for *_, text in clue_lines(result, None)]
    assert texts[:3] == ["S04E01: “Title 1” is on screen.", "S04E02: Only these names.",
                         "The dialogue doesn’t point to one episode."]
    assert texts[3].startswith("32 minutes.")


@pytest.mark.parametrize("screen, why", [
    (None, "The app hasn’t read the text on screen yet."),
    ((), "No text was seen on screen in the first minutes."),
    (["Starring Al Reed"], "No episode title was seen on screen in the first minutes."),
    (["The Lost Key", "Night Train"], "More than one episode title is on screen: S04E01, S04E02.")])
def test_why_the_title_did_not_help(screen, why):
    assert says("title-card", screen=screen) == why


@pytest.mark.parametrize("screen, why", [
    (None, "The app hasn’t read the text on screen yet."),
    (["The Lost Key"], "No writer or director was seen on screen in the first minutes."),
    (["Written by", "Bo Marsh"], "Only the writer’s credit was seen. The app needs the director’s too."),
    (["Directed by", "Ann Field"], "Only the director’s credit was seen. The app needs the writer’s too."),
    (["Written by", "Zed Quill", "Directed by", "Ann Field"],
     "Credits were seen, but the app couldn’t match both the writer and the director with TMDB’s names.")])
def test_why_the_credits_did_not_help(screen, why):
    assert says("credits", screen=screen) == why


def test_credits_that_fit_several_episodes_say_how_many():
    same = [replace(e, credits=TWO[0].credits) for e in TWO]
    file = FileClues(1920, TALK, None, tuple(ScreenLine(t, 1.0) for t in ("Written by", "Bo Marsh", "Directed by", "Ann Field")))
    empty = MatchResult("a", None, False, 0.0, None, 0.0, "", duration_s=1920)
    assert clue_lines(empty, file, same)[1][3] == "The credits fit 2 episodes, so they can’t tell which one this is."
    bare = [replace(e, credits=()) for e in TWO]
    assert clue_lines(empty, file, bare)[1][3] == "TMDB doesn’t list both a writer and a director for these episodes."


@pytest.mark.parametrize("reason, first, second, missing, why", [
    ("Waiting for subtitles", 0.0, 0.0, ["S04E01"], "The app couldn’t download subtitles to compare."),
    ("because likely", 0.0, 0.0, ["S04E01"], "Not compared with known subtitles."),
    ("because likely", 0.12, 0.05, ["S04E02"], "The closest is S04E01, but only 12% of the dialogue matches its subtitles."),
    ("because likely", 0.05, 0.12, [], "The closest is S04E02, but only 12% of the dialogue matches its subtitles."),
    ("because likely", 0.52, 0.5, [], "Two episodes fit almost equally well: S04E01 with 52%, and S04E02 with 50%."),
    ("because likely", 0.0, 0.0, [], "The dialogue doesn’t point to one episode.")])
def test_why_the_dialogue_did_not_help(reason, first, second, missing, why):
    result = MatchResult("a", E1, False, first, E2, second, reason, duration_s=1920)
    assert says("what-is-said", result, missing=missing) == why
    assert says("what-is-said", result, missing=missing, dialogue="", spoken="") == (
        "The app couldn’t read any speech or subtitles in this file.")
    assert says("what-is-said", result, missing=missing, dialogue="") == (
        "This video has no subtitles, and the app hasn’t listened to it.")


def test_a_movie_and_an_unknown_length_have_their_own_words():
    assert says("title-card", screen=["Moth"], movie=True) == "No title on screen points to one movie."
    assert says("length", MatchResult("a", None, False, 0.0, None, 0.0, "")) == "The app couldn’t read how long this video is."


@pytest.mark.parametrize("movie", [False, True])
def test_a_choice_says_that_matching_leaves_it_alone(review, movie):  # noqa: F811
    title = MOTH if movie else E1
    id = review.add("a.mkv", title, "waiting", movie=movie)
    skipped = "Matching again skips this file, because you chose it."
    before = show(review.page(f"/review?open={id}"))
    assert skipped not in before and "The app couldn't download subtitles to compare." in before
    review.store.set_pick(id, Pick((title,)))
    page = review.page(f"/review?open={id}")
    assert skipped in show(page) and "The app couldn't download subtitles to compare." in show(page)
    assert "Match this file again</button>" not in page
    review.send(f"/review/{id}/clear", {})
    page = review.page(f"/review?open={id}")
    assert skipped not in show(page) and "Match this file again</button>" in page


def test_i_dont_know_stops_the_suggestion(review):  # noqa: F811
    id = review.add("a.mkv")
    page = review.page(f"/review?open={id}")
    assert "The app stops suggesting S04E01." in words(page)
    after = choose(review, id, episode="unknown").html
    assert "No guess" in about(after, id) and 'name="tick"' not in after
    assert "You said no to S04E01 Title 1." in show(about(after, id))
    assert review.store.history()[0]["action"] == "rejected"
    [row] = review.store.review_rows()
    review.store.save_review(0, row.group, [row.file], [row.result])
    assert "No guess" in about(review.page(), id) and review.ticked() == set()


def test_rejected_episode_can_still_be_chosen(review):  # noqa: F811
    id = review.add("a.mkv")
    choose(review, id, episode="unknown")
    page = review.page(f"/review?open={id}")
    assert 'value="S04E01"' in page and "Yes, it" not in page and "All 3 episodes" in page
    choose(review, id, episode="S04E01")
    assert review.ticked() == {id}


def test_i_dont_know_for_a_movie(review):  # noqa: F811
    id = review.add("m.mkv", VIOLET, movie=True)
    assert "stops suggesting The Violet (1999)" in review.page(f"/review?open={id}")
    after = pick(review, id, movie="unknown")
    assert "No guess" in about(after.html, id) and review.ticked() == set()


def test_i_dont_know_on_fix_names(fix):  # noqa: F811
    id = fix.add("Atlantic Lighthouses - S04E02 - Title 2.mkv", "S04E01")
    fix.send(f"/fix/{id}/pick", fix.form(), episode="unknown")
    [row] = [row for row in fix.store.review_rows() if row.id == id]
    assert row.rejected == ("S04E01",) and f'name="tick" value="{id}"' not in fix.page()


@pytest.mark.parametrize("kind, checked", [("unsure", []), ("likely", ["S04E01"]), ("strong", ["S04E01"])])
def test_unsure_file_opens_with_nothing_chosen(review, kind, checked):  # noqa: F811
    id = review.add("a.mkv", kind=kind)
    page = review.page(f"/review?open={id}")
    assert re.findall(r'name="episode" value="(\w+)" checked', page) == checked


def test_leaving_a_typed_name_for_an_episode_works(review):  # noqa: F811
    id = review.add("a.mkv", kind="unsure")
    choose(review, id, typed="Bloopers")
    choose(review, id, typed="Bloopers", episode="S04E02")  # the field still holds the old name
    assert review.store.review_rows()[0].pick.codes == ("S04E02",)


def test_a_part_left_over_from_another_answer_is_ignored(review):  # noqa: F811
    id = review.add("m.mkv", VIOLET, movie=True)
    pick(review, id, movie="603", **{"is": "whole", "part": "2", "typed": "x"})
    assert review.store.review_rows()[0].pick == Pick((VIOLET,))
    pick(review, id, movie="603", **{"is": "part", "part": "2", "typed": "x"})
    assert review.store.review_rows()[0].pick == Pick((VIOLET,), part=2)
    pick(review, id, movie="603", **{"is": "extra", "part": "2", "typed": "Bloopers"})
    assert review.store.review_rows()[0].pick == Pick((VIOLET,), "Bloopers")


@pytest.mark.parametrize("fields, says", [
    ({"is": "extra", "typed": " "}, "Type a name for the extra."), ({"is": "part", "part": ""}, "Choose which part")])
def test_extra_without_a_name_is_refused(review, fields, says):  # noqa: F811
    id = review.add("m.mkv", VIOLET, movie=True)
    answer = pick(review, id, movie="603", **fields)
    assert answer.status_code == 400 and says in answer.html and review.store.review_rows()[0].pick is None


def test_match_this_file_again_matches_only_that_one(review):  # noqa: F811
    odd, other = review.add("a.mkv", E3, "unsure"), review.add("b.mkv", E2, "likely")
    before = {row.id: row for row in review.store.review_rows()}
    page = review.page(f"/review?open={odd}")
    assert f'name="only" value="{odd}"' in page
    review.send("/review/open", review.form(tick={other}), open=odd)
    review.send("/review/rerun", review.form(page), only=odd, anyway="1")
    review.site.finish()
    after = {row.id: row for row in review.store.review_rows()}
    assert after[odd].batch_id != before[odd].batch_id and after[other].batch_id == before[other].batch_id
    assert after[other].ticked


def test_enter_in_the_name_field_saves_the_open_file(review):  # noqa: F811
    first, id = review.add("0.mkv", E2, "likely"), review.add("a.mkv", kind="unsure")
    page = review.page(f"/review?open={id}")
    form = page.split(f'action="/review/{id}/pick"')[1]
    button = re.search(r"<button[^>]*>", form)[0]
    assert "formaction" not in button and 'tabindex="-1"' in button


def test_search_results_join_the_list(review):  # noqa: F811
    id = review.add("a.mkv", VIOLET, "likely", movie=True)
    page = review.page(f"/review?open={id}&q=moth")
    values = re.findall(r'name="movie" value="(\w+)"', page)
    assert values == ["603", "949", "unknown"]


def test_problem_stands_with_the_question(review):  # noqa: F811
    id = review.add("a.mkv", kind="unsure")
    answer = choose(review, id)
    assert "Choose an episode, or type a name." in answer.html and answer.html.count('role="alert"') == 1


def test_a_file_too_short_for_the_movie_asks_what_it_is(review):  # noqa: F811
    id = review.add("m.mkv", VIOLET, "unsure", movie=True, minutes=6)
    [row] = review.store.review_rows()
    review.store.save_review(0, row.group, [row.file], [replace(row.result, reason=_MUCH_SHORTER)])
    page = review.page(f"/review?open={id}")
    assert re.findall(r'name="is" value="(\w+)" checked', page) == []
    form = {name: value for name, value in review.form(page).items() if name != "is"}
    answer = review.send(f"/review/{id}/pick", form, use="1", movie="603")
    assert answer.status_code == 400 and "Choose whether this is the whole movie" in answer.html
    assert review.store.review_rows()[0].pick is None


def test_a_refused_choice_keeps_what_was_filled_in(review):  # noqa: F811
    id = review.add("m.mkv", VIOLET, "unsure", movie=True)
    page = pick(review, id, movie="603", **{"is": "extra", "typed": ""}).html
    assert re.findall(r'name="(movie|is)" value="(\w+)" checked', page) == [("movie", "603"), ("is", "extra")]
