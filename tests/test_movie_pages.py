"""Marking movies, and reviewing, choosing and approving them."""

import re
from dataclasses import replace

import pytest

from mediasleuth.models import Clue, Episode, FileClues, MatchResult, Movie, Pick, ScreenLine
from mediasleuth.review import screen_lines
from test_review import DISC, Review
from test_tmdb import Films
from test_web import Internet, plain, site  # noqa: F401  (site is a fixture)

E1 = Episode(4, 1, "Title 1", "About 1", None)
VIOLET = Movie(603, "The Violet", "1999", "A gardener.", 136)
MOTH = Movie(949, "Moth", "1995", "A thief.", 170)
MARK = "These are movies"
UNMARK = "These aren't movies"


@pytest.fixture
def review(site, monkeypatch):  # noqa: F811
    films = Films({603: ("The Violet", "1999-03-31"), 604: ("The Violet Reloaded", "2003-05-15"),
                   949: ("Moth", "1995-12-15")})
    others = Internet.__call__
    monkeypatch.setattr(Internet, "__call__", lambda self, request: (
        films(request) if "/movie" in request.url.path else others(self, request)))
    found = Review(site)
    found.films = films
    return found


def straight(review, on=True):
    review.store.set_setting("movie_folders", "0" if on else "1")


def approve(review, *ids):
    """Tick exactly these, approve them, and return the page that lists the new names."""
    checked = review.check(tick=ids, untick=review.ticked() - set(ids))
    review.approve(checked)
    return checked.html


def undo_all(review):
    for move in review.store.moves("moved"):
        review.send("/history/undo", {"move": move.id})
        review.site.app.state.moves.wait()


def pick(review, id, **fields):
    """Send the form as the Save choice button does."""
    what = {"is": "extra" if fields.get("typed") else "part" if fields.get("part") else "whole"}
    return review.send(f"/review/{id}/pick", review.form(review.page(f"/review?open={id}")),
                       **{"use": "1", **what, **fields})


def visible(page):
    return re.sub(r"<[^>]*>", " ", page.split("</head>")[1])


def text(response):
    return plain(response.text.replace("&#39;", "'").replace("’", "'"))


# --- marking

def test_marking_a_folder_and_taking_it_back(site):  # noqa: F811
    site.enter_keys()
    site.use_input("THE_VIOLET/a.mkv")
    page = text(site.get("/group/THE_VIOLET"))
    assert "What's in this folder?" in page and MARK in page and UNMARK not in page
    assert site.post("/group/THE_VIOLET", data={"kind": "movie"}, follow_redirects=False).status_code == 303
    home = text(site.get("/"))
    assert "THE<wbr>" not in home and "Movie. Not matched yet." in home and "Not a movie?" in home
    page = text(site.get("/group/THE_VIOLET"))
    assert "You told the app that this is a movie." in page and "This isn't a movie" in page and MARK not in page
    site.post("/group/THE_VIOLET", data={"kind": "none"})
    assert site.store.get_choice("THE_VIOLET") is None


def test_marking_loose_files(site):  # noqa: F811
    site.use_input("a.mkv")
    home = text(site.get("/"))
    assert "Is this a movie?" in home and 'action="/group/"' in home
    page = text(site.get("/group/"))
    assert MARK in page and "Search for a show" not in page
    site.post("/group/", data={"kind": "movie"})
    home = text(site.get("/"))
    assert "<h3>a</h3>" in home and "Movie. Not matched yet." in home and "Not a movie?" in home


