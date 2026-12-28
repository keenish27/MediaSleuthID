"""The page of one file: what it asks first, and where a missing answer is pointed out."""

import re
from dataclasses import replace

from helpers import words
from mediasleuth.movies import _MUCH_SHORTER
from test_movie_pages import VIOLET, review  # noqa: F401
from test_next_steps import strip
from test_review import DISC, Review
from test_web import site  # noqa: F401


def short(review, **more):  # noqa: F811
    id = review.add("m.mkv", VIOLET, "unsure", movie=True, minutes=6, **more)
    row = next(row for row in review.store.review_rows() if row.id == id)
    review.store.save_review(0, row.group, [row.file], [replace(row.result, reason=_MUCH_SHORTER)])
    return id


def save(review, id, **fields):  # noqa: F811
    form = {name: value for name, value in review.form(review.page(f"/review?open={id}")).items()
            if name not in ("is", "movie", "episode")}
    return review.send(f"/review/{id}/pick", form, use="1", **fields).html


def group(page, name):
    """The part of the page that asks this."""
    return page.partition(f'id="ask-{name}"')[2].partition("</fieldset>")[0]


def test_a_short_file_is_asked_about_first(review):  # noqa: F811
    page = review.page(f"/review?open={short(review)}")
    assert "<h1>What is this file?</h1>" in page
    assert "m.mkv, 6 min. The Violet (1999) is 2 h 16 min." in words(page)
    assert page.index('id="ask-is"') < page.index('id="ask-movie"') and "Of which movie" in words(page)
    assert re.findall(r'name="(movie|is)" value="(\w+)" checked', page) == [("movie", "603")]


def test_a_file_of_normal_length_asks_for_the_movie_first(review):  # noqa: F811
    page = review.page(f"/review?open={review.add('m.mkv', VIOLET, 'likely', movie=True, minutes=136)}")
    assert "Is this The Violet (1999)?" in words(page) and page.index('id="ask-movie"') < page.index('id="ask-is"')


def test_a_missing_answer_is_pointed_out_at_its_question(review):  # noqa: F811
    id = short(review)
    page = save(review, id, movie="603")
    assert "Choose whether this is the whole movie" in words(group(page, "is"))
    assert "autofocus" in group(page, "is") and "Choose whether" not in group(page, "movie")
    assert page.count('role="alert"') == 1 and "<svg" in page.partition('id="bar"')[2].split("</b>")[0]
    assert "Choose whether" in words(group(save(review, id), "is"))  # the first question that has no answer
    other = review.add("n.mkv", None, "unsure", folder="N", movie=True)
    assert "Choose a movie." in words(group(save(review, other, **{"is": "whole"}), "movie"))


def test_a_missing_episode_is_pointed_out_at_the_question(review):  # noqa: F811
    page = save(review, review.add("a.mkv", kind="unsure"))
    assert "Choose an episode, or type a name." in words(group(page, "episode")) and page.count('role="alert"') == 1


def test_only_the_whole_movie_can_be_had_already(review):  # noqa: F811
    first = review.add("whole.mkv", VIOLET, movie=True, minutes=136)
    review.approve(review.check(tick=[first]))
    page = review.page(f"/review?open={short(review, folder='OTHER')}")
    assert "You already have this one" in words(group(page, "is")).split("One part of it")[0]
    assert "You already have this one" not in words(group(page, "movie"))


def test_a_phone_shows_the_evidence_above_the_answers(review):  # noqa: F811
    page = review.page(f"/review?open={review.add('a.mkv', kind='likely')}")
    glance = page.partition('class="glance"')[2].partition('id="ans"')[0]
    assert "/frame/2.jpg" in glance and "Likely" in glance and "because likely" in glance
    assert 'href="#oc"' in glance and "See all the clues" in glance and "Not included" not in strip(page)
