"""When the daily limit of subtitle downloads resets, and how the pages say it.

A match saves the moment itself, so that every page can work out how long it still takes. The clock time comes from
static/clock.js, because only the browser knows the reader's time zone: a server often runs on UTC.
"""

import json
import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass

from markupsafe import Markup

from .store import Store

LIMIT_REACHED = "The subtitle download limit has been reached."  # saved with a match and compared, so it stays
LIMIT_SHOWN = "The OpenSubtitles download limit was reached."
LIMIT_OVER = "The OpenSubtitles download limit has reset. You can press Match again now."
DAY_S = 24 * 3600  # OpenSubtitles counts downloads by the day
LONGEST_S = 26 * 3600  # so a later time is a mistake
_KNOWN = "limit_resets"
_UNITS = {"hour": 3600, "minute": 60, "second": 1}


@dataclass(frozen=True)
class Reset:
    at: float | None = None
    about: bool = False  # worked out from the service's words, such as "7 hours"
    latest: float | None = None  # when it surely has reset, if the moment itself isn't known

    def over(self, now: float) -> bool:
        at = self.latest if self.at is None else _whole_minute(self.at)
        return at is not None and now >= at


def _whole_minute(at: float) -> int:
    """Rounded up, so that nobody is told to try a moment too early."""
    return math.ceil(at / 60) * 60


def seconds_in(words: str | None) -> int | None:
    """The service's "16 hours and 45 minutes" in seconds, or None if that makes no sense."""
    found = sum(int(many) * _UNITS[unit] for many, unit in re.findall(r"(\d{1,6}) (hour|minute|second)", words or ""))
    return found if 0 < found <= LONGEST_S else None


def reset_of(group: Mapping, batch: Mapping | None) -> Reset:
    """What is known from a saved group and its match. Older versions saved only the service's words."""
    if group.get("resets_utc"):
        return Reset(group["resets_utc"], bool(group.get("resets_about")))
    ended = batch and batch["finished_at"]
    if not ended:
        return Reset()
    left = seconds_in(group.get("resets_at"))
    return Reset(ended + left, True) if left else Reset(latest=ended + DAY_S)


def span(seconds: float) -> str:
    hours, minutes = divmod(max(math.ceil(seconds / 60), 1), 60)
    return " and ".join(f"{many} {unit}{'' if many == 1 else 's'}" for many, unit in ((hours, "hour"), (minutes, "minute")) if many)


def moment(reset: Reset, now: float) -> Markup:
    """A reset that is still to come. The browser changes it to the reader's own clock time."""
    return Markup('<time datetime="{}"{}>in {}{}</time>').format(
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(_whole_minute(reset.at))), Markup(" data-about") if reset.about else "",
        "about " if reset.about else "", span(reset.at - now))


def when_again(reset: Reset, now: float) -> Markup:
    """When files can be matched again, for a limit that hasn't reset yet."""
    if reset.at is None:
        return Markup("It resets once a day, but OpenSubtitles didn’t say when. You can press Match again to try.")
    return Markup("You can match again {}.").format(moment(reset, now))


def message(reset: Reset, now: float) -> Markup:
    return Markup(LIMIT_OVER) if reset.over(now) else Markup("{} {}").format(LIMIT_SHOWN, when_again(reset, now))


def learn(store: Store, exact: float | None, words: str | None) -> Reset:
    """Kept until it has passed, because the service doesn't say it again to a match that is started too early."""
    now, saved = time.time(), json.loads(store.get_setting(_KNOWN) or "null")
    known = Reset(*saved) if saved and now < saved[0] <= now + LONGEST_S else Reset()
    left = seconds_in(words)
    found = (Reset(exact) if exact and exact > now else known if known.at and not known.about else
             Reset(now + left, True) if left else known if known.at else _from_results(store, now))
    store.set_setting(_KNOWN, json.dumps([found.at, found.about]) if found.at else "")
    return found


def _from_results(store: Store, now: float) -> Reset:
    """What the files on Review and Fix names still say. Older versions kept the moment nowhere else."""
    found = [reset_of(row.group, store.batch(row.batch_id)) for row in store.review_rows()
             if row.group.get("stopped") == LIMIT_REACHED]
    return max((reset for reset in found if reset.at and not reset.over(now)), key=lambda reset: reset.at, default=Reset())


def forget(store: Store) -> None:
    if store.get_setting(_KNOWN):
        store.set_setting(_KNOWN, "")
