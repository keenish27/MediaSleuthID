"""SQLite storage for settings, saved clues, subtitles, results and logs.

Keys, and the passwords of other services, are never stored here in a form that can be read; see keys.py.
The app's own password is kept only as a value that can't be turned back; see login.py.
"""

import json
import os
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from .media import DAMAGED, UNREADABLE
from .models import (Clue, Credit, Episode, FileClues, FixSet, MatchResult, Move, Movie, NameFix,
                     Pick, Reference, Replace, ReviewRow, ScreenLine, Title, VideoFile)
from .naming import name_key
from .screen import credits_begun

SETTINGS = {"use_subvault", "input_dir", "input_marker", "confirm_likely", "use_speech", "finished_dir", "finished_marker",
            "continue_waiting", "names_dir", "names_waiting", "downloads_left", "movie_folders", "naming", "own_episode", "own_movie", "look", "install_id", "setup_at_folders", "reading_times", "limit_resets"}
USUALLY_ON = {"use_subvault", "use_speech", "movie_folders"}  # until the user says otherwise. Other choices are off
OPEN_MOVES = ("waiting", "moving", "copied", "look", "undoing")  # as in the indexes below
OPEN_FIXES = ("waiting", "working", "half")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY CHECK (id = 1), username TEXT NOT NULL, password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sealed (id INTEGER PRIMARY KEY CHECK (id = 1), value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, used_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS choices (folder TEXT PRIMARY KEY, choice TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clues (
    path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER,
    duration_s REAL, dialogue TEXT NOT NULL, problem TEXT,
    screen TEXT, spoken TEXT);
CREATE TABLE IF NOT EXISTS known_subtitles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER, code TEXT, srt TEXT NOT NULL, release TEXT NOT NULL, used_at REAL,
    UNIQUE (tmdb_id, code, release));
CREATE TABLE IF NOT EXISTS missing (path TEXT PRIMARY KEY, since REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cache (name TEXT PRIMARY KEY, saved_at REAL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT NOT NULL,
    started_at REAL, finished_at REAL,
    done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL,
    grouping TEXT NOT NULL, results TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL, line TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS review (
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL UNIQUE, folder TEXT NOT NULL,
    size INTEGER, mtime_ns INTEGER, batch_id INTEGER, grouping TEXT NOT NULL,
    result TEXT NOT NULL, pick TEXT, ticked INTEGER, rejected TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'open');
CREATE TABLE IF NOT EXISTS moves (
    id INTEGER PRIMARY KEY AUTOINCREMENT, review_id INTEGER, source TEXT NOT NULL,
    destination TEXT NOT NULL, size INTEGER, mtime_ns INTEGER, tmdb_id INTEGER,
    codes TEXT NOT NULL, replaces TEXT, chosen_by TEXT NOT NULL, approval INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting', step TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '', at REAL NOT NULL, placed_ns INTEGER NOT NULL DEFAULT 0,
    input_marker TEXT NOT NULL DEFAULT '', old_file TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS one_move_per_file ON moves (source)
    WHERE status IN ('waiting', 'moving', 'copied', 'look', 'undoing');
CREATE UNIQUE INDEX IF NOT EXISTS one_file_per_name ON moves (destination)
    WHERE status IN ('waiting', 'moving', 'copied', 'look', 'undoing');
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, action TEXT NOT NULL,
    file TEXT NOT NULL, detail TEXT NOT NULL, move_id INTEGER, fix_id INTEGER);
CREATE TABLE IF NOT EXISTS fix_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, approval INTEGER NOT NULL, root TEXT NOT NULL,
    marker TEXT NOT NULL, show TEXT NOT NULL, tmdb_id INTEGER,
    status TEXT NOT NULL DEFAULT 'waiting', reason TEXT NOT NULL DEFAULT '', at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS fix_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT, set_id INTEGER NOT NULL, old TEXT NOT NULL,
    new TEXT NOT NULL, temp TEXT NOT NULL, last_place TEXT NOT NULL,
    missing INTEGER NOT NULL DEFAULT 0, size INTEGER, mtime_ns INTEGER, codes TEXT NOT NULL,
    chosen_by TEXT NOT NULL, video INTEGER NOT NULL);
"""


class AlreadyMoving(Exception):
    """One of the files, or its new name, is already part of a move that isn't finished."""


class Store:
    """One connection behind a lock, so page and batch threads can share it."""

    def __init__(self, path: Path, usual_input: Path | None = None):
        path = Path(path)
        self._usual_input = usual_input or path.parent / "Input"
        # SQLite gives its side files the same permissions as the main one
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        path.chmod(0o600)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        if self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'subtitles'").fetchone():
            self._db.executescript("""BEGIN;  -- it held only one version of each episode's
                INSERT OR IGNORE INTO known_subtitles (tmdb_id, code, srt, release)
                    SELECT tmdb_id, code, srt, release FROM subtitles ORDER BY rowid;
                DROP TABLE subtitles;
                COMMIT;""")
        for table, name, kind in (  # not in older databases
                ("clues", "screen", "TEXT"), ("clues", "spoken", "TEXT"),
                ("moves", "input_marker", "TEXT NOT NULL DEFAULT ''"),
                ("moves", "old_file", "TEXT NOT NULL DEFAULT ''"),
                ("history", "fix_id", "INTEGER"), ("known_subtitles", "used_at", "REAL")):
            if name not in {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self._db.execute("UPDATE known_subtitles SET used_at = ? WHERE used_at IS NULL", (time.time(),))
        if self._db.execute("PRAGMA user_version").fetchone()[0] < 1:
            self._forget_pictures_without_credits()

    def _forget_pictures_without_credits(self) -> None:
        """Once: older versions read only the first 5 minutes, so credits after that were missed. The next match reads on."""
        with self._transaction() as db:
            for row in db.execute("SELECT path, screen FROM clues WHERE screen IS NOT NULL").fetchall():
                if len({role for text, _ in json.loads(row["screen"]) for role in credits_begun(text)}) < 2:
                    db.execute("UPDATE clues SET screen = NULL WHERE path = ?", (row["path"],))
            db.execute("PRAGMA user_version = 1")

    def _write(self, sql: str, *values) -> int:
        with self._lock:
            return self._db.execute(sql, values).lastrowid

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Everything inside happens, or none of it."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _rows(self, sql: str, *values) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, values).fetchall()

    def _row(self, sql: str, *values) -> sqlite3.Row | None:
        return next(iter(self._rows(sql, *values)), None)

    # --- copies

    def changes(self) -> int:
        """Goes up with every change made through this connection."""
        with self._lock:
            return self._db.total_changes

    def copy_to(self, path: Path) -> None:
        """A whole copy, as of one moment, in a single file."""
        to = sqlite3.connect(path)
        try:
            with self._lock:
                self._db.backup(to)
            to.execute("PRAGMA journal_mode=DELETE")
        finally:
            to.close()

    # --- settings and choices

    @staticmethod
    def _check_setting(name: str) -> None:
        if name not in SETTINGS:
            raise ValueError(f"Not a stored setting: {name}")

    def get_setting(self, name: str) -> str | None:
        self._check_setting(name)
        row = self._row("SELECT value FROM settings WHERE name = ?", name)
        return row["value"] if row else None

    def set_setting(self, name: str, value: str) -> None:
        self._check_setting(name)
        self._write("INSERT OR REPLACE INTO settings VALUES (?, ?)", name, value)

    def is_on(self, name: str) -> bool:
        value = self.get_setting(name)  # older versions saved "" for off
        return name in USUALLY_ON if value is None else value == "1"

    def input_folder(self) -> Path:
        """The Input folder, or the one the app suggests while none is chosen."""
        return Path(self.get_setting("input_dir") or self._usual_input)

    # --- the keys, encrypted

    def sealed(self) -> str | None:
        row = self._row("SELECT value FROM sealed")
        return row["value"] if row else None

    def set_sealed(self, value: str) -> None:
        self._write("INSERT OR REPLACE INTO sealed VALUES (1, ?)", value)

    # --- the login

    def path(self) -> str:
        return self._row("PRAGMA database_list")["file"]

    def account(self) -> tuple[str, str] | None:
        row = self._row("SELECT username, password FROM account")
        return (row["username"], row["password"]) if row else None

    def create_account(self, username: str, password: str) -> bool:
        """False when there is an account already."""
        with self._lock:
            return self._db.execute("INSERT OR IGNORE INTO account VALUES (1, ?, ?)", (username, password)).rowcount == 1

    def rename_account(self, username: str) -> None:
        self._write("UPDATE account SET username = ?", username)

    def change_account(self, username: str, password: str, keep: str = "", was: str | None = None) -> bool:
        """Also ends every session but `keep`. False, and no change, if the password isn't `was` any more."""
        with self._transaction() as db:
            if not db.execute("UPDATE account SET username = ?, password = ? WHERE password = coalesce(?, password)",
                              (username, password, was)).rowcount:
                return False
            db.execute("DELETE FROM sessions WHERE token != ?", (keep,))
            return True

    def add_session(self, token: str, at: float, oldest: float, password: str) -> bool:
        """Also removes those not used since `oldest`. False if the password isn't this one any more."""
        with self._transaction() as db:
            db.execute("DELETE FROM sessions WHERE used_at < ?", (oldest,))
            return db.execute("INSERT INTO sessions SELECT ?, ? FROM account WHERE password = ?",
                              (token, at, password)).rowcount == 1

    def session(self, token: str) -> float | None:
        row = self._row("SELECT used_at FROM sessions WHERE token = ?", token)
        return row["used_at"] if row else None

    def use_session(self, token: str, at: float) -> None:
        self._write("UPDATE sessions SET used_at = ? WHERE token = ?", at, token)

    def remove_session(self, token: str) -> None:
        self._write("DELETE FROM sessions WHERE token = ?", token)

    def get_choice(self, folder: str) -> dict | None:
        row = self._row("SELECT choice FROM choices WHERE folder = ?", folder)
        return json.loads(row["choice"]) if row else None

    def set_choice(self, folder: str, choice: dict) -> None:
        self._write("INSERT OR REPLACE INTO choices VALUES (?, ?)", folder, json.dumps(choice))

    def clear_choice(self, folder: str) -> None:
        self._write("DELETE FROM choices WHERE folder = ?", folder)

    # --- clues, subtitles and lookups

    def get_clues(self, f: VideoFile) -> FileClues | None:
        row = self._row("SELECT * FROM clues WHERE path = ? AND size = ? AND mtime_ns = ?",
                        f.key, f.size, f.mtime_ns)
        if row is None:
            return None
        screen = row["screen"] and tuple(ScreenLine(*line) for line in json.loads(row["screen"]))
        return FileClues(row["duration_s"], row["dialogue"], row["problem"], screen, row["spoken"])

    def save_clues(self, f: VideoFile, c: FileClues) -> None:
        if c.problem in (UNREADABLE, DAMAGED):  # try again next time; the drive may be back
            return
        screen = None if c.screen is None else json.dumps([(x.text, x.at_s) for x in c.screen])
        self._write("INSERT OR REPLACE INTO clues VALUES (?, ?, ?, ?, ?, ?, ?, ?)", f.key, f.size,
                    f.mtime_ns, c.duration_s, c.dialogue, c.problem, screen, c.spoken)

    def add_reading(self, f: VideoFile, field: str, found) -> None:
        """Add the picture ("screen") or speech ("spoken") to a file's saved clues."""
        saved = self.get_clues(f)
        if saved:
            self.save_clues(f, replace(saved, **{field: found}))

    def get_references(self, tmdb_id: int, code: str) -> list[Reference]:
        """Every saved version of the episode's subtitles, in the order they were saved."""
        now = time.time()  # noted once a day at most
        self._write("UPDATE known_subtitles SET used_at = ? WHERE tmdb_id = ? AND code = ? AND used_at < ?",
                    now, tmdb_id, code, now - 24 * 3600)
        return [Reference(row["srt"], row["release"]) for row in self._rows(
            "SELECT srt, release FROM known_subtitles WHERE tmdb_id = ? AND code = ? ORDER BY id",
            tmdb_id, code)]

    def saved_releases(self, tmdb_id: int) -> list[str]:
        return [row["release"] for row in self._rows("SELECT release FROM known_subtitles WHERE tmdb_id = ?", tmdb_id)]

    def save_reference(self, tmdb_id: int, code: str, srt: str, release: str) -> None:
        self._write("INSERT OR IGNORE INTO known_subtitles (tmdb_id, code, srt, release, used_at) "
                    "VALUES (?, ?, ?, ?, ?)", tmdb_id, code, srt, release, time.time())

    def get_cached(self, key: str, max_age_s: int) -> dict | None:
        row = self._row("SELECT saved_at, value FROM cache WHERE name = ?", key)
        if row is None or time.time() - row["saved_at"] > max_age_s:
            return None
        return json.loads(row["value"])

    def set_cached(self, key: str, value: dict) -> None:
        self._write("INSERT OR REPLACE INTO cache VALUES (?, ?, ?)",
                    key, time.time(), json.dumps(value))

    # --- clearing what is no longer needed

    def clue_paths(self) -> dict[str, float | None]:
        """Every file with saved clues, and since when it is missing, if it is."""
        return {row["path"]: row["since"] for row in self._rows(
            "SELECT clues.path, since FROM clues LEFT JOIN missing ON missing.path = clues.path")}

    def set_missing(self, gone: Mapping[str, float], back: Collection[str], old: Collection[str]) -> None:
        """Note files that are `gone` and those that are `back`, and forget the clues of `old` ones."""
        with self._transaction() as db:
            db.executemany("INSERT OR REPLACE INTO missing VALUES (?, ?)", gone.items())
            db.executemany("DELETE FROM missing WHERE path = ?", [(path,) for path in (*back, *old)])
            db.executemany("DELETE FROM clues WHERE path = ?", [(path,) for path in old])

    def forget_unused(self, before: float) -> None:
        """Drop subtitles not used since then, and lookups saved before it. They can be fetched again."""
        self._write("DELETE FROM known_subtitles WHERE used_at < ?", before)
        self._write("DELETE FROM cache WHERE saved_at < ?", before)

    def give_back_space(self) -> None:
        """Make the database's file smaller, if a quarter of it is empty."""
        with self._lock:
            pages, empty = (self._db.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "freelist_count"))
            if empty * 4 > pages:
                self._db.execute("VACUUM")

    # --- batches

    def start_batch(self) -> int:
        return self._write("INSERT INTO batches (status, started_at) VALUES ('running', ?)",
                           time.time())

    def finish_batch(self, id: int, status: str) -> None:
        self._write("UPDATE batches SET status = ?, finished_at = ? WHERE id = ?",
                    status, time.time(), id)

    def batch(self, id: int) -> dict | None:
        row = self._row("SELECT * FROM batches WHERE id = ?", id)
        return dict(row) if row else None

    def latest_batch_id(self) -> int | None:
        return self._row("SELECT MAX(id) AS id FROM batches")["id"]

    def batches(self, most: int = 50) -> list[dict]:
        """The last matchings that still have a log, newest first, and how many files each covers."""
        found = self._rows("SELECT * FROM batches WHERE id IN (SELECT batch_id FROM logs) "
                           "ORDER BY id DESC LIMIT ?", most)
        return [dict(row) | {"files": sum(len(json.loads(saved["results"])) for saved in self._rows(
            "SELECT results FROM results WHERE batch_id = ?", row["id"]))} for row in found]

    def set_progress(self, id: int, done: int, total: int, label: str) -> None:
        self._write("UPDATE batches SET done = ?, total = ?, label = ? WHERE id = ?",
                    done, total, label, id)

    def mark_interrupted(self) -> None:
        self._write("UPDATE batches SET status = 'interrupted', finished_at = ? "
                    "WHERE status = 'running'", time.time())

    def save_results(self, id: int, group: dict, results: list[MatchResult]) -> None:
        self._write("INSERT INTO results (batch_id, grouping, results) VALUES (?, ?, ?)",
                    id, json.dumps(group), json.dumps([asdict(r) for r in results]))

    def results(self, id: int) -> list[dict]:
        return [{"group": json.loads(row["grouping"]),
                 "results": [_result(r) for r in json.loads(row["results"])]}
                for row in self._rows("SELECT * FROM results WHERE batch_id = ? ORDER BY id", id)]

    # --- the review list

    def save_review(self, batch_id: int, group: dict, files: Sequence[VideoFile],
                    results: list[MatchResult]) -> None:
        """Replace these files' results. The user's choices stay while the file is the same."""
        with self._transaction() as db:
            for file, result in zip(files, results, strict=True):
                old = db.execute("SELECT * FROM review WHERE path = ?", (file.key,)).fetchone()
                same = old is not None and old["state"] == "open" and (
                    old["size"], old["mtime_ns"]) == (file.size, file.mtime_ns)
                pick, ticked, rejected = (
                    (old["pick"], old["ticked"], old["rejected"]) if same else (None, None, "[]"))
                if same and not pick and _code(_result(json.loads(old["result"]))) != _code(result):
                    ticked = None
                db.execute(
                    "INSERT INTO review (path, folder, size, mtime_ns, batch_id, grouping, result, "
                    "pick, ticked, rejected) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (path) DO UPDATE SET folder = excluded.folder, "
                    "size = excluded.size, mtime_ns = excluded.mtime_ns, "
                    "batch_id = excluded.batch_id, grouping = excluded.grouping, "
                    "result = excluded.result, pick = excluded.pick, ticked = excluded.ticked, "
                    "rejected = excluded.rejected, state = 'open'",
                    (file.key, file.folder, file.size, file.mtime_ns, batch_id, json.dumps(group),
                     json.dumps(asdict(result)), pick, ticked, rejected))

    def review_rows(self) -> list[ReviewRow]:
        return [_review_row(row) for row in self._rows(
            "SELECT * FROM review WHERE state = 'open' ORDER BY folder, path")]

    def review_folder(self, id: int) -> str:
        """The disc folder of a file, moved or not."""
        return self._row("SELECT folder FROM review WHERE id = ?", id)["folder"]

    def set_pick(self, id: int, pick: Pick | None) -> None:
        self._write("UPDATE review SET pick = ?, ticked = NULL WHERE id = ?",
                    json.dumps(asdict(pick)) if pick else None, id)

    def set_ticked(self, ids: dict[int, bool | None]) -> None:
        with self._transaction() as db:
            db.executemany("UPDATE review SET ticked = ? WHERE id = ?",
                           [(ticked, id) for id, ticked in ids.items()])

    def reject(self, ids: Collection[int]) -> None:
        """Say no to each file's current episode, chosen or matched."""
        for row in [row for row in self.review_rows() if row.id in ids]:
            codes = [_code(row.result)]
            if row.pick:  # an extra or a part says nothing against the movie itself
                codes = [] if row.pick.typed or row.pick.part else [e.code for e in row.pick.episodes]
            rejected = dict.fromkeys((*row.rejected, *filter(None, codes)))
            self._write("UPDATE review SET rejected = ?, pick = NULL, ticked = NULL WHERE id = ?",
                        json.dumps(list(rejected)), row.id)

    def mark_moved(self, id: int) -> None:
        self._write("UPDATE review SET state = 'moved' WHERE id = ?", id)

    def reopen(self, move: Move, size: int, mtime_ns: int) -> None:
        """Put a file back on the list, unticked. `size` and `mtime_ns` are the file's now."""
        with self._transaction() as db:
            row = db.execute("SELECT * FROM review WHERE id = ?", (move.review_id,)).fetchone()
            if (row["size"], row["mtime_ns"]) != (move.size, move.mtime_ns):
                # another file had this name since, so the saved match is that file's
                unknown = MatchResult(row["path"], None, False, 0.0, None, 0.0,
                                      "Another file has had this name since. Press Match again to match this one")
                db.execute("UPDATE review SET result = ?, pick = NULL, rejected = '[]' WHERE id = ?",
                           (json.dumps(asdict(unknown)), move.review_id))
            db.execute("UPDATE review SET state = 'open', ticked = 0, size = ?, mtime_ns = ? "
                       "WHERE id = ?", (size, mtime_ns, move.review_id))

    # --- moves and history

    def add_moves(self, moves: Sequence[Move]) -> int:
        """Save approved moves together, or none of them. Returns the approval's number."""
        try:
            with self._transaction() as db:
                approval = db.execute("SELECT COALESCE(MAX(approval), 0) + 1 FROM moves").fetchone()[0]
                for move in moves:
                    kept = move.replace and json.dumps(
                        [move.replace.size, move.replace.mtime_ns, str(move.replace.keep_at)])
                    db.execute(
                        "INSERT INTO moves (review_id, source, destination, size, mtime_ns, tmdb_id, "
                        "codes, replaces, chosen_by, approval, at, input_marker) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (move.review_id, str(move.source), str(move.destination), move.size,
                         move.mtime_ns, move.tmdb_id, json.dumps(move.codes), kept, move.chosen_by,
                         approval, time.time(), move.input_marker))
        except sqlite3.IntegrityError:
            raise AlreadyMoving from None
        return approval

    def moves(self, *statuses: str) -> list[Move]:
        """In the order they were approved; all of them if no status is given."""
        return [_move(row) for row in self._rows(f"SELECT * FROM moves {_with_status(statuses)} ORDER BY id", *statuses)]

    def move(self, id: int) -> Move | None:
        row = self._row("SELECT * FROM moves WHERE id = ?", id)
        return _move(row) if row else None

    def update_move(self, id: int, **fields: str | int) -> None:
        if not fields.keys() <= {"status", "step", "reason", "placed_ns", "old_file"}:
            raise ValueError("A move's files and names can't change")
        names = ", ".join(f"{name} = ?" for name in fields)
        self._write(f"UPDATE moves SET {names} WHERE id = ?", *fields.values(), id)

    def approved_codes(self, tmdb_id: int) -> dict[str, Path]:
        """Episodes already in Finished, and where they are after any change of name."""
        finished = Path(self.get_setting("finished_dir") or "/")
        found: dict[str, tuple[int, Path, tuple[str, ...]]] = {}  # by place, the latest record of it
        for record in sorted((*self.moves("moved"), *self.fix_sets("done")), key=lambda r: r.at):
            if isinstance(record, Move):
                found[name_key(record.destination)] = (record.tmdb_id, record.destination, record.codes)
                continue
            videos = [file for file in record.files if file.video]
            for file in videos:
                found.pop(name_key(file.old), None)
            found |= {name_key(file.new): (record.tmdb_id, file.new, file.codes)
                      for file in videos if finished in file.new.parents}
        return {code: place for show, place, codes in found.values() if show == tmdb_id
                for code in codes}

    # --- names fixed inside a show's folder

    def add_fixes(self, sets: Sequence[FixSet]) -> int:
        """Save approved sets together, or none of them. Returns the approval's number."""
        with self._transaction() as db:
            marks = ", ".join("?" * len(OPEN_FIXES))
            if db.execute(f"SELECT 1 FROM fix_sets WHERE status IN ({marks})", OPEN_FIXES).fetchone():
                raise AlreadyMoving
            approval = db.execute("SELECT COALESCE(MAX(approval), 0) + 1 FROM fix_sets").fetchone()[0]
            for one in sets:
                set_id = db.execute(
                    "INSERT INTO fix_sets (approval, root, marker, show, tmdb_id, at) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (approval, str(one.root), one.marker, one.show,
                                                  one.tmdb_id, time.time())).lastrowid
                db.executemany(
                    "INSERT INTO fix_files (set_id, old, new, temp, last_place, size, mtime_ns, codes, "
                    "chosen_by, video) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(set_id, str(f.old), str(f.new), str(f.temp), str(f.old), f.size, f.mtime_ns,
                      json.dumps(f.codes), f.chosen_by, f.video) for f in one.files])
        return approval

    def fix_sets(self, *statuses: str) -> list[FixSet]:
        """In the order they were approved; all of them if no status is given."""
        with self._lock:
            sets = self._db.execute(f"SELECT * FROM fix_sets {_with_status(statuses)} ORDER BY id", statuses).fetchall()
            files: dict[int, list[NameFix]] = {row["id"]: [] for row in sets}
            for row in self._db.execute("SELECT * FROM fix_files ORDER BY id"):
                if row["set_id"] in files:
                    files[row["set_id"]].append(_name_fix(row))
        return [FixSet(row["id"], row["approval"], Path(row["root"]), row["marker"], row["show"],
                       row["tmdb_id"], tuple(files[row["id"]]), row["status"], row["reason"], row["at"])
                for row in sets]

    def update_fix(self, id: int, status: str, reason: str = "") -> None:
        self._write("UPDATE fix_sets SET status = ?, reason = ? WHERE id = ?", status, reason, id)

    def set_places(self, places: dict[int, Path | None]) -> None:
        """Record where files are now (None: not found), and take their matches and clues along.

        Files can trade places, so everything is read before anything is written. A place is
        spelled as the drive lists it, since matches are found by a file's exact path.
        """
        with self._transaction() as db:
            carried = []
            for id, place in places.items():
                db.execute("UPDATE fix_files SET missing = ? WHERE id = ?", (place is None, id))
                file = db.execute("SELECT fix_files.*, root FROM fix_files JOIN fix_sets "
                                  "ON fix_sets.id = set_id WHERE fix_files.id = ?", (id,)).fetchone()
                if place is None or str(place) == file["last_place"]:
                    continue
                db.execute("UPDATE fix_files SET last_place = ? WHERE id = ?", (str(place), id))
                same = (file["last_place"], file["size"], file["mtime_ns"])
                rows = [db.execute(f"SELECT * FROM {table} WHERE path = ? AND size = ? AND mtime_ns = ?",
                                   same).fetchone() for table in ("review", "clues")]
                carried.append((place, place.parent.relative_to(file["root"]), file["last_place"], rows))
            for _, _, before, _ in carried:
                db.execute("UPDATE review SET state = 'moved' WHERE path = ?", (before,))
                db.execute("DELETE FROM review WHERE path = ? AND id NOT IN "
                           "(SELECT review_id FROM moves WHERE review_id IS NOT NULL)", (before,))
                db.execute("DELETE FROM clues WHERE path = ?", (before,))
            for place, folder, _, (review, clues) in carried:
                if review:
                    _put_row(db, "review", dict(review) | {
                        "id": None, "path": str(place), "ticked": None,
                        "folder": "" if folder == Path(".") else str(folder)})
                if clues:
                    _put_row(db, "clues", dict(clues) | {"path": str(place)})

    def open_names(self) -> set[str]:
        """Every name an unfinished set has, wants or may use, as name_key gives it."""
        return {name_key(path) for one in self.fix_sets(*OPEN_FIXES) for file in one.files
                for path in (file.old, file.new, file.temp)}

    def add_history(self, action: str, file: str, detail: str, move_id: int | None = None,
                    fix_id: int | None = None) -> None:
        self._write("INSERT INTO history (at, action, file, detail, move_id, fix_id) "
                    "VALUES (?, ?, ?, ?, ?, ?)", time.time(), action, file, detail, move_id, fix_id)

    def history(self) -> list[dict]:
        """Newest first."""
        return [dict(row) for row in self._rows("SELECT * FROM history ORDER BY id DESC")]

    def clear_history(self) -> None:
        self._write("DELETE FROM history")

    def clear_logs(self) -> None:
        self._write("DELETE FROM logs WHERE batch_id IN (SELECT id FROM batches WHERE status != 'running')")

    def log(self, id: int, message: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}"
        self._write("INSERT INTO logs (batch_id, line) VALUES (?, ?)", id, line)

    def read_log(self, id: int) -> list[str]:
        return [row["line"] for row in
                self._rows("SELECT line FROM logs WHERE batch_id = ? ORDER BY id", id)]


