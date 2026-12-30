"""The History page: what happened, undoing moves and new names, and files that were replaced."""

from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .answers import Once, Remembered
from .choosing import picture_since
from .home import contents, files, renamed
from .home import when as _when
from .lengths import Lengths
from .library import subtitle_ending
from .models import FixSet, Move, NameFix
from .moves import GONE, Moves, may_be_kept
from .naming import name_key
from .pictures import Pictures, on_its_own
from .renamer import Renamer
from .review import size_text
from .store import OPEN_FIXES, OPEN_MOVES, Store

BUSY = "The app is still working on something else, so nothing was done. Try again when it has finished."
STILL_WAITING = "Some moves are still waiting. Finish or cancel them on the Moves page first."
NAMES_WAITING = "Some names are still being fixed. Finish that on the Fix names page first."
_REPLACED = "The file it had replaced "
Ids = Annotated[list[int] | None, Form()]


PAGE, SHOWN, LONG = 20, 50, 10  # groups on a page, files shown of a large group, and files before Close is at the end too
WAIT = 0.7  # seconds for the drives to answer before the page opens without them
NOT_MOVED = {"waiting": "Waiting to move", "copied": "Copied, not finished", "look": "Needs a look",
             "failed": "Not moved", "cancelled": "Canceled, not moved", "undoing": "Undo not finished"}
_BECAME = {"moved": "done", "undone": "undone", "failed": "not moved", "cancelled": "canceled"}
_SETS_BECAME = {"done": "done", "dropped": "no longer tracked"}


@dataclass
class Group:
    """What was approved together: moves, or names in a show's folder."""
    key: str
    at: float
    moves: list[Move] = field(default_factory=list)
    sets: list[FixSet] = field(default_factory=list)
    went_back: Collection[int] = ()
    rows: list[dict] = field(default_factory=list)  # only for a group that is shown open
    more: int = 0  # files that aren't in `rows`
    whole: Group | None = None  # what this is a part of, if only some of its files were looked for
    stuck: str = ""  # why none of the files can go back, if it is the same for all

    @property
    def when(self) -> str:
        return _when(self.at)

    @property
    def what(self) -> str:
        return contents(self.moves) if self.moves else renamed(self.sets)

    @property
    def undo(self) -> tuple[list[int], int, int]:
        """What one button undoes: the moves or sets, how many files that is, and out of how many.
        Files known to be stuck are left out."""
        stuck = {row["set"] if "set" in row else row["move"].id for row in self.rows if row["why"]}
        able = [(move.id, 1) for move in self.moves if move.status == "moved"] or [
            (one.id, _videos(one)) for one in self.sets if one.status == "done"]
        ids = [(id, many) for id, many in able if id not in stuck]
        return [id for id, _ in ids], sum(many for _, many in ids), sum(many for _, many in able)

    @property
    def unfinished(self) -> bool:
        return any(move.status in OPEN_MOVES for move in self.moves) or any(one.status in OPEN_FIXES for one in self.sets)

    @property
    def total(self) -> int:
        return len(self.moves) or sum(map(_videos, self.sets))

    @property
    def title(self) -> str:
        """"Moved 10 files, 2 undone"."""
        if self.whole:
            return self.whole.title + (f", {self.total} found" if self.total < self.whole.total else "")
        counts = Counter(_BECAME.get(move.status, "not finished") for move in self.moves)
        for one in self.sets:
            counts[_set_became(one, self.went_back)] += _videos(one)
        undone = counts.pop("undone", 0)
        good = counts.pop("done", 0) + undone
        others = [f"{n} {became}" for became, n in sorted(counts.items())]
        if not good:
            first, *rest = sorted(counts.items())
            return ", ".join([f"{files(first[1])} {first[0]}", *(f"{n} {became}" for became, n in rest)])
        back = [] if not undone else ["all undone" if undone == good and good > 1 else
                                      "undone" if undone == good else f"{undone} undone"]
        return ", ".join([f"{'Moved' if self.moves else 'Renamed'} {files(good)}", *back, *others])


def _videos(one: FixSet) -> int:
    return sum(file.video for file in one.files)


def _set_became(one: FixSet, went_back: Collection[int]) -> str:
    if one.status in OPEN_FIXES:
        return "not finished"
    return _SETS_BECAME.get(one.status, "undone" if one.id in went_back else "not renamed")


def _groups(moves: Sequence[Move], sets: Sequence[FixSet], events: Sequence[dict]) -> list[Group]:
    """Newest first. Cleared history stays out."""
    known_moves = {event["move_id"] for event in events}
    known_sets = {event["fix_id"] for event in events}
    went_back = {event["fix_id"] for event in events if event["action"] == "undone"}
    groups: dict[str, Group] = {}
    for move in moves:
        if move.id in known_moves or move.status in OPEN_MOVES:
            key = f"m{move.approval}"
            groups.setdefault(key, Group(key, move.at)).moves.append(move)
    for one in sets:
        if one.id in known_sets or one.status in OPEN_FIXES:
            key = f"n{one.approval}"
            groups.setdefault(key, Group(key, one.at, went_back=went_back)).sets.append(one)
    return sorted(groups.values(), key=lambda group: group.at, reverse=True)


