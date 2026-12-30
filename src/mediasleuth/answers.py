"""Ask a drive many small questions at once, without waiting for one that doesn't answer."""

import threading
import time
from collections.abc import Callable, Hashable, Mapping, Sequence
from functools import partial

_AT_ONCE = 8
_AGAIN_S = 0.1  # for a drive that was waited for already
_KEEP_S = 600
_free = threading.BoundedSemaphore(24)  # a dead drive can keep a thread for minutes


class Once:
    """For one look at many files: asks a drive the same thing only once."""

    def __init__(self) -> None:
        self._got: dict = {}

    def __call__[T](self, ask: Callable[..., T], *about: Hashable) -> T:
        if (ask, about) not in self._got:
            self._got[ask, about] = ask(*about)
        return self._got[ask, about]


def answers[K: Hashable, T](questions: Mapping[K, Callable[[], T]], wait: float,
                              failed: T) -> dict[K, T]:
    """What came back within `wait` seconds, with `failed` for a question that raised an error.
    A question that took longer isn't in it."""
    got: dict[K, T] = {}

    def ask(key: K) -> None:
        try:
            got[key] = questions[key]()
        except Exception:
            got[key] = failed
    _ask_all([partial(ask, key) for key in questions], wait)
    return dict(got)


def _ask_all(questions: Sequence[Callable[[], None]], wait: float, finish: bool = False) -> None:
    """Returns when all are answered, or after `wait` seconds. With `finish`, the rest are still asked after that."""
    left, over = list(reversed(questions)), threading.Event()

    def work() -> None:
        try:
            while finish or not over.is_set():
                try:
                    ask = left.pop()
                except IndexError:
                    return
                ask()
        finally:
            _free.release()
    end = time.monotonic() + wait
    threads = [threading.Thread(target=work, daemon=True)
               for _ in range(min(_AT_ONCE, len(questions))) if _free.acquire(blocking=False)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0, end - time.monotonic()))
    over.set()


class Remembered:
    """`answers` for a page that is opened again and again. A slow drive is waited for once: after that the page shows
    what the drive said last, while it is asked again."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._forget(None)

    def _forget(self, about: object) -> None:
        self._about, self._since = about, time.monotonic()
        self._known: dict = {}
        self._waited: set = set()  # asked before, so not waited for again
        self._asking: set = set()

    def answers[K: Hashable, T](self, about: object, questions: Mapping[K, Callable[[], T]], wait: float,
                                failed: T) -> dict[K, T]:
        """When `about` changes, everything remembered is forgotten."""
        with self._lock:
            if about != self._about or time.monotonic() - self._since > _KEEP_S:
                self._forget(about)
            known, asking = self._known, self._asking
            new = questions.keys() - self._waited
            self._waited |= new
            todo = [key for key in questions if key not in asking]

        def ask(key: K) -> None:
            with self._lock:
                if key in asking:
                    return
                asking.add(key)
            try:
                found = questions[key]()
            except Exception:
                found = failed
            with self._lock:
                known[key] = found
                asking.discard(key)
        _ask_all([partial(ask, key) for key in todo], wait if new else _AGAIN_S, finish=True)
        with self._lock:
            return {key: known[key] for key in questions if key in known}
