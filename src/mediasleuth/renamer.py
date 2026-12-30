"""Carry out approved names inside a show's folder, recover from interruptions, and undo.

Files that need each other's names form a set, which changes completely or goes back to how
it was. After any problem the app looks at where the files really are: a network drive can
report an error for a rename that happened, and the app can be stopped at any moment.
"""

import os
import sqlite3
import stat
import threading
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path

from . import mover
from .answers import Once
from .fixes import order
from .jobs import Background
from .models import FixSet, NameFix
from .mover import ROUNDING_NS, MovesPaused, MoveRefused
from .naming import name_key
from .store import Store

INTERRUPTED = "The app was interrupted, so these names weren't changed"
AWAY = "Can't reach the show's folder, or it isn't the one you chose. Check that its drive is connected"
NO_NOTES = "The app can't save its notes. Check that the disk of the computer that runs the app isn't full"

# by file: which of its names it has now, its modified time, and that name as the drive spells it
Found = dict[int, tuple[Path, int, Path]]


class Renamer(Background):
    def __init__(self, store: Store, data_dir: Path, busy: threading.Lock,
                 rename: Callable[..., None] = mover.rename):
        super().__init__(busy)
        self._store = store
        self._data_dir = data_dir
        self._rename = rename

    def start(self) -> bool:
        """Look at interrupted sets again, then rename every waiting one."""
        return self._work(self._run_waiting)

    def finish(self, set_id: int) -> bool:
        return self._work(lambda: self._resume(set_id, new=True))

    def put_back(self, set_id: int) -> bool:
        return self._work(lambda: self._resume(set_id, new=False))

    def undo(self, set_ids: Sequence[int]) -> bool:
        return self._work(lambda: self._undo(set_ids))

    def why_not(self, one: FixSet, done: Sequence[FixSet], once: Once) -> str:
        """Why these names can't go back right now, or "". Only looks, and may wait for a drive.
        `done` are the sets that could have changed them again."""
        found: Found = {}
        try:
            once(self._reach_folder, one.root, one.marker)
            found = self._current_names(one, once)
            if len(found) < len(one.files) or any(found[file.id][0] != file.old for file in one.files):
                self._check(one, found, False, once)
        except MoveRefused as refused:
            return _changed_later(one, found, done) or str(refused)
        except MovesPaused as pause:
            return str(pause)
        return ""

    def settle_soon(self) -> bool:
        """`settle` in the background, so that a slow drive can't keep the app from opening."""
        return bool(self._store.fix_sets("working")) and self._work(self.settle)

    def cancel_waiting(self) -> bool:
        """False if something else is running."""
        if not self._busy.acquire(blocking=False):
            return False
        try:
            self.paused = ""
            for one in self._store.fix_sets("waiting"):
                self._store.update_fix(one.id, "cancelled")
                self._note("cancelled", one, "Not renamed")
        finally:
            self._busy.release()
        return True

    def forget(self, set_id: int) -> bool:
        """Stop keeping track of an unfinished set whose folder is gone for good. Renames nothing,
        and doesn't need the folder. False if something else is running."""
        if not self._busy.acquire(blocking=False):
            return False
        try:
            for one in self._store.fix_sets("working", "half"):
                if one.id == set_id:
                    self.paused = ""
                    self._store.update_fix(one.id, "dropped")
                    for file in one.files:
                        if file.video:
                            self._store.add_history("no longer tracked", file.old.name, "Last seen as "
                                                    f"{file.place or file.old}", fix_id=one.id)
        finally:
            self._busy.release()
        return True

    def settle(self) -> None:
        """Work out how far interrupted sets got. Nothing is renamed."""
        for one in self._store.fix_sets("working"):
            try:
                self._reach(one)
                found = self._current_names(one)
                self._clear_reserved(one, found)
            except (MovesPaused, OSError):
                continue  # its drive is away; tried again when the user asks
            self._conclude(one, found, INTERRUPTED)

    def _work(self, work: Callable[[], None]) -> bool:
        def run() -> None:
            try:
                work()
            except sqlite3.Error:
                raise MovesPaused(NO_NOTES) from None
        return self._launch(run)

    def _run_waiting(self) -> None:
        self.settle()
        for one in self._store.fix_sets("waiting"):
            self._change(one, new=True)

    def _undo(self, set_ids: Sequence[int]) -> None:
        self.settle()
        for one in reversed(self._store.fix_sets("done")):
            if one.id in set_ids:
                self._change(one, new=False)

    def _change(self, one: FixSet, new: bool) -> None:
        """Rename a whole set, or leave it as it was."""
        self._reach(one)
        before = one.status  # "waiting", or "done" for an undo
        found = self._current_names(one)
        if len(found) == len(one.files) and all(
                found[file.id][0] == _goal(file, new) for file in one.files):
            self._conclude(one, found)  # the user did it by hand
            return
        try:
            self._check(one, found, new)
        except MoveRefused as refused:
            self._refused(one, found, str(refused))
            return
        try:
            self._store.update_fix(one.id, "working")
            self._take_steps(one, found, new)
        except MoveRefused as refused:
            self._return(one, new, before, str(refused))
        except (MovesPaused, OSError) as problem:
            self._stopped(one, before, problem)
        else:
            self._conclude(one, self._current_names(one))

    def _refused(self, one: FixSet, found: Found, reason: str) -> None:
        """Nothing was renamed, and nothing is: the user may have changed names by hand."""
        self._store.set_places({id: place for id, (_, _, place) in found.items()})
        if one.status == "waiting":
            self._store.update_fix(one.id, "back", reason)
            self._note("failed", one, reason)
            return
        reason = _changed_later(one, found, self._store.fix_sets("done")) or reason
        self._store.update_fix(one.id, "done", reason)
        self._note("undo failed", one, reason)

    def _return(self, one: FixSet, new: bool, before: str, reason: str) -> None:
        """One file can't be renamed, so those already done get their names back."""
        try:
            self._take_steps(one, self._current_names(one), not new)
        except MoveRefused:
            pass  # still half done, and the page says why
        except (MovesPaused, OSError) as problem:
            self._stopped(one, before, problem)
        self._conclude(one, self._current_names(one), reason, undoing=before == "done")

    def _resume(self, set_id: int, new: bool) -> None:
        for one in [one for one in self._store.fix_sets("half") if one.id == set_id]:
            self._reach(one)
            reason = ""
            self._store.update_fix(one.id, "working")
            try:
                self._take_steps(one, self._current_names(one), new)
            except MoveRefused as refused:
                reason = str(refused)
            except (MovesPaused, OSError) as problem:
                self._stopped(one, "half", problem)
            self._conclude(one, self._current_names(one), reason)

    def _stopped(self, one: FixSet, before: str, problem: Exception) -> None:
        """The drive went away or is full, so nothing more is tried. Always raises."""
        pause = problem if isinstance(problem, MovesPaused) else MovesPaused(mover.LOST)
        self._reach(one)  # if it's away, the set stays "working" and is settled later
        found = self._current_names(one)
        if before != "half" and len(found) == len(one.files) and all(
                found[file.id][0] == (file.new if before == "done" else file.old) for file in one.files):
            self._store.update_fix(one.id, before)
        else:
            self._conclude(one, found, str(pause))
        raise pause from None

    def _take_steps(self, one: FixSet, found: Found, new: bool) -> None:
        """Files that can't be found are left out."""
        files = {file.id: file for file in one.files if file.id in found}
        steps = order({id: found[id][0] for id in files}, {id: _goal(files[id], new) for id in files},
                      {id: files[id].temp for id in files})
        protected = mover.read_protected(self._data_dir)
        for step in steps:
            file = files[step.id]
            self._reach(one)
            try:
                self._rename(step.start, step.end, file.size, found[step.id][1], protected)
            except (MoveRefused, MovesPaused) as problem:
                self._reach(one)
                if self._current_names(one).get(step.id, (None,))[0] != step.end:
                    if isinstance(problem, MoveRefused):
                        raise MoveRefused(f"{file.old.name}: {problem}") from None
                    raise
            self._store.set_places({step.id: step.end})

    def _reach(self, one: FixSet) -> None:
        self._reach_folder(one.root, one.marker)

    @staticmethod
    def _reach_folder(root: Path, marker: str) -> None:
        try:
            mover.check_marker(root, marker)
        except MovesPaused:
            raise MovesPaused(AWAY) from None

    def _current_names(self, one: FixSet, once: Once | None = None) -> Found:
        """Which of its three names each file has now, by its size and time.

        Folders are listed, because a disk that ignores capitals finds a file under a name
        that isn't quite the one it has. `once` is only for looking, since what it remembers can change.
        """
        listed: dict[Path, dict[str, str]] = {}
        found: Found = {}
        try:
            for file in one.files:
                places = [file.place] if file.place else []
                for path in dict.fromkeys((*places, file.old, file.new, file.temp)):
                    if path.parent not in listed:
                        listed[path.parent] = (once or Once())(_names_in, path.parent)
                    names = listed[path.parent]
                    name = names.get(path.name) or names.get(unicodedata.normalize("NFC", path.name))
                    if name is None:
                        continue
                    info = os.lstat(path)
                    if (stat.S_ISREG(info.st_mode) and info.st_size == file.size
                            and abs(info.st_mtime_ns - file.mtime_ns) < ROUNDING_NS):
                        found[file.id] = path, info.st_mtime_ns, path.with_name(name)
                        break
        except OSError:
            raise MovesPaused(AWAY) from None
        if once is None or len(found) < len(one.files):
            self._reach(one)  # a drive that left meanwhile must not look like missing files
        return found

    def _check(self, one: FixSet, found: Found, new: bool, once: Once | None = None) -> None:
        """Refuse, before anything is renamed, a set that can't change completely."""
        once = once or Once()
        protected = once(mover.read_protected, self._data_dir)
        root = once(Path.resolve, one.root)
        held = {name_key(path) for path, _, _ in found.values()}
        for file in one.files:
            goal = _goal(file, new)

            def refuse(reason: str) -> None:
                raise MoveRefused(f"{file.old.name}: {reason}")
            if file.id not in found or found[file.id][0] != _goal(file, not new) or (
                    new and found[file.id][1] != file.mtime_ns):
                refuse("It has been changed, renamed or removed since you approved this" if new
                       else "It has been changed, renamed or removed since")
            if mover.is_protected(file.old, protected) or mover.is_protected(goal, protected):
                refuse("This is in a protected folder, so the app won't change it")
            for folder in {file.old.parent, file.new.parent}:
                real = once(Path.resolve, folder)
                if once(Path.is_symlink, folder) or not (real == root or root in real.parents):
                    refuse("Its folder is a link to another place")
            for path in (goal, file.temp):
                if os.path.lexists(path) and name_key(path) not in held:
                    refuse(f"{mover.TAKEN}: {path.name}")

    def _clear_reserved(self, one: FixSet, found: Found) -> None:
        """Remove the empty file that holds a name when the app is stopped in mid-rename.

        Only the next name in either direction can be one; any other empty file is someone else's.
        """
        files = {file.id: file for file in one.files if file.id in found}
        now, temps = {id: found[id][0] for id in files}, {id: file.temp for id, file in files.items()}
        for new in (True, False):
            for step in order(now, {id: _goal(file, new) for id, file in files.items()}, temps)[:1]:
                try:
                    info = os.lstat(step.end)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_size == 0:
                    os.unlink(step.end)

    def _conclude(self, one: FixSet, found: Found, reason: str = "", undoing: bool = False) -> None:
        """Record where the files ended up, and what that makes of the set."""
        self._store.set_places({file.id: found[file.id][2] if file.id in found else None
                                for file in one.files})
        here = [file for file in one.files if file.id in found]
        missing = [file.old.name for file in one.files if file.id not in found]
        renamed = sum(found[file.id][0] == file.new for file in here)
        if here and renamed == len(here):
            status = "done"
        elif all(found[file.id][0] == file.old for file in here):
            status = "back"
        else:
            status = "half"
        if status == "half" and reason == INTERRUPTED:
            reason = ""  # it says that no name was changed
        parts = [reason] if reason and (status != "done" or undoing) else []
        if status == "half":
            parts.insert(0, f"{renamed} of {len(one.files)} files have their new names")
        if missing:
            parts.append(f"Can't find {', '.join(missing)} under the old, new or temporary name. "
                         "It may have been changed, moved or deleted")
        self._store.update_fix(one.id, status, ". ".join(parts))
        if status == "done" and undoing:
            self._note("undo failed", one, ". ".join(parts))
        elif status == "done":
            self._note("renamed", one)
        elif status == "back" and not reason:
            self._note("undone", one)
        else:
            self._note("failed", one, ". ".join(parts))

    def _note(self, action: str, one: FixSet, detail: str = "") -> None:
        for file in one.files:
            if file.video:
                names = (f"From {file.new} back to {file.old}" if action == "undone"
                         else f"From {file.old} to {file.new}")
                self._store.add_history(action, file.old.name, detail or names, fix_id=one.id)


def _goal(file: NameFix, new: bool) -> Path:
    return file.new if new else file.old


def _names_in(folder: Path) -> dict[str, str]:
    """The names as the drive spells them, by that spelling and by the usual one for accents."""
    try:
        names = os.listdir(folder)
    except FileNotFoundError:  # a season's folder that isn't made yet
        return {}
    return {unicodedata.normalize("NFC", name): name for name in names} | {name: name for name in names}


def _changed_later(one: FixSet, found: Found, done: Sequence[FixSet]) -> str:
    """What to do about a file that isn't found because it was given yet another name."""
    for file in one.files:
        if file.id not in found and any(
                name_key(later.old) == name_key(file.new) and later.size == file.size
                and abs(later.mtime_ns - file.mtime_ns) < ROUNDING_NS
                for newer in done if newer.id > one.id for later in newer.files):
            return f"{file.old.name}: Its name was changed again later. Undo that first"
    return ""
