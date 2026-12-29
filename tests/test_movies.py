"""Judging which movie a file is, without files or network."""

from dataclasses import replace

import pytest

from helpers import another, talk
from mediasleuth.models import Credit, FileClues, MatchResult, Movie, Reference, ScreenLine
from mediasleuth.movies import ANOTHER_EDITION, judge, next_download, settle_copies

NOT_CONFIRMED = "Not confirmed."


def movie(id, title, runtime=None, director="", writer="", year="1999"):
    credits = tuple(Credit(name, role) for name, role in ((director, "director"), (writer, "writer")) if name)
    return Movie(id, title, year, "", runtime, credits)


def shown(*lines, credits=()):
    """Lines of one frame, and then a frame for each credit."""
    found = [ScreenLine(text, 2.0) for text in lines]
    for number, (label, name) in enumerate(credits, 2):
        found += [ScreenLine(label, number * 2.0), ScreenLine(name, number * 2.0)]
    return tuple(found)


def by(director, writer):
    return ("written by", writer), ("directed by", director)


def file(minutes, screen=(), said="", spoken=""):
    return FileClues(minutes * 60, said, None, screen, spoken)


def run(clues, *candidates, **references):
    """`references` are given as m2="srt" for movie 2, or m2=("srt", "release name")."""
    saved = {f"movie-{key[1:]}": [Reference(*(value if isinstance(value, tuple) else (value, "R")))]
             for key, value in references.items()}
    return judge("/in/a.mkv", clues, candidates, saved)


def verdict(result):
    return "strong" if result.strong else "likely" if result.likely else "unsure"


HARBOR = movie(1, "Quiet Harbor", 120, "Dee Quillaaa", "Wyn Quillbbb")
OTHER = movie(2, "Loud Mountain", 95, "Ann Marshccc", "Bob Marshddd")
HARBOR_CREDITS = by("Dee Quillaaa", "Wyn Quillbbb")


# --- title, credits and length

def test_clear_title_and_length_is_strong():
    result = run(file(121, shown("QUIET HARBOR")), OTHER, HARBOR)
    assert (verdict(result), result.episode, result.file_key) == ("strong", HARBOR, "/in/a.mkv")
    assert result.duration_s == 121 * 60 and {c.kind for c in result.clues} == {"title", "length"}


def test_clear_title_and_credits_is_strong_for_a_longer_cut():
    result = run(file(160, shown("QUIET HARBOR", credits=HARBOR_CREDITS)), HARBOR, OTHER)
    assert (verdict(result), result.episode) == ("strong", HARBOR)


def test_clear_title_alone_is_likely():
    result = run(file(140, shown("QUIET HARBOR")), HARBOR, OTHER)
    assert (verdict(result), result.episode) == ("likely", HARBOR) and result.reason.endswith(NOT_CONFIRMED)


def test_one_word_title_needs_credits():
    abbot = replace(HARBOR, title="Abbot")
    assert verdict(run(file(120, shown("ABBOT")), abbot, OTHER)) == "likely"
    assert verdict(run(file(120, shown("ABBOT", credits=HARBOR_CREDITS)), abbot, OTHER)) == "strong"


def test_credits_and_length_are_only_likely():
    result = run(file(120, shown(credits=HARBOR_CREDITS)), HARBOR, OTHER)
    assert (verdict(result), result.episode) == ("likely", HARBOR) and result.reason.endswith(NOT_CONFIRMED)


def test_wrong_name_with_the_same_writer_director_and_length_is_not_strong():
    named = movie(1, "Juniper Grey", 154, "Quentin Fairbanks", "Quentin Fairbanks")
    really = file(154, shown(credits=by("Quentin Fairbanks", "Quentin Fairbanks")))
    assert verdict(run(really, named)) != "strong"


def test_name_and_length_alone_are_unsure_with_a_guess():
    result = run(file(120), OTHER, HARBOR)
    assert (verdict(result), result.episode) == ("unsure", HARBOR)
    assert result.reason == ("Nothing in the video says which movie this is. "
                             "This guess comes from its name and length.")


def test_guess_can_have_no_runtime():
    unknown = replace(HARBOR, runtime_min=None)
    assert run(file(10), OTHER, unknown).episode == unknown


# --- sequels and remakes

def test_missed_sequel_number_is_not_strong():
    first, second = movie(1, "Iron Man", 126), movie(2, "Iron Man 2", 124)
    assert verdict(run(file(124.5, shown("IRON MAN")), first, second)) == "likely"


def test_number_on_its_own_line_picks_the_sequel():
    first, second = movie(1, "Toy Story", 81), movie(2, "Toy Story 2", 92)
    result = run(file(92, shown("TOY STORY", "2")), first, second)
    assert (verdict(result), result.episode) == ("strong", second)