def _found(groups: Sequence[Group], q: str) -> list[Group]:
    """Only the files whose old or new name has every word of `q`."""
    wanted = q.casefold().split()

    def fits(*paths: Path) -> bool:
        names = " ".join(path.name for path in paths).casefold()
        return all(word in names for word in wanted)
    found = [Group(group.key, group.at, [move for move in group.moves if fits(move.source, move.destination)],
                   [one for one in group.sets if any(fits(file.old, file.new) for file in one.files)],
                   group.went_back, whole=group)
             for group in groups]
    return [group for group in found if group.total]


def _beyond(detail: str, old: Path, new: Path) -> str:
    """What a step says besides the two paths, which stand above the steps. A different path stays."""
    for known in (f"From {old} to {new}", f"From {new} back to {old}", f"To {new}"):
        rest = detail.removeprefix(known)
        if rest != detail and (not rest or rest.startswith((". ", ", "))):
            return rest[2:3].upper() + rest[3:]
    return detail


def _move_row(move: Move, steps: list[dict], again: bool) -> dict:
    notes = []
    if move.status == "undone":
        notes.append("Undone, then approved again later" if again else "Undone, back in Input")
        notes += [_REPLACED + e["detail"].rpartition(_REPLACED)[2] for e in steps
                  if move.replace and e["action"] == "undone" and _REPLACED in e["detail"]]
    elif move.status != "moved":
        notes.append(NOT_MOVED.get(move.status, "Not finished"))
        notes += [move.reason] if move.reason else []
    elif move.replace:
        notes.append("Replaced an older file")
    if not any(e["action"] == "approved" for e in steps):  # saved without its move before 23 Dec 2026
        steps = [{"at": move.at, "action": "approved", "detail": f"To {move.destination}"}, *steps]
    return {"key": f"move-{move.id}", "move": move, "old": move.source, "new": move.destination, "notes": notes,
            "steps": steps, "undo": [move.id] if move.status == "moved" else [], "button": "Undo", "linked": 0,
            "open": "/moves" if move.status in OPEN_MOVES else "", "why": ""}


def _name_rows(one: FixSet, steps: Sequence[dict], went_back: Collection[int]) -> list[dict]:
    videos, rows = [file for file in one.files if file.video], []
    became = _set_became(one, went_back)
    for file in videos:
        subtitles = [other for other in one.files if not other.video and other.old.parent == file.old.parent
                     and subtitle_ending(file.old, other.old.name)]
        notes = []
        if became == "undone":
            notes.append("Undone, old name is back")
        elif became != "done":
            notes += [became.capitalize(), *([one.reason] if one.reason else [])]
        elif len(videos) > 1:
            notes.append(f"{'Swapped names' if len(videos) == 2 else 'Names changed together'}, undone together")
        if subtitles and became == "done":
            notes.append(f"{files(len(subtitles), 'subtitle file')} renamed too")
        rows.append({"key": f"name-{file.id}", "file": file, "old": file.old, "new": file.new, "notes": notes,
                     "steps": [step for step in steps if step["file"] == file.old.name], "subtitles": subtitles,
                     "undo": [one.id] if became == "done" and not rows else [], "why": "", "set": one.id,
                     "button": {1: "Undo", 2: "Undo both"}.get(len(videos), f"Undo these {len(videos)}"),
                     "linked": len(videos) if len(videos) > 1 else 0,
                     "open": "/fix" if became == "not finished" and not rows else ""})
    return rows