def test_a_folder_marked_by_mistake_can_be_given_its_show_at_once(site):  # noqa: F811
    site.enter_keys()
    site.use_input(f"{DISC}/a.mkv", f"{DISC}/b.mkv")
    site.post(f"/group/{DISC}", data={"kind": "movie"})
    page = text(site.get(f"/group/{DISC}"))
    assert "Not movies?" in page and "You told the app that these are movies." in page and UNMARK in page
    assert "a.mkv" in plain(page) and "b.mkv" in plain(page)
    assert "Show and seasons" in page and "Save show and seasons" in page
    site.post(f"/group/{DISC}", data={"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4]})
    assert site.store.get_choice(DISC)["seasons"] == [4]


def test_a_loose_file_marked_by_mistake_says_what_to_do_for_each_case(site):  # noqa: F811
    site.enter_keys()
    site.use_input("holiday.mkv")
    site.post("/group/", data={"kind": "movie"})
    page = text(site.get("/group/"))
    assert "Not a movie?" in page and "holiday.mkv" in plain(page) and "This isn't a movie" in page
    assert "put it in a folder named after the show and season" in page
    assert "Leave it alone" in page and "Show and seasons" not in page


def test_one_file_page_offers_the_way_back_in_plain_words(review):
    id = review.add("m.mkv", VIOLET, folder="Films/One", movie=True)
    review.store.set_choice("Films", {"kind": "movie"})
    page = text(review.site.get(f"/review?open={id}"))
    assert 'href="/group/Films/One">Not a movie? Change your answer</a>' in page and "say so for its folder" not in page
    other = review.add("a.mkv", E1)
    page = text(review.site.get(f"/review?open={other}"))
    assert ">It's a movie? Change your answer</a>" in page and "say so for its folder" not in page


def test_page_names_the_folder_above_that_is_marked(site):  # noqa: F811
    site.use_input("Movies/One/a.mkv")
    page = text(site.get("/group/Movies/One"))
    assert 'href="/group/Movies"' in page
    page = text(site.get("/group/Movies"))  # it has no files of its own
    assert MARK in page and "Search for a show" not in page
    site.post("/group/Movies", data={"kind": "movie"})
    page = text(site.get("/group/Movies/One"))
    assert "You told the app that" in page and "Everything in" in page and 'href="/group/Movies"' in page


def test_page_counts_files_in_folders_inside(site):  # noqa: F811
    site.use_input("Movies/a.mkv", "Movies/One/b.mkv", "Movies/Two/c.mkv")
    assert "1 file, and 2 more in the folders inside" in text(site.get("/group/Movies"))
    assert "more in the folders" not in text(site.get("/group/Movies/One"))


def test_folder_that_is_not_there_is_404(site):  # noqa: F811
    site.use_input("One/a.mkv")
    assert site.get("/group/On").status_code == 404
    assert site.get("/group/").status_code == 404  # no loose files


def test_changing_from_show_to_movie_clears_chosen_episodes(review):
    inside, other = review.add("a.mkv", folder="Set/One"), review.add("b.mkv")
    for id in (inside, other):
        review.store.set_pick(id, Pick((E1,)))
    review.site.post("/group/Set", data={"kind": "movie"})
    picks = {row.id: row.pick for row in review.store.review_rows()}
    assert picks == {inside: None, other: Pick((E1,))}


def test_changing_from_movie_to_show_clears_chosen_movies(review):
    id = review.add("a.mkv", VIOLET, movie=True)
    review.store.set_choice(DISC, {"kind": "movie"})
    review.store.set_pick(id, Pick((VIOLET,)))
    review.site.post(f"/group/{DISC}", data={"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4]})
    assert review.store.review_rows()[0].pick is None


def test_marking_again_keeps_chosen_movies(review):
    id = review.add("a.mkv", VIOLET, movie=True)
    review.store.set_pick(id, Pick((VIOLET,)))
    review.site.post(f"/group/{DISC}", data={"kind": "movie"})
    assert review.store.review_rows()[0].pick == Pick((VIOLET,))


def test_show_page_opens_for_a_marked_folder(site):  # noqa: F811
    site.enter_keys()
    site.use_input("Movies/One/a.mkv")
    site.store.set_choice("Movies", {"kind": "movie"})
    site.store.set_choice("Movies/One", {"kind": "movie"})
    assert site.get("/group/Movies/One").status_code == 200


def test_saving_a_show_without_its_fields_is_refused(site):  # noqa: F811
    site.use_input("One/a.mkv")
    assert site.post("/group/One", data={}).status_code == 400
    assert site.post("/group/One", data={"kind": "nonsense"}).status_code == 400


def test_home_lists_movies_whose_names_give_no_hint(review):
    site = review.site  # noqa: F811
    site.use_input("Movies/D1_t00.mkv", "THE_VIOLET/D1_t00.mkv", "Movies/Moth.mkv")
    for folder in ("Movies", "THE_VIOLET"):
        site.store.set_choice(folder, {"kind": "movie"})
    chosen = review.add("title_t01.mkv", VIOLET, folder="Movies", movie=True)
    site.store.set_pick(chosen, Pick((VIOLET,)))
    page = text(site.get("/"))
    assert page.count("The name gives no hint") == 1
    [card] = [card.split("</details>")[0] for card in page.split('<li class="job')[1:] if "The name gives no hint" in card]
    assert re.findall(r'class="nm">([^<>]*)<', card) == ["D1_t00.mkv"] and "<h3>Movies</h3>" in card


def test_home_offers_fetch_all_only_for_shows(site):  # noqa: F811
    site.use_input("a.mkv")
    site.store.set_choice("", {"kind": "movie"})
    assert "/test/fetch-all" not in site.get("/").text


# --- the review list

def test_movies_have_their_own_section_after_the_shows(review):
    review.add("m.mkv", VIOLET, folder="THE_VIOLET", movie=True)
    review.add("a.mkv", E1)
    page = review.page()
    assert re.findall(r'<h2 id="show-\d">(.*?)</h2>', page) == ["Atlantic Lighthouses, Season 4", "Movies"]
    shows, movies = page.split('id="show-2"')
    assert "Wrong show or season?" in shows and "Not movies?" in movies and 'href="/group/THE_VIOLET"' in movies
    assert "season" not in movies


def test_loose_movies_link_to_the_page_for_loose_files(review):
    review.add("m.mkv", VIOLET, folder="", movie=True)
    assert 'href="/group/"' in review.page()


def test_change_link_goes_to_the_folder_that_was_marked(review):
    review.store.set_choice("Films", {"kind": "movie"})
    review.add("a.mkv", VIOLET, folder="Films/One", movie=True)
    review.add("b.mkv", MOTH, folder="Films/Two", movie=True)
    assert re.findall(r'href="(/group/[^"]*)"', review.page()) == ["/group/Films"]


def test_strong_movie_starts_ticked(review):
    id = review.add("m.mkv", VIOLET, folder="THE_VIOLET", movie=True)
    page = review.page()
    assert review.ticked() == {id}
    assert "movie-603" not in visible(page) and "movie-603" not in visible(review.check().html)


def test_evidence_of_a_movie_names_no_code(review):
    path = review.input / "m.mkv"
    id = review.add("m.mkv", VIOLET, folder="", movie=True, missing_references=["Moth (1995)"])
    row = review.store.review_rows()[0]
    review.store.save_review(0, row.group, [row.file], [MatchResult(
        str(path), VIOLET, False, 0.4, MOTH, 0.1, "why", True,
        (Clue("title", "movie-603", "“The Violet” is on screen", True),), 8160.0)])
    page = visible(review.page(f"/review?open={id}"))
    assert "movie-" not in page and "“The Violet” is on screen" in page and row.id == id
    assert "TMDB says 136 for The Violet (1999)" in page and "Moth (1995), 10%" in page
    assert re.search(r"Movies not compared\s+Moth \(1995\)", page)


@pytest.mark.parametrize("folder", ["THE_VIOLET", ""])
def test_approved_movie_is_moved_and_can_be_undone(review, folder):
    review.add("m.mkv", VIOLET, folder=folder, movie=True)
    checked = review.check()
    assert "/m.mkv" not in visible(checked.html) or folder
    review.approve(checked)
    assert review.in_finished() == ["Movies/The Violet (1999)/The Violet (1999).mkv"]
    [move] = review.store.moves()
    assert (move.tmdb_id, move.codes) == (603, ("movie-603",))
    undo_all(review)
    assert review.in_finished() == [] and (review.input / folder / "m.mkv").exists()


def test_rejected_movie_is_not_ticked_when_it_matches_again(review):
    review.add("m.mkv", VIOLET, movie=True)
    pick(review, review.store.review_rows()[0].id, movie="unknown")
    [row] = review.store.review_rows()
    review.store.save_review(0, row.group, [row.file], [row.result])
    assert review.ticked() == set() and "You said no to The Violet (1999)" in review.page()
    review.store.save_review(0, row.group, [row.file], [replace(row.result, episode=MOTH)])
    assert "You said no" not in review.page()


# --- choosing a movie

def test_other_movie_can_be_searched_for_and_chosen(review):
    id = review.add("D1_t00.mkv", VIOLET, "unsure", movie=True)
    page = review.send("/review/open", review.form(), open=id, **{f"q-{id}": "moth"}).html
    assert 'value="949"' in page and "About Moth" in page and 'value="603"' in page
    assert pick(review, id, movie="949").status_code == 200
    [row] = review.store.review_rows()
    assert row.pick.episodes[0].title == "Moth" and review.ticked() == {id}
    assert "You chose Moth (1995)" in str(review.store.history())
    approve(review, id)
    assert review.in_finished() == ["Movies/Moth (1995)/Moth (1995).mkv"]


def test_opening_a_row_searches_for_the_files_name(review):
    id = review.add("The.Violet.mkv", None, "unsure", movie=True)
    page = review.page(f"/review?open={id}")
    assert 'value="603"' in page and 'value="604"' in page and 'value="949"' not in page


def test_search_text_of_one_row_is_not_used_for_another(review):
    first = review.add("a.mkv", VIOLET, movie=True)
    second = review.add("The.Violet.mkv", None, "unsure", movie=True)
    page = review.send("/review/open", review.form(), open=second, **{f"q-{first}": "moth"}).html
    assert 'value="949"' not in page


def test_search_that_finds_nothing_says_so(review):
    id = review.add("a.mkv", VIOLET, movie=True)
    assert "TMDB has no movie called “zzz”" in review.page(f"/review?open={id}&q=zzz")


def test_search_with_a_year_typed_after_the_title(review):
    id = review.add("a.mkv", VIOLET, movie=True)
    assert 'value="949"' in review.page(f"/review?open={id}&q=moth 1995")


def test_tmdb_problem_still_offers_the_match(review):
    review.films.broken["/movie"] = 503
    id = review.add("a.mkv", VIOLET, "likely", movie=True)
    page = review.page(f"/review?open={id}&q=moth")
    assert 'value="603"' in page and "TMDB" in page
    assert pick(review, id, movie="603").status_code == 200
    assert review.store.review_rows()[0].pick == Pick((VIOLET,))


def test_enter_in_the_search_box_searches(review):
    id = review.add("a.mkv", VIOLET, movie=True)
    form = review.form(review.page(f"/review?open={id}"))
    page = review.send(f"/review/{id}/pick", form, movie="603", **{f"q-{id}": "moth"})
    assert 'value="949"' in page.html and review.store.review_rows()[0].pick is None
    review.send(f"/review/{id}/pick", form, movie="603")  # the text is as it was
    assert review.store.review_rows()[0].pick == Pick((VIOLET,))


@pytest.mark.parametrize("sent", ["", "x", "²", "12345"])
def test_choosing_no_real_movie_is_explained(review, sent):
    id = review.add("a.mkv", None, "unsure", movie=True)
    answer = pick(review, id, movie=sent)
    assert answer.status_code == 400 and 'role="alert"' in answer.html
    assert review.store.review_rows()[0].pick is None


def test_text_read_on_screen_is_shown_once_a_line(review):
    id = review.add("a.mkv", None, "unsure", movie=True)
    lines = ["WARNER", "8", "THE <b>VIOLET", "Warner", "- -", "Keanu"]
    clues = FileClues(100.0, "", None, tuple(ScreenLine(line, n) for n, line in enumerate(lines)))
    assert screen_lines(clues) == ["WARNER", "THE <b>VIOLET", "Keanu"]
    assert len(screen_lines(FileClues(1.0, "", None, tuple(
        ScreenLine(f"Line {n}00", n) for n in range(60))))) == 40
    assert screen_lines(FileClues(1.0, "", None)) == []
    review.store.save_clues(review.store.review_rows()[0].file, clues)
    page = review.page(f"/review?open={id}")
    assert "Text on screen near the start" in page and page.count("WARNER") == 1
    assert "THE &lt;b&gt;VIOLET" in page and "<b>VIOLET" not in page


# --- where movies go

def test_movies_go_straight_in_movies_when_chosen(review):
    straight(review)
    id = review.add("m.mkv", VIOLET, movie=True)
    approve(review, id)
    assert review.in_finished() == ["Movies/The Violet (1999).mkv"]
    undo_all(review)
    assert review.in_finished() == [] and (review.input / DISC / "m.mkv").exists()


def test_choice_of_folders_is_in_settings(site):  # noqa: F811
    def chosen():
        return re.findall(r'value="(\d)" checked', site.get("/settings/movies").text)
    assert chosen() == ["1"]
    site.post("/settings/movies", data={"value": "0"})
    assert chosen() == ["0"] and site.store.get_setting("movie_folders") == "0"
    page = text(site.get("/settings/movies"))
    assert "Straight in Movies" in page and "Movies/Moth (1995)/Moth (1995).mkv" in page
    site.post("/settings/movies", data={"value": "1"})
    assert chosen() == ["1"]


def test_new_names_follow_the_setting_when_it_changes(review):
    review.add("m.mkv", VIOLET, movie=True)
    assert "<span>Movies/The Violet (1999)</span>" in review.check().html.replace("<wbr>", "")
    straight(review)
    page = review.check().html
    assert "<span>Movies</span>" in page and "<b>The Violet (1999).mkv</b>" in page


def test_setting_changed_after_the_check_page_moves_nothing(review):
    review.add("m.mkv", VIOLET, movie=True)
    checked = review.check()
    straight(review)
    answer = review.approve(checked)
    assert "Something changed" in answer.html and "<span>Movies</span>" in answer.html
    assert review.in_finished() == [] and review.store.moves() == []


@pytest.mark.parametrize("flat", [True, False])
def test_history_heads_movies_as_movies(review, flat):
    straight(review, flat)
    approve(review, review.add("m.mkv", VIOLET, movie=True))
    assert "1 movie: The Violet (1999)" in review.page("/history")


@pytest.mark.parametrize("flat", [True, False])
def test_two_parts_go_in_one_folder_in_both_layouts(review, flat):
    straight(review, flat)
    ids = [review.add(f"{n}.mkv", VIOLET, movie=True) for n in (1, 2)]
    for part, id in enumerate(ids, 1):
        pick(review, id, movie="603", part=str(part))
    assert "The Violet (1999), part 2" in review.page()
    page = approve(review, *ids)
    assert "different formats" not in page
    assert review.in_finished() == [f"Movies/The Violet (1999)/The Violet (1999) - pt{n}.mkv" for n in (1, 2)]


def test_part_in_the_files_name_is_already_picked(review):
    named = review.add("The Violet (1999) - part 2.mkv", VIOLET, "unsure", movie=True)
    assert '<option value="2" selected>' in review.page(f"/review?open={named}")
    pick(review, named, movie="603", part="")  # the user can still say it is the whole movie
    assert " selected>part" not in review.page(f"/review?open={named}")


def test_part_two_is_not_a_duplicate_of_part_one(review):
    first, second = (review.add(f"{n}.mkv", VIOLET, movie=True) for n in (1, 2))
    pick(review, first, movie="603", part="1")
    approve(review, first)
    pick(review, second, movie="603", part="2")
    assert "Possible duplicate" not in review.page() and review.ticked() == {second}
    pick(review, second, movie="603", part="1")
    assert ("Part 1 of The Violet (1999) is already in Finished, as The Violet (1999) - pt1.mkv"
            in review.page())


LONG_CUT = "The Violet (1999) {edition-Long Cut}"


@pytest.mark.parametrize("flat", [True, False])
def test_edition_in_the_files_name_is_kept_without_a_choice(review, flat):
    straight(review, flat)
    id = review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)
    assert "The Violet (1999), Long Cut" in review.page()
    approve(review, id)
    assert review.in_finished() == [f"Movies/{LONG_CUT}.mkv" if flat else f"Movies/{LONG_CUT}/{LONG_CUT}.mkv"]
    undo_all(review)
    assert review.in_finished() == []


def test_two_parts_of_an_edition_keep_their_label(review):
    ids = [review.add(f"{LONG_CUT} - part {n}.mkv", VIOLET, "unsure", movie=True) for n in (1, 2)]
    for part, id in enumerate(ids, 1):
        page = review.page(f"/review?open={id}")
        assert 'name="edition" maxlength="200" value="Long Cut"' in page and f'<option value="{part}" selected>' in page
        pick(review, id, movie="603", part=str(part))
    assert "The Violet (1999), Long Cut, part 2" in review.page()
    approve(review, *ids)
    assert review.in_finished() == [f"Movies/{LONG_CUT}/{LONG_CUT} - pt{n}.mkv" for n in (1, 2)]


def test_edition_can_be_typed_changed_and_taken_away(review):
    id = review.add("m.mkv", VIOLET, movie=True)
    for typed, kept in ((" Long  Cut ", "Long Cut"), ("{edition-Longer Cut}", "Longer Cut"), ("", "")):
        pick(review, id, movie="603", edition=typed)
        assert review.store.review_rows()[0].pick == Pick((VIOLET,), edition=kept)
    named = review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)
    pick(review, named, movie="603", edition="")
    assert "Long Cut</b>" not in review.page()


def test_edition_that_is_too_long_is_refused_and_stays_in_the_box(review):
    id = review.add("m.mkv", VIOLET, movie=True)
    answer = pick(review, id, movie="603", edition="x" * 33)
    assert answer.status_code == 400 and "This edition has 33 characters. An edition can have up to 32." in answer.html
    box = answer.html.split('id="ask-edition"')[1]
    assert "x" * 33 in box and 'aria-describedby="edition-hint edition-problem" aria-invalid="true"' in box
    assert review.store.review_rows()[0].pick is None


def test_too_long_an_edition_in_a_files_name_cannot_move(review):
    id = review.add(f"The Violet (1999) {{edition-{'x' * 33}}}.mkv", VIOLET, movie=True)
    assert "This edition has 33 characters. An edition can have up to 32." in review.check(tick=[id]).html


def test_another_edition_is_not_a_duplicate(review):
    usual, long = review.add("m.mkv", VIOLET, movie=True), review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)
    assert "Also chosen for" not in review.page()
    approve(review, usual)
    assert "Possible duplicate" not in review.page() and "already have this one" not in review.page(f"/review?open={long}")
    approve(review, long)
    review.add(f"again/{LONG_CUT}.mkv", VIOLET, movie=True)
    assert f"The Violet (1999), Long Cut, is already in Finished, as {LONG_CUT}.mkv" in review.page()


def test_saying_no_to_a_movie_covers_its_editions(review):
    id = review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)
    pick(review, id, movie="unknown")
    assert review.store.review_rows()[0].rejected == ("movie-603",)
    assert "You said no to" in review.page()


