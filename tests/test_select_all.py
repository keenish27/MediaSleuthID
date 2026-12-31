"""Select all in a group of files. What a click does was looked at in a browser."""

import re

from mediasleuth import mover
from mediasleuth.looks import STATIC
from test_fix_pages import fix, named  # noqa: F401  (these are fixtures)
from test_review import E1, E2, review  # noqa: F401
from test_web import site  # noqa: F401

ALL = re.compile(r'<label class="pickl every" hidden><input type="checkbox" autocomplete="off" aria-label="Select all: ([^"]*)">')


def groups(page):
    """What each group of files is called, and what its Select all is called."""
    return {re.sub(r" \(\d+\)", "", re.search(r"<h2[^>]*>(.*?)</h2>", part)[1]): ALL.findall(part)
            for part in page.split('<details class="grp"')[1:]}


def test_each_section_with_checkboxes_has_its_own(fix):  # noqa: F811
    fix.swap()
    fix.add("Season 03/s03e02.mkv", "S03E02")
    fix.add("Season 03/x.mkv")
    fix.add(named("S03E04"), "S03E04", "unsure")
    page = fix.page()
    assert groups(page) == {
        "Names to fix": ["Names to fix"], "Unsure": [], "Right episode, written differently":
        ["Right episode, written differently"], "Probably right": []}
    assert '<script src="/static/ticks.js?v=' in page


def test_a_protected_folder_has_none(fix):  # noqa: F811
    fix.swap()
    (fix.site.data / mover.PROTECTED_LIST).write_text(f"{fix.root}\n")
    page = fix.page()
    assert "This folder is protected" in page and not ALL.search(page)


def test_each_show_on_review_has_its_own(review):  # noqa: F811
    review.add("a.mkv", E1)
    review.add("b.mkv", E2, "likely")
    page = review.page()
    assert list(groups(page).values()) == [["Atlantic Lighthouses, Season 4"]]
    assert '<script src="/static/ticks.js?v=' in page


def test_its_own_checkbox_is_never_sent_or_counted():
    script, kit = (STATIC / "ticks.js").read_text(), (STATIC.parent / "templates/_kit.html").read_text()
    box = re.search(r'<label class="pickl every".*?</label>', kit)[0]
    assert " name=" not in box and "input[name=tick]:enabled" in script
