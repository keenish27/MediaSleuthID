"""What History says when a file that was replaced is no longer where the app kept it."""

import re

import pytest

from helpers import newest_group, words
from test_history import kept, replace_one, send
from test_review import DISC, review  # noqa: F401
from test_web import site  # noqa: F401

MISSING = "1 replaced file is no longer where the app kept it."
NOTHING = "The file it replaced is no longer kept, so Undo leaves nothing in its place."
AWAY = "The app can't reach the drive with 1 replaced file."


def text(review):  # noqa: F811
    return words(newest_group(review))


@pytest.fixture
def replaced(review):  # noqa: F811
    old = replace_one(review)
    assert MISSING not in text(review) and NOTHING not in text(review) and AWAY not in text(review)
    return old


def test_a_file_that_was_removed_outside_the_app_is_named(review, replaced):  # noqa: F811
    kept(review)[0].unlink()
    page = newest_group(review)
    section = page[page.index('id="replaced"'):]
    assert MISSING in words(section) and replaced.name in words(section) and "Delete" not in words(section)
    assert NOTHING in words(page) and "1 replaced file is missing. See which" in words(page)
    send(review, "/history/undo", move=1)  # it can still be undone
    assert (review.input / DISC / "a.mkv").exists() and not replaced.exists()
    assert MISSING not in text(review) and NOTHING not in text(review)


def test_a_file_that_was_changed_counts_as_missing(review, replaced):  # noqa: F811
    kept(review)[0].write_bytes(b"edited by another program")
    assert MISSING in text(review) and NOTHING in text(review)


def test_the_warning_can_be_dismissed_but_the_note_beside_undo_stays(review, replaced):  # noqa: F811
    kept(review)[0].unlink()
    assert re.search(r'action="/history/missing-seen".*?name="move" value="1".*?Dismiss', newest_group(review), re.S)
    answer = send(review, "/history/missing-seen", move=1)
    assert answer.url.path == "/history"
    assert MISSING not in text(review) and "is missing" not in text(review) and NOTHING in text(review)


@pytest.mark.parametrize("action", ["delete-replaced", "send-to-input"])
def test_what_the_user_did_in_the_app_is_no_surprise(review, replaced, action):  # noqa: F811
    send(review, f"/history/{action}", move=1)
    assert kept(review) == [] and MISSING not in text(review) and NOTHING in text(review)


def test_a_drive_that_is_away_is_not_a_missing_file(review, replaced):  # noqa: F811
    away = review.finished.with_name("Unplugged")
    review.finished.rename(away)
    assert AWAY in text(review) and MISSING not in text(review) and NOTHING not in text(review)
    review.finished.mkdir()  # an empty folder can be left where a drive was
    assert AWAY in text(review) and MISSING not in text(review)
    review.finished.rmdir()
    away.rename(review.finished)
    assert AWAY not in text(review) and "Delete" in text(review)


def test_dismissing_leaves_other_files_alone(review, replaced):  # noqa: F811
    send(review, "/history/missing-seen", move=[1, 99])  # it is there, and 99 is nothing
    assert "Delete" in text(review)
    review.site.post("/history/missing-seen")
    assert review.site.post("/history/missing-seen", data={"move": "1"},
                            headers={"Origin": "https://evil.example"}).status_code == 403
    send(review, "/history/undo", move=1)
    assert replaced.read_bytes() == b"finished earlier"


def test_a_failed_check_is_not_a_missing_file(review, replaced, monkeypatch):  # noqa: F811
    def refuse(*_):
        raise PermissionError
    monkeypatch.setattr("mediasleuth.moves.os.lstat", refuse)
    assert MISSING not in text(review)


def test_finished_folder_chosen_since(review, replaced, tmp_path):  # noqa: F811
    """The old one has a marker too, so its files can still be told from a drive that is away."""
    other = tmp_path / "Other"
    other.mkdir()
    review.site.post("/settings/folders", data={"input": str(review.input), "finished": str(other)})
    review.store.set_setting("finished_dir", str(other))
    assert MISSING not in text(review) and AWAY not in text(review)
    kept(review)[0].unlink()
    assert MISSING in text(review)
    review.finished.rename(review.finished.with_name("Unplugged"))
    assert AWAY in text(review) and MISSING not in text(review)
