"""History with a lot in it: groups, paging, search, what can be undone, and slow drives."""

import re
import threading
import time

import pytest

from helpers import newest_group, words
from mediasleuth.answers import Once, Remembered, answers
from mediasleuth.models import Move
from test_fix_pages import fix, named, site  # noqa: F401  (fixtures)
from test_history import NAME, approve_all, replace_one, send
from test_review import DISC, E1, E2, FOLDER, review  # noqa: F401
E3 = type(E1)(4, 3, "Title 3", "", None)


def made_up(review, groups, each=1):  # noqa: F811
    """Moves that are only on record; group 0 is the oldest."""
    for group in range(groups):
        review.store.add_moves([Move(0, 1, review.input / f"D{group}" / f"old {group} {n}.mkv",
                                     review.finished / FOLDER / f"new {group} {n}.mkv", 1, 1, 7, ("S04E01",),
                                     None, "you") for n in range(each)])
        for move in review.store.moves()[-each:]:
            review.store.update_move(move.id, status="moved")
            review.store.add_history("approved", "x", "", move.id)


def titles(page):
    return re.findall(r"<h2[^>]*>(.*?)</h2>", page.replace("&nbsp;", " "))


def test_a_group_says_what_was_done_when_and_to_what(review):  # noqa: F811
    for name, episode in (("a.mkv", E1), ("b.mkv", E2), ("c.mkv", E3)):
        review.add(name, episode)
    approve_all(review)
    [title] = titles(newest_group(review))
    assert re.fullmatch(r"Moved 3 files · Today, \d+:\d\d [AP]M", title)
    assert "3 episodes of Atlantic Lighthouses, Season 4" in words(newest_group(review))
    send(review, "/history/undo", move=1)
    assert titles(newest_group(review))[0].startswith("Moved 3 files, 1 undone · Today")
    send(review, "/history/undo", move=[2, 3])
    assert titles(newest_group(review))[0].startswith("Moved 3 files, all undone · Today")


def test_only_one_group_is_open(review):  # noqa: F811
    made_up(review, 3)
    page = newest_group(review)
    assert "old 2 0.mkv" in page and "old 1 0.mkv" not in page and page.count(">Open<") == 2
    links = re.findall(r'href="(/history\?[^"#]*open=[^"]*)#[^"]*"', page.replace("&amp;", "&"))
    page = review.page(links[0])
    assert "old 1 0.mkv" in page and "old 2 0.mkv" not in page


def test_twenty_groups_a_page(review):  # noqa: F811
    made_up(review, 45)
    first = review.page("/history")
    assert len(titles(first)) == 20 and "Older" in first and "Newer" not in first
    last = review.page("/history?page=3")
    assert len(titles(last)) == 5 and "Newer" in last and "Older" not in last
    assert "Page 3 of 3" in words(last) and "old" not in re.findall(r"<td.*?</td>", last)
    assert len(titles(review.page("/history?page=99"))) == 5


def test_opening_a_group_shows_the_page_it_is_on(review):  # noqa: F811
    made_up(review, 45)
    oldest = min(move.approval for move in review.store.moves())
    page = review.page(f"/history?open=m{oldest}")
    assert "old 0 0.mkv" in page and "Page 3 of 3" in words(page)


def test_a_large_group_shows_fifty_files_and_undoes_all(review):  # noqa: F811
    made_up(review, 1, each=60)
    review.site.app.state.moves.why_not = lambda move, once: ""
    page = newest_group(review)
    assert page.count('<tr id="move-') == 50 and "Show all 60 files" in words(page)
    [form] = [f for f in re.findall(r"<form.*?</form>", page, re.S) if "Undo all 60" in f]
    assert form.count('name="move"') == 60
    link = re.search(r'href="([^"]*all=1[^"#]*)', page)[1].replace("&amp;", "&")
    assert review.page(link).count('<tr id="move-') == 60


def test_search_finds_old_and_new_names(review):  # noqa: F811
    made_up(review, 30, each=2)
    page = review.page("/history?q=OLD+29+1")
    assert "1 file found" in words(page) and "old 29 1.mkv" in page and "old 29 0.mkv" not in page
    assert "new 27 0.mkv" in review.page("/history?q=new+27+0")
    assert "No file found" in words(review.page("/history?q=zebra"))


