"""History: what the page says and offers in the new looks."""

import re
import threading
import time

import pytest
from helpers import newest_group, words
from test_fix_pages import SHOW, fix, half_done, named  # noqa: F401
from test_history import NAME, approve_all, replace_one, send
from test_review import E2, FOLDER, review  # noqa: F401
from test_web import site  # noqa: F401


def test_empty_history_leads_home(site):  # noqa: F811
    text = words(site.get("/history"))
    assert "Nothing has been moved or renamed yet. When it has, you can undo it here." in text
    assert "Go to Home" in text and "Clear history" not in text and "Logs" not in text


def test_logs_are_listed_newest_first(site):  # noqa: F811
    ids = [site.store.start_batch() for _ in range(3)]
    for id in ids:
        site.store.log(id, f"line of {id}")
        site.store.finish_batch(id, "done")
    assert [batch["id"] for batch in site.store.batches()] == ids[::-1]
    assert [batch["id"] for batch in site.store.batches(most=2)] == [ids[2], ids[1]]
    page = site.get("/logs").text
    assert re.findall(r'href="/batch/(\d+)"', page) == [str(id) for id in ids[::-1]]
    assert f'href="/batch/{ids[0]}/log.txt"' in page
    site.store.clear_logs()
    assert site.store.batches() == [] and "No logs yet" in words(site.get("/logs"))


def test_a_log_says_how_many_files_it_covers(site):  # noqa: F811
    site.use_input("ATLANTIC_LIGHTHOUSES_S4D1/a.mkv")
    site.enter_keys()
    site.post("/go")
    site.finish()
    assert [batch["files"] for batch in site.store.batches()] == [1]


