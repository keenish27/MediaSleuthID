"""What the pages mark and say about an old and a new name."""

import unicodedata

import pytest

from mediasleuth.fix_pages import name_parts
from mediasleuth.name_difference import difference

SHOW = "Psych - S01E08 - "


def compare(old, new, moves=False):
    return difference(f"{SHOW}{old}.mkv", f"{SHOW}{new}.mkv", name_parts, moves)


def marked(parts):
    return [text for part in parts for text, changed in part if changed]


def whole(parts):
    return "".join(text for part in parts for text, _ in part)


@pytest.mark.parametrize("old, new, marks, note", [
    ("Shawn vs. The Red Phantom", "Shawn vs. the Red Phantom", (["The"], ["the"]),
     "Only capital letters change: “The” becomes “the”."),
    ("Whos There Now", "Who's There Now", (["Whos"], ["Who's"]), "Only punctuation changes: “Whos” becomes “Who's”."),
    ("One, Two Three", "One Two Three", (["One,"], ["One"]), "Only punctuation changes: “One,” becomes “One”."),
    ("At the Cafe Tonight", "At the Café Tonight", (["Cafe"], ["Café"]), "Only accents change: “Cafe” becomes “Café”."),
    ("The Spellingg Bee", "The Spelling Bee", (["Spellingg"], ["Spelling"]),
     "Only one word changes: “Spellingg” becomes “Spelling”."),
    ("The Red Head Club", "The Redhead Club", (["Red Head"], ["Redhead"]), "“Red Head” becomes “Redhead”."),
    ("The Sun Flower Club", "The Sunflower Club", (["Sun Flower"], ["Sunflower"]), "“Sun Flower” becomes “Sunflower”."),
    ("Black and Tan", "Black and Tan Part 1", ([], ["Part 1"]), "“Part 1” is added."),
    ("Black and Tan 1080p", "Black and Tan", (["1080p"], []), "“1080p” is removed."),
    ("Now Or Never Is Not A Plan", "Now or Never Is Not a Plan", (["Or", "A"], ["or", "a"]),
     "Only capital letters change: “Or” becomes “or”, and “A” becomes “a”."),
    ("One Or Two Or Three Or Four", "One or Two or Three or Four", (["Or"] * 3, ["or"] * 3),
     "Only capital letters change."),
    ("Cloudy...With A Chance Of Rain", "Cloudy... with a Chance of Rain",
     (["Cloudy...With A", "Of"], ["Cloudy... with a", "of"]),
     "“Cloudy...With A” becomes “Cloudy... with a”, and “Of” becomes “of”."),
])
def test_the_words_that_change_are_marked_and_said(old, new, marks, note):
    found = compare(old, new)
    assert (marked(found.old), marked(found.new)) == marks
    assert found.note == note


def test_nothing_is_marked_when_most_words_change():
    found = compare("Pilot Episode", "Speak Now or Forever Hold Your Piece")
    assert marked(found.old) == marked(found.new) == [] and found.note == ""


def test_a_name_all_in_capitals_is_only_said():
    found = compare("SHAWN VS. THE RED PHANTOM", "Shawn vs. the Red Phantom")
    assert marked(found.new) == [] and found.note == "Only capital letters change."


def test_spaces_that_a_browser_hides_are_said():
    assert compare("Two  Words", "Two Words").note == "Only spaces change."


def test_a_file_that_only_goes_to_another_folder():
    found = compare("Forget Me Not", "Forget Me Not", moves=True)
    assert found.note == "Only the folder changes." and marked(found.new) == []
    assert compare("Forget Me not", "Forget Me Not", moves=True).note == (
        "In the name, only capital letters change: “not” becomes “Not”.")


def test_an_accent_stored_in_two_ways_is_no_difference():
    found = compare(unicodedata.normalize("NFD", "The Café"), "The Café")
    assert marked(found.old) == [] and found.note == ""


def test_endings_are_never_marked():
    found = difference(f"{SHOW}The Bea.en.forced.srt", f"{SHOW}The Bee.en.forced.srt", name_parts)
    assert (marked(found.old), marked(found.new)) == (["Bea"], ["Bee"])


@pytest.mark.parametrize("old, new", [
    ("x.mkv", f"{SHOW}Title.mkv"), ("Psych (2006) - S01E08 - A Title.mkv", f"{SHOW}A Title.mkv"),
    (".mkv", "a.mkv"), ("S01E08", "S01E08 - One.mkv"), ("a  b.mkv", "a b.mkv")])
def test_the_pieces_are_the_whole_name(old, new):
    found = difference(old, new, name_parts)
    assert (whole(found.old), whole(found.new)) == (old, new)