def test_parts_in_different_formats_give_a_warning(review):
    warning = "Its parts have different formats, so they may not play as one video."
    first, second = review.add("1.mkv", VIOLET, movie=True), review.add("2.mp4", VIOLET, movie=True)
    pick(review, first, movie="603", part="1")
    pick(review, second, movie="603", part="2")
    assert review.check(tick=[first, second]).html.count(warning) == 2
    assert warning not in approve(review, first)
    (review.finished / "Movies/The Violet (1999)/The Violet (1999) - pt1.en.srt").write_text("x")
    assert warning in review.check(tick=[second]).html


def test_subtitles_beside_a_part_are_not_another_format(review):
    id = review.add("2.mkv", VIOLET, movie=True)
    pick(review, id, movie="603", part="2")
    folder = review.finished / "Movies/The Violet (1999)"
    folder.mkdir(parents=True)
    (folder / "The Violet (1999) - pt1.srt").write_text("x")
    (folder / "The Violet (1999) - pt1.MKV").write_text("x")
    assert "different formats" not in review.check(tick=[id]).html


@pytest.mark.parametrize("flat", [True, False])
def test_movie_already_there_in_the_other_layout_gives_a_warning(review, flat):
    straight(review, flat)
    id = review.add("m.mkv", VIOLET, movie=True)
    other = "Movies/The Violet (1999)/The Violet (1999).mkv" if flat else "Movies/The Violet (1999).mkv"
    assert "may already be in Finished" not in review.check(tick=[id]).html
    (review.finished / other).parent.mkdir(parents=True)
    (review.finished / other).write_text("x")
    assert f"This movie may already be in Finished, as {other}." in review.check(tick=[id]).html