def _with_status(statuses: Sequence[str]) -> str:
    return f"WHERE status IN ({', '.join('?' * len(statuses))})" if statuses else ""


def _code(result: MatchResult) -> str | None:
    return result.episode.code if result.episode else None


def _title(saved: dict) -> Title:
    credits = tuple(Credit(**c) for c in saved.pop("credits", ()))
    return (Movie if "tmdb_id" in saved else Episode)(**saved, credits=credits)


def _review_row(row: sqlite3.Row) -> ReviewRow:
    pick = json.loads(row["pick"]) if row["pick"] else None
    return ReviewRow(
        row["id"], VideoFile(Path(row["path"]), row["folder"], row["size"], row["mtime_ns"]),
        row["batch_id"], json.loads(row["grouping"]), _result(json.loads(row["result"])),
        pick and Pick(tuple(_title(e) for e in pick["episodes"]), pick["typed"], pick.get("part"),
                      pick.get("edition", "")),
        None if row["ticked"] is None else bool(row["ticked"]), tuple(json.loads(row["rejected"])))


def _put_row(db: sqlite3.Connection, table: str, values: dict) -> None:
    """Write a row over the one with the same path, if there is one, which keeps its id."""
    names = [name for name in values if name != "id"]
    db.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))}) "
               f"ON CONFLICT (path) DO UPDATE SET "
               + ", ".join(f"{name} = excluded.{name}" for name in names),
               [values[name] for name in names])


