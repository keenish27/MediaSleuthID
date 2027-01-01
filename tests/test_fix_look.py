"""Fix names: what the pages say and offer in the new looks."""

import re

import pytest

from helpers import words
from mediasleuth import mover
from mediasleuth.matching import NOTHING_COMPARED
from test_fix_pages import SHOW, episode, fix, half_done, named  # noqa: F401
from test_web import site  # noqa: F401


def bar(page):
    return page.split('id="bar"')[1].split("</form>")[0]


def test_fix_names_starts_with_one_button(fix):  # noqa: F811
    fix.store.set_setting("names_dir", "")
    page = fix.page()
    main = page.split("<main")[1].split("</main>")[0]
    assert re.findall(r'class="btn main"[^>]*>([^<]*)', main) == ["Choose a show’s folder"]
    assert "Nothing is renamed until you approve it." in words(page) and "<table" not in page


def test_a_folder_that_is_not_matched_yet_says_so(fix):  # noqa: F811
    fix.put(named("S04E01"))
    fix.put(named("S04E02"))
    text = words(fix.page())
    assert "The app hasn't looked at 2 files yet" in text and "they may be wrong" in text
    assert "Match 2 files" in words(bar(fix.page())) and "Matching changes nothing in this folder." in text


def test_sections_come_in_order_and_empty_ones_are_left_out(fix):  # noqa: F811
    fix.swap()
    text = words(fix.page())
    assert "Names to fix (2)" in text and "Unsure (" not in text and "written differently" not in text
    fix.add(named("S03E01"), "S03E01")
    fix.add("Season 03/x.mkv")
    fix.add("Season 03/s03e02.mkv", "S03E02")
    fix.put("Featurettes/Bloopers.mkv")
    text = words(fix.page())
    places = [text.index(part) for part in ("Names to fix (2)", "Unsure (1)", "written differently (1)",
                                            "Already right (1)", "Left alone (1)")]
    assert places == sorted(places)
    assert "New name Atlantic Lighthouses - S03E02 - Older 2.mkv" in text


def test_a_guess_that_is_already_the_name_needs_nothing(fix):  # noqa: F811
    fix.add(named("S03E01"), "S03E01")
    fix.add(named("S04E01"), "S04E01", "unsure")
    page = fix.page()
    text = words(page)
    assert "Probably right (1)" in text and "Already right (1)" in text and "Unsure (" not in text
    assert "Same as the app's best guess, but not proven." in text and "because unsure" in text
    assert "1 name is right, and 1 probably right." in words(bar(page)) and "nothing you need to fix" in text
    assert "who they say they are" not in text and 'name="tick"' not in page and "Choose episode" not in page


def test_a_name_that_is_kept_doesnt_mention_the_weak_guess(fix):  # noqa: F811
    id = fix.add(named("S04E01"), "S04E03", "unsure", reason=NOTHING_COMPARED, missing=["S04E01", "S04E03"], dialogue=0.0)
    page = fix.page()
    text = words(page)
    assert "Probably right (1)" in text and "Unsure (" not in text and "nothing you need to fix" in text
    assert "no other file claims this episode" in text and "best guess, but" not in text
    assert "S04E03" not in text and "Title 3" not in text
    opened = words(fix.page(f"/fix?open={id}"))
    assert "no other file claims this episode" in opened and "Is it" not in opened


def test_only_a_guess_that_differs_needs_an_answer(fix):  # noqa: F811
    fix.add(named("S04E01"), "S04E01", "unsure")
    fix.add(named("S04E02"), "S04E03", "unsure")
    page = fix.page()
    text = words(page)
    assert "1 file needs your answer" in words(bar(page)) and "1 to check" in page
    assert text.index("Unsure (1)") < text.index("Probably right (1)")


def test_nothing_needs_an_answer_while_files_wait_to_be_matched(fix):  # noqa: F811
    fix.add(named("S04E01"), "S04E01", "unsure")
    fix.put(named("S04E02"))
    text = words(bar(fix.page()))
    assert "Nothing to fix so far" in text and "0 files" not in text


