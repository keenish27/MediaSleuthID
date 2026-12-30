"""Pictures saved from the user's files, and the four clue icons."""

import asyncio
import re
import shutil
import threading

import httpx
import pytest
from fastapi import FastAPI

from mediasleuth import pictures as module
from mediasleuth.models import Clue, Episode, MatchResult, Movie
from mediasleuth.pictures import Pictures
from mediasleuth.review import clue_marks
from test_review import DISC, E1, moved, review, site  # noqa: F401  (fixtures)

FILE = ("/in/a.mkv", 100, 5)


@pytest.fixture
def reads(monkeypatch):
    """Every picture read from a video, instead of starting ffmpeg."""
    seen = []
    monkeypatch.setattr(module, "read_frame", lambda path, at: seen.append((str(path), at)) or b"JPEG%d" % len(seen))
    return seen


def test_picture_is_read_once(tmp_path, reads):
    pictures = Pictures(tmp_path / "pictures")
    assert pictures.get(*FILE, 2) is None
    assert pictures.make(*FILE, 2, 100.0) == pictures.make(*FILE, 2, 100.0) == pictures.get(*FILE, 2) == b"JPEG1"
    assert reads == [("/in/a.mkv", 40.0)]


def test_changed_file_gets_a_new_picture(tmp_path, reads):
    pictures = Pictures(tmp_path / "pictures")
    pictures.make(*FILE, 2, 100.0)
    for other in (("/in/a.mkv", 101, 5), ("/in/a.mkv", 100, 6), ("/in/b.mkv", 100, 5)):
        assert pictures.get(*other, 2) is None
    assert pictures.get(*FILE, 1) is None


def test_picture_that_cannot_be_saved_is_still_shown(tmp_path, reads):
    (tmp_path / "pictures").write_text("a file is in the way")
    assert Pictures(tmp_path / "pictures").make(*FILE, 2, 100.0) == b"JPEG1"


def test_pictures_are_private(tmp_path, reads):
    pictures = Pictures(tmp_path / "pictures")
    pictures.make(*FILE, 2, 100.0)
    saved = list((tmp_path / "pictures").iterdir())
    assert (tmp_path / "pictures").stat().st_mode & 0o777 == 0o700
    assert len(saved) == 1 and saved[0].stat().st_mode & 0o777 == 0o600


def test_saved_picture_shows_with_the_drive_away(review, reads):  # noqa: F811
    id = review.add("a.mkv")
    first = review.site.get(f"/review/{id}/frame/2.jpg")
    assert first.status_code == 200 and first.headers["cache-control"] == "private, max-age=86400"
    review.input.rename(review.input.with_name("Away"))
    assert review.site.get(f"/review/{id}/frame/2.jpg").content == first.content
    assert len(reads) == 1


def test_missing_picture_is_404_and_saves_nothing(review):  # noqa: F811
    id = review.add("a.mkv")
    review.input.rename(review.input.with_name("Away"))
    answer = review.site.get(f"/review/{id}/frame/2.jpg")
    assert answer.status_code == 404 and answer.headers["cache-control"] == "no-store"
    assert not list((review.site.data / "pictures").glob("*"))


def test_taken_name_shows_the_file_already_there(review, reads, monkeypatch):  # noqa: F811
    """At the same moment as the new file's picture, so that the two can be compared."""
    monkeypatch.setattr("mediasleuth.review_pages.read_duration", lambda path: 1810.0)
    id = review.add("a.mkv")
    old = moved(review, id)
    page = review.check(tick={id}).html
    [address] = re.findall(rf'src="(/review/{id}/taken\.jpg\?v=[^"]+)"', page)
    assert "New file, in Input" in page and "Already in your library" in page and "same point" in page
    new, there = review.site.get(f"/review/{id}/frame/2.jpg"), review.site.get(address)
    assert there.headers["content-type"] == "image/jpeg" and there.headers["cache-control"] == "private, max-age=86400"
    assert there.content != new.content and review.site.get(address).content == there.content
    assert [path for path, _ in reads] == [str(review.input / DISC / "a.mkv"), str(old)]
    assert reads[0][1] == reads[1][1] == 720.0


