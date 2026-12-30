"""Groups of files that fold away. How they slide was looked at in a browser."""

import re

from mediasleuth.looks import STATIC
from test_fix_pages import fix  # noqa: F401  (these are fixtures)
from test_review import E1, E2, review  # noqa: F401
from test_web import site  # noqa: F401


def folds(page):
    return re.findall(r'<details class="grp" open><summary>.*?<h2 id="([^"]+)">(.*?)</h2>', page, re.S)


def test_each_group_on_review_folds_and_starts_open(review):  # noqa: F811
    review.add("a.mkv", E1, "strong")
    review.add("b.mkv", E2, "likely")
    page = review.page()
    assert len(folds(page)) == page.count('<section class="sheet"') == 1
    assert page.index("<summary>") < page.index(">2 files</span>") < page.index("</summary>") < page.index('name="tick"')


def test_the_groups_on_fix_names_fold(fix):  # noqa: F811
    fix.add("Season 04/Show - S04E01 - A.mkv", "S04E02")
    fix.add("Season 04/Show - S04E03 - C.mkv", "S04E04", kind="unsure")
    assert {name for name, _ in folds(fix.page())} >= {"wrong"}


def test_pages_with_groups_may_run_the_script(review):  # noqa: F811
    review.add("a.mkv", E1, "strong")
    page = review.site.get("/review")
    script = re.search(r'<script src="(/static/folds\.js\?v=\w+)" defer></script>', page.text)[1]
    assert "javascript" in review.site.get(script).headers["content-type"]
    policy = page.headers["content-security-policy"]
    assert "script-src 'self';" in policy and "connect-src 'self';" in policy and "unsafe" not in policy


def test_all_that_folds_has_one_box_to_slide():
    for path in (STATIC.parent / "templates").glob("*.html"):
        text = path.read_text()
        assert text.count("<details") == text.count('<div class="fd">') == text.count("</div></details>"), path.name


def test_a_closed_group_keeps_its_ticks_in_the_count():
    """A browser counts no ticks in what content-visibility hides."""
    assert "details::details-content{content-visibility:visible;" in (STATIC / "app.css").read_text()