def test_near_title_loses_to_the_exact_one():
    first, second = movie(1, "Abbot", 117), movie(2, "Abbots", 137)
    assert run(file(137, shown("ABBOTS")), first, second).episode == second
    assert run(file(117, shown("ABBOT")), first, second).episode == first


OLD = movie(1, "Quiet Night", 91, "Dee Quillaaa", "Wyn Quillbbb", "1978")
NEW = movie(2, "Quiet Night", 109, "Ann Marshccc", "Bob Marshddd", "2007")
NEW_CREDITS = by("Ann Marshccc", "Bob Marshddd")


def test_remakes_with_one_title_are_told_apart_by_credits():
    result = run(file(109, shown("QUIET NIGHT", credits=NEW_CREDITS)), OLD, NEW)
    assert (verdict(result), result.episode) == ("strong", NEW)


def test_length_only_makes_one_of_two_remakes_likely():
    result = run(file(109, shown("QUIET NIGHT")), OLD, NEW)
    assert (verdict(result), result.episode) == ("likely", NEW)
    assert verdict(run(file(100, shown("QUIET NIGHT")), OLD, NEW)) == "unsure"
    assert verdict(run(file(109, shown("QUIET NIGHT")), OLD, NEW, replace(NEW, tmdb_id=3))) == "unsure"
    assert verdict(run(file(109, shown("QUIET NIGHT", credits=by("Dee Quillaaa", "Bob Marshddd"))),
                       OLD, NEW)) != "strong"


def test_length_of_one_remake_does_not_beat_the_credits_of_another():
    result = run(file(91, shown("QUIET NIGHT", credits=NEW_CREDITS)), OLD, NEW)
    assert verdict(result) != "strong"


def test_obscure_movies_with_the_same_title_or_no_credits_do_not_block_a_match():
    moth = movie(1, "Moth", 170, "Dee Quillaaa", "Wyn Quillbbb")
    others = (movie(2, "Moth", 101, "Ann Marshccc", "Bob Marshddd"), movie(3, "Moth"),
              movie(4, "Big Moth Wave", 110))
    result = run(file(170, shown("MOTH", credits=HARBOR_CREDITS)), *others, moth)
    assert (verdict(result), result.episode) == ("strong", moth)


@pytest.mark.parametrize("sequel", [movie(2, "Harbor II", 119), movie(2, "Harbor II"),
                                    movie(2, "Return to Harbor", 119, "Dee Quillaaa", "Wyn Quillbbb")])
def test_possible_sequel_blocks_a_shared_title(sequel):
    first, other = movie(1, "Harbor", 120, "Dee Quillaaa", "Wyn Quillbbb"), movie(3, "Harbor", 80)
    assert verdict(run(file(120, shown("HARBOR", credits=HARBOR_CREDITS)), first, sequel, other)) != "strong"


def test_short_films_with_the_same_title_are_no_rivals_of_a_long_file():
    short = movie(2, "Quiet Harbor", 4)
    result = run(file(121, shown("QUIET HARBOR")), HARBOR, short)
    assert (verdict(result), result.episode) == ("strong", HARBOR)


def test_half_a_movie_is_not_a_shorter_one_with_the_same_title():
    long, short = movie(1, "Quiet Field", 254), movie(2, "Quiet Field", 86)
    assert verdict(run(file(127, shown("QUIET FIELD")), long, short)) == "unsure"


def test_extra_is_not_a_short_film_with_the_same_title():
    assert verdict(run(file(6, shown("QUIET HARBOR")), HARBOR, movie(2, "Quiet Harbor", 6))) == "unsure"


def test_credits_of_a_whole_series_name_no_movie():
    series = [replace(HARBOR, tmdb_id=n, title=f"Harbor {word}", runtime_min=100 + 20 * n)
              for n, word in enumerate(("One", "Two", "Three"), 1)]
    result = run(file(140, shown(credits=HARBOR_CREDITS)), *series)
    assert verdict(result) == "unsure" and result.episode == series[1]


def test_movie_without_credits_on_tmdb_is_not_ruled_out():
    unknown = replace(OTHER, credits=())
    assert verdict(run(file(120, shown(credits=HARBOR_CREDITS)), HARBOR, unknown)) == "unsure"


def test_unknown_runtime_never_backs_up_a_title():
    assert verdict(run(file(120, shown("QUIET HARBOR")), replace(HARBOR, runtime_min=None), OTHER)) == "likely"
    assert verdict(run(file(120, shown("QUIET HARBOR")), HARBOR, replace(OTHER, runtime_min=None))) == "likely"


