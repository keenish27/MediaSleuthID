import pytest

from mediasleuth.names import guesses_from, movie_guesses, parse_folder_name, part_of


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