def test_undone_files_say_where_they_are(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    answer = send(review, "/history/undo", move=[move.id for move in review.store.moves()])
    page = review.page(f"/history?{answer.url.query.decode()}")
    text = words(page)
    assert "2 files are back in Input." in text and text.count("Undone, back in Input") == 2
    assert "Moved 2 files, all undone" in text and 'action="/history/undo"' not in page
    assert "are back in Input" not in words(review.page("/history"))


def test_undo_that_did_not_work_is_said_at_the_top(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    [path] = review.finished.rglob("*Title 1.mkv")
    path.write_bytes(b"edited by another program")
    answer = send(review, "/history/undo", move=1)
    text = words(review.page(f"/history?{answer.url.query.decode()}"))
    assert "1 file couldn't be undone." in text and "back in Input." not in text


def test_replaced_files_and_their_size_are_named_at_the_top(review):  # noqa: F811
    replace_one(review)
    page = newest_group(review)
    assert "1 replaced file is kept and uses 0 KB. See replaced files" in words(page)
    assert 'href="#replaced"' in page and 'id="replaced"' in page
    assert "Replaced an older file" in words(page)


def test_each_replaced_file_can_be_deleted_and_so_can_all(review):  # noqa: F811
    replace_one(review)
    assert "Delete all" not in words(review.page("/history"))
    other = review.finished / FOLDER / NAME.format(2)
    other.write_bytes(b"finished earlier")
    id = review.add("b.mkv", E2)
    review.approve(review.check(), replace=[str(id)])
    review.site.app.state.moves.wait()
    page = review.page("/history")
    first, second = sorted(move.id for move in review.store.moves())
    asks = {box: sorted(map(int, re.findall(r'name="move" value="(\d+)"', inside)))
            for box, inside in re.findall(r'<div class="askdel" id="([^"]+)" popover(.*?)</form>', page, re.S)}
    assert asks == {f"del-{first}": [first], f"del-{second}": [second], "del-all": [first, second]}
    for box in asks:  # a button on the page opens it, and one inside closes it
        assert page.count(f'popovertarget="{box}"') == 2
    assert "Delete all 2 files" in words(page) and page.count(">Keep") == 3
    deletes = [button for button in re.findall(r"<button.*?</button>", page, re.S) if re.search(r">[^<]*Delete[^<]*</button>", button)]
    assert len(deletes) == 6 and all("danger" in button and "<svg" in button for button in deletes)
    send(review, "/history/delete-replaced", move=second)
    page = review.page("/history")
    assert f"del-{first}" in page and f"del-{second}" not in page and "del-all" not in page


def test_home_says_how_much_space_replaced_files_use(review):  # noqa: F811
    old = replace_one(review)
    page = review.page("/")
    assert "1 replaced file uses 0 KB" in words(page) and 'href="/history#replaced"' in page
    assert "It is kept so that you can undo" in words(page)
    send(review, "/history/delete-replaced", move=review.store.moves()[0].id)
    assert old.exists() and "replaced file" not in words(review.page("/"))


def test_home_opens_without_a_drive_that_does_not_answer(review, monkeypatch):  # noqa: F811
    replace_one(review)
    go_on = threading.Event()
    monkeypatch.setattr("mediasleuth.moves.is_kept", lambda move: go_on.wait(20))
    try:
        started = time.monotonic()
        assert "replaced file" not in words(review.page("/")) and time.monotonic() - started < 10
    finally:
        go_on.set()


def test_moves_page_says_what_the_replaced_files_use(review):  # noqa: F811
    replace_one(review)
    page = review.page("/moves")
    assert "The file you replaced is kept and uses 0 KB. See replaced files" in words(page)
    assert 'href="/history#replaced"' in page


def test_moves_page_is_quiet_when_nothing_was_replaced(review):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    assert "replaced" not in words(review.page("/moves")) and "replaced" not in words(review.page("/"))


def test_a_group_says_what_became_of_its_files(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    review.add("c.mkv", type(E2)(4, 3, "Title 3", "", None))
    approve_all(review)
    send(review, "/history/undo", move=1)
    text = words(newest_group(review))
    assert "Moved 3 files, 1 undone" in text and "Undo all 2" in text


def test_unfinished_rows_lead_to_the_page_that_finishes_them(review, fix):  # noqa: F811
    review.add("a.mkv")
    approve_all(review)
    review.store.update_move(1, status="moving")
    assert 'href="/moves">Finish moving</a>' in review.page("/history")
    half_done(fix)
    page = fix.page(f"/history?open=n{fix.store.fix_sets()[0].approval}")
    assert 'href="/fix">Finish in Fix names</a>' in page and "Not finished" in page


def test_linked_files_are_undone_together(fix):  # noqa: F811
    fix.swap()
    before = fix.files()
    fix.approve(fix.check())
    page = newest_group(fix)
    [group] = re.findall(r'<tbody class="lk2">.*?</tbody>', page, re.S)
    assert "Swapped names, undone together" in words(group) and "Undo both" in group
    assert group.count("<form") == 1 and "Renamed 2 files" in words(page)
    answer = fix.send("/history/undo-names", {"set": re.findall(r'name="set" value="(\d+)"', group)})
    assert fix.files() == before
    text = words(fix.page(f"/history?{answer.url.query.decode()}"))
    assert "2 files have their old names back." in text and text.count("Undone, old name is back") == 2
    assert "undone together" not in text


def test_an_approval_of_several_shows_names_them(review):  # noqa: F811
    from mediasleuth.models import Move
    def approve(*places):
        review.store.add_moves([Move(0, 1, review.input / f"{place.replace('/', ' ')}.mkv",
                                     review.finished / place / f"{place.rpartition('/')[2]}.mkv", 1, 1, 7,
                                     ("movie-949" if "Movies" in place else f"S{place[-2:]}E01",), None, "you")
                                for place in places])
        for move in review.store.moves()[-len(places):]:
            review.store.update_move(move.id, status="moved")
            review.store.add_history("approved", "x", "", move.id)
    approve("TV Shows/Alpha/Season 01", "TV Shows/Alpha/Season 02", "Movies/Moth (1995)")
    approve("TV Shows/Alpha/Season 01", "TV Shows/Beta/Season 01", "TV Shows/Gamma/Season 01")
    for page in (words(review.page("/history")), words(review.page("/"))):
        assert "1 movie: Moth (1995) · 2 episodes of Alpha" in page and "3 episodes of 3 shows" in page


@pytest.mark.parametrize("status", ["done", "failed", "interrupted"])
def test_a_log_leads_back_to_the_list(site, status):  # noqa: F811
    batch = site.store.start_batch()
    site.store.log(batch, "a line")
    site.store.finish_batch(batch, status)
    assert f'href="/batch/{batch}"' in site.get("/logs").text
    for path in (f"/batch/{batch}", f"/batch/{batch}/log"):
        page = site.get(path).text
        assert re.search(r'<div class="acts">(?:(?!</div>).)*<a class="btn second" href="/logs">Back to logs</a>', page, re.S)
        assert re.search(r'<a[^>]*href="/settings"[^>]*aria-current="page"', page), path  # the list is under Settings
