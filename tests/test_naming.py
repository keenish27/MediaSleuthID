import unicodedata

import pytest

from mediasleuth.models import Episode, Movie, Pick, Show
from mediasleuth.naming import (JELLYFIN, PLEX, PLEX_FLAT, BadEdition, CannotName, clean, library_path, movie_names, movie_path,
                                name_key, tv_path)

AD = Show(7589, "Atlantic Lighthouses", "2003")


def ep(season, number, title):
    return Episode(season, number, title, "", None)


def path(show, *episodes, suffix=".mkv", **patterns):
    return str(tv_path(show, Pick(tuple(episodes)), suffix, **patterns))


def test_tv_path():
    assert path(AD, ep(4, 1, "Flight of the Pelican")) == (
        "TV Shows/Atlantic Lighthouses/Season 04/"
        "Atlantic Lighthouses - S04E01 - Flight of the Pelican.mkv")


def test_year_is_added_when_two_shows_share_a_name():
    orchid = Show(2316, "The Orchid", "2005", shares_name=True)
    assert path(orchid, ep(1, 1, "Pilot")) == (
        "TV Shows/The Orchid (2005)/Season 01/The Orchid (2005) - S01E01 - Pilot.mkv")


def test_shared_name_without_a_known_year():
    assert Show(1, "The Orchid", None, shares_name=True).label == "The Orchid"


def test_another_pattern():
    pattern = "{name_only} ({year})/{code} {title}"
    assert path(AD, ep(1, 2, "Fog Signal"), episode_name=pattern) == (
        "Atlantic Lighthouses (2003)/S01E02 Fog Signal.mkv")
    assert path(Show(1, "Show", None), ep(1, 2, "T"), episode_name=pattern) == "Show/S01E02 T.mkv"


def test_words_in_titles_are_not_filled_in():
    assert path(AD, ep(1, 1, "{show}")).endswith("S01E01 - {show}.mkv")


def test_specials():
    assert "/Season 00/" in path(AD, ep(0, 3, "Extra"))


def test_two_episodes():
    assert path(AD, ep(4, 2, "Second"), ep(4, 1, "First")).endswith(
        "/Season 04/Atlantic Lighthouses - S04E01-E02 - First + Second.mkv")


def test_a_part_of_an_episode_is_named_as_plex_asks():
    pick = Pick((ep(8, 18, "My Finale"),), part=2)
    name = "Atlantic Lighthouses - S08E18 - pt2.mkv"
    assert str(tv_path(AD, pick, ".mkv")) == f"TV Shows/Atlantic Lighthouses/Season 08/{name}"
    assert library_path("Atlantic Lighthouses", pick, ".mkv").name == name
    assert pick.codes == ("S08E18-pt2",)


@pytest.mark.parametrize("pick", [Pick((ep(4, 1, "A"),), part=9), Pick((ep(4, 1, "A"), ep(4, 2, "B")), part=1)])
def test_a_part_that_cannot_be_named(pick):
    with pytest.raises(CannotName):
        tv_path(AD, pick, ".mkv")


@pytest.mark.parametrize("second", [ep(4, 3, "C"), ep(5, 2, "B"), ep(4, 1, "A")])
def test_two_episodes_apart_or_in_two_seasons(second):
    with pytest.raises(CannotName):
        path(AD, ep(4, 1, "A"), second)


@pytest.mark.parametrize("typed", ["Bloopers", "Bloopers.mkv", "Bloopers.MKV"])
def test_typed_name(typed):
    assert str(tv_path(AD, Pick(typed=typed), ".mkv")) == (
        "TV Shows/Atlantic Lighthouses/Featurettes/Bloopers.mkv")


@pytest.mark.parametrize("given, safe", [
    ("Face/Off", "Face-Off"), ("Part: One", "Part - One"), ('What? "Now"', "What Now"),
    ("../../etc", "etc"), (".hidden", "hidden"), ("Wait...", "Wait"), ("a\x00b\n", "ab"),
    ("CON", "CON_"), ("nul.x", "nul_.x"), ("  two   spaces ", "two spaces"), ("S.O.B.s", "S.O.B.s"),
    ("a\u202eb", "ab"), (unicodedata.normalize("NFD", "Señor"), "Señor")])
def test_clean(given, safe):
    assert clean(given) == safe


@pytest.mark.parametrize("pick", [Pick(typed="???"), Pick(typed=" "), Pick(typed=".mkv"), Pick()])
def test_nothing_left_after_cleaning(pick):
    with pytest.raises(CannotName):
        tv_path(AD, pick, ".mkv")


def test_untitled_episode():
    assert path(AD, ep(1, 1, "???")).endswith("Atlantic Lighthouses - S01E01.mkv")


