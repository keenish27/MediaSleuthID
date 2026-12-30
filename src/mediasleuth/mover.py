"""Move one file without losing or overwriting anything.

The order of the steps is what keeps files safe. An original is removed only once a whole
copy is under its new name, and a name is reserved before anything is put there.
"""

import errno
import fcntl
import hashlib
import os
import secrets
import shutil
import stat
from collections.abc import Callable, Sequence
from pathlib import Path

from .models import Replace

MARKER = ".mediasleuth-finished"
PROTECTED_LIST = "protected-folders.txt"
FINDER_FILE = ".DS_Store"  # a Mac leaves it in folders it has shown: only how the window looked
SPARE_SPACE = 100 * 1024 ** 2
_BLOCK = 4 * 1024 ** 2
_THIS_FILE_ONLY = {errno.EACCES, errno.EPERM, errno.ENAMETOOLONG, errno.EINVAL, errno.EILSEQ,
                   errno.EISDIR, errno.ENOTDIR, errno.EEXIST, errno.EFBIG}
CHANGED = "This file has changed since it was matched. Press Match again to look at it again"
MATCH_AGAIN = "This file has changed since it was matched. Match it again"
OLD_CHANGED = "The existing file has changed since you chose to replace it"
TAKEN = "A file with this name is already there"
LOST = "A folder can't be reached. Check that its drive is connected"
IN_USE = "This file is in use. Close the app that has it open, then try again"
OTHER_DRIVE = "Its new folder is on another drive, so it keeps its old name"
NO_ROOM = "The drive has no free space left, not even to rename a file"
FULL = "There isn't enough free space in the Finished folder"
ROUNDING_NS = 2 * 10**9  # some drives keep times only to 2 seconds


class MoveRefused(Exception):
    """This file can't be moved; others may still be. The message is safe to show."""


class OriginalStays(MoveRefused):
    """The whole copy has its name, but the original couldn't be deleted."""

    def __init__(self):
        super().__init__("Copied, but the original couldn't be deleted. It may be locked. Unlock it "
                         "and press Finish, or keep both files")


class MovesPaused(Exception):
    """A folder can't be reached or a disk is full, so nothing more should move."""


# --- the marker that shows the right drive is connected

def write_marker(finished: Path) -> str:
    """The folder's id, made on first use."""
    path = Path(finished, MARKER)
    try:
        with open(path, "x", encoding="ascii") as file:
            file.write(secrets.token_hex(16) + "\n")
    except FileExistsError:
        if not path.read_text(encoding="ascii").strip():  # a full disk or a crash left it blank
            path.write_text(secrets.token_hex(16) + "\n", encoding="ascii")
    return path.read_text(encoding="ascii").strip()


def check_marker(finished: Path, marker: str) -> None:
    try:
        found = Path(finished, MARKER).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        found = ""
    if not marker or found != marker:
        raise MovesPaused("Can't reach the Finished folder, or it isn't the one you chose. "
                          "Check that its drive is connected")


# --- protected folders

def read_protected(data_dir: Path) -> tuple[Path, ...]:
    """Folders the app must never change, one a line. A missing list protects nothing."""
    try:
        lines = Path(data_dir, PROTECTED_LIST).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ()
    except (OSError, ValueError):
        raise MovesPaused("The list of protected folders can't be read") from None
    folders = tuple(Path(line.strip()).expanduser() for line in lines
                    if line.strip() and not line.strip().startswith("#"))
    if not all(folder.is_absolute() for folder in folders):
        raise MovesPaused("The list of protected folders has a line that isn't a full path")
    return folders


def is_protected(path: Path, protected: Sequence[Path]) -> bool:
    """Whether path is one of the folders or inside one, through any link or capitals."""
    if not protected:
        return False
    real = Path(path).resolve()
    for folder in protected:
        folder = Path(folder).resolve()
        for place in (real, *real.parents):
            if place == folder or _same_place(place, folder):
                return True
    return False


def may_be_protected(path: Path, data_dir: Path) -> bool:
    """True as well if the list of protected folders can't be read."""
    try:
        return is_protected(path, read_protected(data_dir))
    except MovesPaused:
        return True


