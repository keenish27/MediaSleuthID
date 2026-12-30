"""Home's reminder that names checked on Fix names wait for the user."""

import re

import pytest

from helpers import words
from mediasleuth.fixes import show_changes
from mediasleuth.home import State, opening
from mediasleuth.library import read_show
from mediasleuth.names_waiting import NamesWaiting, names_waiting, remember
from test_fix_pages import SHOW, fix, named, site  # noqa: F401  (fixtures)


def matched(fix):
    """What the runner does when a match of the show ends."""
    show = read_show(fix.root)
    remember(show, show_changes(show, fix.store), fix.store)


@pytest.fixture
def home(fix):  # noqa: F811
    (fix.site.data / "Input").mkdir(exist_ok=True)
    fix.store.finish_batch(fix.store.start_batch(), "done")
    return lambda: fix.page("/")


def reminds(page):
    text = words(page)
    assert ("Names waiting for you" in text) == ("Stop reminding me" in text) != ("Wrong names in your library?" in text)
    return "Names waiting for you" in text


@pytest.mark.parametrize("wrong, unsure, title, note, line, button", [
    (4, 2, "4 names to fix", "Also, 2 files need your answer.", "Foxtail has 4 names to fix.", "See names"),
    (1, 1, "1 name to fix", "Also, 1 file needs your answer.", "Foxtail has 1 name to fix.", "See names"),
    (1, 0, "1 name to fix", "", "Foxtail has 1 name to fix.", "See names"),
    (0, 1, "1 file needs your answer", "", "Foxtail: 1 file needs your answer.", "See files"),
    (0, 3, "3 files need your answer", "", "Foxtail: 3 files need your answer.", "See files")])
def test_what_it_says(wrong, unsure, title, note, line, button):
    waiting = NamesWaiting("/s", "Foxtail", wrong, unsure, 0)
    first, lines = opening(State("/in", True, names_waiting=waiting))
    assert (first.title, first.note, first.main.label, lines) == (title, note, button, [])
    _, [other] = opening(State("/in", True, sure=1, names_waiting=waiting))
    assert (other.text, other.action.label, other.other.label) == (line, button, "Stop reminding me")


def test_wrong_names_are_mentioned_until_they_are_renamed(fix, home):  # noqa: F811
    fix.swap()
    fix.add(named("S04E03"), "S04E02", "unsure")
    assert not reminds(home())
    matched(fix)
    page = home()
    assert reminds(page) and f"{SHOW}: 2 to fix, 1 not sure." in words(page)
    fix.page()
    assert reminds(home())
    fix.approve(fix.check())
    assert not reminds(home())


def test_undoing_the_rename_does_not_bring_it_back(fix, home):  # noqa: F811
    fix.swap()
    matched(fix)
    fix.approve(fix.check())
    [one] = fix.store.fix_sets("done")
    fix.send("/history/undo-names", {"set": str(one.id)})
    assert fix.store.fix_sets("back") and not reminds(home())


def test_unsure_files_are_mentioned_until_they_were_seen(fix, home):  # noqa: F811
    fix.add(named("S04E03"), "S04E02", "unsure")
    matched(fix)
    assert reminds(home())
    fix.page()
    assert not reminds(home())


def test_names_that_need_nothing_are_not_mentioned(fix, home):  # noqa: F811
    fix.add(named("S04E01"), "S04E01")
    fix.add(named("S04E02"), "S04E02", "unsure")
    fix.add("Season 04/other S04E03.mkv", "S04E03")
    fix.put(named("S03E01"))
    matched(fix)
    assert not reminds(home())


def test_stop_reminding_me_lasts_until_the_next_match(fix, home):  # noqa: F811
    fix.swap()
    matched(fix)
    fix.send("/fix/quiet")
    assert not reminds(home())
    fix.page()
    assert not reminds(home()) and "Names to fix (2)" in words(fix.page())
    matched(fix)
    assert reminds(home())


def test_another_show_or_a_missing_drive(fix, home):  # noqa: F811
    fix.swap()
    matched(fix)
    away = fix.root.rename(fix.root.with_name("away"))
    assert reminds(home())
    away.rename(fix.root)
    other = fix.root.with_name("Foxtail")
    (other / "Season 01").mkdir(parents=True)
    fix.store.set_setting("names_dir", str(other))
    page = home()
    assert reminds(page) and f"{SHOW}: 2 to fix" in words(page)
    fix.page()  # the other show's list
    assert reminds(home())
    back = dict(re.findall(r'<input type="hidden" name="(section|folder)" value="([^"]*)">', page))
    assert page.count('action="/settings"') == 2 and back == {"section": "names", "folder": str(fix.root)}
    assert fix.send("/settings", back).url.path == "/fix" and "Names to fix (2)" in words(fix.page())
    assert 'action="/settings"' not in home()


def test_another_show_without_wrong_names_keeps_the_reminder(fix, home):  # noqa: F811
    fix.swap()
    matched(fix)
    other = fix.root.with_name("Foxtail")
    (other / "Season 01").mkdir(parents=True)
    (other / "Season 01" / "Foxtail S01E01.mkv").write_bytes(b"x")
    show = read_show(other)
    remember(show, [], fix.store)
    assert names_waiting(fix.store).root == str(fix.root)
    remember(read_show(fix.root), [], fix.store)
    assert names_waiting(fix.store) is None


def test_a_protected_show_is_not_mentioned(fix, home):  # noqa: F811
    fix.swap()
    matched(fix)
    (fix.site.data / "protected-folders.txt").write_text(str(fix.root))
    assert not reminds(home())