def test_swapped_files_share_one_checkbox(fix):  # noqa: F811
    fix.add(named("S04E01"), "S04E02")
    fix.add(named("S04E02"), "S04E01", "likely")
    fix.add("Season 03/a.mkv", "S03E01")
    page = fix.page()
    [group] = re.findall(r'<tbody class="lk2">.*?</tbody>', page, re.S)
    text = words(group)
    assert text.count("Swap these 2 names") == 1 and "Not included, both keep their names" in text
    assert group.count('type="checkbox"') == 1 and "a.mkv" not in group and "<th" not in group


def test_the_shared_checkbox_includes_every_file_and_is_remembered(fix):  # noqa: F811
    ids = set(fix.swap())
    assert fix.ticked() == ids
    fix.check(untick=ids)
    assert fix.ticked() == set() and " checked" not in fix.page().split('class="lk2"')[1].split("</tbody>")[0]
    fix.check(tick=ids)
    assert fix.ticked() == ids and "Rename 2 files" in words(fix.check())


def test_a_swap_starts_included_only_if_every_match_is_sure(fix):  # noqa: F811
    fix.add(named("S04E01"), "S04E02")
    fix.add(named("S04E02"), "S04E01", "likely")
    assert fix.ticked() == set()


def test_a_chain_keeps_a_checkbox_for_each_file(fix):  # noqa: F811
    first = fix.add(named("S04E01"), "S04E02")
    last = fix.add(named("S04E02"), "S04E03")
    page = fix.page()
    [group] = re.findall(r'<tbody class="lk2">.*?</tbody>', page, re.S)
    assert group.count('type="checkbox"') == 2 and "Swap these" not in group
    assert words(group).count(f"Needs the name that {named('S04E02').split('/')[-1]} has now, so include that file too.") == 1
    assert "Rename 1 file" in words(fix.check(untick={first})) and fix.ticked() == {last}


def test_a_protected_swap_has_no_checkbox(fix, monkeypatch):  # noqa: F811
    fix.swap()
    monkeypatch.setattr(mover, "may_be_protected", lambda *_: True)
    assert "Swap these 2 names" in words(fix.page()) and 'type="checkbox"' not in fix.page()


def test_no_word_about_linked_files_without_any(fix):  # noqa: F811
    fix.add("Season 03/a.mkv", "S03E01")
    assert "Swap these" not in words(fix.page()) and "lk2" not in fix.page()


def test_strip_counts_and_leads_to_the_new_names(fix):  # noqa: F811
    fix.swap()
    text = words(bar(fix.page()))
    assert "of 2 files included" in text and "Nothing is renamed yet." in text and "Next: see new names" in text


def test_the_reason_has_its_number_here_too(fix):  # noqa: F811
    from mediasleuth.models import Clue
    from dataclasses import replace
    id = fix.add("Season 03/a.mkv", "S03E01", "likely")
    [row] = fix.store.review_rows()
    fix.store.save_review(0, row.group, [row.file], [replace(row.result, clues=(
        Clue("summary", "S03E01", "67% of the summary's words are spoken", False),))])
    for page in (fix.page(), fix.page(f"/fix?open={id}")):
        assert "67% of the words in this episode's summary are spoken." in words(page)


def test_edit_match_opens_a_page_with_only_that_file(fix):  # noqa: F811
    first, _ = fix.swap()
    assert "Edit match" in fix.page()
    page = fix.send("/fix/open", fix.form(), open=first).html
    assert f'action="/fix/{first}/pick"' in page and "Save match" in bar(page) and "Back to Fix names" in bar(page)
    assert "Is this S04E02 Title 2?" in words(page) and "has this number now, but it matches S04E01." in words(page)
    assert f'href="/fix#file-{first}"' in page and "It's a movie" not in words(page)


def test_match_again_keeps_what_was_selected(fix):  # noqa: F811
    first, second = fix.swap()
    fix.site.app.state.runner.start = lambda **_: None  # a new match may start with other ticks
    fix.send("/fix/match", fix.form(untick={first}))
    assert {row.id: row.ticked for row in fix.store.review_rows()}[first] is False


def test_unfinished_work_hides_the_rest(fix):  # noqa: F811
    half_done(fix)
    page = fix.page()
    assert "2 files are only partly renamed" in words(page) and "Put the old names back" in page
    assert "Has a temporary name" in page
    assert "Names to fix" not in page and "Match again" not in page and "Choose another show" not in page


