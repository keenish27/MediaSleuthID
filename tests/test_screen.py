import pytest

from mediasleuth.models import Credit, Episode, ScreenLine
from mediasleuth.screen import _same_person, credits_begun, credits_clue, credits_fit, title_clue

SHOW = "Atlantic Lighthouses"
TITLES = {1: "Flight of the Pelican", 9: "Stormed", 12: "Piñatitis", 13: "It Runs Deeper",
          14: "Answer Me This (1)", 15: "Atlantic Lighthouses", 10: "Mr. K"}
SEASON = [Episode(4, n, title, "", None) for n, title in TITLES.items()]


def frames(*texts):
    """Each text is one frame, 2 seconds apart; ' | ' separates its lines."""
    return [ScreenLine(line, 2.0 * n) for n, text in enumerate(texts) for line in text.split(" | ")]


# --- titles

def test_full_title_line_matches():
    clue = title_clue(frames("IT RUNS DEEPER"), SEASON, SHOW)
    assert (clue.kind, clue.code, clue.alone) == ("title", "S04E13", True)


@pytest.mark.parametrize("text", ["Harold Finch Runs a Big Farm", "Runs", "it runs deeper every day",
                                  "", "!!!"])
def test_other_text_does_not_count(text):
    assert title_clue(frames(text), SEASON, SHOW) is None


@pytest.mark.parametrize("text,code", [
    ("lt Runs Deeper", "S04E13"), ("FLIGHT OF | THE PELICAN", "S04E01"),
    ("PINATITIS", "S04E12"), ("Answer Me This", "S04E14"), ("“It Runs Deeper”", "S04E13")])
def test_small_differences_are_allowed(text, code):
    assert title_clue(frames(text), SEASON, SHOW).code == code


def test_lines_from_different_frames_are_not_joined():
    assert title_clue(frames("FLIGHT OF", "THE PELICAN"), SEASON, SHOW) is None


@pytest.mark.parametrize("text", ["Stormed", "ATLANTIC LIGHTHOUSES", "MR. K"])
def test_weak_titles_are_not_enough_alone(text):
    assert title_clue(frames(text), SEASON, SHOW).alone is False


def test_two_different_titles_give_no_clue():
    assert title_clue(frames("It Runs Deeper", "Flight of the Pelican"), SEASON, SHOW) is None


def test_two_episodes_with_the_same_title_give_no_clue():
    parts = [Episode(2, 2, "Marjorie's Romance (1)", "", None),
             Episode(2, 3, "Marjorie's Romance (2)", "", None)]
    assert title_clue(frames("Marjorie's Romance"), parts, "The Ashton Family") is None


# --- credits

def episode(season, number, director, *writers):
    return Episode(season, number, f"T{number}", "", None, tuple(
        [Credit(d, "director") for d in director.split("/") if d]
        + [Credit(w, "writer") for w in writers]))


LUND = episode(1, 1, "Sidney Lanthorn", "Bill Lund")
PAIR_A = episode(1, 2, "Sidney Lanthorn", "Harry Winslow", "Hannibal Cooke")
PAIR_B = episode(1, 3, "Sidney Lanthorn", "Hannibal Cooke", "Harry Winslow")
HOBSON = episode(1, 4, "Jerry Hobson", "Harry Winslow", "Hannibal Cooke")
TRIO = episode(1, 5, "Sidney Salter", "Leo Selwin", "Bill Lund", "Henry Sharn")
SHARP = episode(1, 6, "Sidney Salter", "Henry Sharn")
ONE = [LUND, PAIR_A, PAIR_B, HOBSON, TRIO, SHARP]


def test_credits_that_fit_one_episode():
    clue = credits_clue(frames("WRITTEN BY | BILL LUND", "DIRECTED BY | SIDNEY LANTHORN"), ONE, ONE)
    assert (clue.kind, clue.code, clue.alone) == ("credits", "S01E01", True)
    assert "Bill Lund" in clue.detail and "Sidney Lanthorn" in clue.detail


def test_shared_credits_give_no_clue_but_narrow():
    seen = frames("WRITTEN BY | HARRY WINSLOW | AND | HANNIBAL COOKE", "DIRECTED BY | SIDNEY LANTHORN")
    assert credits_clue(seen, ONE, ONE) is None
    assert credits_fit(seen, ONE) == {"S01E02", "S01E03"}


def test_missed_name_widens_the_fit():
    seen = frames("TELEPLAY BY | LEO SELWLNXX | HENRY SHARN", "DIRECTED BY | SIDNEY SALTER")
    assert credits_fit(seen, ONE) == {"S01E05", "S01E06"}


@pytest.mark.parametrize("text", [
    "WRITTEN BY HARRY WINSLOW AND HANNIBAL COOKE | DIRECTED BY JERRY HOBSON",
    "WRITTENBY | HARRYWINSLOW & HANNIBALCOOKE | DIRECTEDBY | JERRYHOBSON",
    "written by | RECTI | HARRY WlNSLOW | and | HANNIBAL C00KE | directed by | JERRY HOBSON"])
def test_layouts_and_small_reading_errors(text):
    assert credits_fit(frames(text), ONE) == {"S01E04"}


@pytest.mark.parametrize("text", [
    "Written and Directed by | BILL LUND", "WRITTEN & DIRECTED BY BILL LUND", "WrittenandDirectedby | BILLLUND",
    "Directed and Written by | BILL LUND", "Written and Directed by | BILL LUND | produced by | SIDNEY LANTHORN"])