def test_extra_goes_in_the_movies_featurettes_folder(review):
    id = review.add("x.mkv", None, "unsure", minutes=6, movie=True)
    pick(review, id, movie="603", typed="Bloopers")
    assert "“Bloopers”, an extra of The Violet (1999)" in review.page()
    assert "Plex shows extras only" not in approve(review, id)
    assert review.in_finished() == ["Movies/The Violet (1999)/Featurettes/Bloopers.mkv"]
    assert review.store.moves()[0].codes == () and "1 extra: Bloopers" in review.page("/history")


def test_extra_of_a_movie_without_a_folder_gives_a_warning(review):
    straight(review)
    id = review.add("x.mkv", None, "unsure", movie=True)
    pick(review, id, movie="603", typed="Bloopers")
    assert "Plex shows extras only for a movie that is in its own folder." in approve(review, id)
    assert review.in_finished() == ["Movies/The Violet (1999)/Featurettes/Bloopers.mkv"]


def test_extra_without_a_movie_is_refused(review):
    id = review.add("x.mkv", None, "unsure", movie=True)
    answer = pick(review, id, typed="Bloopers")
    assert answer.status_code == 400 and "Choose which movie this extra belongs to." in answer.html


def test_part_that_cannot_be_is_refused(review):
    id = review.add("x.mkv", VIOLET, movie=True)
    assert pick(review, id, movie="603", part="9").status_code == 400


