"""Carry out approved moves in the background, settle interrupted ones, and undo.

Every move is saved before it starts, and each step before it is taken, so whatever stops
the app, the next start can tell what happened.
"""

import os
import stat
import threading
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path, PurePath

from . import mover
from .answers import answers
from .jobs import Background
from .models import Move
from .mover import MovesPaused, MoveRefused, OriginalStays
from .store import OPEN_MOVES, Store

INTERRUPTED = "The app was interrupted, so this file wasn't moved. It is still in Input"
BOTH = "Copied, but the original is still there. Press Finish to compare them and remove the extra one"
CHANGED_SINCE = ("The file in Finished has been changed, replaced or removed since it was "
                 "moved. If you fixed its name since, undo that first")
GONE = "The file isn't there any more. It was renamed, moved or deleted"
CHANGED = "The file was changed after it was moved"
OLD_NAME_TAKEN = "A file with its old name is already in Input"
NO_INPUT = ("Can't reach the Input folder, or it isn't the one this file came from. Check that its "
            "drive is connected")
UNSETTLED = "unsettled"  # a waiting move whose drive went away part-way
_ROUNDING_NS = 2 * 10**9  # some drives keep times only to 2 seconds


class Moves(Background):

    def __init__(self, store: Store, data_dir: Path, busy: threading.Lock,
                 move: Callable[..., None] = mover.move):
        super().__init__(busy)
        self._store = store
        self._data_dir = data_dir
        self._move = move

    # --- what the page can ask for

    def start(self) -> bool:
        """Carry on with every approved move. False if something else is running."""
        return self._launch(self._run_waiting)

    def undo(self, ids: Sequence[int]) -> bool:
        return self._launch(lambda: self._undo(ids))

    def finish(self, id: int) -> bool:
        """End a move that left whole files in both places."""
        return self._launch(lambda: self._finish(id))

    def keep_both(self, id: int) -> bool:
        """End a move whose original can't be deleted, leaving the file in both places."""
        return self._launch(lambda: self._keep_both(id))

    def cancel_waiting(self) -> bool:
        """False if something else is running, since a file could be moving right now."""
        if not self._busy.acquire(blocking=False):
            return False
        try:
            self._cancel_waiting()
        finally:
            self._busy.release()
        return True

    def _cancel_waiting(self) -> None:
        self.paused = ""
        for move in self._store.moves("waiting"):
            if move.step == UNSETTLED:
                try:
                    self._reach(move)
                    self._settle(move, nothing_arrived="cancelled")
                except (MovesPaused, OSError):
                    self.paused = "Connect the drive first, so the app can clear up its unfinished copy"
                    continue
                if self._store.move(move.id).status != "cancelled":
                    continue  # it had arrived after all
            self._store.update_move(move.id, status="cancelled")
            self._note("cancelled", move, "Not moved")

    def dismiss(self, id: int) -> None:
        """The user has looked at a move that couldn't be settled."""
        move = self._store.move(id)
        if move and move.status == "look":
            self._store.update_move(id, status="failed")

    def why_not(self, move: Move) -> str:
        """Why this move can't be undone right now, or "". Only looks, and may wait for a drive."""
        try:
            self._reach(move)
            if any(mover.is_protected(path, mover.read_protected(self._data_dir))
                   for path in (move.source, move.destination)):
                return "This is in a protected folder, so the app won't change it"
        except MovesPaused as pause:
            return str(pause)
        if not os.path.lexists(move.destination):
            return GONE
        if not self._is_whole(move.destination, move, exact=True):
            return CHANGED
        return OLD_NAME_TAKEN if os.path.lexists(move.source) else ""

    def kept(self) -> list[Move]:
        """Moves whose replaced file is still set aside, unchanged."""
        return [move for move in self._store.moves() if may_be_kept(move) and is_kept(move)]

    def old_file(self, move: Move) -> str:
        """Where the file is that this move replaced: "kept", "gone", or "away" when its drive can't be reached. Only
        looks, and may wait for a drive."""
        if is_kept(move):
            return "kept"
        folder = move.replace.keep_at.parent.parent
        try:
            if str(folder) == self._store.get_setting("finished_dir"):
                self._check_finished()
            elif not (folder / mover.MARKER).is_file():  # chosen earlier; an empty folder can be left where a drive was
                return "away"
            os.lstat(move.replace.keep_at)
        except FileNotFoundError:
            return "gone"
        except (OSError, MovesPaused):
            return "away"
        return "kept" if is_kept(move) else "gone"

    def seen_missing(self, ids: Sequence[int]) -> None:
        """The user knows that the files these moves replaced are missing."""
        for move in self._store.moves("moved"):
            if move.id in ids and move.replace and not move.old_file and self.old_file(move) == "gone":
                self._store.update_move(move.id, old_file="seen")

    def delete_kept(self, ids: Sequence[int]) -> bool:
        """Delete files set aside by these moves, for good."""
        return self._launch(lambda: self._delete_kept(ids))

    def send_to_input(self, id: int) -> bool:
        """Put a file that was replaced in Input, so that it can be matched and named."""
        return self._launch(lambda: self._send_to_input(id))

    def settle(self) -> None:
        """Work out what interrupted moves left behind. No whole video is moved or removed,
        except that a file set aside for a replacement that didn't happen goes back."""
        for move in self._store.moves("moving", "undoing"):
            try:
                self._reach(move)
                self._settle(move)
            except (MovesPaused, OSError):
                continue  # its drive is away; tried again when the user continues

    # --- running

    def _run_waiting(self) -> None:
        self.settle()
        for waiting in self._store.moves("waiting"):
            move = self._store.move(waiting.id)
            if move.status != "waiting":  # cancelled meanwhile
                continue
            self._reach(move)
            if move.step == UNSETTLED:
                self._settle(move, nothing_arrived="waiting")
                if self._store.move(move.id).status != "waiting":
                    continue
            protected = mover.read_protected(self._data_dir)
            self._store.update_move(move.id, status="moving", step="", reason="")
            try:
                if not move.source.parent.is_dir():
                    raise MoveRefused("This file's folder is no longer in Input")
                self._move(move.source, move.destination, move.size, move.mtime_ns, protected,
                           self._stepper(move), replace=move.replace)
                self._moved(move)
            except OriginalStays as problem:
                self._copied(move, "", problem)
            except (MoveRefused, MovesPaused, OSError) as problem:
                self._still_there(move)
                if not isinstance(problem, MoveRefused):
                    self._settle(move, nothing_arrived="waiting")
                    raise _as_pause(problem) from None
                self._store.update_move(move.id, status="failed", reason=str(problem))
                self._note("failed", move, str(problem))

    def _copied(self, move: Move, step: str, problem: OriginalStays) -> None:
        self._store.update_move(move.id, status="copied", step=step, reason=str(problem))
        self._note("failed", move, str(problem))

    def _still_there(self, move: Move) -> None:
        """After a problem: if a drive went away, pause and tidy up once it is back."""
        try:
            self._reach(move)
        except MovesPaused:
            if move.source.exists():
                self._store.update_move(move.id, status="waiting", step=UNSETTLED)
            raise

    def _moved(self, move: Move) -> None:
        self._store.update_move(move.id, status="moved", reason="",
                                placed_ns=os.stat(move.destination).st_mtime_ns)
        self._store.mark_moved(move.review_id)
        aside = ". The file that was there was set aside" if move.replace else ""
        self._note("moved", move, f"From {move.source} to {move.destination}{aside}")
        try:
            protected = mover.read_protected(self._data_dir)
        except MovesPaused:
            return  # the file has moved, and an empty folder does no harm
        mover.remove_empty(move.source.parent, self._input_of(move), protected, stay=0)

    # --- undo

    def _undo(self, ids: Sequence[int]) -> None:
        self.settle()
        for move in [m for m in self._store.moves("moved") if m.id in ids]:
            self._reach(move)
            protected = mover.read_protected(self._data_dir)
            self._store.update_move(move.id, status="undoing", step="", reason="")
            try:
                if not self._is_whole(move.destination, move, exact=True):
                    raise MoveRefused(CHANGED_SINCE)
                self._move(move.destination, move.source, move.size, move.placed_ns, protected,
                           self._stepper(move))
                self._undone(move)
            except OriginalStays as problem:
                self._copied(move, "undo", problem)
            except (MoveRefused, MovesPaused, OSError) as problem:
                self._reach(move)  # if a drive went away, it stays "undoing" and is settled later
                if not isinstance(problem, MoveRefused):
                    self._settle(move, undoing=True)
                    raise _as_pause(problem) from None
                self._store.update_move(move.id, status="moved", reason=str(problem))
                self._note("undo failed", move, str(problem))

    def _undone(self, move: Move) -> None:
        protected = mover.read_protected(self._data_dir)  # first, since it can pause
        detail = f"From {move.destination} back to {move.source}"
        if move.replace:
            back = self._old_is_back(move) or mover.restore(move.replace.keep_at, move.destination)
            detail += (". The file it had replaced is back" if back
                       else ". The file it had replaced is no longer kept")
        info = os.stat(move.source)
        self._store.reopen(move, info.st_size, info.st_mtime_ns)
        self._store.update_move(move.id, status="undone", reason="")
        self._note("undone", move, detail)
        if finished := self._store.get_setting("finished_dir"):
            mover.remove_empty(move.destination.parent, Path(finished), protected)

    # --- files set aside by a replacement

    def _delete_kept(self, ids: Sequence[int]) -> None:
        self._check_finished()
        for move in [m for m in self.kept() if m.id in ids]:
            if mover.is_protected(move.replace.keep_at, mover.read_protected(self._data_dir)):
                self._store.add_history("failed", move.destination.name, "The replaced file is protected")
                continue
            try:
                move.replace.keep_at.unlink()
            except OSError:
                self._store.add_history("failed", move.destination.name,
                                        "The replaced file couldn't be deleted")
                continue
            self._store.update_move(move.id, old_file="deleted")
            self._store.add_history("deleted", move.destination.name, "The replaced file was deleted")

    def _send_to_input(self, id: int) -> None:
        self._check_finished()
        input_dir = Path(self._store.get_setting("input_dir") or self._data_dir / "Input")
        if not input_dir.is_dir():
            raise MovesPaused(NO_INPUT)
        for move in [m for m in self.kept() if m.id == id]:
            old, name = move.replace, move.destination
            to = input_dir / "Replaced files" / name.name
            count = 1
            while os.path.lexists(to):
                count += 1
                to = to.with_name(f"{name.stem} ({count}){name.suffix}")
            try:
                self._move(old.keep_at, to, old.size, old.mtime_ns,
                           mover.read_protected(self._data_dir), lambda step: None)
            except MoveRefused as refused:
                self._store.add_history("failed", name.name, f"The replaced file wasn't moved to Input: {refused}")
            else:
                self._store.update_move(move.id, old_file="input")
                self._store.add_history("moved to Input", name.name, f"The replaced file is now {to}")

    # --- interrupted moves

    def _settle(self, move: Move, undoing: bool | None = None,
                nothing_arrived: str = "failed") -> None:
        undoing = move.status == "undoing" if undoing is None else undoing
        start, end = ((move.destination, move.source) if undoing else (move.source, move.destination))
        arrived, left = self._is_whole(end, move), self._is_whole(start, move)
        if undoing and arrived and not left:
            mover.clear_leftovers(start)  # the name being given back to a replaced file
        if arrived and left:
            self._store.update_move(move.id, status="copied", step="undo" if undoing else "",
                                    reason=BOTH)
        elif arrived and (not os.path.lexists(start) or undoing and self._old_is_back(move)):
            (self._undone if undoing else self._moved)(move)
        elif os.path.lexists(start):
            mover.clear_leftovers(end)
            if undoing:
                self._store.update_move(move.id, status="moved", reason="Undo was interrupted")
                return
            if move.replace:
                mover.clear_leftovers(move.replace.keep_at)
                mover.restore(move.replace.keep_at, move.destination)
            reason = INTERRUPTED if nothing_arrived == "failed" else ""
            self._store.update_move(move.id, status=nothing_arrived, step="", reason=reason)
            if reason:
                self._note("failed", move, reason)
        else:
            reason = (f"Needs a look: the app was interrupted, and this file isn't whole at "
                      f"{move.source} or at {move.destination}. Nothing was removed")
            self._store.update_move(move.id, status="look", reason=reason)
            self._note("failed", move, reason)

    @staticmethod
    def _old_is_back(move: Move) -> bool:
        """Whether the replaced file has its name again. An empty file there was only reserved."""
        if not move.replace:
            return False
        mover.clear_leftovers(move.destination)
        try:
            info = os.lstat(move.destination)
        except FileNotFoundError:
            return False
        return (info.st_size, info.st_mtime_ns) == (move.replace.size, move.replace.mtime_ns)

    def _finish(self, id: int) -> None:
        move = self._store.move(id)
        if move is None or move.status != "copied":
            return
        self._reach(move)
        undoing = move.step == "undo"
        extra, keep = (move.destination, move.source) if undoing else (move.source, move.destination)
        try:
            mover.remove_extra(extra, keep, mover.read_protected(self._data_dir))
        except OriginalStays as problem:
            self._store.update_move(id, reason=str(problem))
        except MoveRefused as refused:
            self._store.update_move(id, status="look", reason=str(refused))
            self._note("failed", move, str(refused))
        else:
            (self._undone if undoing else self._moved)(move)

    def _keep_both(self, id: int) -> None:
        move = self._store.move(id)
        if move and move.status == "copied":
            self._reach(move)
            (self._undone if move.step == "undo" else self._moved)(move)

    # --- helpers

    def _reach(self, move: Move) -> None:
        """Both folders must be the ones the user chose, or nothing moves."""
        self._check_finished()
        input_dir = self._input_of(move)
        try:
            os.listdir(input_dir)
            if move.input_marker:  # an empty folder can be left where a drive was
                mover.check_marker(input_dir, move.input_marker)
        except (OSError, MovesPaused):
            raise MovesPaused(NO_INPUT) from None

    def _check_finished(self) -> None:
        finished = self._store.get_setting("finished_dir")
        if not finished:
            raise MovesPaused("Choose a Finished folder in Settings")
        mover.check_marker(Path(finished), self._store.get_setting("finished_marker") or "")

    def _input_of(self, move: Move) -> Path:
        """The Input folder the file came from, even if another one is chosen now."""
        folder = self._store.review_folder(move.review_id)
        return move.source.parents[len(PurePath(folder).parts)]

    @staticmethod
    def _is_whole(path: Path, move: Move, exact: bool = False) -> bool:
        """Same size and time as the file that was approved. Copies are checked before they
        get their name, so nothing partial can look like this."""
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return False
        if exact:
            return (info.st_size, info.st_mtime_ns) == (move.size, move.placed_ns)
        return info.st_size == move.size and abs(info.st_mtime_ns - move.mtime_ns) < _ROUNDING_NS

    def _stepper(self, move: Move) -> Callable[[str], None]:
        return lambda name: self._store.update_move(move.id, step=name)

    def _note(self, action: str, move: Move, detail: str) -> None:
        self._store.add_history(action, move.source.name, detail, move.id)


def _as_pause(problem: Exception) -> MovesPaused:
    return problem if isinstance(problem, MovesPaused) else MovesPaused(mover.LOST)


def may_be_kept(move: Move) -> bool:
    return move.replace is not None and move.status not in OPEN_MOVES


def is_kept(move: Move) -> bool:
    """Whether the file set aside is still there, as it was when it was replaced."""
    try:
        info = os.lstat(move.replace.keep_at)
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode)
            and (info.st_size, info.st_mtime_ns) == (move.replace.size, move.replace.mtime_ns))


def seen_kept(moves: Sequence[Move], wait: float) -> list[Move]:
    """The moves whose replaced file is known to be there. A drive that takes longer than `wait` seconds is left out."""
    maybe = {move.id: move for move in moves if may_be_kept(move)}
    got = answers({id: partial(is_kept, move) for id, move in maybe.items()}, wait, False) if maybe else {}
    return [move for id, move in maybe.items() if got.get(id)]
