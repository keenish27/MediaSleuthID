"""What Home says about names that were checked on Fix names and still wait for the user.

The counts are saved, so that Home never has to read the show's folder, which can be on a slow or missing drive.
"""

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from .fixes import Change
from .library import ShowFolder
from .models import FixSet
from .store import Store

_SETTING = "names_waiting"


@dataclass(frozen=True)
class NamesWaiting:
    root: str
    show: str
    wrong: int
    unsure: int
    approval: int  # the last one before the match, so a later one means that the user has acted


def remember(show: ShowFolder, found: Sequence[Change], store: Store) -> None:
    """After a match."""
    last = max((one.approval for one in store.fix_sets()), default=0)
    now, known = _counted(show, found, last), names_waiting(store)
    if now or known and known.root == str(show.root):  # a show with nothing to fix doesn't end another's reminder
        _save(now, store)


def seen(show: ShowFolder, found: Sequence[Change], store: Store) -> None:
    """The user has the list open. Unsure files they leave alone after that aren't mentioned again."""
    if (known := names_waiting(store)) and known.root == str(show.root):
        now = _counted(show, found, known.approval)
        _save(now if now and now.wrong else None, store)


def forget(store: Store) -> None:
    _save(None, store)


def names_waiting(store: Store, sets: Sequence[FixSet] | None = None) -> NamesWaiting | None:
    if not (saved := store.get_setting(_SETTING)):
        return None
    known = NamesWaiting(**json.loads(saved))
    if any(one.status == "done" and str(one.root) == known.root and one.approval > known.approval
           for one in (store.fix_sets() if sets is None else sets)):
        forget(store)  # for good, or undoing the rename would bring it back
        return None
    return known


def _counted(show: ShowFolder, found: Sequence[Change], approval: int) -> NamesWaiting | None:
    kinds = Counter(change.kind for change in found)
    if not kinds["wrong"] and not kinds["unsure"]:
        return None
    return NamesWaiting(str(show.root), show.name, kinds["wrong"], kinds["unsure"], approval)


def _save(waiting: NamesWaiting | None, store: Store) -> None:
    store.set_setting(_SETTING, json.dumps(asdict(waiting)) if waiting else "")
