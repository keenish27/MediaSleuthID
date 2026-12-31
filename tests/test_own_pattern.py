"""The user's own naming pattern: what may be typed, the names it gives, and its page."""

import re
from dataclasses import replace

import pytest

from helpers import words
from mediasleuth.models import Episode, Movie, Pick, Show
from mediasleuth.naming import JELLYFIN, PLEX, PLEX_FLAT, CannotName
from mediasleuth.own_names import EPISODE, FLAT_START, KEYWORDS, MOVIE, STARTS, OwnNames, check, examples
from test_movie_pages import LONG_CUT, VIOLET, approve, pick, review, straight  # noqa: F401
from test_web import site  # noqa: F401

SHOW = Show(7589, "Night Harbor", "1964")
ONE, TWO = Episode(1, 1, "Fog: Part/One", "", None), Episode(1, 2, "Salt", "", None)
BOXES = {"episode": "{show}/S{season-short}/{code} {show} {title}", "movie": "{year}/{title} [{edition}]"}


def tv(pattern, pick=Pick((ONE,)), show=SHOW):
    return str(OwnNames(pattern, "{title}").tv_path(show, pick, ".mkv"))


def film(pattern, movie=VIOLET, **more):
    return str(OwnNames("{show}{code}", pattern).movie_path(movie, ".mkv", **more))


def save(site, path="/settings/naming/pattern", **fields):  # noqa: F811
    return site.post(path, data=BOXES | fields, follow_redirects=False)


# --- the names

@pytest.mark.parametrize("app, names", [("plex", PLEX), ("jellyfin", JELLYFIN), (None, PLEX_FLAT)])
def test_starting_patterns_give_exactly_the_apps_names(app, names):
    own = OwnNames(*(STARTS[app] if app else FLAT_START))
    for show in (SHOW, replace(SHOW, shares_name=True), replace(SHOW, year=None)):
        for chosen in (Pick((ONE,)), Pick((ONE, TWO)), Pick((TWO,), part=2), Pick(typed="Bloopers")):
            assert own.tv_path(show, chosen, ".mkv") == names.tv_path(show, chosen, ".mkv")
    for movie in (VIOLET, Movie(1, "Moth: Two", None, "", None)):
        for more in ({}, {"edition": "Long Cut"}):
            assert own.movie_path(movie, ".mkv", **more) == names.movie_path(movie, ".mkv", **more)
            if app:
                for extra in ({"part": 2}, {"typed": "Bloopers"}):
                    assert own.movie_path(movie, ".mkv", **more, **extra) == names.movie_path(movie, ".mkv", **more, **extra)


@pytest.mark.parametrize("pattern, expected", [
    ("{show} ({year})/Season {season-short}/{code} - {title}", "Night Harbor (1964)/Season 1/S01E01 - Fog - Part-One"),
    ("{show}.{code}.{title}", "Night Harbor.S01E01.Fog - Part-One"),
    ("{show} [tmdbid-{tmdb}]/{show} {code}", "Night Harbor [tmdbid-7589]/Night Harbor S01E01")])
def test_an_episode_by_ones_own_pattern(pattern, expected):
    assert tv(pattern) == f"TV Shows/{expected}.mkv"


def test_the_year_is_not_given_twice():
    shared = replace(SHOW, shares_name=True)
    assert "Night Harbor (1964)/" in tv("{show} ({year})/{code}", show=shared)
    assert "Night Harbor (1964)/" in tv("{show}/{code}", show=shared)


@pytest.mark.parametrize("pattern, expected", [
    ("{title} ({year}) - {edition}", "Up"), ("{title} [{edition}] x", "Up x"), ("{edition} - {title}", "Up"),
    ("{title}.{year}.{edition}", "Up"), ("{year}/{edition}/{title}", "Up"), ("{title} ({year}, {edition})", "Up"),
    ("({edition}) {title}_{year}_end", "Up_end")])
def test_what_surrounds_an_empty_keyword_goes_too(pattern, expected):
    assert film(pattern, Movie(1, "Up", None, "", None)) == f"Movies/{expected}.mkv"


def test_words_in_a_title_are_never_keywords():
    assert film("{title} {year}", Movie(1, "{year} \0 {title}", "1999", "", None)) == "Movies/{year} {title} 1999.mkv"


@pytest.mark.parametrize("title", ["???", "..", ""])
def test_a_title_that_cannot_be_a_name_is_refused(title):
    with pytest.raises(CannotName):
        film("{title} ({year})", Movie(1, title, "1999", "", None))


