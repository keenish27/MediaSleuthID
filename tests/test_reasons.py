"""What stands beside Strong, Likely and Unsure: the reason in words, with what its number measures."""

import pytest

from mediasleuth.models import Clue, Episode, FileClues, MatchResult, Movie
from mediasleuth.review import reason_of

E1, E2 = Episode(1, 1, "Pilot", "", 22), Episode(1, 2, "Fog Signal", "", 22)
MOTH = Movie(949, "Moth", "1995", "A thief.", 170)
HEARD = FileClues(1320.0, "", None, (), "1\n00:00:01,000 --> 00:00:02,000\nhello there\n")
SILENT, UNREAD = FileClues(1320.0, "", None, (), ""), FileClues(1320.0, "", None, (), None)
TITLE = Clue("title", "S01E01", "“Pilot” is on screen", True)
SUBTITLES = Clue("subtitles", "S01E01", "91% of the dialogue matches known subtitles", True)
SUMMARY = Clue("summary", "S01E01", "67% of the summary's words are spoken", False)
CREDITS = Clue("credits", "S01E01", "Written by A; directed by B", False)


def said(kind, *clues, title=E1, clued=HEARD, reason="", **more):
    return reason_of(MatchResult("a", title, kind == "strong", more.pop("dialogue", 0.0), more.pop("second", None),
                                 more.pop("second_dialogue", 0.0), reason, kind == "likely", clues, 1320.0), clued)


def test_a_number_says_what_it_measures():
    assert said("strong", SUBTITLES) == "91% of the dialogue matches this episode’s subtitles."
    assert said("likely", SUMMARY) == ("67% of the words in this episode’s summary are spoken. "
                                       "That alone isn’t enough to be sure.")


def test_clues_that_agree_are_all_named():
    assert said("strong", TITLE, CREDITS, Clue("length", "S01E01", "x", False)) == (
        "“Pilot” is on screen. The credits on screen fit this episode.")
    assert said("strong", TITLE, SUBTITLES).count(".") == 2


def test_a_clue_for_another_episode_is_left_out():
    assert "67%" not in said("strong", TITLE, Clue("summary", "S01E02", "67% of the summary's words are spoken", False))


@pytest.mark.parametrize("ending", ["but nothing else backs it up", "but they are a different length",
                                    "but similar episodes weren't compared"])
def test_a_doubt_is_said_once(ending):
    clue = Clue("subtitles", "S01E01", f"58% of the dialogue matches known subtitles, {ending}", False)
    assert said("likely", clue) == f"58% of the dialogue matches this episode’s subtitles, {ending}.".replace("'", "’")


def test_movies_are_called_movies():
    title = Clue("title", "movie-949", "“Moth” is on screen", True)
    length = Clue("length", "movie-949", "x", False)
    assert said("strong", title, length, title=MOTH) == "“Moth” is on screen. The length fits this movie."
    clue = Clue("subtitles", "movie-949", "91% of the dialogue matches the known subtitles of Moth (1995)", True)
    assert said("strong", clue, title=MOTH) == "91% of the dialogue matches this movie’s subtitles."


@pytest.mark.parametrize("reason", ["Dialogue didn't match any episode well", "No known subtitles have been compared yet"])
def test_nothing_to_compare_says_so(reason):
    assert said("unsure", title=None, clued=SILENT, reason=reason) == "This video has no speech or subtitles to check."
    assert said("unsure", title=None, clued=UNREAD, reason=reason) == (
        "This video has no subtitles to check, and the app hasn’t listened to it.")


def test_the_only_episode_left_is_still_named_without_anything_to_check():
    assert said("unsure", clued=SILENT, reason="It's the only episode left") == (
        "This video has no speech or subtitles to check. It’s the only episode left.")


def test_unsure_says_how_close_it_was():
    assert said("unsure", reason="Two episodes scored too close together", dialogue=0.41, second=E2,
                second_dialogue=0.39) == (
        "Two episodes fit almost equally well: S01E01 has 41% of the dialogue in common, and S01E02 has 39%.")
    assert said("unsure", reason="Dialogue didn't match any episode well", dialogue=0.12) == (
        "Only 12% of the dialogue matches this episode’s subtitles.")


def test_any_other_reason_stays_as_it_is():
    assert said("unsure", reason="Same episode as b.mkv") == "Same episode as b.mkv."
    assert said("strong", reason="Separate clues agree: x") == "Separate clues agree: x."  # saved before clues were
    assert said("waiting", reason="Waiting for subtitles") == (
        "The other clues didn’t settle it, and the app couldn’t download subtitles to compare.")


def test_a_doubt_that_another_clue_settles_is_left_out():
    clue = Clue("subtitles", "S01E01", "78% of the dialogue matches known subtitles, but nothing else backs it up", False)
    assert said("strong", TITLE, clue) == "“Pilot” is on screen. 78% of the dialogue matches this episode’s subtitles."