def test_shorter_file_already_there_shows_its_own_middle(review, monkeypatch):  # noqa: F811
    monkeypatch.setattr("mediasleuth.choosing.read_duration", lambda path: 500.0)

    def read(path, at):
        if at > 500:
            raise OSError("There is no picture at that time")
        return b"at %d" % at
    monkeypatch.setattr(module, "read_frame", read)
    id = review.add("a.mkv")
    moved(review, id)
    assert review.site.get(f"/review/{id}/taken.jpg").content == b"at 200"


def test_file_already_there_that_cannot_be_read_says_so(review):  # noqa: F811
    id = review.add("a.mkv")
    old = moved(review, id)
    page = review.check(tick={id}).html
    assert "No picture available" in page and "taken.jpg" not in page
    answer = review.site.get(f"/review/{id}/taken.jpg")  # it broke after the page was made
    assert answer.headers["content-type"] == "image/svg+xml" and "No picture available" in answer.text
    assert answer.headers["cache-control"] == "no-store" and old.read_bytes() == b"finished earlier"


def test_no_picture_of_a_file_that_is_not_there(review):  # noqa: F811
    id = review.add("a.mkv")
    assert review.site.get(f"/review/{id}/taken.jpg").status_code == 404
    assert review.site.get("/review/999/taken.jpg").status_code == 404


def test_moved_file_keeps_its_picture(review, reads):  # noqa: F811
    id = review.add("a.mkv")
    content = review.site.get(f"/review/{id}/frame/2.jpg").content
    review.approve(review.check())
    move = review.store.moves()[0]
    assert move.status == "moved"
    assert review.site.get(f"/history/{move.id}/picture.jpg").content == content
    assert review.site.get("/history/999/picture.jpg").status_code == 404


def test_clear_history_deletes_the_pictures(review, reads):  # noqa: F811
    id = review.add("a.mkv")
    review.site.get(f"/review/{id}/frame/2.jpg")
    assert "pictures" in review.page("/history/clear")
    review.site.post("/history/clear")
    assert not list((review.site.data / "pictures").glob("*"))


def test_clearing_twice_or_a_missing_folder_is_fine(tmp_path):
    pictures = Pictures(tmp_path / "pictures")
    pictures.clear()
    shutil.rmtree(tmp_path / "pictures", ignore_errors=True)
    pictures.clear()


OTHER = Episode(4, 9, "Other", "", None)
FULL, HALF, CROSS, NONE = "full", "half", "cross", "none"


def clue(kind, episode=E1, alone=False):
    return Clue(kind, episode.code, "", alone)


@pytest.mark.parametrize("clues, episode, expected", [
    ([], E1, [NONE, NONE, NONE, NONE]),
    ([clue("title", alone=True)], E1, [FULL, NONE, NONE, NONE]),
    ([clue("credits"), clue("length")], E1, [NONE, HALF, NONE, HALF]),
    ([clue("shared credits")], E1, [NONE, HALF, NONE, NONE]),
    ([clue("title", OTHER, True), clue("subtitles", alone=True)], E1, [CROSS, NONE, FULL, NONE]),
    ([clue("summary", OTHER), clue("subtitles", alone=True)], E1, [NONE, NONE, FULL, NONE]),
    ([clue("summary"), clue("subtitles", OTHER)], E1, [NONE, NONE, HALF, NONE]),
    ([clue("title", alone=True), clue("length")], None, [CROSS, NONE, NONE, CROSS])])
def test_clue_marks(clues, episode, expected):
    marks = clue_marks(MatchResult("k", episode, False, 0.0, None, 0.0, "", clues=tuple(clues)))
    assert marks == list(zip(("title-card", "credits", "what-is-said", "length"), expected))