def add_history_pages(app: FastAPI, page: Callable, store: Store, moves: Moves,
                      fixes: Renamer, pictures: Pictures, lengths: Lengths) -> None:

    remembered = Remembered()

    def outcome(undone: Sequence[int], names: Sequence[int]) -> tuple[str, str]:
        if moves.running or fixes.running:
            return "", ""
        back_in = [move.status == "undone" for move in store.moves() if move.id in undone]
        videos = [one.status not in ("done", *OPEN_FIXES) for one in store.fix_sets() if one.id in names
                  for file in one.files if file.video]
        good, bad = back_in.count(True), back_in.count(False) + videos.count(False)
        said = f"{good} {'file is' if good == 1 else 'files are'} back in Input." if good else ""
        if back := videos.count(True):
            said = ("1 file has its old name back." if back == 1
                    else f"{back} files have their old names back.")
        return said, f"{files(bad)} couldn’t be undone." if bad else ""

    def history_page(request: Request, error: str = "", status: int = 200, undone: Sequence[int] = (),
                     names: Sequence[int] = (), number: int = 0, open: str = "", every: bool = False, q: str = ""):
        events, all_moves, sets = store.history(), store.moves(), store.fix_sets()
        done = [one for one in sets if one.status == "done"]
        others = [e for e in events if e["move_id"] is None and e["fix_id"] is None
                  and e["action"] != "approved"]
        latest = {e["file"]: e for e in reversed(others)}  # the list has the newest first
        problems = {name: e["detail"] for name, e in latest.items() if e["action"] == "failed"}
        groups, q = _groups(all_moves, sets, events), q.strip()
        if not open:  # after an undo, the files it was about
            open = next((group.key for group in groups if any(move.id in undone for move in group.moves)
                         or any(one.id in names for one in group.sets)), "")
        found = _found(groups, q) if q else groups
        place = next((n for n, group in enumerate(found) if group.key == open), None)
        pages = max(1, -(-len(found) // PAGE))
        number = min(pages, max(1, number or (place or 0) // PAGE + 1))
        shown = found[(number - 1) * PAGE:number * PAGE]
        room = sum(group.total for group in shown) if every else SHOWN
        for group in sorted(shown, key=lambda group: group.key != open):  # the one asked for gets its files first
            if q or group.key == open:
                _fill(group, events, all_moves, room)
                room = max(0, room - len(group.rows))
        slow, old = look(shown, all_moves, done)
        worked, failed = outcome(undone, names)
        show = next((one for one in sets if one.id in names), None)
        fixing = show and str(show.root) == store.get_setting("names_dir")
        then = ("Back to " + (show.show if fixing else "Fix names"), "/fix") if show else ("Review them", "/review")

        def link(**changed) -> str:
            query = {"page": number, "q": q} | changed
            return "/history?" + urlencode({name: value for name, value in query.items() if value})
        return page(request, "history.html", status, groups=shown, long=LONG, any=bool(groups), fixes=fixes, q=q, link=link,
                    number=number, pages=pages, count_found=sum(group.total for group in found) if q else 0,
                    others=[e | {"when": _when(e["at"])} for e in others], problems=problems, **old,
                    slow=slow, error=error, moves=moves, size_text=size_text, worked=worked, failed=failed, then=then, gone=GONE,
                    when=_when, pictured=lambda file: isinstance(file, NameFix) or file.status in ("moved", "undone")
                    or pictures.has(file.source, file.size, file.mtime_ns))

    def _fill(group: Group, events: Sequence[dict], all_moves: Sequence[Move], room: int) -> None:
        ids, field = (({move.id for move in group.moves}, "move_id") if group.moves
                      else ({one.id for one in group.sets}, "fix_id"))
        steps: dict[int, list[dict]] = {}
        for event in reversed(events):
            if event[field] in ids:
                steps.setdefault(event[field], []).append(event)
        if group.moves:
            newest = {(move.source, move.size): move.id for move in all_moves}
            group.rows = [_move_row(move, steps.get(move.id, []), newest[move.source, move.size] != move.id)
                          for move in group.moves[:room]]
        else:
            for one in sorted(group.sets, key=_videos, reverse=True):  # linked files first
                if len(group.rows) < room:
                    group.rows += _name_rows(one, steps.get(one.id, []), group.went_back)
        for row in group.rows:
            row["steps"] = [step | {"detail": _beyond(step["detail"], row["old"], row["new"])}
                            for step in row["steps"]]
        group.more = group.total - len(group.rows)

    def look(groups: Sequence[Group], all_moves: Sequence[Move],
             done: Sequence[FixSet]) -> tuple[list[Path], dict[str, list[Move]]]:
        """Find out what can go back. Returns the folders that are slow to answer, and the moves whose
        replaced file is still kept, is missing, or is on a drive that is away."""
        rows = [row for group in groups for row in group.rows if row["undo"]]
        fixed = {name_key(file.old) for one in done for file in one.files}
        by_id = {one.id: one for one in done}
        maybe = [move for move in all_moves if may_be_kept(move)]
        once = Once()
        questions = {row["key"]: partial(moves.why_not, row["move"], once) if "move" in row
                     else partial(fixes.why_not, by_id[row["set"]], done, once) for row in rows}
        state = [(move.id, move.status, move.old_file) for move in all_moves], list(by_id), store.get_setting("finished_dir")
        got = remembered.answers(state, questions | {move.id: partial(moves.old_file, move) for move in maybe}, WAIT, None)
        slow = []
        for row in rows:
            if row["key"] not in got:
                slow.append(Path(store.get_setting("finished_dir") or row["new"].parent) if "move" in row
                            else by_id[row["set"]].root)
            row["why"] = got.get(row["key"], "")
            if row["why"] is None:
                row["why"] = "The app can’t check this file"
            if row["why"] == GONE and name_key(row["new"]) in fixed:
                row["why"] = "You gave it a new name later. Undo that first"
        slow += [move.replace.keep_at.parent.parent for move in maybe if move.id not in got]
        for row in rows:
            if "move" in row and row["move"].replace and got.get(row["move"].id) != "kept":
                row["nothing_back"] = bool(row["move"].old_file) or got.get(row["move"].id) == "gone"
        for group in groups:  # linked files share a reason
            why = {row["set"]: row["why"] for row in group.rows if "set" in row and row["why"]}
            for row in group.rows:
                row["why"] = why.get(row.get("set"), row["why"])
            reasons = {row["why"] for row in group.rows if row["undo"] or row.get("set") in why}
            if len(group.rows) > 1 and len(reasons) == 1 and "" not in reasons and not group.more:
                group.stuck = reasons.pop()
        unexplained = [move for move in maybe if move.status == "moved" and not move.old_file]
        return list(dict.fromkeys(slow)), {
            "kept": [move for move in maybe if got.get(move.id) == "kept"],
            "missing": [move for move in unexplained if got.get(move.id) == "gone"],
            "away": [move for move in unexplained if move.id in got and got[move.id] in ("away", None)]}

    def after(request: Request, started: bool, asked: str = "", ids: Sequence[int] = (), at: str = ""):
        query = f"?{asked}={','.join(map(str, ids))}" if ids else ""
        return RedirectResponse(f"/history{query}{at}", 303) if started else history_page(request, BUSY, 409)

    def numbers(text: str) -> list[int]:
        return [int(id) for id in text.split(",") if id.isdigit()]

    def confirm(request: Request, what: str, status: int = 200):
        waiting = unfinished() if what == "clear" else ""
        return page(request, "confirm.html", status, what=what, error=waiting)

    def unfinished() -> str:
        """Why history can't be cleared yet."""
        return STILL_WAITING if store.moves(*OPEN_MOVES) else (
            NAMES_WAITING if store.fix_sets(*OPEN_FIXES) else "")

    @app.get("/history")
    def show_history(request: Request, undone: str = "", names: str = "", page: int = 0, open: str = "",
                     all: int = 0, q: str = ""):
        return history_page(request, undone=numbers(undone), names=numbers(names), number=page, open=open,
                            every=bool(all), q=q)

    @app.get("/history/{move}/picture.jpg")
    @on_its_own
    def moved_picture(move: int):
        """A moved file's picture is saved under the place it came from."""
        if not (found := store.move(move)):
            raise HTTPException(404, "There is no such picture.")
        return picture_since(pictures, lengths, (found.source, found.size, found.mtime_ns),
                             [(found.destination, found.placed_ns), (found.source, found.mtime_ns)])

    @app.get("/history/names/{file}/picture.jpg")
    @on_its_own
    def renamed_picture(file: int):
        found = next((one for fix in store.fix_sets() for one in fix.files if one.id == file), None)
        if not found:
            raise HTTPException(404, "There is no such picture.")
        return picture_since(pictures, lengths, (found.old, found.size, found.mtime_ns), [(found.place, found.mtime_ns)])

    @app.post("/history/undo")
    def undo(request: Request, move: Ids = None):
        return after(request, moves.undo(move or []), "undone", move or [])

    @app.post("/history/undo-names")
    def undo_names(request: Request, set: Ids = None):
        return after(request, fixes.undo(set or []), "names", set or [])

    @app.post("/history/send-to-input")
    def send_to_input(request: Request, move: Annotated[int, Form()]):
        return after(request, moves.send_to_input(move), at="#replaced")

    @app.post("/history/delete-replaced")
    def delete_replaced(request: Request, move: Ids = None):
        return after(request, moves.delete_kept(move or []), at="#replaced")

    @app.post("/history/missing-seen")
    def missing_seen(move: Ids = None):
        moves.seen_missing(move or [])
        return RedirectResponse("/history", 303)

    @app.get("/history/clear")
    def ask_clear(request: Request):
        return confirm(request, "clear")

    @app.post("/history/clear")
    def clear(request: Request):
        if unfinished():
            return confirm(request, "clear", 409)
        store.clear_history()
        pictures.clear()
        return RedirectResponse("/history", 303)

    @app.get("/logs")
    def show_logs(request: Request):
        return page(request, "logs.html",
                    logs=[batch | {"when": _when(batch["started_at"])} for batch in store.batches()])

    @app.get("/logs/clear")
    def ask_clear_logs(request: Request):
        return confirm(request, "logs")

    @app.post("/logs/clear")
    def clear_logs(request: Request):
        store.clear_logs()
        return RedirectResponse("/logs", 303)
