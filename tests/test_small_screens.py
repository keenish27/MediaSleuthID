"""Words that only a narrow window shows, or that a narrow window lacked."""

from helpers import newest_group, words
from test_fix_history import fix  # noqa: F401
from test_history import approve_all
from test_next_steps import strip
from test_review import E2, review, site  # noqa: F401  (fixtures)

LABELS = '<span class="mo lab">Old name</span>', '<span class="mo lab">New name</span>'


def test_old_and_new_names_are_labelled_in_every_row(review, fix):  # noqa: F811
    review.add("a.mkv")
    review.add("b.mkv", E2)
    approve_all(review)
    for page in (newest_group(review), review.page("/moves")):
        assert [page.count(label) for label in LABELS] == [2, 2]


def test_renamed_files_are_labelled(fix):  # noqa: F811
    fix.swap()
    page = fix.approve(fix.check()).html
    assert "2 files renamed" in words(page) and [page.count(label) for label in LABELS] == [2, 2]


def test_the_number_of_selected_files_is_on_the_phone_button(review):  # noqa: F811
    review.add("a.mkv")
    page = review.page()
    assert 'Next: new names (<span class="live"></span>)' in page and "Nothing is renamed yet." in strip(page)


def test_the_long_path_is_also_in_the_card(review):  # noqa: F811
    review.add("a.mkv")
    page = review.check().html
    assert '<p class="ph">These files go into' in page.partition('id="ready"')[2]
