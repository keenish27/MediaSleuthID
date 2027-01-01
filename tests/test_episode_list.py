"""The list for choosing an episode by hand: what is likely first, what other files have last."""

import re

from helpers import words
from mediasleuth.episode_list import Known, Note, shelves
from mediasleuth.models import Episode, Pick
from test_fix_pages import episode, fix, named  # noqa: F401
from test_review import E1, Review
from test_web import site  # noqa: F401

SEASON = [Episode(1, n, f"Title {n}", "", None) for n in range(1, 83)]
SURE = (59, 61, 62, 63, 66, 68, 69, 70, 72, 75, 76, 77, 80, 82)
PROBABLY = (52, 53, 58, 60, 64, 73, 74, 78, 79, 81)


def numbers(some):
    return [e.number for e in some]


def about(given_up=(67,)):
    return Known({f"S01E{n:02d}": Note("Matched to ", "x.mkv") for n in SURE + PROBABLY},
                 {f"S01E{n:02d}": Note("", "y.mkv", " has this number now") for n in given_up})


def test_a_number_another_file_gives_up_comes_first_then_the_closest():
    found = shelves(SEASON, ["S01E01"], "Night Show - S01E65 - Salt.mkv", about())
    assert numbers(found.near) == [67, 51, 54, 55, 56, 57, 65, 71] and found.number == "S01E65"
    assert len(found.taken) == 24 and len(found.rest) == 82 - 24 - 8 - 1  # one is the guess
    everything = numbers([*found.near, *found.rest, *found.taken])
    assert sorted(everything) == list(range(2, 83))  # each once, and the guess stands above


def test_many_given_up_numbers_leave_room_for_the_closest():
    found = shelves(SEASON, [], "S01E40.mkv", about(given_up=range(1, 31)))
    assert numbers(found.near)[:4] == [30, 29, 28, 27] and {39, 40, 41} <= set(numbers(found.near)) and len(found.near) == 8


def test_without_a_number_or_with_few_left_there_is_one_list():
    for name in ("title_t03.mkv", "Night Show - S04E01.mkv"):
        found = shelves(SEASON, [], name, about())
        assert numbers(found.near) == [n for n in range(1, 83) if n not in SURE + PROBABLY] and not found.rest and not found.number
    found = shelves(SEASON[:10], [], "S01E03.mkv", Known({}, {}))
    assert numbers(found.near) == list(range(1, 11)) and not found.rest


def test_when_all_are_taken_only_that_list_is_left():
    found = shelves(SEASON[:3], [], "S01E01.mkv", Known({e.code: Note("x") for e in SEASON[:3]}, {}))
    assert not found.near and not found.rest and numbers(found.taken) == [1, 2, 3]


# --- on the pages

def part(page, title):
    """The fold with this title."""
    return next((words(one) for one in re.findall(r'<details class="pick1.*?</details>', page, re.S) if title in words(one)), "")


def test_review_says_which_file_has_an_episode(site):  # noqa: F811
    review = Review(site)
    sure, likely = review.add("a.mkv", E1), review.add("b.mkv", episode("S04E02"), "likely")
    weak, open_one = review.add("c.mkv", episode("S04E03"), "unsure"), review.add("d.mkv", None, "unsure")
    page = review.page(f"/review?open={open_one}")
    taken = part(page, "Probably not these")
    assert "S04E01 Title 1 Matched to a.mkv" in taken and "S04E02 Title 2 Likely match for b.mkv" in taken
    assert "S04E03" not in taken and "S04E03" in part(page, "Choose the episode")  # a guess means little
    assert "Matched to" not in part(review.page(f"/review?open={sure}"), "S04E01")  # not its own
    assert all(page.count(f'value="S04E0{n}"') == 1 for n in (1, 2, 3)) and likely and weak
    review.store.set_pick(sure, Pick(typed="Bloopers"))
    assert "S04E01" not in part(review.page(f"/review?open={open_one}"), "Probably not these")


def test_a_taken_episode_can_be_chosen_and_both_files_say_so(fix):  # noqa: F811
    first, second = fix.add(named("S04E01"), "S04E02"), fix.add("Season 04/x.mkv", None, "unsure")
    page = fix.page(f"/fix?open={second}")
    assert f"Matched to {named('S04E01').split('/')[1]}" in part(page, "Probably not these")
    assert "has this number now, but it matches S04E02." in part(page, "Choose the episode")
    fix.send(f"/fix/{second}/pick", fix.form(page, action=f"/fix/{second}/pick") | {"episode": "S04E02"}, use="1")
    page = fix.page()
    assert page.count("Also chosen for") == 2 and "Also chosen for x.mkv" in words(page)
    assert "You chose this for x.mkv" not in part(fix.page(f"/fix?open={second}"), "S04E02")
    assert "You chose this for x.mkv" in part(fix.page(f"/fix?open={first}"), "") or "You chose this for x.mkv" in words(
        fix.page(f"/fix?open={first}"))


def test_a_name_that_is_probably_right_counts_as_taken(fix):  # noqa: F811
    fix.add(named("S04E03"), "S04E03", "unsure")
    page = fix.page(f"/fix?open={fix.add('Season 04/x.mkv', None, 'unsure')}")
    assert "S04E03 Title 3 Probably" in part(page, "Probably not these")


def test_a_screen_reader_gets_the_title_first_and_the_plot_after(site):  # noqa: F811
    review = Review(site)
    page = review.page(f"/review?open={review.add('d.mkv', None, 'unsure')}")
    for ids in re.findall(r'aria-(?:labelledby|describedby)="([^"]*-S04E\d\d[^"]*)"', page):
        assert all(page.count(f'id="{id}"') == 1 for id in ids.split())
