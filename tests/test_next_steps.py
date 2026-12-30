"""What the pages say to do next: names that can't be used, after an undo, and when an undo can't be done."""

import re

from helpers import newest_group, words
from test_history import NAME, approve_all, rows, send
from test_review import DISC, E1, E2, E3, review, site  # noqa: F401  (fixtures)

BOTH = "Both would be named Atlantic Lighthouses - S04E01 - Title 1.mkv. Only one can have that name."


def strip(page):
    """The words of the action strip."""
    return words(page.partition('id="bar"')[2].partition("</div></div></div>")[0].partition(">")[2])


# --- New names

def test_files_that_cannot_move_come_first(review):  # noqa: F811
    ids = [review.add(name, episode) for name, episode in (("a.mkv", E1), ("b.mkv", E1), ("c.mkv", E2))]
    page = review.check().html
    assert "1 of 3 files is ready" in strip(page) and "2 can't move yet. Nothing has moved." in strip(page)
    text = words(page)
    assert "2 files can't move yet" in text and page.index('id="st"') < page.index('id="ready"')
    assert text.count(BOTH) == 1 and "They stay in Input. The other file can go now." in text
    for id in ids[:2]:
        assert f'href="/review?open={id}"' in page
    assert f'href="/review?open={ids[2]}"' not in page and "Rename and move 1 file" in strip(page)


def test_with_nothing_ready_the_way_back_is_the_main_button(review):  # noqa: F811
    for name in ("a.mkv", "b.mkv"):
        review.add(name, E1)
    page = review.check().html
    assert "None of these 2 files can move yet" in strip(page)
    assert '<a class="btn main" href="/review">Back to Review</a>' in page and "Rename and move" not in page
    assert "The other" not in words(page)


def test_review_shows_files_with_the_same_answer(review):  # noqa: F811
    for name, episode, kind in (("a.mkv", E1, "strong"), ("b.mkv", E1, "likely"), ("c.mkv", E2, "strong"),
                                ("d.mkv", E1, "unsure")):
        review.add(name, episode, kind)
    page = review.page()
    found = {name: words(row) for row in re.findall(r"<tr id=.*?</tr>", page, re.S)
             for name in ("a.mkv", "b.mkv", "c.mkv", "d.mkv") if f"<b>{name}</b>" in row}
    assert "Also chosen for b.mkv" in found["a.mkv"] and "Also chosen for a.mkv" in found["b.mkv"]
    assert "Also chosen" not in found["c.mkv"] + found["d.mkv"]


# --- after an undo

def undo_all(review):  # noqa: F811
    ids = [move.id for move in review.store.moves()]
    review.send("/history/undo", {"move": ids})
    review.site.app.state.moves.wait()
    return review.page(f"/history?undone={','.join(map(str, ids))}")


def test_undo_says_what_comes_next(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    assert 'id="bar"' not in review.page("/history")
    said = strip(undo_all(review))
    assert "Done. 2 files are back in Input." in said and "Your choices are kept." in said and "Review them" in said


def test_review_says_why_undone_files_are_not_selected(review):  # noqa: F811
    review.add("a.mkv")
    review.add("c.mkv", E3, "likely")
    review.check(tick=[1, 2])
    review.approve(review.check(tick=[1, 2]))
    undo_all(review)
    assert "You undid 2 files, so they aren't selected." in words(review.page())
    review.check(tick=[1, 2])
    assert "You undid" not in words(review.page())


def test_a_missing_file_says_how_to_undo_anyway(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    [move] = review.store.moves()
    move.destination.rename(move.destination.with_name("mine.mkv"))
    text = words(newest_group(review))
    assert "If you renamed it, give it back the name shown here, then press Undo." in text


def test_a_reason_for_all_files_is_said_once(review):  # noqa: F811
    for name, episode in (("a.mkv", E1), ("b.mkv", E2)):
        review.add(name, episode)
    approve_all(review)
    review.input.rename(review.input.with_name("Away"))
    text = words(newest_group(review))
    assert text.count("Can't reach the Input folder") == 1 and "None of these can be undone now." in text


def test_a_search_does_not_change_what_was_done(review):  # noqa: F811
    for name, episode in (("a.mkv", E1), ("b.mkv", E2)):
        review.add(name, episode)
    approve_all(review)
    assert "Moved 2 files, 1 found" in words(review.page("/history?q=title+1"))
    assert "found ·" not in words(review.page("/history?q=title"))