def unchanged(path: Path, size: int, mtime_ns: int) -> bool | None:
    """Whether this is still the file with this size and time. None means there is no file, or its drive is away."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return stat.S_ISREG(info.st_mode) and (info.st_size, info.st_mtime_ns) == (size, mtime_ns)


def _same_drive(a: Path, b: Path) -> bool:
    return os.stat(a).st_dev == os.stat(b).st_dev


def _same_place(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


# --- moving

def part_path(destination: Path) -> Path:
    """Where a copy is made. Short, so that a long name still fits."""
    code = hashlib.sha256(destination.name.encode()).hexdigest()[:16]
    return destination.with_name(f".{code}.mediasleuth-part")


def move(source: Path, destination: Path, size: int, mtime_ns: int, protected: Sequence[Path],
         step: Callable[[str], None], replace: Replace | None = None) -> None:
    """Move source to destination, which must be free unless `replace` is given.

    `step` is called just after a name is reserved, and before each other risky action.
    """
    try:
        _move(source, destination, (size, mtime_ns), protected, step, replace)
    except OSError as error:
        if error.errno in _THIS_FILE_ONLY:
            raise MoveRefused("The app isn't allowed to move this file, or the drive doesn't "
                              "accept its name") from None
        raise MovesPaused(FULL if error.errno in (errno.ENOSPC, errno.EDQUOT) else LOST) from None


def _move(source: Path, destination: Path, expected: tuple[int, int], protected: Sequence[Path],
          step: Callable[[str], None], replace: Replace | None) -> None:
    if is_protected(source, protected) or is_protected(destination, protected):
        raise MoveRefused("This is in a protected folder, so the app won't change it")
    _check(source, expected, CHANGED)
    if replace:
        _check(destination, (replace.size, replace.mtime_ns), OLD_CHANGED)
        if os.path.lexists(replace.keep_at):
            raise MoveRefused("The existing file couldn't be set aside")
    destination.parent.mkdir(parents=True, exist_ok=True)

    part = part_path(destination)
    made: list[tuple[Path, int]] = []  # what this call created, to clear up if it fails
    aside = False
    try:
        if not replace:
            made.append(_reserve(destination))
            step("reserved")
        same_drive = _same_drive(source, destination.parent)
        if same_drive and not replace:
            step("placed")
            if _put(source, destination, made[0]):
                made.clear()
                return
        elif same_drive:
            aside = _set_aside(destination, replace, step)
            made.append(_reserve(destination))
            step("reserved")
            step("placed")
            if _put(source, destination, made[0]):
                made.clear()
                return

        # another drive, though some network drives only say so when asked to rename
        if _free_space(destination.parent) < expected[0] + SPARE_SPACE:
            raise MovesPaused(FULL)
        step("copying")
        part.unlink(missing_ok=True)  # only this app uses this name
        made.append((part, 0))
        _copy(source, part)
        if _digest(source) != _digest(part):
            raise MoveRefused("The copy didn't match the original, so it was thrown away")
        os.utime(part, ns=(expected[1], expected[1]))
        step("checked")
        _check(source, expected, CHANGED)
        if replace and not aside:
            aside = _set_aside(destination, replace, step)
            made.append(_reserve(destination))
            step("reserved")
        reserved = next(entry for entry in made if entry[0] == destination)
        _put(part, destination, reserved)
        made.clear()
        aside = False  # both files are where they belong now
        _flush_folder(destination.parent)
        step("placed")
        _delete(source)
    except BaseException:
        _clear_up(made)
        if aside and not os.path.lexists(destination):
            restore(replace.keep_at, destination)
        raise


def rename(start: Path, end: Path, size: int, mtime_ns: int, protected: Sequence[Path]) -> None:
    """Give a file a free name on the same drive. Nothing is copied or replaced.

    A network drive can report an error for a rename that happened, so look before trying again.
    """
    try:
        if is_protected(start, protected) or is_protected(end, protected):
            raise MoveRefused("This is in a protected folder, so the app won't change it")
        _check(start, (size, mtime_ns), MATCH_AGAIN)
        end.parent.mkdir(exist_ok=True)  # only a season's folder, never the show's
        if not _same_drive(start.parent, end.parent):
            raise MoveRefused(OTHER_DRIVE)
        reserved = _reserve(end)
        try:
            if not _put(start, end, reserved):
                raise MoveRefused(OTHER_DRIVE)
        except BaseException:
            _clear_up([reserved])
            raise
        for folder in {start.parent, end.parent}:
            _flush_folder(folder)
    except OSError as error:
        if error.errno in (errno.EBUSY, errno.ETXTBSY):
            raise MoveRefused(IN_USE) from None
        if error.errno in _THIS_FILE_ONLY:
            raise MoveRefused("The app isn't allowed to rename this file, or the drive doesn't "
                              "accept its name") from None
        raise MovesPaused(NO_ROOM if error.errno in (errno.ENOSPC, errno.EDQUOT) else LOST) from None


def restore(kept: Path, destination: Path) -> bool:
    """Put a file that was set aside back under its name, if both allow it."""
    try:
        if not os.path.lexists(kept):
            return False
        reserved = _reserve(destination)
        try:
            return _put(kept, destination, reserved)
        finally:
            _clear_up([reserved])
    except (OSError, MoveRefused):
        return False  # it stays whole where it was set aside


def clear_leftovers(path: Path) -> None:
    """Remove what an interrupted move leaves at a name: an empty file and a part file."""
    part_path(path).unlink(missing_ok=True)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISREG(info.st_mode) and info.st_size == 0:
        os.unlink(path)


def remove_empty(folder: Path, root: Path, protected: Sequence[Path], stay: int = 1) -> None:
    """Remove a folder a file has left, and those it is in, as long as nothing is in them.
    `root` stays, with the first `stay` levels in it: 1 keeps TV Shows and Movies in Finished. So does everything
    outside it."""
    try:
        while ".." not in folder.parts and len(folder.relative_to(root).parts) > stay:
            if folder.is_symlink() or is_protected(folder, protected):
                return
            if os.listdir(folder) == [FINDER_FILE]:
                os.unlink(folder / FINDER_FILE)
            os.rmdir(folder)  # refuses a folder with anything in it
            folder = folder.parent
    except (OSError, ValueError):
        pass  # it isn't empty, or can't be reached: the file has moved, which is what counts


def remove_extra(extra: Path, keep: Path, protected: Sequence[Path]) -> None:
    """Remove one of two copies, only after comparing everything in them."""
    if is_protected(extra, protected):
        raise MoveRefused("This is in a protected folder, so the app won't change it")
    try:
        same = (all(stat.S_ISREG(os.lstat(path).st_mode) for path in (extra, keep))
                and not os.path.samefile(extra, keep) and _digest(extra) == _digest(keep))
        if not same:
            raise MoveRefused(f"The two files aren't the same, so both were kept: {extra} and {keep}")
        _flush_folder(keep.parent)
        _delete(extra)
    except OSError:
        raise MovesPaused(LOST) from None


def _delete(original: Path) -> None:
    try:
        os.unlink(original)
    except PermissionError:
        raise OriginalStays from None


def _check(path: Path, expected: tuple[int, int], message: str) -> None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        if message == OLD_CHANGED:
            raise MoveRefused(message) from None
        if not path.parent.is_dir():
            raise MovesPaused(LOST) from None
        raise MoveRefused("This file is no longer there") from None
    if not stat.S_ISREG(info.st_mode):
        raise MoveRefused("This is a link or not an ordinary file, so it stays where it is")
    if (info.st_size, info.st_mtime_ns) != expected:
        raise MoveRefused(message)


def _reserve(path: Path) -> tuple[Path, int]:
    """Take the name with an empty file, or refuse. Nothing can be overwritten this way."""
    try:
        file = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        raise MoveRefused(TAKEN) from None
    try:
        return path, os.fstat(file).st_ino
    finally:
        os.close(file)


def _put(moving: Path, destination: Path, reserved: tuple[Path, int]) -> bool:
    """Put a file under its reserved name. False means it is on another drive."""
    info = os.lstat(destination)
    if info.st_size or info.st_ino != reserved[1]:
        raise MoveRefused(TAKEN)
    try:
        os.replace(moving, destination)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        return False
    return True


def _set_aside(destination: Path, replace: Replace, step: Callable[[str], None]) -> bool:
    step("aside")
    _check(destination, (replace.size, replace.mtime_ns), OLD_CHANGED)
    replace.keep_at.parent.mkdir(exist_ok=True)
    reserved = _reserve(replace.keep_at)
    try:
        if not _put(destination, replace.keep_at, reserved):
            raise MoveRefused("The existing file couldn't be set aside")
    except BaseException:
        _clear_up([reserved])
        raise
    return True


def _clear_up(made: list[tuple[Path, int]]) -> None:
    """Remove part files and empty reservations, never anything with a video in it."""
    for path, inode in made:
        try:
            info = os.lstat(path)
            if not inode or (info.st_size == 0 and info.st_ino == inode):
                os.unlink(path)
        except OSError:
            pass


def _copy(source: Path, part: Path) -> None:
    with open(source, "rb") as reading, open(part, "xb") as writing:
        shutil.copyfileobj(reading, writing, _BLOCK)
        writing.flush()
        _flush(writing.fileno())


def _flush(handle: int) -> None:
    """Wait until the drive has really stored it. On a Mac, fsync alone doesn't do that."""
    try:
        fcntl.fcntl(handle, fcntl.F_FULLFSYNC)
    except (AttributeError, OSError):  # not a Mac, or a drive that can't
        os.fsync(handle)


def _digest(path: Path) -> bytes:
    with open(path, "rb") as file:
        try:
            fcntl.fcntl(file.fileno(), fcntl.F_NOCACHE, 1)  # read the drive, not a memory of it
        except (AttributeError, OSError):
            pass
        return hashlib.file_digest(file, "sha256").digest()


def _free_space(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _flush_folder(folder: Path) -> None:
    """Make sure the new name is on the disk before the original goes."""
    handle = os.open(folder, os.O_RDONLY)
    try:
        _flush(handle)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOTSUP):  # some network drives can't
            raise
    finally:
        os.close(handle)