def test_unknown_length_of_the_file_never_backs_up_a_title():
    clues = FileClues(None, "", None, shown("QUIET HARBOR"))
    assert verdict(run(clues, HARBOR)) == "likely"


def test_length_of_a_sequel_stops_its_missed_number_from_being_strong():
    first = movie(1, "Quiet Harbor", 120, "Dee Quillaaa", "Wyn Quillbbb")
    second = movie(2, "Quiet Harbor II", 95, "Dee Quillaaa", "Bob Marshddd")
    result = run(file(95, shown("QUIET HARBOR", credits=HARBOR_CREDITS)), first, second)
    assert verdict(result) != "strong"


def test_extra_named_like_a_short_film_is_not_strong():
    short = movie(3, "Making the Harbor", 12)
    assert verdict(run(file(11.5, shown("MAKING THE HARBOR")), HARBOR, short)) == "likely"


def test_short_file_downloads_nothing_for_a_movie_of_unknown_length():
    unknown = replace(OTHER, runtime_min=None)
    assert next_download(file(8, said=talk(5)), [HARBOR, unknown], {}, ()) is None
    assert next_download(file(95, said=talk(5)), [HARBOR, unknown], {}, ()) is not None


# --- clues against each other

def test_title_and_subtitles_that_disagree_are_unsure():
    result = run(file(120, shown("QUIET HARBOR"), talk(5)), HARBOR, OTHER, m2=talk(5))
    assert verdict(result) == "unsure"
    assert result.reason == ("The clues disagree. Title card: Quiet Harbor (1999). "
                             "Dialogue: Loud Mountain (1999).")


def test_credits_that_rule_out_the_title_make_it_unsure():
    result = run(file(95, shown("LOUD MOUNTAIN", credits=HARBOR_CREDITS)), HARBOR, OTHER)
    assert verdict(result) == "unsure" and "The clues disagree" in result.reason
    result = run(file(95, shown("LOUD MOUNTAIN", credits=HARBOR_CREDITS)), HARBOR,
                 replace(HARBOR, tmdb_id=3, title="Quiet Harbor Returns"), OTHER)
    assert verdict(result) == "unsure" and "The clues disagree" in result.reason
    assert "movie-" not in result.reason


# --- known subtitles

@pytest.mark.parametrize("heard", [{"said": talk(5)}, {"spoken": talk(5)}])
def test_matching_subtitles_with_the_title_in_their_name_are_strong(heard):
    result = run(file(160, **heard), HARBOR, OTHER, m1=(another(5), "Quiet.Harbor.1999.DVDRip"), m2=talk(9))
    assert (verdict(result), result.episode) == ("strong", HARBOR)
    assert result.dialogue > 0.55 and result.runner_up in (None, OTHER)


def test_matching_subtitles_with_the_right_length_are_strong():
    assert verdict(run(file(120, said=talk(5)), HARBOR, OTHER, m1=talk(5))) == "strong"


def test_matching_subtitles_without_backing_are_likely():
    result = run(file(160, said=talk(5)), HARBOR, OTHER, m1=talk(5))
    assert (verdict(result), result.episode) == ("likely", HARBOR) and result.reason.endswith(NOT_CONFIRMED)


def test_subtitles_of_a_different_length_are_likely():
    result = run(file(120, said=talk(5, 600)), HARBOR, OTHER, m1=talk(5, 1200))
    assert verdict(result) == "likely"


def test_subtitles_that_match_two_movies_name_neither():
    result = run(file(160, said=talk(5)), HARBOR, OTHER, m1=talk(5), m2=another(5))
    assert verdict(result) == "unsure"


def test_best_of_two_saved_versions_counts():
    saved = {"movie-1": [Reference(talk(8), "A"), Reference(talk(5), "B")]}
    assert judge("k", file(120, said=talk(5)), [HARBOR, OTHER], saved).strong


# --- lengths that can't be right

def test_short_extra_is_unsure_and_has_no_guess():
    result = run(file(6), HARBOR, OTHER)
    assert (verdict(result), result.episode) == ("unsure", None)
    assert result.reason == ("None of the movies found has about this length. "
                             "It may be an extra, or one part of a movie.")


def test_extra_that_shows_the_title_is_unsure():
    result = run(file(6, shown("QUIET HARBOR", credits=HARBOR_CREDITS)), HARBOR, OTHER)
    assert (verdict(result), result.episode) == ("unsure", HARBOR)
    assert result.reason == "Much shorter than this movie. It may be an extra, or one part of it."