def test_nothing_leaves_the_fixed_folders():
    for title in ("../../x", "/etc", "a/../../b"):
        assert ".." not in film("{title}/{title}", Movie(1, title, None, "", None)).split("/")
        assert film("{title}/{title}", Movie(1, title, None, "", None)).count("/") == 2


def test_a_long_title_is_cut_but_never_the_number():
    name = tv("{show} - {title} - {code}", Pick((replace(ONE, title="é" * 300),))).split("/")[-1]
    assert len(name.encode()) <= 255 and name.endswith("- S01E01.mkv")


def test_parts_and_extras_get_their_places():
    assert tv("{show}/{code} {title}", Pick((TWO,), part=2)) == "TV Shows/Night Harbor/S01E02 - pt2.mkv"
    assert tv("{show} {code}", Pick(typed="Bloopers")) == "TV Shows/Night Harbor/Featurettes/Bloopers.mkv"
    assert film("{year}/{title}/{title}", typed="Bloopers") == "Movies/1999/The Violet/Featurettes/Bloopers.mkv"
    assert film("{title}", typed="Bloopers") == "Movies/The Violet (1999)/Featurettes/Bloopers.mkv"
    assert film("{title}", part=1) == "Movies/The Violet - pt1.mkv"


# --- what may be typed

@pytest.mark.parametrize("kind, typed, problem", [
    (EPISODE, "", "Type a pattern"), (EPISODE, "{seson} {code}", "Did you mean {season}?"),
    (EPISODE, "{edition}", "{edition} only works for movies."), (MOVIE, "{show}", "{show} only works for episodes."),
    (EPISODE, "{show}/{code", "missing its partner"), (EPISODE, "{show}\\{code}", "Use / for a folder"),
    (EPISODE, "{show}/", "after the last /"), (EPISODE, "{code}/{show}", "Add {code} to the file name"),
    (EPISODE, "x/{code}", "Add {show}"), (MOVIE, "{title}/{year}", "Add {title} to the file name"),
    (MOVIE, "../{title}", "Each folder’s name"), (MOVIE, "{title}" + "x" * 300, "up to 300"), (MOVIE, "{{title}}", "partner")])
def test_a_pattern_that_cannot_work_says_why(kind, typed, problem):
    assert problem in check(kind, typed).problem


@pytest.mark.parametrize("typed, kept", [
    (" /{Show} // { CODE }.mkv ", "{show}/{code}"), ("{show}\n{code}", "{show} {code}"), ("{show}.{code}", "{show}.{code}")])
def test_a_pattern_is_tidied(typed, kept):
    assert (check(EPISODE, typed).text, check(EPISODE, typed).problem) == (kept, "")


def test_warnings_do_not_stop_a_pattern():
    assert not check(EPISODE, STARTS["plex"][0]).warnings and not check(MOVIE, STARTS["jellyfin"][1]).warnings
    assert len(check(MOVIE, "{title}").warnings) == 2 and len(check(EPISODE, "{show} {code}").warnings) == 2


def test_every_keyword_gives_the_sample_the_list_shows():
    for one in KEYWORDS[EPISODE]:
        assert any(one.sample in name for _, files in examples(EPISODE, f"{{show}} {{code}} x{{{one.word}}}x") for _, name in files)
    for one in KEYWORDS[MOVIE]:
        assert any(f"x{one.sample}x" in name for _, files in examples(MOVIE, f"{{title}} x{{{one.word}}}x") for _, name in files)


# --- the page

@pytest.mark.parametrize("path, to", [("/setup/pattern", "/setup/folders"), ("/settings/naming/pattern", "/settings?saved=pattern")])
def test_a_pattern_is_built_and_saved(site, path, to):  # noqa: F811
    page = site.get(path).text
    assert STARTS["plex"][0] in page and "Night Show - S01E01 - Pilot.mkv" in words(page).replace(" .", ".")
    assert page.index('class="kbs"') < page.index(">Result<") < page.index("What the keywords mean")
    assert all(f'data-word="{one.typed}"' in page and f"<code>{one.typed}</code>" in page for some in KEYWORDS.values() for one in some)
    answer = save(site, path)
    assert answer.status_code == 303 and answer.headers["location"] == to
    assert [site.store.get_setting(name) for name in ("naming", "own_episode", "own_movie")] == ["own", *BOXES.values()]
    assert BOXES["movie"] in site.get(path).text


def test_a_mistake_saves_nothing_and_keeps_what_was_typed(site):  # noqa: F811
    answer = save(site, movie="{titel} <b>")
    assert answer.status_code == 409 and "Did you mean {title}?" in answer.text and "{titel} &lt;b&gt;" in answer.text
    assert 'aria-invalid="true"' in answer.text and BOXES["episode"] in answer.text
    assert site.store.get_setting("naming") is None and site.store.get_setting("own_episode") is None