def test_long_title_is_shortened():
    name = tv_path(AD, Pick((ep(4, 1, "é" * 300),)), ".mkv").name
    assert len(name.encode()) <= 255
    assert name.startswith("Atlantic Lighthouses - S04E01 - éé") and name.endswith("é.mkv")
    assert len(tv_path(AD, Pick(typed="x" * 400), ".mkv").name.encode()) <= 255


def test_show_name_too_long_to_use():
    with pytest.raises(CannotName):
        path(Show(1, "x" * 300, None), ep(1, 1, "A"))


@pytest.mark.parametrize("bad", ["../../../etc", "/etc/passwd", "..", "a/../../b", "\\\\server\\x"])
def test_result_never_leaves_finished(bad):
    for made in (lambda: tv_path(Show(1, bad, bad, True), Pick((ep(1, 1, bad),)), ".mkv"),
                 lambda: tv_path(AD, Pick(typed=bad), ".mkv")):
        try:
            found = made()
        except CannotName:
            continue
        assert not found.is_absolute()
        assert found.parts[0] == "TV Shows" and len(found.parts) == 4
        assert not {"..", "", "."} & set(found.parts)


def test_name_key_ignores_capitals_and_accent_form():
    a = tv_path(AD, Pick(typed="SEÑOR"), ".mkv")
    b = tv_path(AD, Pick(typed=unicodedata.normalize("NFD", "señor")), ".mkv")
    assert a != b and name_key(a) == name_key(b)


def test_library_path_uses_the_folders_own_name():
    pick = Pick((ep(1, 33, "Title: One"),))
    assert str(library_path("Night Harbor", pick, ".mkv")) == (
        "Season 01/Night Harbor - S01E33 - Title - One.mkv")
    assert str(library_path("Night Harbor (1964)", pick, ".mkv")) == (
        "Season 01/Night Harbor (1964) - S01E33 - Title - One.mkv")


def test_typed_name_goes_to_featurettes():
    assert str(library_path("Night Harbor", Pick(typed="Behind the Scenes.mkv"), ".mkv")) == (
        "Featurettes/Behind the Scenes.mkv")


# --- movies

VIOLET = Movie(603, "The Violet", "1999", "", 136)


@pytest.mark.parametrize("movie, typed, expected", [
    (VIOLET, "", "Movies/The Violet (1999)/The Violet (1999).mkv"),
    (VIOLET, "Bloopers", "Movies/The Violet (1999)/Featurettes/Bloopers.mkv"),
    (VIOLET, "Bloopers.mkv", "Movies/The Violet (1999)/Featurettes/Bloopers.mkv"),
    (Movie(1, "Abbot: Part/Two?", None, "", None), "", "Movies/Abbot - Part-Two/Abbot - Part-Two.mkv"),
    (Movie(2, "Up", "2009", "", 96), "", "Movies/Up (2009)/Up (2009).mkv"),
])
def test_movie_path(movie, typed, expected):
    assert str(movie_path(movie, ".mkv", typed)) == expected


@pytest.mark.parametrize("options, expected", [
    ({}, "Movies/The Violet (1999).mkv"),
    ({"part": 2}, "Movies/The Violet (1999)/The Violet (1999) - pt2.mkv"),
    ({"typed": "Bloopers"}, "Movies/The Violet (1999)/Featurettes/Bloopers.mkv"),
])
def test_movie_path_straight_in_movies(options, expected):
    assert str(movie_path(VIOLET, ".mkv", names=PLEX_FLAT, **options)) == expected


def test_part_has_the_same_name_in_both_layouts():
    assert movie_path(VIOLET, ".mkv", part=1) == movie_path(VIOLET, ".mkv", part=1, names=PLEX_FLAT)


@pytest.mark.parametrize("names", [PLEX, PLEX_FLAT, JELLYFIN])
@pytest.mark.parametrize("title", ["???", "...", "", "x" * 300])
def test_movie_without_a_usable_title_cannot_be_named(title, names):
    with pytest.raises(CannotName):
        movie_path(Movie(1, title, "1999", "", None), ".mkv", names=names)


def test_extra_needs_a_usable_name():
    with pytest.raises(CannotName):
        movie_path(VIOLET, ".mkv", "...")


def test_long_extra_name_is_shortened():
    assert len(movie_path(VIOLET, ".mkv", "y" * 300).name) == 255


def test_part_and_typed_name_together_are_refused():
    with pytest.raises(CannotName, match="not both"):
        movie_path(VIOLET, ".mkv", "Bloopers", part=1)


@pytest.mark.parametrize("part", [0, 9])
def test_part_outside_one_to_eight_is_refused(part):
    with pytest.raises(CannotName):
        movie_path(VIOLET, ".mkv", part=part)


