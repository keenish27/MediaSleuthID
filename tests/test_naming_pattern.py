"""Choosing Plex or Jellyfin names, in setup and Settings, and what changes with it."""

import re

import pytest

from helpers import words
from mediasleuth.library import looks_like_a_movie, read_show
from mediasleuth.models import Movie
from mediasleuth.names import edition_from
from mediasleuth.naming import APPS, movie_path
from test_movie_pages import LONG_CUT, VIOLET, approve, pick, review, straight, undo_all  # noqa: F401
from test_web import site  # noqa: F401

IN_FOLDER = "Movies/The Violet (1999)"
JELLYFIN_CUT = f"{IN_FOLDER}/The Violet (1999) - Long Cut.mkv"
PLEX_CUT = f"Movies/{LONG_CUT}/{LONG_CUT}.mkv"


def use(site, app):  # noqa: F811
    answer = site.post("/settings/naming", data={"value": app}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/settings?saved=naming"


def checked(page):
    return re.findall(r'value="(\w+)"[^>]* checked', page)


# --- setup

def test_setup_asks_for_the_app_and_goes_on(site):  # noqa: F811
    page = site.get("/setup/app").text
    assert "Step 2 of 4" in page and checked(page) == ["plex"] and "keep Plex" in page
    answer = site.post("/setup/app", data={"value": "jellyfin"}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == "/setup/folders"
    assert site.store.get_setting("naming") == "jellyfin"
    page = site.get("/setup/app").text
    assert checked(page) == ["jellyfin"] and "keep Jellyfin" in page
    folders = site.get("/setup/folders").text
    assert 'href="/setup/app">Back' in folders and "Jellyfin can use it as a library" in folders


@pytest.mark.parametrize("path", ["/setup/app", "/settings/naming"])
def test_an_app_that_does_not_exist_is_refused(site, path):  # noqa: F811
    assert site.post(path, data={"value": "x"}).status_code == 400
    assert site.store.get_setting("naming") is None


@pytest.mark.parametrize("path", ["/setup/app", "/settings/naming"])
def test_the_examples_are_the_names_the_app_gives(site, path):  # noqa: F811
    page = site.get(path).text
    for word, names in APPS.items():
        example = page.split(f'id="eg-{word}"')[1].split("</figure>")[0]
        shown = [re.sub(r"<[^>]*>", "", code) for code in re.findall(r"<code>(.*?)</code>", example)]
        assert "/".join(shown) == str(movie_path(Movie(1, "Moth", "1995", "", None), ".mkv", names=names,
                                                 edition="Extended Edition"))
        assert f'aria-describedby="eg-{word}"' in page


# --- Settings

def test_settings_show_the_pattern_and_what_it_means_for_movies(site):  # noqa: F811
    assert 'href="/settings/movies"' in site.get("/settings").text
    use(site, "jellyfin")
    assert "Naming pattern saved." in words(site.get("/settings?saved=naming"))
    page = site.get("/settings").text
    assert 'href="/settings/movies"' not in page and "Always, with the Jellyfin pattern" in page
    page = site.get("/settings/movies").text
    assert "Always, with the Jellyfin pattern" in page and 'type="radio"' not in page
    assert checked(site.get("/settings/naming").text) == ["jellyfin"]


def test_straight_in_movies_comes_back_with_plex(site):  # noqa: F811
    note = "Your Movie filing choice comes back if you return to Plex."
    assert note not in words(site.get("/settings/naming"))
    site.post("/settings/movies", data={"value": "0"})
    assert note in words(site.get("/settings/naming"))
    use(site, "jellyfin")
    site.post("/settings/movies", data={"value": "1"})  # from a page that was still open
    use(site, "plex")
    assert "Straight in Movies" in words(site.get("/settings"))


# --- the files

@pytest.mark.parametrize("flat", [True, False])
def test_jellyfin_gives_an_edition_its_place_beside_the_movie(review, flat):  # noqa: F811
    straight(review, flat)
    use(review.site, "jellyfin")
    ids = [review.add("m.mkv", VIOLET, movie=True), review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)]
    assert "Also chosen for" not in review.page()
    approve(review, *ids)
    assert sorted(review.in_finished()) == [JELLYFIN_CUT, f"{IN_FOLDER}/The Violet (1999).mkv"]


def test_a_move_can_be_undone_after_the_pattern_changed(review):  # noqa: F811
    use(review.site, "jellyfin")
    approve(review, review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True))
    use(review.site, "plex")
    assert review.in_finished() == [JELLYFIN_CUT]
    undo_all(review)
    assert review.in_finished() == []


def test_changing_the_pattern_keeps_matches_and_selections(review):  # noqa: F811
    id = review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)
    before = review.ticked()
    use(review.site, "jellyfin")
    assert review.ticked() == before == {id} and "The Violet (1999), Long Cut" in review.page()


def test_names_that_were_open_during_a_change_are_not_used(review):  # noqa: F811
    id = review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)
    shown = review.check(tick=[id])
    use(review.site, "jellyfin")
    answer = review.approve(shown)
    assert answer.status_code == 409 and "Something changed since you looked" in answer.html
    assert review.in_finished() == []


@pytest.mark.parametrize("app, other", [("jellyfin", PLEX_CUT), ("plex", JELLYFIN_CUT),
                                        ("jellyfin", f"Movies/{LONG_CUT}.mkv")])
def test_an_edition_under_the_other_pattern_gives_a_warning(review, app, other):  # noqa: F811
    use(review.site, app)
    id = review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)
    assert "may already be in Finished" not in review.check(tick=[id]).html
    (review.finished / other).parent.mkdir(parents=True)
    (review.finished / other).write_text("x")
    assert f"This movie may already be in Finished, as {other}." in review.check(tick=[id]).html


def test_extras_of_two_editions_with_one_name_never_replace_each_other(review):  # noqa: F811
    use(review.site, "jellyfin")
    ids = [review.add(name, None, "unsure", minutes=6, movie=True) for name in ("x.mkv", "y.mkv")]
    for id, edition in zip(ids, ("", "Long Cut")):
        pick(review, id, movie="603", typed="Bloopers", edition=edition)
    assert "Both would be named Bloopers.mkv" in review.check(tick=ids).html
    approve(review, ids[0])
    page = review.check(tick=[ids[1]])
    assert "Replace the file" in page.html
    review.approve(page)
    assert review.in_finished() == [f"{IN_FOLDER}/Featurettes/Bloopers.mkv"] and len(review.store.moves("moved")) == 1


# --- names that are there already

def test_a_jellyfin_name_is_read_as_the_edition_it_says():
    assert edition_from(["Moth (1995) - Extended Edition"]) == "Extended Edition"


@pytest.mark.parametrize("folder, file, movie", [
    ("Moth (1995)", "Moth (1995) - Extended Edition.mkv", True),
    ("Night Harbor (1964)", "Night Harbor (1964) - Pilot.mkv", False)])
def test_fix_names_stops_at_a_jellyfin_movie_but_not_at_a_show(tmp_path, folder, file, movie):
    (tmp_path / folder).mkdir()
    (tmp_path / folder / file).write_text("x")
    assert looks_like_a_movie(read_show(tmp_path / folder)) is movie
