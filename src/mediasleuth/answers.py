"""Ask a drive many small questions at once, without waiting for one that doesn't answer."""

import threading
import time
from collections.abc import Callable, Hashable, Mapping

_AT_ONCE = 8
_free = threading.BoundedSemaphore(24)  # a dead drive can keep a thread for minutes


def answers[K: Hashable, T](questions: Mapping[K, Callable[[], T]], wait: float,
                              failed: T) -> dict[K, T]:
    """What came back within `wait` seconds, with `failed` for a question that raised an error.
    A question that took longer isn't in it."""
    left, got, over = list(reversed(questions.items())), {}, threading.Event()

    def work() -> None:
        try:
            while not over.is_set():
                try:
                    key, ask = left.pop()
                except IndexError:
                    return
                try:
                    got[key] = ask()
                except Exception:
                    got[key] = failed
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
    return dict(got)