def test_approved_extra_does_not_make_its_movie_a_duplicate(review):
    extra = review.add("x.mkv", None, "unsure", movie=True)
    pick(review, extra, movie="603", typed="Bloopers")
    approve(review, extra)
    id = review.add("m.mkv", VIOLET, movie=True)
    assert "Possible duplicate" not in review.page() and review.ticked() == {id}


def test_second_copy_of_a_movie_in_finished_is_a_possible_duplicate(review):
    approve(review, review.add("m.mkv", VIOLET, movie=True))
    review.add("again.mkv", VIOLET, movie=True)
    page = review.page()
    assert "The Violet (1999) is already in Finished, as The Violet (1999).mkv" in page
    assert "Possible duplicate" in page and review.ticked() == set() and "movie-603" not in visible(page)


def test_show_and_movie_with_the_same_number_are_not_duplicates(review):
    movie = Movie(7589, "Moth", "1995", "", 170)
    show = review.add("a.mkv", E1)
    approve(review, show)
    id = review.add("m.mkv", movie, movie=True)
    assert "Possible duplicate" not in review.page() and review.ticked() == {id}
    assert "You already have" not in review.page(f"/review?open={id}")
    approve(review, id)
    assert len(review.in_finished()) == 2
    review.add("b.mkv", Episode(4, 2, "Title 2", "", None))
    assert "Possible duplicate" not in review.page() and "different" not in review.check().html


