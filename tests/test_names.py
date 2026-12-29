import pytest

from mediasleuth.names import edition_from, guesses_from, movie_guesses, parse_folder_name, part_of


@pytest.mark.parametrize("name,expected", [
    ("ATLANTIC_LIGHTHOUSES_S4D1", ("ATLANTIC LIGHTHOUSES", 4, "1")),
    ("Atlantic Lighthouses S4 D1", ("Atlantic Lighthouses", 4, "1")),
    ("Atlantic Lighthouses Season 4 Disc 1", ("Atlantic Lighthouses", 4, "1")),
    ("Atlantic Lighthouses - Season 4 - Disc 1", ("Atlantic Lighthouses", 4, "1")),
    ("ASHTON_FAM_VOL1_D1A", ("ASHTON FAM", None, "1A")),
    ("THE_X_FILES_S10D2", ("THE X FILES", 10, "2")),
    ("24_S1D1", ("24", 1, "1")),
    ("Lantern", ("Lantern", None, None)),
])
def test_parse_folder_name(name, expected):
    g = parse_folder_name(name)
    assert (g.show, g.season, g.disc) == expected


@pytest.mark.parametrize("name, expected", [
    ("The Violet (1999)", [("The Violet", "1999")]),
    ("The Violet [1999] extra words", [("The Violet", "1999")]),
    ("THE_VIOLET_D1", [("THE VIOLET", None)]),
    ("THE_VIOLET_DISC_2", [("THE VIOLET", None)]),
    ("The.Violet.1999.1080p.BluRay.x264", [("The Violet", "1999")]),
    ("The Violet 1080p", [("The Violet", None)]),
    ("The Violet_t00", [("The Violet", None)]),
    ("Mr. & Mrs. Smith (2005)", [("Mr. & Mrs. Smith", "2005")]),
    ("2001 A Space Odyssey (1968)", [("2001 A Space Odyssey", "1968")]),
    ("1917", [("1917", None)]),
    ("Apollo 13", [("Apollo 13", None)]),
    ("Blade Runner 2049", [("Blade Runner 2049", None)]),
    ("Wonder Woman 1984", [("Wonder Woman 1984", None), ("Wonder Woman", "1984")]),
    *[(name, []) for name in ("title_t00", "title00", "D1_t00", "B5_t00", "t01", "DISC_1", "VIDEO_TS",
                              "Movies", "movie", "1080p", "???", "")],
])
def test_movie_guesses(name, expected):
    assert [(g.title, g.year) for g in movie_guesses(name)] == expected


@pytest.mark.parametrize("name", ["Deleted Scenes", "Behind.the.Scenes", "Bloopers", "trailer 2", "Gag Reel",
                                  "Making Of", "Featurette", "Special Features"])
def test_names_of_extras_are_not_movie_titles(name):
    assert movie_guesses(name) == ()


def test_movies_with_such_words_in_their_titles_are_kept():
    assert [movie_guesses(name)[0].title for name in ("The Interview", "Trailer Park Boys The Movie")] == [
        "The Interview", "Trailer Park Boys The Movie"]


def test_a_single_letter_counts_only_when_nothing_else_is_known():
    assert [g.title for g in guesses_from(["a", "FARGO"])] == ["FARGO"]
    assert [g.title for g in guesses_from(["M"])] == ["M"]
    assert [g.title for g in guesses_from(["Moth", "Vienna"])] == ["Moth", "Vienna"]


@pytest.mark.parametrize(("name", "part"), [
    ("Quiet Harbor (1999) - part 1", 1), ("Quiet Harbor (1999) {edition-Long Cut} - part 2", 2),
    ("Quiet Harbor (1999) - pt2", 2), ("Quiet Harbor CD1", 1), ("quiet.harbor.cd2", 2), ("Quiet_Harbor_CD_3", 3),
    ("Quiet Harbor", None), ("Quiet Harbor Part 2", None), ("Quiet Harbor - Part 2 (1999)", None),
    ("Quiet Harbor Part 2 (1999)", None), ("Quiet Harbor (1999)", None), ("Quiet Harbor CD0", None),
    ("ABCD1", None)])
def test_part_is_read_from_a_name_but_not_from_a_title(name, part):
    assert part_of(name) == part


@pytest.mark.parametrize(("name", "edition", "guesses"), [
    ("Moth (1995) {edition-Extended Edition}", "Extended Edition", [("Moth", "1995")]),
    ("Moth {Edition-The long one} (1995)", "The long one", [("Moth", "1995")]),
    ("Moth (1995) {edition-Extended Edition} - part 2", "Extended Edition", [("Moth", "1995")]),
    ("Moth (1995) Extended Edition - pt1", "Extended Edition", [("Moth", "1995")]),
    ("Moth (1995) [Unrated]", "Unrated", [("Moth", "1995")]),
    ("Moth (1995) Final Cut", "Final Cut", [("Moth", "1995")]),
    ("Moth.1995.1080p.Extended.x264", "Extended", [("Moth", "1995")]),
    ("Moth Extended Edition", "Extended Edition", [("Moth", None), ("Moth Extended Edition", None)]),
    ("MOTH_DIRECTORS_CUT_t00", "Director's Cut", [("MOTH", None), ("MOTH DIRECTORS CUT", None)]),
    ("Moth - Director’s Cut (1995)", "Director's Cut", [("Moth", "1995"), ("Moth - Director’s Cut", "1995")]),
    ("Moth 25th Anniversary Edition 1080p", "25th Anniversary Edition",
     [("Moth", None), ("Moth 25th Anniversary Edition", None)]),
    ("Extended Edition", "Extended Edition", []),
])
def test_edition_is_read_and_left_out_of_the_title(name, edition, guesses):
    assert edition_from([name]) == edition
    assert [(g.title, g.year) for g in movie_guesses(name)] == guesses


@pytest.mark.parametrize("name", [
    "The Final Cut (2004)", "The Final Cut", "Uncut (1997)", "Uncut Harbor (2019)", "Director's Cut (2016)",
    "The Special Edition", "Moth (1995) Extended Scenes", "Moth (1995) - Theatrical Trailer", "Moth (1995)",
    "Moth 2049", "Moth (1995) {edition-}", "title_t00"])
def test_other_words_are_not_an_edition(name):
    assert edition_from([name]) == ""


def test_a_files_own_edition_comes_before_its_folders():
    assert edition_from(["Moth Unrated Cut", "Moth (1995) Extended Edition"]) == "Unrated Cut"
    assert edition_from(["title_t00", "Moth (1995) Extended Edition"]) == "Extended Edition"