def test_everything_right_says_so(fix):  # noqa: F811
    fix.add(named("S04E01"), "S04E01")
    fix.add(named("S04E02"), "S04E02")
    text = words(fix.page())
    assert "All the names are right." in text and "All 2 names match what the app found" in text
    assert "Next:" not in fix.page()
    fix.add("Season 04/x.mkv")
    assert "All the names are right" not in words(fix.page())


def test_not_everything_is_right_while_a_video_is_unmatched(fix):  # noqa: F811
    fix.add(named("S04E01"), "S04E01")
    fix.put(named("S04E02"))
    text = words(fix.page())
    assert "All the names are right" not in text and "The app hasn't looked at 1 file yet" in text


def test_undo_all_after_renaming(fix):  # noqa: F811
    fix.swap()
    before = fix.files()
    done = fix.approve(fix.check())
    text = words(done)
    assert "Done. 2 files renamed" in text and "Undo this rename" in text and f"Back to {SHOW}" in text
    assert "S04E01 - Title 1" in text and "S04E02 - Title 2" in text
    fix.send("/history/undo-names", {"set": re.findall(r'name="set" value="(\d+)"', done.html)})
    assert fix.files() == before
    assert "2 files renamed" not in words(fix.page()) and "Names to fix (2)" in words(fix.page())


def test_renamed_page_is_shown_once(fix):  # noqa: F811
    fix.swap()
    fix.approve(fix.check())
    assert "All the names are right." in words(fix.page())


def test_protected_folder_has_nothing_to_select(fix):  # noqa: F811
    first, _ = fix.swap()
    (fix.site.data / mover.PROTECTED_LIST).write_text(f"{fix.root}\n")
    page = fix.page()
    assert 'name="tick"' not in page and "Next:" not in page and "This folder is protected" in page
    fix.send("/fix/open", fix.form(html=page), open=first)
    assert all(row.ticked is None for row in fix.store.review_rows())


def test_check_page_says_included_and_leads_to_the_file_in_the_way(fix):  # noqa: F811
    ids = fix.ring()
    fix.add("Season 03/a.mkv", "S03E01")
    page = fix.check(untick={ids[2]}).html
    assert "Include it too, or choose its episode first." in page and "Tick" not in page
    assert f'href="/fix?open={ids[2]}"' in page
    fix.add("Season 03/b.mkv", "S03E01")
    assert "Another included file would get the same name" in fix.check().html


@pytest.mark.parametrize("status, says", [("working", "Renaming was interrupted"),
                                          ("waiting", "2 files are waiting to be renamed")])
def test_other_unfinished_states_have_their_title(fix, status, says):  # noqa: F811
    half_done(fix)
    fix.store.update_fix(fix.store.fix_sets()[0].id, status)
    fix.site.app.state.fixes.paused = ""
    assert says in words(fix.page())


def test_match_again_is_above_the_files(fix):  # noqa: F811
    first, _ = fix.swap()
    page = fix.page()
    assert page.count(">Match again<") == 1 and page.index(">Match again<") < page.index(f'id="file-{first}"')
    assert page.index(">Next<") < page.index(">Match again<")  # Enter presses a form's first button


def test_match_again_is_above_the_files_when_all_names_are_right(fix):  # noqa: F811
    fix.add(named("S04E01"), "S04E01")
    page = fix.page()
    assert page.count(">Match again<") == 1 and page.index(">Match again<") < page.index("Already right (1)")


def test_new_files_beside_matched_ones_leave_the_form_whole(fix):  # noqa: F811
    """Browsers end the outer form where a form inside it ends, and then the boxes and buttons below do nothing."""
    fix.swap()
    fix.put(named("S04E05"))
    page = fix.page()
    picking = page.split('class="pickf"')[1].split("</form>")[0]
    assert "<form" not in picking and 'name="tick"' in picking and "Next: see new names" in picking
    assert "The app hasn't looked at 1 file yet. Press Match again." in words(page)


def test_no_match_again_while_matching(fix):  # noqa: F811
    fix.swap()
    fix.put(named("S04E05"))
    fix.store.start_batch()
    assert "See progress" in fix.page() and "Match again" not in fix.page()