LONG_CUT = "The Violet (1999) {edition-Long Cut}"


@pytest.mark.parametrize("options, expected", [
    ({}, f"Movies/{LONG_CUT}/{LONG_CUT}.mkv"),
    ({"names": PLEX_FLAT}, f"Movies/{LONG_CUT}.mkv"),
    ({"part": 2}, f"Movies/{LONG_CUT}/{LONG_CUT} - pt2.mkv"),
    ({"part": 2, "names": PLEX_FLAT}, f"Movies/{LONG_CUT}/{LONG_CUT} - pt2.mkv"),
    ({"typed": "Bloopers"}, f"Movies/{LONG_CUT}/Featurettes/Bloopers.mkv"),
])
def test_edition_goes_on_the_folder_and_the_file(options, expected):
    assert str(movie_path(VIOLET, ".mkv", edition="Long Cut", **options)) == expected


@pytest.mark.parametrize("edition, name", [
    ("x" * 32, "x" * 32), ("Cut: {one/two}", "Cut - one-two"), ("../Up", "Up"), ("{title}", "title")])
def test_edition_is_made_safe(edition, name):
    assert movie_path(VIOLET, ".mkv", edition=edition).stem == f"The Violet (1999) {{edition-{name}}}"


@pytest.mark.parametrize("edition", ["x" * 33, "???", "{}"])
@pytest.mark.parametrize("names", [PLEX, JELLYFIN])
def test_edition_that_cannot_be_used_is_refused(edition, names):
    with pytest.raises(BadEdition):
        movie_path(VIOLET, ".mkv", edition=edition, names=names)


@pytest.mark.parametrize("options, expected", [
    ({}, "The Violet (1999).mkv"),
    ({"part": 2}, "The Violet (1999) - pt2.mkv"),
    ({"typed": "Bloopers"}, "Featurettes/Bloopers.mkv"),
    ({"edition": "Long Cut"}, "The Violet (1999) - Long Cut.mkv"),
    ({"edition": "Long Cut", "part": 2}, "The Violet (1999) - Long Cut - pt2.mkv"),
    ({"edition": "Long Cut", "typed": "Bloopers"}, "Featurettes/Bloopers.mkv"),
    ({"edition": "Cut: {one/two}"}, "The Violet (1999) - Cut - one-two.mkv"),
])
def test_jellyfin_keeps_every_edition_in_one_folder(options, expected):
    assert str(movie_path(VIOLET, ".mkv", names=JELLYFIN, **options)) == f"Movies/The Violet (1999)/{expected}"


def test_names_without_an_edition_are_the_same_for_both_apps():
    for options in ({}, {"part": 2}, {"typed": "Bloopers"}):
        assert movie_path(VIOLET, ".mkv", names=JELLYFIN, **options) == movie_path(VIOLET, ".mkv", **options)


@pytest.mark.parametrize("app, own_folder, names", [
    (None, True, PLEX), ("plex", True, PLEX), ("plex", False, PLEX_FLAT), (None, False, PLEX_FLAT),
    ("jellyfin", True, JELLYFIN), ("jellyfin", False, JELLYFIN)])
def test_movie_filing_counts_only_for_plex(app, own_folder, names):
    assert movie_names(app, own_folder) is names


def test_titles_in_words():
    assert (VIOLET.code, VIOLET.short, VIOLET.label) == ("movie-603", "The Violet (1999)", "The Violet (1999)")
    assert Movie(1, "Foo", None, "", None).short == "Foo"
    episode = ep(4, 1, "Pilot")
    assert (episode.short, episode.label) == ("S04E01", "S04E01 Pilot")


@pytest.mark.parametrize("pick, codes, seen", [
    (Pick((VIOLET,)), ("movie-603",), "movie-603"),
    (Pick((VIOLET,), part=2), ("movie-603-pt2",), "movie-603-pt2"),
    (Pick((VIOLET,), "Bloopers"), (), "movie-603: Bloopers"),
    (Pick((VIOLET,), part=2, edition="Long Cut"), ("movie-603-{long cut}-pt2",), "movie-603-{long cut}-pt2"),
    (Pick((VIOLET,), "Bloopers", edition="Long Cut"), (), "movie-603-{long cut}: Bloopers"),
    (Pick((ep(4, 1, "A"), ep(4, 2, "B"))), ("S04E01", "S04E02"), "S04E01+S04E02"),
    (Pick(typed="Bloopers"), (), "Bloopers"),
])
def test_codes_of_a_movie_a_part_and_an_extra(pick, codes, seen):
    assert (pick.codes, pick.seen) == (codes, seen)
