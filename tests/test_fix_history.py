"""History and Undo for names fixed inside a show's folder."""

import re
from pathlib import Path

import pytest

from helpers import words
from mediasleuth import mover
from mediasleuth.models import Move
from test_fix_pages import SHOW, Fix, fix, half_done, named, site  # noqa: F401  (fixtures)
from test_review import DISC, Review


def rows(page):
    """The text of each file's row, by its old name."""
    found = {}
    for row in re.findall(r'<tr id="name-.*?</tr>', page, re.S):
        found[re.search(r'<td class="fi">(?:<span class="mo lab">.*?</span> )?(.*?)</td>', row)[1]] = " ".join(re.sub(r"<[^>]*>", " ", row).split())
    return found


def short(code, ending=".mkv"):
    return Path(named(code, ending)).name


def test_renames_and_moves_are_in_time_order(fix):  # noqa: F811
    def move(name):
        path = fix.site.data / "Input" / name
        fix.store.add_moves([Move(0, 1, path, fix.site.data / "Finished/TV Shows" / name / "Season 01" / name,
                                  1, 1, 7, ("S01E01",), None, "match")])
        one = fix.store.moves()[-1]
        fix.store.add_history("approved", name, "To there", one.id)
        fix.store.update_move(one.id, status="moved")
    move("first.mkv")
    fix.swap()
    fix.approve(fix.check())
    move("last.mkv")
    page = fix.page("/history")
    places = [page.index(text) for text in ("Moved 1 file", "Renamed 2 files", "Moved 1 file")]
    places[2] = page.rindex("Moved 1 file")
    assert places == sorted(places)


def test_one_row_a_file_with_old_and_new_name(fix):  # noqa: F811
    fix.swap()
    fix.approve(fix.check())
    page = fix.page("/history")
    found = rows(page)
    assert set(found) == {short("S04E01"), short("S04E02")}
    assert short("S04E02") in found[short("S04E01")]
    assert "Other activity" not in page
    for label in ("Old name", "New name"):
        assert f'<th scope="col">{label}</th>' in page


def test_subtitle_files_are_shown_with_their_video(fix):  # noqa: F811
    fix.swap()
    fix.put(named("S04E01", ".en.srt"))
    fix.approve(fix.check())
    found = rows(fix.page("/history"))
    assert len(found) == 2 and "1 subtitle file renamed too" in found[short("S04E01")]
    assert short("S04E02", ".en.srt") in found[short("S04E01")]
    assert "subtitle file" not in found[short("S04E02")]


def undo(fix, text):  # noqa: F811
    """Press the button with this text."""
    page = fix.page("/history")
    form = next(f for f in re.findall(r"<form.*?</form>", page, re.S) if f">{text}</button>" in f)
    assert 'action="/history/undo-names"' in form
    return fix.send("/history/undo-names", {"set": re.findall(r'name="set" value="(\d+)"', form)})


def test_undo_button_covers_the_whole_ring(fix):  # noqa: F811
    before = (fix.ring(), fix.files())[1]
    fix.approve(fix.check())
    assert "Names changed together, undone together" in words(fix.page("/history"))
    undo(fix, "Undo these 3")
    assert fix.files() == before
    page = fix.page("/history")
    assert page.count("Undone, old name is back") == 3 and "Undo these" not in page


def test_undo_all_of_one_approval_of_names(fix):  # noqa: F811
    fix.swap()
    fix.add("Season 03/a.mkv", "S03E01")
    before = fix.files()
    fix.approve(fix.check())
    undo(fix, "Undo all 3")
    assert fix.files() == before


def test_undo_that_cannot_work_says_which_name_is_taken(fix):  # noqa: F811
    fix.add("Season 03/a.mkv", "S03E01")
    fix.approve(fix.check())
    fix.put("Season 03/a.mkv")
    fix.send("/history/undo-names", {"set": fix.store.fix_sets()[0].id})
    page = fix.page("/history")
    assert f"{mover.TAKEN}: a.mkv" in page and "Undo<" not in page
    assert (fix.root / named("S03E01")).exists()


def test_undone_files_are_back_on_the_fix_page_with_their_match(fix):  # noqa: F811
    fix.swap()
    fix.approve(fix.check())
    assert "Already right (2)" in fix.page()
    undo(fix, "Undo both")
    page = fix.page()
    assert "Names to fix (2)" in words(page) and "S04E02 Title 2" in words(page)


def test_clear_history_is_refused_while_names_are_unfinished(fix):  # noqa: F811
    half_done(fix)
    page = fix.page("/history")
    assert page.count("Not finished<") == 2 and 'href="/fix"' in page.split("<main")[1]
    assert "Fix names page first" in fix.page("/history/clear")
    assert fix.site.post("/history/clear").status_code == 409 and fix.store.history()
    fix.send(f"/fix/{fix.store.fix_sets()[0].id}/finish")
    fix.send("/history/clear")
    assert "Nothing solved yet" in fix.page("/history")


@pytest.mark.parametrize("cancelled", [True, False])
def test_names_that_were_not_changed_say_so(fix, cancelled):  # noqa: F811
    fix.swap()
    checked, fixes = fix.check(), fix.site.app.state.fixes
    if cancelled:
        fixes.start = lambda: False
        fix.approve(checked)
        fix.send("/fix/cancel")
    else:
        def refuse(*args):
            raise mover.MoveRefused("The file is in use")
        fixes._rename = refuse
        fix.approve(checked)
    page = fix.page("/history")
    assert page.count('<span class="sub">Not renamed</span>') == 2 and "Undo" not in page.split("<main")[1]
    assert cancelled or "The file is in use" in page


def test_undoing_a_move_after_its_name_was_fixed_says_what_to_do(site):  # noqa: F811
    """A file moved in from Input under the wrong name, then fixed in Finished."""
    review = Review(site)
    review.add("a.mkv")
    review.approve(review.check())
    fix = Fix(site)  # noqa: F811
    fix.root = review.finished / "TV Shows" / SHOW
    site.store.set_setting("names_dir", str(fix.root))
    site.store.set_choice(str(fix.root), {"tmdb_id": 7589, "show": SHOW, "seasons": [3, 4]})
    fix.send("/fix/match")
    site.finish()
    [row] = site.store.review_rows()
    fix.send(f"/fix/{row.id}/pick", fix.form(), episode="S04E03")
    fix.approve(fix.check(tick={row.id}))
    assert (fix.root / named("S04E03")).exists()

    def undo_move():
        site.post("/history/undo", data={"move": site.store.moves()[0].id})
        site.app.state.moves.wait()
        return True

    def first():
        return fix.page(f"/history?open=m{site.store.moves()[0].approval}")
    assert "Can't undo. You gave it a new name later. Undo that first" in words(undo_move() and first())
    assert (fix.root / named("S04E03")).exists()
    undo(fix, "Undo")
    undo_move()
    assert "Undone, back in Input" in words(first())
    assert (review.input / DISC / "a.mkv").read_bytes() == b"a.mkv" * 100