def test_clue_marks_of_a_movie():
    movie = Movie(603, "The Violet", "1999", "", 136)
    result = MatchResult("k", movie, True, 0.0, None, 0.0, "", clues=(Clue("title", "movie-603", "", True),))
    assert clue_marks(result)[0] == ("title-card", "full")


def test_a_saved_picture_does_not_wait_for_a_slow_one(tmp_path, monkeypatch):
    found, go_on, reading = Pictures(tmp_path), threading.Event(), threading.Event()
    found._save(found._at("a.mkv", 1, 1, 2), b"saved")
    monkeypatch.setattr("mediasleuth.pictures.read_frame", lambda *_: (reading.set(), go_on.wait(5), b"new")[2])
    slow = threading.Thread(target=found.make, args=("b.mkv", 1, 1, 2, 60.0))
    slow.start()
    try:
        assert reading.wait(5)
        got = []
        quick = threading.Thread(target=lambda: got.append(found.make("a.mkv", 1, 1, 2, 60.0)))
        quick.start()
        quick.join(2)
        assert got == [b"saved"]
    finally:
        go_on.set()
        slow.join()


def cleared_and_moved(review):
    """What a browser with its own copy leaves: the history was cleared, and nobody asked for the picture again."""
    id = review.add("a.mkv")
    review.site.get(f"/review/{id}/frame/2.jpg")
    review.site.post("/history/clear")
    review.approve(review.check())
    return review.store.moves()[-1]


def test_a_moved_file_gets_a_new_picture_if_none_is_saved(review, reads, monkeypatch):  # noqa: F811
    monkeypatch.setattr("mediasleuth.lengths.read_duration", lambda path: 100.0)
    move = cleared_and_moved(review)
    review.site.app.state.lengths._read = lambda path: 100.0
    address = f"/history/{move.id}/picture.jpg"
    for page in ("/moves", f"/history?open=m{move.approval}", "/"):
        assert f'src="{address}"' in review.page(page), page
    before = len(reads)
    first = review.site.get(address)
    assert first.headers["content-type"] == "image/jpeg" and reads[before:] == [(str(move.destination), 40.0)]
    assert review.site.get(address).content == first.content and len(reads) == before + 1  # saved now
    review.site.post("/history/undo", data={"move": str(move.id)})
    review.site.app.state.moves.wait()
    assert review.site.get(address).content == first.content


@pytest.mark.parametrize("problem", ["gone", "another file", "no length"])
def test_a_moved_file_without_a_picture_shows_a_film_icon(review, reads, problem):  # noqa: F811
    move = cleared_and_moved(review)
    review.site.app.state.lengths._read = lambda path: None if problem == "no length" else 100.0
    if problem != "no length":
        move.destination.unlink()
    if problem == "another file":
        move.destination.write_bytes(b"something else entirely")
    before = len(reads)
    answer = review.site.get(f"/history/{move.id}/picture.jpg")
    assert answer.status_code == 200 and "svg" in answer.headers["content-type"] and len(reads) == before
    assert answer.headers["cache-control"] == "no-store"  # its drive may be back later


def test_pictures_do_not_keep_pages_waiting():
    app, stuck, begun = FastAPI(), threading.Event(), []

    @app.get("/picture")
    @module.on_its_own
    def one():
        begun.append(1)
        stuck.wait(10)

    @app.get("/page")
    def page():
        return "here"

    async def look():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://here") as web:
            many = [asyncio.create_task(web.get("/picture")) for _ in range(60)]  # more than there are workers for pages
            await asyncio.sleep(0.2)
            answer = await asyncio.wait_for(web.get("/page"), 3)
            stuck.set()
            return answer.json(), {(await one).status_code for one in many}
    try:
        assert asyncio.run(look()) == ("here", {200}) and len(begun) == 60
    finally:
        stuck.set()