def test_two_movies_with_one_name_do_not_both_move(review):
    twin = Movie(77, "The Violet", "1999", "", 90)
    ids = [review.add("a.mkv", VIOLET, movie=True), review.add("b.mkv", twin, movie=True)]
    assert "Only one can have that name." in approve(review, *ids)
    assert review.in_finished() == []
    approve(review, ids[0])
    pick(review, ids[1], movie="77", part="2")
    assert "already holds a different movie with the same name" in review.check(tick=[ids[1]]).html


# --- running again, and records

@pytest.mark.parametrize("change, says", [
    (lambda r: None, "Nothing has changed"),
    (lambda r: r.store.clear_choice("Films"), ""),
])
def test_running_a_movie_again_needs_something_new(review, monkeypatch, change, says):
    started = []
    monkeypatch.setattr(review.site.runner, "start", lambda **only: started.append(only))
    review.store.set_choice("Films", {"kind": "movie"})
    review.store.set_setting("use_speech", "0")
    review.add("m.mkv", VIOLET, "likely", folder="Films/One", movie=True)
    id = review.store.review_rows()[0].id
    change(review)
    page = review.send("/review/rerun", review.form(), only=id).html
    assert says in page and bool(started) == (not says)
    assert "season" not in page.split("Nothing has changed")[-1].split("</div>")[0]


