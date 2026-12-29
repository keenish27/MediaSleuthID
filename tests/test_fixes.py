"""New names for files that are already in a show's folder: order, links and what blocks them."""

import random
import re
import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from mediasleuth.fixes import TEMP, changes, digest, links, order, plan, temp_path
from mediasleuth.library import ShowFolder, season_number, subtitle_files
from mediasleuth.matching import CREDITS_NARROW, HOLDS_TWO, NOT_CHOSEN, NOTHING_COMPARED, TOO_CLOSE, WAITING
from mediasleuth.models import Clue, Episode, MatchResult, Pick, ReviewRow, VideoFile
from mediasleuth.naming import name_key
from mediasleuth.review import as_item

FOLDER = Path("/Show/Season 01")


def paths(**names):
    return {int(id[1:]): FOLDER / name for id, name in names.items()}


def temps(now):
    return {id: temp_path(path) for id, path in now.items()}


def moves(now, goal):
    return [(step.id, step.start.name, step.end.name) for step in order(now, goal, temps(now))]


def test_plain_rename_is_one_step():
    assert moves(paths(f1="a.mkv"), paths(f1="b.mkv")) == [(1, "a.mkv", "b.mkv")]


def test_file_that_is_already_right_needs_no_step():
    assert moves(paths(f1="a.mkv"), paths(f1="a.mkv")) == []


def test_chain_starts_at_the_free_end():
    steps = moves(paths(f1="a", f2="b", f3="c"), paths(f1="b", f2="c", f3="d"))
    assert steps == [(3, "c", "d"), (2, "b", "c"), (1, "a", "b")]


def test_swap_uses_one_temporary_name():
    steps = moves(paths(f1="a", f2="b"), paths(f1="b", f2="a"))
    assert steps == [(1, "a", f"a{TEMP}"), (2, "b", "a"), (1, f"a{TEMP}", "b")]


def test_ring_of_twenty_takes_21_steps():
    now = {n: FOLDER / f"{n}.mkv" for n in range(20)}
    goal = {n: FOLDER / f"{(n + 7) % 20}.mkv" for n in range(20)}
    steps = order(now, goal, temps(now))
    assert len(steps) == 21 and sum(step.end.name.endswith(TEMP) for step in steps) == 1


def test_capitals_only_goes_through_a_temporary_name():
    assert moves(paths(f1="show.mkv"), paths(f1="Show.mkv")) == [
        (1, "show.mkv", f"show.mkv{TEMP}"), (1, f"show.mkv{TEMP}", "Show.mkv")]


class PretendDisk:
    """Treats capitals as the same name and refuses a name that is taken, as most disks do."""

    def __init__(self, now):
        self.files = {name_key(path): (id, path) for id, path in now.items()}

    def rename(self, step):
        id, _ = self.files.pop(name_key(step.start))
        assert id == step.id and name_key(step.end) not in self.files
        self.files[name_key(step.end)] = (id, step.end)
        assert sum(path.name.endswith(TEMP) for _, path in self.files.values()) <= 1

    def places(self):
        return dict(self.files.values())


def test_every_stop_can_be_finished_or_put_back():
    rng = random.Random(1)
    for number in range(500):
        count = rng.randint(1, 7)
        pool = [f"n{k}" for k in range(count + 2)]
        now = {id: FOLDER / name for id, name in enumerate(rng.sample(pool, count))}
        goal = {id: FOLDER / name for id, name in enumerate(rng.sample(pool, count))}
        if number % 5 == 0:
            goal[0] = now[0].with_name(now[0].name.upper())
        if len({name_key(path) for path in goal.values()}) < count:
            continue
        temp, steps = temps(now), order(now, goal, temps(now))
        for stop in range(len(steps) + 1):
            for end in (goal, now):
                disk = PretendDisk(now)
                for step in steps[:stop]:
                    disk.rename(step)
                for step in order(disk.places(), end, temp):
                    disk.rename(step)
                assert disk.places() == end


def test_temporary_name_says_what_the_file_was():
    assert temp_path(FOLDER / "Show - S01E01 - Pilot.mkv").name == f"Show - S01E01 - Pilot.mkv{TEMP}"


def test_long_name_leaves_room_for_the_ending():
    names = [temp_path(FOLDER / ("é" * 120 + end)) for end in ("a.mkv", "b.mkv")]
    assert all(len(name.name.encode()) <= 255 and name.name.endswith(TEMP) for name in names)
    assert names[0] != names[1]


