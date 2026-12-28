import sqlite3
import stat
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from mediasleuth import store as store_module
from mediasleuth.media import DAMAGED
from mediasleuth.models import (Clue, Credit, Episode, FileClues, FixSet, MatchResult, Move, Movie, NameFix,
                                Pick, Reference, Replace, ScreenLine, VideoFile)
from mediasleuth.naming import name_key
from mediasleuth.store import AlreadyMoving, Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "app.db")


def video(size=10, mtime_ns=5):
    return VideoFile(Path("/in/S4D1/a.mkv"), "S4D1", size, mtime_ns)


CLUES = FileClues(1800.5, "hello there", None)


def test_settings_survive_reopen(tmp_path):
    Store(tmp_path / "app.db").set_setting("input_dir", "/somewhere")
    assert Store(tmp_path / "app.db").get_setting("input_dir") == "/somewhere"


def test_unset_setting_is_none(store):
    assert store.get_setting("confirm_likely") is None


@pytest.mark.parametrize("name", ["tmdb_key", "os_key", "os_user", "os_password"])
def test_store_refuses_key_names(store, name):
    with pytest.raises(ValueError):
        store.set_setting(name, "SECRET")
    with pytest.raises(ValueError):
        store.get_setting(name)


def test_choice_round_trip(store):
    choice = {"tmdb_id": 7589, "show": "Atlantic Lighthouses", "seasons": [4]}
    store.set_choice("S4D1", choice)
    assert store.get_choice("S4D1") == choice and store.get_choice("other") is None


def test_clues_round_trip(store):
    store.save_clues(video(), CLUES)
    assert store.get_clues(video()) == CLUES


def test_clues_ignored_when_file_changed(store):
    store.save_clues(video(), CLUES)
    assert store.get_clues(video(size=11)) is None
    assert store.get_clues(video(mtime_ns=6)) is None


def test_unreadable_file_is_not_remembered(store):
    store.save_clues(video(), FileClues(None, "", "Couldn't read this file"))
    assert store.get_clues(video()) is None


def test_partly_read_file_is_not_remembered(store):
    store.save_clues(video(), FileClues(1800.0, "some of it", DAMAGED))
    assert store.get_clues(video()) is None


def test_reference_round_trip(store):
    store.save_reference(7589, "S04E01", "some srt", "A.Release")
    store.save_reference(7589, "S04E01", "other srt", "B.Release")
    assert store.get_references(7589, "S04E01") == [
        Reference("some srt", "A.Release"), Reference("other srt", "B.Release")]
    assert store.get_references(7589, "S04E02") == [] == store.get_references(1, "S04E01")


def test_cache_expires(store, monkeypatch):
    monkeypatch.setattr(store_module.time, "time", lambda: 1000.0)
    store.set_cached("show", {"id": 1})
    monkeypatch.setattr(store_module.time, "time", lambda: 1050.0)
    assert store.get_cached("show", 60) == {"id": 1}
    assert store.get_cached("show", 40) is None


def test_results_round_trip(store):
    e1 = Episode(4, 1, "Flight of the Pelican", "Michael...", 32,
                 (Credit("Troy Milner", "director"),))
    e2 = Episode(4, 2, "Borderline Peculiarities", "", None)
    results = [MatchResult("/in/a.mkv", e1, True, 0.9, e2, 0.1, "Dialogue matches",
                           clues=(Clue("credits", "S04E01", "Written by A", True),)),
               MatchResult("/in/b.mkv", None, False, 0.0, None, 0.0, "No match", likely=False)]
    group = {"title": "Atlantic Lighthouses, Season 4",
             "missing_references": ["S04E02"], "resets_at": None}
    batch = store.start_batch()
    store.save_results(batch, group, results)
    assert store.results(batch) == [{"group": group, "results": results}]