def test_one_credit_for_writing_and_directing(text):
    show = [*ONE, episode(1, 7, "Bill Lund", "Bill Lund")]
    assert credits_clue(frames(text), show, show).code == "S01E07"
    assert credits_begun(text) == {"writer", "director"}


def test_same_person_with_a_longer_name():
    show = [episode(1, 1, "Greg Marlowe", "Barbie Alder"), episode(1, 2, "Greg Marlowe", "Brad Copeford")]
    seen = frames("written by | BARBIE FIELDER ALDER", "directed by | GREG MARLOWE")
    assert credits_clue(seen, show, show).code == "S01E01"


def test_same_credits_in_another_season_give_no_clue():
    seen = frames("written by | BILL LUND", "directed by | SIDNEY LANTHORN")
    assert credits_clue(seen, ONE, ONE + [episode(2, 1, "Sidney Lanthorn", "Bill Lund")]) is None


def test_credits_of_an_episode_in_an_unchosen_season():
    seen = frames("written by | GENE THORNTON", "directed by | SIDNEY SALTER")
    whole = ONE + [episode(2, 1, "Sidney Salter", "Gene Thornton")]
    assert credits_clue(seen, ONE, whole) is None and credits_fit(seen, whole) == {"S02E01"}


def test_missing_tmdb_credits_mean_not_alone():
    seen = frames("written by | BILL LUND", "directed by | SIDNEY LANTHORN")
    gap = ONE + [episode(1, 7, "")]
    assert credits_clue(seen, gap, gap).alone is False


def test_producer_or_creator_is_not_a_writer():
    seen = frames("created by | BILL LUND", "executive producer | HENRY SHARN",
                  "directed by | SIDNEY LANTHORN")
    assert credits_fit(seen, ONE) is None


def test_name_under_a_later_label_is_not_a_writer():
    seen = frames("written by | BILL LUND | produced by | HENRY SHARN", "directed by | SIDNEY LANTHORN")
    assert credits_fit(seen, ONE) == {"S01E01"}


def test_person_with_both_roles_is_ignored_when_frames_blend():
    both = [episode(1, 1, "Chuck Marlin", "Jim Valence"), episode(1, 2, "Joe Rossi", "Chuck Marlin"),
            episode(1, 3, "Joe Rossi", "Jim Valence")]
    seen = frames("written by | directed by | JIM VALENCE | CHUCK MARLIN", "directed by | CHUCK MARLIN",
                  "written by | JIM VALENCE")
    assert credits_fit(seen, both) == {"S01E01"}


def test_only_one_role_read_is_not_usable():
    assert credits_fit(frames("directed by | JERRY HOBSON"), ONE) is None
    assert credits_fit(frames("written by | BILL LUND"), ONE) is None
    assert credits_fit([], ONE) is None


def test_credits_that_fit_nothing():
    seen = frames("written by | GENE THORNTON | BILL LUND", "directed by | JERRY HOBSON")
    assert credits_fit(seen, ONE) == frozenset()


@pytest.mark.parametrize("text", [
    "written by | JIM VALENCE | directed by | BILL LUND", "writtenby | JIMVALENCE | directedby | BILLLUND",
    "written by | JIMMY VALENCE | directed by | WILL LUND", "written by JAMES R. VALENCE | directed by WILLIAM LUND"])
@pytest.mark.parametrize("names", [("James Valence", "William Lund"), ("Jim Valence", "Bill Lund"),
                                   ("James Robert Valence", "William Lund")])
def test_a_nickname_and_the_full_name_are_one_person(text, names):
    writer, director = names
    show = [episode(1, 1, director, writer), episode(1, 2, director, "Carl Valence"), episode(1, 3, "Dora Lund", writer)]
    assert credits_fit(frames(text), show) == {"S01E01"}


@pytest.mark.parametrize(("a", "b"), [
    ("Jim Vale", "Tim Vale"), ("Jim Valence", "James Rossi"), ("Bill", "William"),
    ("Hank Valence", "Harry Valence"), ("Jim", "James Valence"), ("", "James Valence")])
def test_other_people_are_not_taken_for_a_nickname(a, b):
    assert not _same_person(a, b) and not _same_person(b, a)


def test_two_people_whose_names_could_be_one_leave_it_open():
    show = [episode(1, 1, "Bill Lund", "Jim Valence"), episode(1, 2, "Bill Lund", "James Valence")]
    seen = frames("written by | JIM VALENCE", "directed by | BILL LUND")
    assert credits_fit(seen, show) == {"S01E01", "S01E02"} and credits_clue(seen, show, show) is None


def test_nickname_of_a_person_with_both_roles_is_ignored_when_frames_blend():
    both = [episode(1, 1, "Charles Marlin", "Jim Valence"), episode(1, 2, "Joe Rossi", "Chuck Marlin"),
            episode(1, 3, "Joe Rossi", "Jim Valence")]
    seen = frames("written by | directed by | JIM VALENCE | CHUCK MARLIN", "directed by | CHUCK MARLIN",
                  "written by | JIM VALENCE")
    assert credits_fit(seen, both) == {"S01E01"}


def test_names_in_other_letters_are_compared_as_they_are():
    assert _same_person("Анна Лунд", "АННА ЛУНД") and not _same_person("Анна Лунд", "Пётр Росс")