# --- what needs a new name

SHOW = "Night Harbor"
ROOT = Path("/tv", SHOW)
SWAP = "S01E33 S02E01"
RING_OF_3 = "S01E34 S02E02 S02E03"
RING_OF_20 = ("S02E11 S02E14 S02E25 S02E24 S02E20 S02E26 S02E27 S02E30 S02E21 S02E29 S02E17 S02E15 "
              "S02E28 S02E13 S02E22 S02E12 S02E18 S02E19 S02E23 S02E16")


def episode(code):
    season, number = map(int, re.fullmatch(r"S(\d+)E(\d+)", code).groups())
    return Episode(season, number, f"Story {code[1:3]}{code[4:]}", "", None)


def named(code, ending=".mkv"):
    one = episode(code)
    return f"Season {one.season:02d}/{SHOW} - {code} - {one.title}{ending}"


class Folder:
    """A pretend show's folder. Nothing here is on a disk."""

    def __init__(self):
        self.items, self.places, self.extra = [], {}, {}

    def add(self, place, code=None, kind="strong", pick=None, ticked=None, size=None, mtime_ns=None,
            reason="", rejected=(), missing=(), dialogue=0.5, clues=()):
        """A video at `place` that was matched to the episode `code`."""
        id = len(self.items) + 1
        path = ROOT / place
        file = VideoFile(path, str(Path(place).parent), size or 1000 + id, mtime_ns or id * 10**10)
        result = MatchResult(file.key, episode(code) if code else None, kind == "strong", dialogue, None, 0.0,
                             reason, kind == "likely", tuple(clues))
        row = ReviewRow(id, file, 1, {"tmdb_id": 7, "missing_references": list(missing)}, result, pick, ticked, rejected)
        self.items.append(as_item(row, {}, True))
        self.places[path] = file
        return id

    def ring(self, codes, **options):
        """Each file has one code in its name and holds the next one's episode."""
        codes = codes.split()
        return [self.add(named(now), then, **options) for now, then in zip(codes, codes[1:] + codes[:1])]

    def other(self, *places, size=50):
        for n, place in enumerate(places):
            self.extra[ROOT / place] = VideoFile(ROOT / place, "", size + n, (900 + n) * 10**10)

    def show(self):
        names, seasons, subtitles = {ROOT: ()}, {}, {}
        for path in (*self.places, *self.extra):
            names[path.parent] = (*names.get(path.parent, ()), path.name)
        for folder in names:
            if folder != ROOT:
                names[ROOT] = (*names[ROOT], folder.name)
                if number := season_number(folder.name):
                    seasons[number] = (*seasons.get(number, ()), folder)
        for video in self.places:
            if found := subtitle_files(video, names[video.parent]):
                subtitles[video] = tuple(self.extra[path] for path in found)
        return ShowFolder(ROOT, SHOW, tuple(self.places.values()), seasons, (), (), subtitles, (), names)

    def changes(self):
        return changes(self.items, self.show())

    def plan(self, *ticked, protected=(), busy=()):
        ids = ticked or [item.id for item in self.items]
        return plan(ids, self.changes(), self.show(), protected, busy)


@pytest.fixture
def folder():
    return Folder()


def kinds(folder):
    return [change.kind for change in folder.changes()]


def test_right_wrong_wording_and_unsure(folder):
    folder.add(named("S01E01"), "S01E01")
    folder.add(named("S01E02"), "S01E03")
    folder.add("Season 01/D1_t00.mkv", "S01E04")
    folder.add("Season 01/night harbor s01e05.mkv", "S01E05")
    folder.add("Season 01/Night Harbor - S01E06-E07.mkv", "S01E06")
    folder.add("Season 01/x.mkv")
    folder.add("Season 01/y.mkv", "S01E08", kind="unsure")
    folder.add("Season 01/Night Harbor - S01E09-E10 - A.mkv",
               pick=Pick((episode("S01E09"), episode("S01E10"))))
    folder.add("Season 01/extra.mkv", pick=Pick(typed="Behind the Scenes"))
    assert kinds(folder) == ["right", "wrong", "wrong", "wording", "wrong", "unsure", "unsure", "wording",
                             "wrong"]
    found = folder.changes()
    assert found[0].new == found[0].old and not found[0].item.can_tick
    assert found[1].new == ROOT / named("S01E03")
    assert found[5].new is None and not found[5].item.can_tick
    assert found[6].new == ROOT / named("S01E08")
    assert found[8].new == ROOT / "Featurettes/Behind the Scenes.mkv"