def test_a_name_written_differently_shows_what_changes(fix):  # noqa: F811
    id = fix.add(named("S04E01").replace("Title", "title"), "S04E01")
    page = fix.page()
    row = page.split(f'id="file-{id}"')[1].split("</tr>")[0]
    assert '<span class="df">title</span>' in row and '<mark class="df">Title</mark>' in row
    assert "Only capital letters change: “title” becomes “Title”." in row.replace("&#8220;", "“")
    assert f'aria-describedby="differs-{id}"' in row and f'id="differs-{id}"' in row
    assert "Not included" not in words(row) and "These stay as they are unless you include them." in words(page)
    checked = fix.check(tick={id}).html
    assert '<mark class="df">Title</mark>' in checked and "Only capital letters change" in words(checked)


def test_a_right_name_in_the_wrong_folder_is_not_called_new(fix):  # noqa: F811
    id = fix.add(named("S04E01").replace("Season 04", "Season 03"), "S04E01")
    fix.put(named("S04E02"))
    row = words(fix.page().split(f'id="file-{id}"')[1].split("</tr>")[0])
    assert "Only the folder changes." in row and "Goes to Season 04" in row and "New name" not in row


def test_a_subtitle_file_shows_what_changes_without_a_note(fix):  # noqa: F811
    id = fix.add(named("S04E01").replace("Title", "title"), "S04E01")
    fix.put(named("S04E01", ".en.srt").replace("Title", "title"))
    checked = fix.check(tick={id}).html
    assert checked.count('<mark class="df">Title</mark>') == 2 and words(checked).count("Only capital letters change") == 1


def split(fix, kind="likely", endings=(".mkv", ".mkv")):
    ids = [fix.add(named(code, ending), "S04E01", kind, part=part)
           for part, (code, ending) in enumerate(zip(("S04E01", "S04E02"), endings), 1)]
    return ids


def test_parts_of_one_episode_share_a_box_that_starts_empty(fix):  # noqa: F811
    ids = split(fix)
    page = fix.page()
    [group] = re.findall(r'<tbody class="lk2">.*?</tbody>', page, re.S)
    text = words(group)
    assert "One episode in 2 files" in text and "Swap" not in text and "same format" not in text
    assert "leave them as they are" in text and ", part 1" in text and ", part 2" in text
    assert group.count('type="checkbox"') == 1 and fix.ticked() == set()
    checked = fix.check(tick=ids)
    assert words(checked).count("Changes together with the other part") == 2 and "Swaps" not in checked.html
    fix.approve(checked)
    assert sorted(fix.files()) == [f"Season 04/{SHOW} - S04E01 - pt{n}.mkv" for n in (1, 2)]
    assert f"1 episode: {SHOW} S04E01" in words(fix.page("/history")) and "S04E01-pt" not in fix.page("/history")


def test_parts_keep_their_names_once_they_are_right(fix):  # noqa: F811
    for part in (1, 2):
        fix.add(f"Season 04/{SHOW} - S04E01 - pt{part}.mkv", "S04E01", "likely", part=part)
    assert "All 2 names match" in words(fix.page())


def test_parts_in_two_formats_get_a_warning(fix):  # noqa: F811
    split(fix, endings=(".mkv", ".mp4"))
    assert "These have different formats, so they may not play as one video." in words(fix.page())


def test_edit_match_knows_the_part(fix):  # noqa: F811
    first, second = split(fix)
    opened = fix.page(f"/fix?open={second}")
    assert re.search(r'name="split" value="1" checked', opened) and '<option value="2" selected>' in opened
    for id, part in ((first, "2"), (second, "1")):
        fix.send(f"/fix/{id}/pick", {"episode": "S04E01", "split": "1", "part": part})
    assert {row.id: row.pick.part for row in fix.store.review_rows()} == {first: 2, second: 1}
    fix.send(f"/fix/{first}/pick", {"episode": "S04E01", "part": "2"})
    assert next(row.pick.part for row in fix.store.review_rows() if row.id == first) is None


@pytest.mark.parametrize("more", [{"part": ""}, {"part": "9"}, {"part": "1", "next": "1"}])
def test_a_part_that_cannot_be_used_is_refused(fix, more):  # noqa: F811
    id = fix.add(named("S04E01"), "S04E01")
    assert fix.send(f"/fix/{id}/pick", {"episode": "S04E01", "split": "1"} | more).status_code == 400
    assert fix.store.review_rows()[0].pick is None
