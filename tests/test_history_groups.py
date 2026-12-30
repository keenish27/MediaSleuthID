"""Opening and closing the groups on History."""

import re

import pytest

from helpers import newest_group, words
from mediasleuth.models import Move
from test_history import approve_all, rows, send
from test_review import DISC, E2, FOLDER, review  # noqa: F401
from test_web import site  # noqa: F401


@pytest.fixture
def many(review):  # noqa: F811
    """`many(3, 51)` makes two groups of moved files, the newest with 51. Their keys are m1 and m2."""
    def make(*sizes, status="moved"):
        for size in sizes:
            first = len(review.store.moves())
            review.store.add_moves([Move(0, 1, review.input / DISC / f"file {first + n}.mkv", review.finished / FOLDER / f"new {first + n}.mkv",
                                         1, 1, 7, (), None, "you") for n in range(size)])
            for move in review.store.moves()[first:]:
                review.store.update_move(move.id, status=status)
                review.store.add_history("moved", move.source.name, "", move.id)
        return review
    return make


def links(page):
    """The address behind each Open and Close, by its spoken name."""
    return {name: address.replace("&amp;", "&") for address, name in re.findall(r'<a class="btn[^"]*" href="([^"]*)" aria-label="([^"]*)"', page)}


def sections(page):
    return re.findall(r'<section class="sheet hg2.*?</section>', page, re.S)


def test_every_group_is_closed_at_first(many):
    page = many(3, 2).page("/history")
    assert rows(page) == {} and len(sections(page)) == 2 and "Undo" not in words("".join(sections(page)))
    assert [name.split(",")[0] for name in links(page)] == ["Open Moved 2 files", "Open Moved 3 files"]
    assert "Open a group to see its files or undo them." in words(page)


def test_a_lone_group_is_closed_too(many):
    assert rows(many(1).page("/history")) == {}


def test_open_and_close_lead_to_the_groups_heading(many):
    review = many(3, 2)
    page = review.page("/history")
    address = list(links(page).values())[1]
    assert address.endswith("#t-m1") and '<h2 id="t-m1" tabindex="-1">' in page
    page = review.page(address)
    assert len(rows(page)) == 3
    [close] = [address for name, address in links(page).items() if name.startswith("Close")]
    assert close.endswith("#t-m1") and rows(review.page(close)) == {}


def test_close_stays_on_the_same_page_of_groups(many):
    review = many(*[1] * 25)
    page = review.page("/history?open=m2")
    [close] = [address for name, address in links(page).items() if name.startswith("Close")]
    assert "page=2" in close and "Page 2 of 2" in words(review.page(close))


@pytest.mark.parametrize("size, twice", [(10, False), (11, True), (51, True)])
def test_a_long_group_can_be_closed_at_its_end(many, size, twice):
    page = many(size).page("/history?open=m1")
    assert ("Close this group" in words(page)) == twice
    assert ("Show all 51 files" in words(page)) == (size == 51)
    assert sum(name.startswith("Close") for name in links(page)) == 1 + twice


def test_undo_stands_before_close_so_that_close_is_where_open_was(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    [section] = sections(newest_group(review))
    assert section.index("Undo all 2") < section.index('aria-label="Close') < section.index("<table")


def test_an_undo_leaves_its_group_open(review):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    page = send(review, "/history/undo", move=review.store.moves()[0].id).text
    assert len(rows(page)) == 2 and any(name.startswith("Close") for name in links(page))


def test_a_closed_group_leads_to_what_is_not_finished(many):
    review = many(2, status="waiting")
    [section] = sections(review.page("/history"))
    assert "2 files not finished" in words(section) and '<a href="/moves">Finish moving</a>' in section
    [section] = sections(review.page("/history?open=m1"))
    assert section.count("Finish moving") == 2  # beside each file, not on top as well


def test_found_groups_are_open_and_have_no_close(many):
    page = many(3, 2).page("/history?q=file")
    assert len(rows(page)) == 5 and links(page) == {} and "Show all" in page


def test_a_group_beyond_the_first_files_found_can_be_opened(many):
    review = many(3, 2, 51)
    page = review.page("/history?q=file")
    assert len(rows(page)) == 50
    for name, address in links(page).items():
        assert name.startswith("Open")
        opened = review.page(address)
        [section] = [one for one in sections(opened) if f'id="{address.partition("#")[2]}"' in one]
        assert len(rows(section)) == int(re.search(r"Moved (\d+)", name)[1])