def test_a_guess_that_is_the_episode_in_the_name_is_probable(folder):
    folder.add(named("S01E01"), "S01E01", kind="unsure")
    folder.add("Season 01/s01e02.mkv", "S01E02", kind="unsure")
    folder.add(named("S01E03"), "S01E04", kind="unsure")
    folder.add(named("S01E05").replace("S01E05", "S01E05-E06"), "S01E05", kind="unsure")
    assert kinds(folder) == ["probable", "probable", "unsure", "unsure"]
    assert not any(change.item.can_tick or change.ticked for change in folder.changes())


@pytest.mark.parametrize("reason", [HOLDS_TWO, f"The credits fit S02E01, {NOT_CHOSEN}", WAITING])
def test_a_guess_with_a_reason_to_look_stays_unsure(folder, reason):
    folder.add(named("S01E01"), "S01E01", kind="unsure", reason=reason)
    assert kinds(folder) == ["unsure"]


@pytest.mark.parametrize("kind", ["unsure", "strong"])
def test_a_guess_that_another_file_shares_stays_unsure(folder, kind):
    folder.add(named("S01E01"), "S01E01", kind="unsure")
    folder.add("Season 01/x.mkv", "S01E01", kind=kind)
    assert kinds(folder)[0] == "unsure"


WEAK = {"kind": "unsure", "reason": NOTHING_COMPARED, "missing": ("S01E01", "S01E02", "S01E09"), "dialogue": 0.0}


def test_a_weak_guess_gives_way_to_a_name_no_other_file_claims(folder):
    folder.add(named("S01E01"), "S01E09", **WEAK)
    folder.add(named("S01E03"), "S01E03")
    kept, _ = folder.changes()
    assert (kept.kind, kept.new, kept.kept, kept.item.guesses) == ("probable", kept.old, True, ())
    assert not (kept.ticked or kept.item.can_tick) and "no other file claims" in kept.item.why


def test_two_weak_guesses_of_each_others_names_claim_nothing(folder):
    folder.ring("S01E01 S01E02", **WEAK)
    assert kinds(folder) == ["probable", "probable"]


@pytest.mark.parametrize("more", [
    {"missing": ("S01E09",)},  # compared with the name's episode, which didn't fit
    {"dialogue": 0.2},
    {"reason": TOO_CLOSE},
    {"reason": CREDITS_NARROW},
    {"reason": HOLDS_TWO},
    {"clues": [Clue("summary", "S01E09", "", False)]},
    {"rejected": ("S01E01",)},
    {"rejected": ("S01E09",)}])
def test_a_guess_with_something_behind_it_stays_unsure(folder, more):
    folder.add(named("S01E01"), "S01E09", **WEAK | more)
    assert kinds(folder) == ["unsure"]


@pytest.mark.parametrize("other", [
    {"code": "S01E01"}, {"code": "S01E01", "kind": "likely"}, {"pick": Pick((episode("S01E01"),))}])
def test_a_name_another_file_claims_doesnt_beat_a_weak_guess(folder, other):
    folder.add(named("S01E01"), "S01E09", **WEAK)
    folder.add("Season 01/x.mkv", **other)
    assert kinds(folder)[0] == "unsure"


def test_a_name_two_files_have_doesnt_beat_a_weak_guess(folder):
    folder.add(named("S01E01"), "S01E09", **WEAK)
    folder.add("Season 01/s01e01.mkv", "S01E02")
    assert kinds(folder) == ["unsure", "wrong"]


def test_a_guess_the_user_said_no_to_stays_unsure(folder):
    folder.add(named("S01E01"), "S01E01", kind="unsure", rejected=("S01E01",))
    assert kinds(folder) == ["unsure"]


def test_right_episode_in_the_wrong_season_folder_is_wording(folder):
    folder.add(named("S01E01").replace("Season 01", "Season 02"), "S01E01")
    folder.add(named("S01E02"), "S01E02")
    assert kinds(folder) == ["wording", "right"]


def test_accent_form_alone_is_already_right(folder):
    place = unicodedata.normalize("NFD", f"Season 01/{SHOW} - S01E01 - Rose Consommé.mkv")
    beef = Episode(1, 1, unicodedata.normalize("NFC", "Rose Consommé"), "", None)
    folder.add(place, pick=Pick((beef,)))
    folder.add(named("S01E02").upper().replace("SEASON", "Season").replace(".MKV", ".mkv"), "S01E02")
    assert kinds(folder) == ["right", "wording"]