def _name_fix(row: sqlite3.Row) -> NameFix:
    old, new, temp = (Path(row[name]) for name in ("old", "new", "temp"))
    place = Path(row["last_place"])  # as the drive spells it, which can store accents another way
    if place not in (old, new, temp):
        place = next((path for path in (old, new, temp) if unicodedata.normalize("NFC", str(path))
                      == unicodedata.normalize("NFC", str(place))), place)
    return NameFix(row["id"], old, new, temp, None if row["missing"] else place, row["size"], row["mtime_ns"],
                   tuple(json.loads(row["codes"])), row["chosen_by"], bool(row["video"]))


def _move(row: sqlite3.Row) -> Move:
    kept = json.loads(row["replaces"]) if row["replaces"] else None
    return Move(row["id"], row["review_id"], Path(row["source"]), Path(row["destination"]),
                row["size"], row["mtime_ns"], row["tmdb_id"], tuple(json.loads(row["codes"])),
                kept and Replace(kept[0], kept[1], Path(kept[2])), row["chosen_by"], row["approval"],
                row["status"], row["step"], row["reason"], row["at"], row["placed_ns"],
                row["input_marker"], row["old_file"])


def _result(saved: dict) -> MatchResult:
    for name in ("episode", "runner_up"):
        if saved[name]:
            saved[name] = _title(saved[name])
    saved["clues"] = tuple(Clue(**c) for c in saved.get("clues", ()))
    return MatchResult(**saved)
