"""How many subtitle downloads are left, and when the limit resets.

With a login, OpenSubtitles can be asked. A key alone only learns it from the reply to a download, so the last
number is saved and shown with its age.
"""

import json
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from threading import Lock, Thread

from markupsafe import Markup

from .keys import Keys
from .limit import DAY_S, Reset, forget as forget_reset, moment, seconds_in, span
from .models import SubtitleSource
from .store import Store
from .tmdb import ServiceError

_SETTING = "downloads_left"
CHECK_AGAIN_S = 3600
FEW = 5  # when the day's total isn't known


@dataclass(frozen=True)
class _Known:
    left: int
    total: int | None
    at: float
    resets: float | None
    about: bool  # the reset is worked out from the service's words
    login: bool  # the limit differs with and without one

    def over(self, now: float) -> bool:
        return now >= (self.at + DAY_S if self.resets is None else self.resets)


@dataclass(frozen=True)
class Note:
    text: str
    low: bool = False
    can_check: bool = False


class Allowance:
    def __init__(self, store: Store, keys: Keys, sign_in: Callable[[], SubtitleSource]):
        self._store, self._keys, self._sign_in = store, keys, sign_in
        self._asking = Lock()
        self._asked = float("-inf")
        self._problem = ""  # why the last check that the user asked for failed

    @property
    def asking(self) -> bool:
        return self._asking.locked()

    def _login(self) -> bool:
        return bool(self._keys.get("os_user"))

    def _known(self) -> _Known | None:
        saved = self._store.get_setting(_SETTING)
        known = _Known(**json.loads(saved)) if saved else None
        return known if known and known.login == self._login() else None

    def learn(self, left: int, total: int | None, resets: float | None, words: str | None) -> None:
        """What a reply said. A reply without a reset leaves the one that is known."""
        now, before = time.time(), self._known()
        if before and before.over(now):
            before = None
        about = not resets
        if not resets and before and before.resets:
            resets, about = before.resets, before.about
        elif not resets and (wait := seconds_in(words)):
            resets = now + wait
        self._store.set_setting(_SETTING, json.dumps(asdict(_Known(
            max(left, 0), total or (before.total if before else None), now, resets, about and bool(resets), self._login()))))
        self._problem = ""

    def forget(self) -> None:
        """For another key or login, which has a limit of its own."""
        self._store.set_setting(_SETTING, "")
        forget_reset(self._store)
        self._asked, self._problem = float("-inf"), ""

    def check(self) -> None:
        """Ask now, because the user wants to know."""
        if self._asking.acquire(blocking=False):
            self._problem = self._ask()

    def check_soon(self) -> None:
        """Ask in the background if the number is old, at most once an hour. Only a login can ask."""
        known, now = self._known(), time.time()
        fresh = known and not known.over(now) and now - known.at < CHECK_AGAIN_S
        if (self._login() and not fresh and time.monotonic() - self._asked >= CHECK_AGAIN_S
                and self._asking.acquire(blocking=False)):  # here, so that the page knows that it is asking
            Thread(target=self._ask, daemon=True).start()

    def _ask(self) -> str:
        self._asked = time.monotonic()
        try:
            self._sign_in()  # which tells `learn`
            return ""
        except ServiceError as error:
            return str(error)
        finally:
            self._asking.release()

    def note(self) -> Note | None:
        """For Home and Settings. None without a key."""
        if not self._keys.get("os_key"):
            return None
        login, known, now = self._login(), self._known(), time.time()
        if not known:
            text, low = ("OpenSubtitles downloads left: not checked yet." if login else
                         "You’ll see how many OpenSubtitles downloads are left after the first one."), False
        elif known.over(now):
            text, low = "Your OpenSubtitles downloads have reset.", False
            if known.total:
                text += f" You should have about {known.total}."
        else:
            text, low = _left(known, now)
        if self._problem:
            text = Markup("{} {}").format(text, self._problem)
        return Note(text, low, login)


def _left(known: _Known, now: float) -> tuple[str, bool]:
    low = known.left <= (known.total / 5 if known.total else FEW)
    age = now - known.at
    if known.left:
        of = f" of {known.total}" if known.total else ""
        word = "download" if (known.total or known.left) == 1 else "downloads"
        today = " today" if known.login and age < CHECK_AGAIN_S else ""
        text = (f"{'Only ' if low else ''}{known.left}{of} OpenSubtitles {word} left{today}, "
                f"{'checked' if known.login else 'as of'} {_ago(age)}.")
    else:
        text = "No OpenSubtitles downloads left today."
    if known.resets is None:
        return text, low
    return Markup("{} Resets {}.").format(text, moment(Reset(known.resets, known.about), now)), low


def _ago(seconds: float) -> str:
    hours = math.floor(seconds / 3600)
    return f"{span(hours * 3600 if hours else max(seconds, 1))} ago"
