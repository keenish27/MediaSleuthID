"""History, undoing moves, and files set aside by a replacement."""

import re
import shutil

import pytest

from helpers import words
from mediasleuth.models import Move
from test_review import DISC, E1, E2, FOLDER, moved, review, site  # noqa: F401  (fixtures)
from test_web import KEYS

NAME = "Atlantic Lighthouses - S04E0{0} - Title {0}.mkv"


def approve_all(review):  # noqa: F811
    review.approve(review.check())


def send(review, path, **data):  # noqa: F811
    response = review.send(path, data)
    review.site.app.state.moves.wait()
    return response


def replace_one(review):  # noqa: F811
    """Approve a.mkv over a file that is already in Finished. Returns that file's path."""
    old = review.finished / FOLDER / NAME.format(1)
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"finished earlier")
    id = review.add("a.mkv")
    review.approve(review.check(), replace=[str(id)])
    return old


def kept(review):  # noqa: F811
    return list((review.finished / ".mediasleuth-replaced").iterdir())


def test_empty_history(review):  # noqa: F811
    assert "Nothing solved yet" in review.page("/history")


def test_history_shows_both_locations(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    page = words(review.page("/history"))
    assert str(review.input / DISC / "a.mkv") in page
    assert str(review.finished / FOLDER / NAME.format(1)) in page and "Undo" in page


def test_undo_from_the_page(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    send(review, "/history/undo", move=review.store.moves()[0].id)
    assert (review.input / DISC / "a.mkv").read_bytes() == b"a.mkv" * 100 and review.in_finished() == []
    page = review.page("/history")
    assert "Undone" in page and 'name="move"' not in page and "a.mkv" in review.page("/review")


def test_undo_all_of_one_approval(review):  # noqa: F811
    review.add("other.mkv", E1, folder="OLDER")
    approve_all(review)
    review.add("a.mkv", E2)
    review.add("b.mkv", type(E1)(4, 3, "Title 3", "", None))
    approve_all(review)
    page = review.page("/history")
    [button] = re.findall(r"<form[^>]*>(?:(?!</form>).)*Undo all 2.*?</form>", page, re.S)
    send(review, "/history/undo", move=re.findall(r'name="move" value="(\d+)"', button))
    assert review.in_finished() == [f"{FOLDER}/{NAME.format(1)}"]
    assert (review.input / DISC / "a.mkv").exists() and (review.input / DISC / "b.mkv").exists()


def rows(page):
    """The text of each file's row, by its old name."""
    found = {}
    for row in re.findall(r'<tr id="move-.*?</tr>', page, re.S):
        found[re.search(r'<td class="fi">(?:<span class="mo lab">.*?</span> )?(.*?)</td>', row)[1]] = " ".join(re.sub(r"<[^>]*>", " ", row).split())
    return found


def test_each_file_has_one_labelled_row(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    send(review, "/history/undo", move=review.store.moves()[0].id)
    page = review.page("/history")
    assert page.count('<tr id="move-') == 2 and page.count("<h2") == 1
    assert "2 episodes of Atlantic Lighthouses, Season 4" in words(page)
    a, b = rows(page)["a.mkv"], rows(page)["b.mkv"]
    assert f"{NAME.format(1)}" in a and "Undone, back in Input" in a
    assert "Undone" not in b and "Undo" in b
    assert page.count('name="move"') == 1 and "Undo all" not in page
    assert [a.index(step) for step in ("Approved", "Moved", "Undone.")] == sorted(
        a.index(step) for step in ("Approved", "Moved", "Undone."))


def test_newest_approval_is_first(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    review.add("b.mkv", E2)
    approve_all(review)
    assert list(rows(review.page("/history"))) == ["b.mkv"]
    first = review.store.moves()[0].approval
    assert list(rows(review.page(f"/history?open=m{first}"))) == ["a.mkv"]


def test_file_approved_again_after_undo(review):  # noqa: F811
    id = review.add("a.mkv")
    approve_all(review)
    send(review, "/history/undo", move=review.store.moves()[0].id)
    review.approve(review.check(tick=[id]))
    assert [m.status for m in review.store.moves()] == ["undone", "moved"]
    page = review.page(f"/history?open=m{review.store.moves()[0].approval}")
    assert "ack in Input" not in page and "Undone, then approved again later" in words(page)
    assert 'name="move"' not in page and review.page("/history").count('name="move"') == 1


def test_waiting_and_failed_moves_have_no_undo(review):  # noqa: F811
    for name, status in (("wait.mkv", "waiting"), ("fail.mkv", "failed")):
        review.store.add_moves([Move(0, 1, review.input / DISC / name, review.finished / FOLDER / name,
                                     1, 1, 7, (), None, "you")])
        id = review.store.moves()[-1].id
        review.store.update_move(id, status=status, reason="the reason" if status == "failed" else "")
        review.store.add_history("approved", name, "", id)
    first, last = (review.page(f"/history?open=m{move.approval}") for move in review.store.moves())
    assert "Waiting to move" in rows(first)["wait.mkv"] and "Finish moving" in rows(first)["wait.mkv"]
    assert "Not moved" in rows(last)["fail.mkv"] and "the reason" in rows(last)["fail.mkv"]
    assert 'name="move"' not in first + last


def test_choices_and_rejections_are_listed_apart(review):  # noqa: F811
    review.store.add_history("rejected", "x.mkv", "Not S04E01 Title 1")
    page = review.page("/history")
    assert "Other activity" in page and "Not S04E01 Title 1" in page and rows(page) == {}


def test_undo_that_cannot_work_says_why(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    (review.finished / FOLDER / NAME.format(1)).write_bytes(b"edited by another program")
    send(review, "/history/undo", move=review.store.moves()[0].id)
    assert "Can't undo. The file was changed after it was moved" in words(review.page("/history"))
    assert not (review.input / DISC / "a.mkv").exists()


def test_undo_while_busy_says_so(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    with review.site.app.state.moves._busy:
        page = send(review, "/history/undo", move=review.store.moves()[0].id)
    assert "still working on something else" in page.html and len(review.in_finished()) == 1


def test_undo_paused_says_why(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    away = review.finished.with_name("away")
    review.finished.rename(away)
    send(review, "/history/undo", move=review.store.moves()[0].id)
    assert "Can’t reach the Finished folder" in review.page("/history")
    away.rename(review.finished)
    assert len(review.in_finished()) == 1


# --- clearing

def test_clear_asks_first(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    batch = review.store.start_batch()
    review.store.log(batch, "a line")
    review.store.finish_batch(batch, "done")
    page = review.page("/history/clear")
    assert "Undo" in page and len(review.store.history()) == 2
    send(review, "/history/clear")
    assert review.store.history() == []
    assert "Nothing solved yet" in review.page("/history")
    assert len(review.in_finished()) == 1
    assert review.store.approved_codes(7589).keys() == {"S04E01"}


def test_clear_is_refused_while_moves_wait(review):  # noqa: F811
    review.store.add_history("rejected", "x.mkv", "")
    file = review.input / "x.mkv"
    review.store.add_moves([Move(0, 1, file, review.finished / "x.mkv", 1, 1, 7, (), None, "you")])
    for page in (review.page("/history/clear"), send(review, "/history/clear").html):
        assert "still waiting" in page
    assert len(review.store.history()) == 1


def test_no_key_or_password_in_history(review):  # noqa: F811
    replace_one(review)
    shutil.rmtree(review.finished)
    send(review, "/history/undo", move=review.store.moves()[0].id)
    text = review.page("/history") + str(review.store.history())
    assert all(secret not in text for secret in KEYS.values())


def test_history_is_escaped_and_other_sites_are_refused(review):  # noqa: F811
    review.store.add_history("rejected", "<b>x.mkv", "<i>y")
    page = review.site.get("/history").text
    assert "<b>x" not in page and "<i>y" not in page
    for path in ("undo", "clear", "delete-replaced", "send-to-input"):
        assert review.site.post(f"/history/{path}", data={"move": "1"},
                                headers={"Origin": "https://evil.example"}).status_code == 403


# --- replaced files

def test_delete_replaced_asks_first_and_deletes_only_those(review):  # noqa: F811
    old = replace_one(review)
    stranger = review.finished / ".mediasleuth-replaced" / "mine.mkv"
    stranger.write_bytes(b"not set aside by the app")
    page = review.page("/history")
    assert f"Delete {old.name}?" in words(page) and "can't be undone" in words(page) and "mine.mkv" not in page
    assert len(kept(review)) == 2
    answer = send(review, "/history/delete-replaced", move=review.store.moves()[0].id)
    assert answer.url.path == "/history" and answer.url.fragment == "replaced"
    assert kept(review) == [stranger] and old.read_bytes() == b"a.mkv" * 100
    assert review.store.history()[0]["action"] == "deleted"


def test_changed_replaced_file_is_not_deleted(review):  # noqa: F811
    replace_one(review)
    [file] = kept(review)
    file.write_bytes(b"changed since")
    send(review, "/history/delete-replaced", move=review.store.moves()[0].id)
    assert file.read_bytes() == b"changed since"


def test_delete_replaced_leaves_files_not_shown(review):  # noqa: F811
    replace_one(review)
    send(review, "/history/delete-replaced", move=99)
    send(review, "/history/delete-replaced")
    assert len(kept(review)) == 1


def test_undo_restores_the_replaced_file(review):  # noqa: F811
    old = replace_one(review)
    send(review, "/history/undo", move=review.store.moves()[0].id)
    assert old.read_bytes() == b"finished earlier" and (review.input / DISC / "a.mkv").exists()
    assert "Replaced files" not in review.page("/history")


def test_undo_after_replaced_file_is_deleted(review):  # noqa: F811
    old = replace_one(review)
    id = review.store.moves()[0].id
    send(review, "/history/delete-replaced", move=id)
    send(review, "/history/undo", move=id)
    assert (review.input / DISC / "a.mkv").exists() and not old.exists()
    assert "no longer kept" in review.page("/history")


@pytest.mark.parametrize("taken", [False, True])
def test_replaced_file_can_be_sent_to_input(review, taken):  # noqa: F811
    old = replace_one(review)
    folder = review.input / "Replaced files"
    if taken:
        folder.mkdir()
        (folder / old.name).write_bytes(b"sent before")
    assert "Move to Input folder" in review.page("/history")
    send(review, "/history/send-to-input", move=review.store.moves()[0].id)
    name = f"{old.stem} (2).mkv" if taken else old.name
    assert (folder / name).read_bytes() == b"finished earlier" and kept(review) == []
    assert old.read_bytes() == b"a.mkv" * 100
    assert not taken or (folder / old.name).read_bytes() == b"sent before"
    assert "Move to Input folder" not in review.page("/history")


def test_replaced_file_stays_if_input_is_protected(review):  # noqa: F811
    replace_one(review)
    (review.site.data / "protected-folders.txt").write_text(f"{review.input}\n")
    send(review, "/history/send-to-input", move=review.store.moves()[0].id)
    page = review.page("/history")
    assert len(kept(review)) == 1 and "protected" in page.split("Move to Input folder")[0]


def test_unfinished_undo_can_be_settled_from_the_moves_page(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    [move] = review.store.moves()
    review.store.update_move(move.id, status="undoing")  # as when its drive went away part-way
    page = review.page("/moves")
    assert "Undo not finished" in page and "Check and continue" in page
    send(review, "/moves/continue")
    assert review.store.moves()[0].status == "moved" and "Check and continue" not in review.page("/moves")