def test_likely_and_wording_start_unticked(folder):
    folder.add("Season 01/a.mkv", "S01E01")
    folder.add("Season 01/b.mkv", "S01E02", kind="likely")
    folder.add("Season 01/s01e03.mkv", "S01E03")
    folder.add("Season 01/c.mkv", pick=Pick((episode("S01E04"),)))
    folder.add("Season 01/d.mkv", "S01E05", ticked=False)
    folder.add("Season 01/e.mkv", "S01E06", kind="likely", ticked=True)
    folder.add("Season 01/f.mkv", "S01E07", kind="unsure")
    found = folder.changes()
    assert [change.ticked for change in found] == [True, False, False, True, False, True, False]
    assert [change.item.default for change in found] == [True, False, False, True, True, False, False]
    assert [change.item.can_tick for change in found] == [True] * 6 + [False]
    assert all(change.item.ticked == change.ticked for change in found)


def test_file_directly_in_the_show_folder_goes_to_its_season(folder):
    folder.add("s01e01.mkv", "S01E01")
    folder.add("s02e01.mkv", "S02E01")
    folder.other("season 2/notes.txt")
    first, second = folder.changes()
    assert (first.kind, first.new) == ("wording", ROOT / named("S01E01"))
    assert second.new == ROOT / named("S02E01").replace("Season 02", "season 2")


def test_links_finds_the_swap_the_ring_of_3_and_the_ring_of_20(folder):
    folder.ring(SWAP)
    folder.ring(RING_OF_3)
    folder.ring(RING_OF_20)
    folder.add(named("S01E01"), "S01E01")
    folder.add("Season 01/D1_t00.mkv", "S01E02")
    assert sorted(len(group) for group in links(folder.changes())) == [1, 2, 3, 20]
    plans = folder.plan()
    assert sorted(len(one.changes) for one in plans) == [1, 2, 3, 20]
    assert not any(one.problem for one in plans)


# --- what blocks a set

def test_one_unticked_file_blocks_its_ring_with_one_message(folder):
    ids = folder.ring(RING_OF_20)
    folder.ring(SWAP)
    left = Path(named("S02E13")).name
    out = next(item.id for item in folder.items if item.row.file.path.name == left)
    blocked, swap = sorted(folder.plan(*(id for id in [*ids, 21, 22] if id != out)),
                           key=lambda one: -len(one.changes))
    assert len(blocked.changes) == 19
    assert blocked.problem == f"“{left}” still has a name that is needed here. Tick it too, or choose its episode first."
    assert len(swap.changes) == 2 and swap.problem == ""


def test_unticked_file_blocks_only_what_waits_on_it(folder):
    a = folder.add(named("S01E01"), "S01E02")
    b = folder.add(named("S01E02"), "S01E03")
    folder.add(named("S01E03"), None)
    d = folder.add("Season 01/d.mkv", "S01E09")
    plans = folder.plan(a, b, d)
    assert sorted((len(one.changes), bool(one.problem)) for one in plans) == [
        (1, False), (2, True)]


def test_two_files_of_one_episode_both_stay(folder):
    folder.add(named("S01E01"), "S01E01")
    second = folder.add("Season 01/b.mkv", "S01E01")
    third = folder.add("Season 01/c.mkv", "S01E05")
    fourth = folder.add("Season 01/d.mkv", "S01E05")
    [one] = folder.plan(second)
    assert one.problem == (f"“{Path(named('S01E01')).name}” is also S01E01. Two files seem to hold the "
                           "same episode, so neither is changed.")
    plans = folder.plan(third, fourth)
    assert len(plans) == 2 and all("would get the same name" in one.problem for one in plans)


def test_same_episode_with_another_ending_blocks_too(folder):
    folder.add(named("S01E01", ".mp4"), "S01E01")
    second = folder.add("Season 01/b.mkv", "S01E01")
    assert "is also S01E01" in folder.plan(second)[0].problem


def test_two_endings_under_one_name_are_one_set(folder):
    folder.add(named("S01E01"), "S01E02")
    folder.add(named("S01E02"), "S01E03")
    folder.add(named("S01E02", ".mp4"), "S01E04")
    [one] = folder.plan()
    assert len(one.changes) == 3 and not one.problem


