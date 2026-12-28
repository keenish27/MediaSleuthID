"""Addresses that only take a form are reopened by browsers, above all on phones. They lead back to the list."""

import pytest

from helpers import words
from test_review import review  # noqa: F401  (fixture)
from test_web import site  # noqa: F401  (fixture)


@pytest.mark.parametrize("path, to", [
    ("/review/check", "/review?reopened=1"), ("/review/approve", "/review?reopened=1"),
    ("/review/7/pick", "/review?open=7"), ("/fix/check", "/fix?reopened=1"), ("/fix/7/pick", "/fix?open=7"),
    ("/moves/continue", "/moves"), ("/history/undo", "/history"), ("/go", "/")])
def test_a_reopened_form_leads_back(site, path, to):  # noqa: F811
    answer = site.get(path, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == to


def test_review_says_what_to_do(review):  # noqa: F811
    review.add("a.mkv")
    assert "Check your selection, then press Next again." in words(review.site.get("/review/check"))


def test_nobody_sees_the_web_servers_own_words(site):  # noqa: F811
    page = words(site.get("/nowhere"))
    assert "Not Found" not in page and "There is no page at this address." in page
    assert "Method Not Allowed" not in words(site.post("/history"))
