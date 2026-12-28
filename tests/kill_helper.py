"""Runs in its own process, and kills itself partway through a move or an undo."""

import errno
import os
import signal
import sys
import threading
import time
from pathlib import Path

from mediasleuth import mover
from mediasleuth.moves import Moves
from mediasleuth.store import Store

root, action, drives, die_at = Path(sys.argv[1]), *sys.argv[2:]
count = 0


def die():
    os.kill(os.getpid(), signal.SIGKILL)
    time.sleep(60)  # the signal can take a moment, and nothing more may happen meanwhile


if drives == "other":
    real = os.replace

    def replace(a, b):
        if Path(a).is_relative_to(root / "Input") != Path(b).is_relative_to(root / "Input"):
            raise OSError(errno.EXDEV, "other drive")
        real(a, b)
    mover.os.replace = replace
    mover._same_drive = lambda a, b: Path(a).is_relative_to(root / "Input") == Path(b).is_relative_to(
        root / "Input")

if die_at == "half":
    def half(source, part):
        part.write_bytes(source.read_bytes()[:1000])
        die()
    mover._copy = half


def move(*args, **options):
    args = list(args)
    step = args[5]

    def stepping(name):
        step(name)
        if name == die_at:
            die()
    args[5] = stepping
    mover.move(*args, **options)
    if die_at == "end":
        die()


store = Store(root / "app.db")
if action in ("fix", "unfix"):
    from mediasleuth.renamer import Renamer
    number, count = int(drives), 0

    def rename(*args):
        global count
        count += 1
        if count == number and die_at == "reserved":  # the name is taken, and nothing has it yet
            mover.os.replace = lambda a, b: die()
        mover.rename(*args)
        if count == number:
            die()
    fixes = Renamer(store, root, threading.Lock(), rename=rename)
    if action == "fix":
        fixes.start()
    else:
        fixes.undo([one.id for one in store.fix_sets("done")])
    fixes.wait()
    sys.exit("it was never killed")
moves = Moves(store, root, threading.Lock(), move=move)
if action == "move":
    moves.start()
else:
    moves.undo([m.id for m in store.moves("moved")])
moves.wait()