def test_old_episode_cannot_be_approved_once_the_folder_is_marked(review):
    id = review.add("a.mkv", E1, folder="Films/One")
    old_page = review.form(tick=[id])
    review.store.set_choice("Films", {"kind": "movie"})
    assert review.ticked() == set() and "now marked as a movie. Press Match again" in review.page()
    checked = review.send("/review/check", old_page)
    assert "ready to move" not in checked.html and "now marked as a movie" in checked.html
    review.approve(checked)
    assert review.store.moves() == []


def test_old_movie_cannot_be_approved_once_the_mark_is_gone(review):
    id = review.add("m.mkv", VIOLET, folder="", movie=True)
    old_page = review.form(tick=[id])
    review.site.post("/group/", data={"kind": "none"})
    assert review.ticked() == set() and "no longer marked as a movie" in review.page()
    checked = review.send("/review/check", old_page)
    assert "ready to move" not in checked.html
    review.approve(checked)
    assert review.store.moves() == []


def test_batch_page_shows_a_movie(site):  # noqa: F811
    page = site.show([
        MatchResult("/in/a.mkv", VIOLET, True, 0.0, MOTH, 0.0, "r", duration_s=8160.0),
        MatchResult("/in/b.mkv", None, False, 0.0, None, 0.0, "No idea")], title="Movies", kind="movie")
    shown = visible(page)
    assert "The Violet (1999)" in shown and "movie-603" not in shown and "No idea" in shown
    assert "Episodes not compared" not in shown and "Every episode" not in shown


def test_batch_page_without_movie_results_says_nothing_about_episodes(site):  # noqa: F811
    assert "All episodes" not in site.show([], title="Movies", kind="movie")


def test_results_saved_before_movies_still_show(review):
    review.add("a.mkv", E1)
    [row] = review.store.review_rows()
    assert "kind" not in row.group
    page = review.page()
    assert "Wrong show or season?" in page and "Matched movie" not in page and "S04E01 Title 1" in page
    review.approve(review.check())
    assert len(review.in_finished()) == 1