def test_stranger_with_the_name_blocks(folder):
    folder.add("Season 01/b.mkv", "S01E01")
    folder.other(named("S01E01").upper().replace("SEASON", "Season"))
    [one] = folder.plan()
    assert Path(named("S01E01")).name.upper() in one.problem and "already" in one.problem


def test_file_with_a_temporary_name_blocks(folder):
    folder.ring(SWAP)
    folder.other(named("S01E33") + TEMP)
    assert TEMP in folder.plan()[0].problem


def test_season_folder_that_cannot_be_used_blocks(folder):
    folder.add("a.mkv", "S03E01")
    folder.other("Season 03")  # a file or a link, not a folder that was read
    assert "“Season 03”" in folder.plan()[0].problem


def test_same_size_and_time_in_one_set_is_refused(folder):
    folder.add(named("S01E01"), "S01E02", size=5, mtime_ns=10**12)
    folder.add(named("S01E02"), "S01E01", size=5, mtime_ns=10**12 + 10**9)
    folder.add("Season 01/c.mkv", "S01E03", size=5, mtime_ns=10**12)
    pair, alone = sorted(folder.plan(), key=lambda one: -len(one.changes))
    assert "same size and time" in pair.problem and not alone.problem


def test_protected_and_busy_names_block(folder, tmp_path):
    folder.add("Season 01/a.mkv", "S01E01")
    assert "protected" in folder.plan(protected=[ROOT])[0].problem
    assert "unfinished move" in folder.plan(busy={name_key(ROOT / named("S01E01"))})[0].problem
    assert not folder.plan(busy={name_key(ROOT / named("S01E02"))})[0].problem


# --- subtitle files

def test_subtitle_files_join_their_videos_set_and_keep_their_ending(folder):
    folder.ring(SWAP)
    folder.other(named("S01E33", ".en.srt"), named("S02E01", ".en.srt"), named("S02E01", ".EN.forced.srt"))
    [one] = folder.plan()
    assert not one.problem and [(file.path, new) for file, new in one.subtitles] == [
        (ROOT / named("S01E33", ".en.srt"), ROOT / named("S02E01", ".en.srt")),
        (ROOT / named("S02E01", ".en.srt"), ROOT / named("S01E33", ".en.srt")),
        (ROOT / named("S02E01", ".EN.forced.srt"), ROOT / named("S01E33", ".EN.forced.srt"))]


def test_subtitle_file_of_a_right_video_stays(folder):
    folder.add(named("S01E01"), "S01E01")
    folder.add("Season 01/b.mkv", "S01E02")
    folder.other(named("S01E01", ".srt"))
    [one] = folder.plan()
    assert one.subtitles == ()


def test_stray_subtitle_file_with_the_new_name_blocks_the_set_and_is_named(folder):
    folder.add("Season 01/b.mkv", "S01E02")
    folder.other("Season 01/b.en.srt", named("S01E02", ".en.srt"))
    [one] = folder.plan()
    assert f"“{Path(named('S01E02', '.en.srt')).name}”" in one.problem


def test_subtitle_name_that_gets_too_long_blocks(folder):
    long = Episode(1, 2, "x" * 300, "", None)
    folder.add("Season 01/b.mkv", pick=Pick((long,)))
    folder.other("Season 01/b.english.forced.srt")
    assert "too long" in folder.plan()[0].problem


def test_digest_notices_any_change(folder):
    folder.ring(SWAP)
    folder.other(named("S01E33", ".en.srt"))
    plans = folder.plan()
    first = plans[0].changes[0]
    row = first.item.row

    def with_file(**new):
        item = replace(first.item, row=replace(row, file=replace(row.file, **new)))
        return replace(plans[0], changes=(replace(first, item=item), *plans[0].changes[1:]))
    [(file, name)] = plans[0].subtitles
    others = [with_file(size=1), with_file(mtime_ns=1),
              replace(plans[0], changes=(replace(first, new=ROOT / "z.mkv"), *plans[0].changes[1:])),
              replace(plans[0], changes=plans[0].changes[1:]),
              replace(plans[0], subtitles=()),
              replace(plans[0], subtitles=((replace(file, size=1), name),)),
              replace(plans[0], problem="Something")]
    assert digest(plans) == digest(folder.plan())
    assert len({digest(plans), *(digest([other]) for other in others)}) == len(others) + 1