def test_starting_from_an_app_can_be_taken_back(site):  # noqa: F811
    page = save(site, do="jellyfin").text
    assert STARTS["jellyfin"][1] in page and "Both boxes now have Jellyfin’s pattern." in page and "Put mine back" in page
    page = save(site, do="back", old_episode="{show} {code} old", old_movie="{title} old").text
    assert "{show} {code} old" in page and "{title} old" in page
    assert site.store.get_setting("naming") is None


def test_the_result_can_be_asked_for_alone(site):  # noqa: F811
    page = site.post("/pattern/example", data={"kind": "movie", "text": "{title} by {year}"}).text
    assert "Moth by 1995.mkv" in words(page) and "<html" not in page
    assert "partner" in site.post("/pattern/example", data={"kind": "movie", "text": "{title"}).text
    assert site.post("/pattern/example", data={"kind": "x"}).status_code == 400


def test_only_this_page_may_run_its_script(site):  # noqa: F811
    assert "script-src 'self'; connect-src 'self'" in site.get("/setup/pattern").headers["content-security-policy"]
    assert "script-src" not in site.get("/setup/app").headers["content-security-policy"]


def test_setup_leads_to_the_builder_only_for_ones_own(site):  # noqa: F811
    assert "My own pattern" in site.get("/setup/app").text
    answer = site.post("/setup/app", data={"value": "own"}, follow_redirects=False)
    assert answer.headers["location"] == "/setup/pattern" and site.store.get_setting("naming") is None


def test_a_pattern_that_is_gone_means_plex(site):  # noqa: F811
    site.store.set_setting("naming", "own")
    page = site.get("/settings/naming").text
    assert "Now: Plex" in page and re.search(r'value="plex"[^>]* checked', page)


def test_ones_pattern_stays_saved_and_the_change_says_what_it_means(site):  # noqa: F811
    use = lambda app: site.post("/settings/naming", data={"value": app}, follow_redirects=False).headers["location"]  # noqa: E731
    before = site.get("/settings/naming").text
    assert 'value="own"' not in before and "Build my pattern" in before and "Edit my pattern" not in before
    assert use("own") == "/settings/naming/pattern"  # from a page that was open before an update
    assert "Save and use" in site.get("/settings/naming/pattern").text
    save(site)
    assert "Save and use" not in site.get("/settings/naming/pattern").text
    page = site.get("/settings?saved=pattern").text
    assert "one show at a time" in words(page) and 'href="/fix">Fix names' in page
    assert "Set by your own pattern" in page and 'href="/settings/movies"' not in page
    assert "Set by your own pattern" in site.get("/settings/movies").text
    assert "Edit my pattern" in site.get("/settings/naming").text and 'id="eg-own"' in site.get("/settings/naming").text
    assert use("plex") == "/settings?saved=pattern" and use("jellyfin") == "/settings?saved=naming"
    assert use("own") == "/settings?saved=pattern" and site.store.get_setting("own_movie") == BOXES["movie"]


# --- moving files

def test_a_movie_goes_where_the_pattern_says(review):  # noqa: F811
    save(review.site)
    ids = [review.add("m.mkv", VIOLET, movie=True), review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)]
    approve(review, *ids)
    assert review.in_finished() == ["Movies/1999/The Violet [Long Cut].mkv", "Movies/1999/The Violet.mkv"]


def test_a_shared_folder_is_not_taken_for_another_movies(review):  # noqa: F811
    save(review.site)
    approve(review, review.add("a.mkv", VIOLET, movie=True))
    other = review.add("b.mkv", Movie(949, "Moth", "1999", "", 170), movie=True)
    assert "already holds a different" not in review.check(tick=[other]).html


def test_two_movies_with_one_name_never_replace_each_other(review):  # noqa: F811
    save(review.site, movie="{title}")
    ids = [review.add("m.mkv", VIOLET, movie=True), review.add(f"{LONG_CUT}.mkv", VIOLET, movie=True)]
    assert "Both would be named The Violet.mkv" in review.check(tick=ids).html


# --- another Finished folder

def test_a_new_finished_folder_says_that_old_videos_stay(site):  # noqa: F811
    old, new = site.data / "Finished", site.data / "Library"
    new.mkdir()
    send = lambda folder: words(site.post("/settings", data={"section": "finished", "folder": str(folder)}))  # noqa: E731
    assert "stay where they are" not in send(new)
    assert "stay where they are" not in send(old)
    (old / "Movies").mkdir()
    assert re.search(r"New files go there\. Videos already in .*Finished stay where they are\.", send(new))
    assert not list(new.glob("[!.]*"))