def test_search_finds_fixed_names(fix):  # noqa: F811
    fix.add("Season 03/a.mkv", "S03E01")
    fix.approve(fix.check())
    assert "1 file found" in words(fix.page("/history?q=S03E01")) and "Undo" in fix.page("/history?q=a.mkv")


# --- what can go back

def two(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    return review.finished / FOLDER / NAME.format(1)


def test_a_reason_stands_where_undo_cannot_work(review):  # noqa: F811
    two(review).write_bytes(b"edited by another program")
    page = newest_group(review)
    text = words(page)
    assert "Can't undo. The file was changed after it was moved" in text and "Undo 1 of 2" in text
    assert 'value="1"' not in page.split("<main")[1]
    assert [move.status for move in review.store.moves()] == ["moved", "moved"]


def test_a_file_that_is_gone_or_whose_old_name_is_taken_says_so(review):  # noqa: F811
    two(review).unlink()
    (review.input / DISC).mkdir()  # the moves left it empty, so it was removed
    (review.input / DISC / "b.mkv").write_bytes(b"another")
    text = words(newest_group(review))
    assert "Can't undo. The file isn't there any more. It was renamed, moved or deleted" in text
    assert "Can't undo. A file with its old name is already in Input" in text
    assert "Undo all" not in text and 'action="/history/undo"' not in newest_group(review)


def test_a_drive_that_is_away_is_the_reason(review):  # noqa: F811
    two(review)
    review.finished.rename(review.finished.with_name("away"))
    page = newest_group(review)
    assert "Can't reach the Finished folder" in words(page) and 'action="/history/undo"' not in page


def test_names_that_cannot_go_back_say_why(fix):  # noqa: F811
    fix.swap()
    fix.add("Season 03/a.mkv", "S03E01")
    fix.approve(fix.check())
    fix.put("Season 03/a.mkv")
    page = newest_group(fix)
    assert "Can't undo. a.mkv: A file with this name is already there" in words(page)
    assert "Undo 2 of 3" in words(page) and "Undo both" in page
    assert [one.status for one in fix.store.fix_sets()] == ["done", "done"]


def test_linked_files_are_rows_like_the_others(fix):  # noqa: F811
    fix.swap()
    fix.approve(fix.check())
    page = newest_group(fix)
    assert words(page).count("Swapped names, undone together") == 2 and page.count("Undo both") == 1
    assert "lk2" in page and "Linked files." not in page


# --- what Details says: From and To are in boxes above the steps, so the steps don't repeat them

def steps(page):
    """The steps under the first file's Details, without their times."""
    return [words(step).split("M: ", 1)[1] for step in re.findall(r"<li>(.*?)</li>", page.split('class="dd"')[1]
                                                                  .split("</details>")[0], re.S)]


def test_steps_do_not_repeat_the_two_paths(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    assert steps(newest_group(review)) == ["Approved.", "Moved."]
    send(review, "/history/undo", move=1)
    assert steps(newest_group(review)) == ["Approved.", "Moved.", "Undone."]


def test_steps_keep_what_else_they_say(review):  # noqa: F811
    replace_one(review)
    assert steps(newest_group(review)) == ["Approved. Replacing the file there",
                                              "Moved. The file that was there was set aside"]
    send(review, "/history/undo", move=review.store.moves()[-1].id)
    page = newest_group(review)
    assert steps(page)[-1] == "Undone. The file it had replaced is back"


def test_steps_keep_a_path_that_is_not_in_the_boxes(review):  # noqa: F811
    made_up(review, 1)
    [move] = review.store.moves()
    review.store.add_history("moved", "x", f"From {move.source} to {move.destination}.old", move.id)
    review.store.add_history("undo failed", "x", "The file was changed", move.id)
    assert steps(newest_group(review))[1:] == [f"Moved. From {move.source} to {move.destination}.old",
                                                  "Undo failed. The file was changed"]


def test_steps_of_new_names_do_not_repeat_them(fix):  # noqa: F811
    fix.swap()
    fix.approve(fix.check())
    assert steps(newest_group(fix)) == ["Renamed."]
    send(fix, "/history/undo-names", set=1)
    assert steps(newest_group(fix)) == ["Renamed.", "Undone."]


# --- drives that are slow

def test_answers_come_back_in_time_or_not_at_all():
    stuck = threading.Event()
    start = time.monotonic()
    got = answers({"quick": lambda: 1, "never": stuck.wait, "wrong": lambda: 1 / 0, "also": lambda: 2}, 0.2, None)
    assert got == {"quick": 1, "wrong": None, "also": 2} and time.monotonic() - start < 1
    stuck.set()


def test_a_slow_drive_is_waited_for_once_and_its_answers_are_kept():
    drive, remembered = threading.Event(), Remembered()

    def look(about="now"):
        start = time.monotonic()
        got = remembered.answers(about, {"file": lambda: drive.wait() and "can go back"}, 0.5, None)
        return got, time.monotonic() - start
    first, again = look(), look()
    assert first[0] == again[0] == {} and first[1] >= 0.5 > 0.4 > again[1]
    drive.set()
    time.sleep(0.05)  # what was asked before is still answered
    assert look()[0] == {"file": "can go back"}
    drive.clear()
    assert look()[0] == {"file": "can go back"}
    assert look("after an undo")[0] == {}
    drive.set()


def test_a_new_answer_replaces_the_remembered_one():
    remembered = Remembered()
    assert [remembered.answers("now", {"file": lambda n=n: n}, 1, None) for n in (1, 2)] == [{"file": 1}, {"file": 2}]


def test_the_same_question_is_asked_once_and_a_failure_again():
    asked, once = [], Once()

    def ask(name):
        asked.append(name)
        if name == "away":
            raise OSError
        return name.upper()
    assert [once(ask, "a"), once(ask, "a"), once(ask, "b")] == ["A", "A", "B"]
    for _ in range(2):
        with pytest.raises(OSError):
            once(ask, "away")
    assert asked == ["a", "b", "away", "away"]


def test_a_slow_drive_is_named_and_the_page_still_opens(review):  # noqa: F811
    two(review)
    stuck = threading.Event()
    review.site.app.state.moves.why_not = lambda move, once: stuck.wait() and ""
    start = time.monotonic()
    page = newest_group(review)
    stuck.set()
    assert time.monotonic() - start < 3
    text = words(page)
    assert str(review.finished) in text and "is slow to answer" in text
    assert "Undo all 2" in text and "The app checks again when you press Undo" in text


def test_a_check_that_fails_is_not_called_slow(review):  # noqa: F811
    two(review)

    def denied(move, once):
        raise PermissionError("no")
    review.site.app.state.moves.why_not = denied
    text = words(newest_group(review))
    assert "slow to answer" not in text and "The app can't check this file" in text


# --- logs and clearing

def test_what_cannot_be_undone_has_a_red_button(review):  # noqa: F811
    for path, name in (("/history/clear", "Clear history"), ("/logs/clear", "Clear logs")):
        [button] = re.findall(rf'<button class="[^"]*danger[^"]*">(.*?){name}</button>', review.page(path))
        assert "<svg" in button  # in two looks every main button is red

def test_clear_history_leaves_the_logs_and_clear_logs_leaves_undo(review):  # noqa: F811
    two(review)
    batch = review.store.start_batch()
    review.store.log(batch, "a line")
    review.store.finish_batch(batch, "done")
    assert "/batch/" not in newest_group(review)
    page = review.page("/logs")
    assert f'href="/batch/{batch}"' in page and f'href="/batch/{batch}/log.txt"' in page
    assert "Undo stays" in words(review.page("/logs/clear")) and review.store.read_log(batch)
    review.send("/logs/clear", {})
    assert review.store.read_log(batch) == [] and "Undo all 2" in words(newest_group(review))
    batch = review.store.start_batch()
    review.store.log(batch, "another")
    review.store.finish_batch(batch, "done")
    send(review, "/history/clear")
    assert review.store.read_log(batch) and "Nothing solved yet" in newest_group(review)


def test_logs_page_when_there_are_none(review):  # noqa: F811
    assert "No logs yet" in words(review.page("/logs")) and "Clear logs" not in review.page("/logs")


def test_more_than_a_thousand_files_can_be_undone_at_once(review):  # noqa: F811
    made_up(review, 1, 1001)
    ids = [move.id for move in review.store.moves()]
    answer = review.site.post("/history/undo", data={"move": ids}, follow_redirects=False)
    assert answer.status_code == 303