def test_file_that_runs_much_longer_is_unsure():
    result = run(file(240, shown("QUIET HARBOR", credits=HARBOR_CREDITS)), HARBOR, OTHER)
    assert (verdict(result), result.reason) == ("unsure", "Much longer than this movie. It may hold two.")


def test_no_candidates_gives_no_guess():
    result = run(file(120, shown("QUIET HARBOR")))
    assert (verdict(result), result.episode) == ("unsure", None)


def test_unreadable_file_is_unsure_and_says_so():
    result = run(FileClues(None, "", "Couldn't read this file"), HARBOR)
    assert (verdict(result), result.reason) == ("unsure", "Couldn't read this file")


# --- what to download

def test_download_goes_to_the_named_movie_then_the_closest_length():
    third = movie(3, "Third Film", 118)
    clues = file(119, shown("LOUD MOUNTAIN"), talk(5))
    order, tried = [], {}
    while (wanted := next_download(clues, [HARBOR, OTHER, third], tried, ())) is not None:
        order.append(wanted.tmdb_id)
        tried[wanted.code] = [Reference(talk(90 + wanted.tmdb_id), "R")]
    assert order == [2, 1, 3]


def test_unavailable_movies_are_not_asked_for():
    clues = file(119, said=talk(5))
    assert next_download(clues, [HARBOR, OTHER], {}, {"movie-1"}) == OTHER
    assert next_download(clues, [HARBOR], {}, {"movie-1"}) is None


@pytest.mark.parametrize("clues", [file(6, said=talk(5)), file(240, said=talk(5)), file(120),
                                   file(120, said=talk(5, 200))])
def test_no_download_for_a_short_file_or_little_dialogue(clues):
    assert next_download(clues, [HARBOR, OTHER], {}, ()) is None


def test_no_download_once_subtitles_match():
    assert next_download(file(160, said=talk(5)), [HARBOR, OTHER], {"movie-1": [Reference(talk(5), "R")]},
                         ()) is None


def test_no_download_for_a_strong_match():
    assert next_download(file(120, shown("QUIET HARBOR"), talk(5)), [HARBOR, OTHER], {}, ()) is None


# --- two files of one movie

def matched(name, strong=True, found=HARBOR):
    return MatchResult(f"/in/{name}", found, strong, 0.0, None, 0.0, "why", not strong)


def test_two_files_of_one_movie_name_each_other():
    a, b, c = settle_copies([matched("a.mkv"), matched("b.mkv"), matched("c.mkv", found=OTHER)], {})
    assert [verdict(r) for r in (a, b, c)] == ["unsure", "unsure", "strong"]
    assert (a.reason, b.reason) == (f"Same movie as b.mkv. {ANOTHER_EDITION}", f"Same movie as a.mkv. {ANOTHER_EDITION}") and a.episode == HARBOR


def test_strong_file_keeps_its_movie_from_a_likely_one():
    a, b = settle_copies([matched("a.mkv", strong=False), matched("b.mkv")], {})
    assert (verdict(a), a.reason, verdict(b)) == ("unsure", f"Same movie as b.mkv. {ANOTHER_EDITION}", "strong")


def test_two_editions_of_one_movie_are_not_copies():
    results = [matched("a.mkv"), matched("b.mkv"), matched("c.mkv")]
    assert settle_copies(results[:2], {"/in/b.mkv": "Extended Edition"}) == results[:2]
    a, b, c = settle_copies(results, {"/in/b.mkv": "Extended Edition", "/in/c.mkv": "extended edition"})
    assert a.strong and (b.reason, c.reason) == (f"Same movie as c.mkv. {ANOTHER_EDITION}", f"Same movie as b.mkv. {ANOTHER_EDITION}")


def test_unsure_guesses_are_left_alone():
    guess = replace(matched("a.mkv"), strong=False)
    assert settle_copies([guess, matched("b.mkv")], {})[0] == guess


def test_copies_in_two_folders_are_named_with_their_folder():
    a, _ = settle_copies([matched("one/a.mkv"), matched("two/a.mkv")], {})
    assert a.reason == f"Same movie as two/a.mkv. {ANOTHER_EDITION}"


def test_title_with_one_word_on_each_line_is_read():
    fight = movie(1, "Fight of the Harbors", 118)
    result = run(file(118, shown("FIGHT", "OF", "THE", "HARBORS")), fight, OTHER)
    assert (verdict(result), result.episode) == ("strong", fight)
    assert run(file(118, shown("A LOW FILM", "FIGHT", "OF", "THE", "HARBORS", "1981")), fight, OTHER).strong


def test_scattered_letters_do_not_make_a_title():
    assert verdict(run(file(120, shown("H", "A", "R", "B", "O", "R")), replace(HARBOR, title="Harbor"), OTHER)) == "unsure"