def test_progress_and_status(store):
    assert store.latest_batch_id() is None and store.batch(1) is None
    first, second = store.start_batch(), store.start_batch()
    assert store.latest_batch_id() == second
    store.set_progress(first, 2, 15, "Reading a.mkv")
    batch = store.batch(first)
    assert (batch["status"], batch["done"], batch["total"], batch["label"]) == (
        "running", 2, 15, "Reading a.mkv")
    store.finish_batch(first, "done")
    assert store.batch(first)["status"] == "done"


def test_log_is_kept_per_batch(store):
    first, second = store.start_batch(), store.start_batch()
    store.log(first, "one")
    store.log(second, "two")
    store.log(first, "three")
    lines = store.read_log(first)
    assert [line[-3:] for line in lines] == ["one", "ree"] and lines[0][:2] == "20"


def test_mark_interrupted_changes_only_running(store):
    done, running = store.start_batch(), store.start_batch()
    store.finish_batch(done, "done")
    store.mark_interrupted()
    assert store.batch(done)["status"] == "done"
    assert store.batch(running)["status"] == "interrupted"


def test_database_is_private(tmp_path):
    Store(tmp_path / "app.db").set_setting("input_dir", "/x")
    for path in tmp_path.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_two_threads_can_write(store):
    batch = store.start_batch()

    def write():
        for _ in range(100):
            store.log(batch, "x")

    threads = [threading.Thread(target=write) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(store.read_log(batch)) == 200


def test_stage_1_database_still_opens(tmp_path):
    path = tmp_path / "app.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE clues (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER,
            duration_s REAL, dialogue TEXT NOT NULL, problem TEXT);
        CREATE TABLE subtitles (tmdb_id INTEGER, code TEXT, srt TEXT NOT NULL,
            release TEXT NOT NULL, PRIMARY KEY (tmdb_id, code));
        INSERT INTO clues VALUES ('/in/a.mkv', 5, 6, 1900.0, 'said', NULL);
        INSERT INTO subtitles VALUES (7589, 'S04E01', 'srt', 'release');
        """)
    old.close()
    for _ in range(2):  # the second opening finds the new columns already there
        store = Store(path)
        file = VideoFile(Path("/in/a.mkv"), "", 5, 6)
        assert store.get_clues(file) == FileClues(1900.0, "said", None)
        assert [r.srt for r in store.get_references(7589, "S04E01")] == ["srt"]


def test_picture_and_speech_round_trip(store):
    file = VideoFile(Path("/in/a.mkv"), "", 5, 6)
    for clues in (FileClues(1900.0, "", None), FileClues(1900.0, "", None, (), ""),
                  FileClues(1900.0, "", None, (ScreenLine("HELLO", 2.0),), "said")):
        store.save_clues(file, clues)
        assert store.get_clues(file) == clues


# --- the review list and moves

E1 = Episode(4, 1, "One", "About one", 30, (Credit("Ann", "writer"),))
E2 = Episode(4, 2, "Two", "", None)
def test_pictures_read_before_late_credits_were_looked_for_are_read_again(tmp_path):
    """Older versions stopped after 5 minutes."""
    files = {name: replace(video(), path=Path(f"/in/S4D1/{name}.mkv")) for name in ("credits", "none", "blank", "unread")}
    both = (ScreenLine("Written by", 2.0), ScreenLine("ANN HALE", 2.0), ScreenLine("DIRECTED BY BO REED", 8.0))
    screens = {"credits": both, "none": both[:2], "blank": (), "unread": None}
    old = Store(tmp_path / "app.db")
    for name, file in files.items():
        old.save_clues(file, FileClues(1900.0, "", None, screens[name], "said"))
    with sqlite3.connect(tmp_path / "app.db") as db:
        db.execute("PRAGMA user_version = 0")
    new = Store(tmp_path / "app.db")
    assert {name: new.get_clues(file).screen for name, file in files.items()} == {
        "credits": both, "none": None, "blank": None, "unread": None}
    assert all(new.get_clues(file).spoken == "said" for file in files.values())
    new.add_reading(files["none"], "screen", both[:2])  # read to the end by now, so it stays
    assert Store(tmp_path / "app.db").get_clues(files["none"]).screen == both[:2]


GROUP = {"title": "Show, Season 4", "tmdb_id": 7, "show": "Show", "seasons": [4], "folders": ["S4D1"]}


def named(name, **changes):
    return replace(video(**changes), path=Path("/in/S4D1", name))


def match(file, episode=E1, strong=True):
    return MatchResult(file.key, episode, strong, 0.9, None, 0.0, "because")


def review(store, *files, episode=E1, batch=1):
    store.save_review(batch, GROUP, files, [match(f, episode) for f in files])
    return {row.file.path.name: row for row in store.review_rows()}


def a_move(row, **changes):
    values = dict(id=0, review_id=row.id, source=row.file.path, destination=Path("/out/One.mkv"),
                  size=10, mtime_ns=5, tmdb_id=7, codes=("S04E01",), replace=None,
                  chosen_by="match")
    return Move(**(values | changes))


def test_review_round_trip(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    assert (row.file, row.batch_id, row.group) == (named("a.mkv"), 1, GROUP)
    assert row.result == match(named("a.mkv"))
    assert (row.pick, row.ticked, row.rejected) == (None, None, ())


def test_rerun_replaces_only_its_own_files(store):
    before = review(store, named("a.mkv"), named("b.mkv"))
    after = review(store, named("b.mkv"), episode=E2, batch=2)
    assert after["a.mkv"] == before["a.mkv"]
    assert (after["b.mkv"].id, after["b.mkv"].batch_id) == (before["b.mkv"].id, 2)
    assert after["b.mkv"].result.episode == E2


@pytest.mark.parametrize("pick", [Pick((E1, E2)), Pick(typed="Bloopers")])
def test_pick_survives_a_rerun(store, pick):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.set_pick(row.id, pick)
    store.set_ticked({row.id: True})
    after = review(store, named("a.mkv"), episode=E2, batch=2)["a.mkv"]
    assert (after.pick, after.ticked) == (pick, True)
    store.set_pick(row.id, None)
    cleared = store.review_rows()[0]
    assert (cleared.pick, cleared.ticked) == (None, None)


def test_tick_is_forgotten_when_the_match_changes(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.set_ticked({row.id: False})
    assert review(store, named("a.mkv"))["a.mkv"].ticked is False
    assert review(store, named("a.mkv"), episode=E2)["a.mkv"].ticked is None


def test_changed_file_loses_its_pick_tick_and_rejection(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.reject([row.id])
    store.set_pick(row.id, Pick((E2,)))
    after = review(store, named("a.mkv", size=11))["a.mkv"]
    assert (after.pick, after.ticked, after.rejected) == (None, None, ())


def test_rejection_applies_only_to_that_episode(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.set_ticked({row.id: True})
    store.reject([row.id])
    rejected = store.review_rows()[0]
    assert (rejected.rejected, rejected.ticked) == (("S04E01",), None)
    review(store, named("a.mkv"), episode=E2)
    store.reject([row.id])
    store.reject([row.id])
    assert store.review_rows()[0].rejected == ("S04E01", "S04E02")


def test_rejecting_a_pick_removes_it(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.set_pick(row.id, Pick((E2,)))
    store.reject([row.id])
    after = store.review_rows()[0]
    assert (after.pick, after.rejected) == (None, ("S04E02",))


def test_moves_round_trip(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    wanted = a_move(row, replace=Replace(3, 4, Path("/out/.r/1.mkv")))
    approval = store.add_moves([wanted])
    [saved] = store.moves()
    assert saved == replace(wanted, id=saved.id, approval=approval, status="waiting", at=saved.at)
    store.update_move(saved.id, status="failed", reason="no")
    assert store.moves("waiting") == [] and store.move(saved.id).reason == "no"


def test_moved_file_leaves_the_review_list(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.mark_moved(row.id)
    assert store.review_rows() == []
    store.reopen(Move(0, row.id, row.file.path, row.file.path, row.file.size, row.file.mtime_ns, 7, (), None,
                      "match"), size=10, mtime_ns=6)
    [back] = store.review_rows()
    assert (back.file.mtime_ns, back.ticked) == (6, False)


def test_new_file_where_a_moved_one_was_is_listed(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.mark_moved(row.id)
    assert "a.mkv" in review(store, named("a.mkv", size=99))


def test_approved_codes_forget_undone_moves(store):
    rows = review(store, named("a.mkv"), named("b.mkv"))
    store.add_moves([a_move(rows["a.mkv"], codes=("S04E01", "S04E02"))])
    [move] = store.moves()
    assert store.approved_codes(7) == {}
    store.update_move(move.id, status="moved")
    assert store.approved_codes(7) == dict.fromkeys(("S04E01", "S04E02"), Path("/out/One.mkv"))
    assert store.approved_codes(8) == {}
    store.update_move(move.id, status="undone")
    assert store.approved_codes(7) == {}


def test_add_moves_is_all_or_none(store):
    rows = review(store, named("a.mkv"), named("b.mkv"))
    store.add_moves([a_move(rows["a.mkv"])])
    with pytest.raises(AlreadyMoving):
        store.add_moves([a_move(rows["b.mkv"], destination=Path("/out/Two.mkv")),
                         a_move(rows["a.mkv"], destination=Path("/out/Three.mkv"))])
    assert len(store.moves()) == 1


def test_two_open_moves_cannot_share_a_destination(store):
    rows = review(store, named("a.mkv"), named("b.mkv"))
    with pytest.raises(AlreadyMoving):
        store.add_moves([a_move(rows["a.mkv"]), a_move(rows["b.mkv"])])
    assert store.moves() == []


def test_file_can_move_again_after_a_failure(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.add_moves([a_move(row)])
    store.update_move(store.moves()[0].id, status="failed")
    store.add_moves([a_move(row)])
    assert len(store.moves("waiting")) == 1


def test_clearing_history_keeps_approved_codes(store):
    row = review(store, named("a.mkv"))["a.mkv"]
    store.add_moves([a_move(row)])
    [move] = store.moves()
    store.update_move(move.id, status="moved")
    store.add_history("moved", "a.mkv", "to One.mkv", move.id)
    [event] = store.history()
    assert (event["action"], event["file"], event["detail"], event["move_id"]) == (
        "moved", "a.mkv", "to One.mkv", move.id)
    batch = store.start_batch()
    store.log(batch, "old")
    store.finish_batch(batch, "done")
    running = store.start_batch()
    store.log(running, "new")
    store.clear_history()
    assert store.history() == [] and list(store.approved_codes(7)) == ["S04E01"]
    assert len(store.read_log(batch)) == 1
    store.clear_logs()
    assert store.read_log(batch) == [] and len(store.read_log(running)) == 1


def test_stage_2_database_opens_and_keeps_its_data(tmp_path):
    path = tmp_path / "app.db"
    Store(path).set_setting("input_dir", "/in")
    with sqlite3.connect(path) as db:
        db.executescript("DROP TABLE review; DROP TABLE moves; DROP TABLE history;")
    store = Store(path)
    assert store.get_setting("input_dir") == "/in" and store.review_rows() == []


def test_older_moves_table_gains_the_input_marker(tmp_path):
    path = tmp_path / "app.db"
    store = Store(path)
    store.add_moves([a_move(review(store, named("a.mkv"))["a.mkv"])])
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE moves DROP COLUMN input_marker")
        db.execute("ALTER TABLE moves DROP COLUMN old_file")
    [move] = Store(path).moves()
    assert move.input_marker == "" and move.source.name == "a.mkv"


# --- names fixed inside a show's folder

ROOT = Path("/tv/Show")


def in_show(name, size=10, folder="Season 01"):
    return VideoFile(ROOT / folder / name, folder, size, 5)


def fix(file, new, codes=("S04E01",), video=True):
    return NameFix(0, file.path, ROOT / new, file.path.with_name(file.path.name + ".mediasleuth-temp"),
                   file.path, file.size, file.mtime_ns, codes, "match", video)


def fix_set(*files, root=ROOT):
    return FixSet(0, 0, root, "mark", "Show", 7, files)


def matched(store, file, episode, pick=None):
    store.save_review(1, GROUP, [file], [match(file, episode)])
    store.save_clues(file, FileClues(1.0, f"talk of {episode.code}", None))
    row = next(r for r in store.review_rows() if r.file == file)
    if pick:
        store.set_pick(row.id, pick)


def renamed(store, *files, status="done"):
    """Save a set, and record that every file has its new name."""
    store.add_fixes([fix_set(*files)])
    [saved] = store.fix_sets("waiting")
    store.set_places({f.id: f.new for f in saved.files})
    store.update_fix(saved.id, status)
    return saved


def by_name(store):
    return {row.file.path.name: row for row in store.review_rows()}


def test_fixes_round_trip(store):
    a, b = in_show("a.mkv"), in_show("a.srt")
    assert store.add_fixes([fix_set(fix(a, "Season 01/b.mkv"), fix(b, "Season 01/b.srt", (), False))]) == 1
    [saved] = store.fix_sets()
    assert (saved.root, saved.marker, saved.show, saved.tmdb_id, saved.status, saved.approval) == (
        ROOT, "mark", "Show", 7, "waiting", 1) and saved.at
    assert [(f.old, f.new, f.place, f.video) for f in saved.files] == [
        (a.path, ROOT / "Season 01/b.mkv", a.path, True), (b.path, ROOT / "Season 01/b.srt", b.path, False)]
    store.update_fix(saved.id, "half", "why")
    assert store.fix_sets("waiting") == [] and store.fix_sets("half")[0].reason == "why"


def test_only_one_approval_can_be_open(store):
    first, second = fix(in_show("a.mkv"), "a2.mkv"), fix(in_show("b.mkv"), "b2.mkv")
    for status in ("waiting", "working", "half"):
        store.add_fixes([fix_set(first)])
        store.update_fix(store.fix_sets()[-1].id, status)
        with pytest.raises(AlreadyMoving):
            store.add_fixes([fix_set(second)])
        store.update_fix(store.fix_sets()[-1].id, "done")
    assert store.add_fixes([fix_set(first), fix_set(second)]) == 4 and len(store.fix_sets()) == 5


def test_add_fixes_is_all_or_none(store):
    broken = replace(fix(in_show("b.mkv"), "b2.mkv"), size=object())
    with pytest.raises(Exception):
        store.add_fixes([fix_set(fix(in_show("a.mkv"), "a2.mkv")), fix_set(broken)])
    assert store.fix_sets() == []


def test_swapped_files_keep_their_own_match_pick_and_clues(store):
    a, b = in_show("a.mkv"), in_show("b.mkv", size=20)
    matched(store, a, E1)
    matched(store, b, E2, pick=Pick((E2,)))
    renamed(store, fix(a, "Season 01/b.mkv"), fix(b, "Season 01/a.mkv"))
    now = by_name(store)
    assert now["b.mkv"].result.episode == E1 and now["b.mkv"].pick is None and now["b.mkv"].file.size == 10
    assert now["a.mkv"].pick == Pick((E2,)) and now["a.mkv"].file.size == 20
    assert "S04E01" in store.get_clues(in_show("b.mkv")).dialogue
    assert "S04E02" in store.get_clues(in_show("a.mkv", size=20)).dialogue


def test_ring_of_three_keeps_matches_at_every_step(store):
    files = [in_show(f"{n}.mkv", size=n) for n in (1, 2, 3)]
    for file, episode in zip(files, (E1, E2, replace(E2, number=3))):
        matched(store, file, episode)
    store.add_fixes([fix_set(*(fix(f, f"Season 02/{f.size % 3 + 1}.mkv") for f in files))])
    [saved] = store.fix_sets()
    one, two, three = saved.files
    for place in ({one.id: one.temp}, {three.id: three.new}, {two.id: two.new}, {one.id: one.new}):
        store.set_places(place)
        assert len(store.review_rows()) == 3
    assert {row.file.path.name: (row.file.size, row.result.episode.number, row.file.folder)
            for row in store.review_rows()} == {
        "2.mkv": (1, 1, "Season 02"), "3.mkv": (2, 2, "Season 02"), "1.mkv": (3, 3, "Season 02")}


def test_old_row_at_the_new_name_is_replaced(store):
    a = in_show("a.mkv")
    matched(store, in_show("b.mkv", size=99), E2)  # deleted by the user since
    matched(store, a, E1)
    renamed(store, fix(a, "Season 01/b.mkv"))
    [row] = store.review_rows()
    assert (row.file.path.name, row.file.size, row.result.episode) == ("b.mkv", 10, E1)


def test_row_used_by_an_earlier_move_is_kept(store):
    a = in_show("a.mkv")
    matched(store, a, E1)
    [row] = store.review_rows()
    store.add_moves([a_move(row)])
    renamed(store, fix(a, "Season 01/b.mkv"))
    assert store.review_folder(row.id) == "Season 01"
    assert [r.file.path.name for r in store.review_rows()] == ["b.mkv"]


def test_missing_file_keeps_its_row(store):
    a = in_show("a.mkv")
    matched(store, a, E1)
    store.add_fixes([fix_set(fix(a, "Season 01/b.mkv"))])
    [file] = store.fix_sets()[0].files
    store.set_places({file.id: None})
    assert store.fix_sets()[0].files[0].place is None and "a.mkv" in by_name(store)
    store.set_places({file.id: file.new})
    assert store.fix_sets()[0].files[0].place == file.new and by_name(store).keys() == {"b.mkv"}


def test_approved_codes_follow_a_swap_in_finished(store):
    store.set_setting("finished_dir", "/tv")
    rows = review(store, named("a.mkv"), named("b.mkv"))
    a, b = in_show("a.mkv"), in_show("b.mkv", size=20)
    store.add_moves([a_move(rows["a.mkv"], destination=a.path, codes=("S04E02",)),
                     a_move(rows["b.mkv"], destination=b.path, codes=("S04E01",))])
    for move in store.moves():
        store.update_move(move.id, status="moved")
    assert store.approved_codes(7) == {"S04E02": a.path, "S04E01": b.path}
    saved = renamed(store, fix(a, "Season 01/b.mkv", ("S04E01",)), fix(b, "Season 01/a.mkv", ("S04E02",)))
    assert store.approved_codes(7) == {"S04E01": b.path, "S04E02": a.path}
    store.update_fix(saved.id, "back")
    assert store.approved_codes(7) == {"S04E02": a.path, "S04E01": b.path}


def test_a_moved_file_that_was_renamed_gives_up_its_old_code(store):
    store.set_setting("finished_dir", "/tv")
    a = in_show("a.mkv")
    store.add_moves([a_move(review(store, named("a.mkv"))["a.mkv"], destination=a.path, codes=("S04E02",))])
    store.update_move(store.moves()[0].id, status="moved")
    renamed(store, fix(a, "Season 01/b.mkv", ("S04E01",)))
    assert store.approved_codes(7) == {"S04E01": ROOT / "Season 01/b.mkv"}


def test_approved_codes_ignore_other_folders(store):
    store.set_setting("finished_dir", "/elsewhere")
    renamed(store, fix(in_show("a.mkv"), "Season 01/b.mkv"))
    assert store.approved_codes(7) == {}


def test_open_names_are_only_those_of_unfinished_sets(store):
    file = fix(in_show("A.mkv"), "Season 01/b.mkv")
    store.add_fixes([fix_set(file)])
    assert store.open_names() == {name_key(p) for p in (file.old, file.new, file.temp)}
    store.update_fix(store.fix_sets()[0].id, "done")
    assert store.open_names() == set()


def test_stage_3_database_opens_and_keeps_its_data(tmp_path):
    path = tmp_path / "app.db"
    store = Store(path)
    review(store, named("a.mkv"))
    store.add_history("moved", "a.mkv", "x")
    with sqlite3.connect(path) as db:
        db.executescript("DROP TABLE fix_sets; DROP TABLE fix_files; ALTER TABLE history DROP COLUMN fix_id;")
    store = Store(path)
    assert len(store.review_rows()) == 1 and store.history()[0]["fix_id"] is None and store.fix_sets() == []
    store.add_history("renamed", "a.mkv", "y", fix_id=3)
    assert store.history()[0]["fix_id"] == 3


# --- movies

VIOLET = Movie(603, "The Violet", "1999", "A gardener...", 136,
               (Credit("Lana Warburton", "director"), Credit("Lana Warburton", "writer")))
MOVIES = {"title": "Movies", "kind": "movie", "tmdb_id": None, "seasons": []}


def add_movie(store):
    result = MatchResult(video().key, VIOLET, True, 0.5, replace(VIOLET, tmdb_id=604), 0.1, "why")
    store.save_review(1, MOVIES, [video()], [result])
    return result, store.review_rows()[0].id


def test_movie_result_and_pick_survive_saving(store):
    result, id = add_movie(store)
    store.save_results(1, MOVIES, [result])
    assert store.results(1)[0]["results"] == [result]
    for pick in (Pick((VIOLET,)), Pick((VIOLET,), "Bloopers"), Pick((VIOLET,), part=2)):
        store.set_pick(id, pick)
        assert (store.review_rows()[0].result, store.review_rows()[0].pick) == (result, pick)


def test_pick_saved_before_parts_still_loads(store):
    _, id = add_movie(store)
    store._write("UPDATE review SET pick = ? WHERE id = ?",
                 '{"episodes": [{"season": 4, "number": 1, "title": "T", "overview": "", '
                 '"runtime_min": null}], "typed": ""}', id)
    assert store.review_rows()[0].pick == Pick((Episode(4, 1, "T", "", None),))


@pytest.mark.parametrize("more", [{"typed": "Bloopers"}, {"part": 2}])
def test_rejecting_an_extra_or_a_part_does_not_refuse_its_movie(store, more):
    _, id = add_movie(store)
    store.set_pick(id, Pick((VIOLET,), **more))
    store.reject([id])
    row = store.review_rows()[0]
    assert (row.pick, row.rejected) == (None, ())


def test_rejecting_a_movie_refuses_it(store):
    _, id = add_movie(store)
    store.reject([id])
    assert store.review_rows()[0].rejected == ("movie-603",)


@pytest.mark.parametrize("name, usual", [("use_speech", True), ("movie_folders", True), ("confirm_likely", False),
                                         ("continue_waiting", False)])
def test_a_setting_is_on_or_off(store, name, usual):
    assert store.is_on(name) is usual
    for value, on in (("1", True), ("0", False), ("", False)):  # older versions saved "" for off
        store.set_setting(name, value)
        assert store.is_on(name) is on


def test_without_a_choice_input_is_the_suggested_folder(tmp_path):
    store = Store(tmp_path / "app.db", tmp_path / "shared" / "Input")
    assert store.input_folder() == tmp_path / "shared" / "Input"
    store.set_setting("input_dir", "/chosen")
    assert store.input_folder() == Path("/chosen")
    assert Store(tmp_path / "app.db").input_folder() == Path("/chosen")
