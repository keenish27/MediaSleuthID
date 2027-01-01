"""The Fix names pages: names of files in a show's folder that the user already has."""

import re
import sqlite3
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData

from . import choosing, mover
from .choosing import find_row, save_show, show_choices, stale_or_none
from .fixes import Change, NameFor, Planned, digest, holders, links, one_episode, plan, share_a_box, show_changes, swaps, temp_path
from .library import NotAShow, ShowFolder, guess_show, read_show, subtitle_ending, without_year
from .limit import LIMIT_REACHED, message, reset_of
from .models import FixSet, NameFix, Pick, ReviewRow, Show
from .mover import MovesPaused
from .names_waiting import forget as forget_waiting, names_waiting, seen
from .name_difference import difference
from .naming import TEMP, CannotName, library_path, name_key
from .own_names import Names, OwnNames
from .renamer import AWAY, NO_NOTES, Renamer
from .pictures import Pictures, on_its_own
from .review import Item, pick_of, same_answers
from .opensubs import explained
from .runner import A_MOVIE, Group, Runner, library_group
from .scan import InputUnavailable
from .store import OPEN_FIXES, OPEN_MOVES, AlreadyMoving, Store
from .tmdb import ServiceError, Tmdb


async def _read_form(request: Request) -> FormData:
    return await request.form()

# reading the form must wait for the browser, but the handlers below are plain functions, so that
# the server runs them on the side and a slow network drive can't hold up its other pages
Sent = Annotated[FormData, Depends(_read_form)]


@dataclass(frozen=True)
class Reading:
    show: ShowFolder
    found: list[Change]
    left_alone: list[Path]

    @property
    def unmatched(self) -> int:
        return len(self.show.videos) - len(self.found)

    def items(self, ids: Collection[int]) -> list[Item]:
        return [change.item for change in self.found if change.item.id in ids]

    def of(self, kind: str) -> list[Change]:
        return [change for change in self.found if change.kind == kind]


def count_text(videos: int, subtitles: int = 0) -> str:
    text = f"{videos} file{'' if videos == 1 else 's'}"
    return text + (f" and {subtitles} subtitle file{'' if subtitles == 1 else 's'}" if subtitles else "")


def name_parts(name: str) -> tuple[str, str, str]:
    """A file's name around what matters: ("Show - ", "S01E02 - Title", ".mkv")."""
    found = re.fullmatch(r"(.*?)(S\d+E\d+.*?)(\.[^.]+)?", name, re.IGNORECASE)
    if found:
        return found[1], found[2], found[3] or ""
    stem, dot, ending = name.rpartition(".")
    return ("", stem, dot + ending) if stem else ("", name, "")


def _differ(old: Path, new: Path):
    return difference(old.name, new.name, name_parts, moves=old.parent != new.parent)


def in_new_words(problem: str) -> str:
    """The same reason, in the words the pages use for a check box."""
    return problem.replace("Another ticked file", "Another included file").replace("Tick it", "Include it")


def _sizes(sets: Sequence[FixSet]) -> str:
    files = [file for one in sets for file in one.files]
    videos = sum(file.video for file in files)
    return count_text(videos, len(files) - videos)


def add_fix_pages(app: FastAPI, page: Callable, store: Store, data_dir: Path,
                  make_tmdb: Callable[[], Tmdb], runner: Runner, fixes: Renamer,
                  missing_keys: Callable[[], list[str]], pictures: Pictures,
                  may_open: Callable[[Path], bool], names: Callable[[], Names]) -> None:

    def root() -> Path | None:
        folder = store.get_setting("names_dir")
        return Path(folder) if folder else None

    def name_for(show: ShowFolder) -> NameFor:
        known: dict[int, Show] = {}

        def named(row: ReviewRow, pick: Pick) -> str | None:
            own, id = names(), row.group["tmdb_id"]
            if not isinstance(own, OwnNames) or not pick.episodes:
                return None
            if id not in known:
                year = re.search(r"\((\d{4})\)\s*$", show.name)
                known[id] = make_tmdb().saved_show(id) or Show(id, without_year(show.name), year and year[1])
            return own.tv_path(known[id], pick, row.file.path.suffix).name
        return named

    def read() -> Reading:
        """Raises InputUnavailable or NotAShow."""
        folder = root()
        if folder is None:
            raise InputUnavailable("not chosen")
        show = read_show(folder)
        busy = store.open_names()
        return Reading(show, show_changes(show, store, name_for(show)),
                       [path for path in show.left_alone if name_key(path) not in busy])

    def fix_page(request: Request, open_id: int | None = None, error: str = "", status: int = 200,
                 busy: int = 0, renamed: int = 0, reopened: int = 0, at: str = ""):
        """`renamed` shows the result of the last approval, once."""
        sets = store.fix_sets()
        names_waiting(store, sets)  # a rename that is done ends the reminder on Home
        latest = max((one.approval for one in sets), default=0)
        by_status = {status: [one for one in sets if one.status == status] for status in OPEN_FIXES}
        unfinished = [one for one in sets if one.status in OPEN_FIXES]
        done = [one for one in sets if one.approval == latest and one.status == "done"]
        refused = [one for one in sets if one.approval == latest and one.status == "back" and one.reason]
        batch = store.batch(store.latest_batch_id() or 0)
        of_names = runner.names_in
        folder = root()
        beside = f"&path={quote(str(folder.parent))}" if folder and may_open(folder.parent) else ""
        values = {"folder": folder, "others": f"/browse?use=names{beside}", "error": error, "reopened": reopened,
                  "busy": busy and not fixes.running, "fixes": fixes,
                  "unfinished": unfinished, "waiting": by_status["waiting"],
                  "interrupted": by_status["working"], "half": by_status["half"], "refused": refused,
                  "done": done, "temp": TEMP, "sizes": _sizes, "batch": batch, "place": _place,
                  "own": isinstance(names(), OwnNames), "of_names": of_names, "matching": of_names.name if of_names else "the files in Input",
                  "progress": _progress(sets, latest), "missing_keys": missing_keys(), "same": {}}
        values |= {"parts": name_parts, "differ": _differ, "reason": lambda item: choosing.reason(store, item),
                   "renamed": sorted((file for one in done for file in one.files if file.video),
                                     key=lambda file: name_key(file.new)) if renamed else [],
                   "pictured": lambda file: file.place is not None or pictures.has(file.old, file.size, file.mtime_ns)}
        if values["folder"] is None or unfinished or fixes.running or values["renamed"]:
            return page(request, "fix.html", status, **values)
        try:
            reading = read()
        except InputUnavailable:
            return page(request, "fix.html", status, away=f"{AWAY}.", **values)
        except NotAShow as problem:
            return page(request, "fix.html", status, away=str(problem), **values)
        group = library_group(reading.show, store, make_tmdb())
        if group.problem == A_MOVIE:
            return page(request, "fix.html", status, movie=True, **values)
        for item in reading.items({open_id}):
            opened = choosing.open_item(store, make_tmdb(), item, {}, reading.found) | {"error": error, "at": at}
            return page(request, "one.html", status, item=item, opened=opened, movies=False, nothing_new=False,
                        away=False, reason=choosing.reason(store, item), sources=choosing.sources(store, item), prefix="/fix", back="Fix names",
                        folder_page="")
        if not (runner.names_in and batch and batch["status"] == "running"):
            seen(reading.show, reading.found, store)
        values["same"] = same_answers([change.item for change in reading.found])
        linked = sorted(links(reading.found), key=len, reverse=True)
        return page(request, "fix.html", status, reading=reading, group=group,
                    linked=[(one, share_a_box(one), {} if swaps(one) else holders(one)) for one in linked],
                    one_episode=one_episode, swaps=swaps,
                    protected=mover.may_be_protected(reading.show.root, data_dir), limit=limit_notice(reading),
                    inside=lambda path: path.relative_to(reading.show.root),
                    leftovers=[path for path in reading.left_alone if path.name.endswith(TEMP)], **values)

    def limit_notice(reading: Reading) -> str:
        latest = store.latest_batch_id() or 0
        for saved in store.results(latest):
            group = saved["group"]
            if group.get("names_in") == str(reading.show.root) and group["stopped"]:
                if group["stopped"] != LIMIT_REACHED:
                    return explained(group["stopped"])
                return message(reset_of(group, store.batch(latest)), time.time())
        return ""

    def after(done: bool, renamed: bool = False) -> RedirectResponse:
        return RedirectResponse(("/fix?renamed=1" if renamed else "/fix") if done or fixes.running
                                else "/fix?busy=1", 303)

    def away(request: Request, problem: Exception):
        return fix_page(request, status=409, error=str(problem) if isinstance(problem, NotAShow) else "")

    @app.get("/fix")
    def show_fix(request: Request, open: int | None = None, busy: int = 0, renamed: int = 0, reopened: int = 0):
        return fix_page(request, open, busy=busy, renamed=renamed, reopened=reopened)

    @app.post("/fix/match")
    def match(request: Request, form: Sent):
        try:
            reading, _, _ = with_ticks(form)
        except (InputUnavailable, NotAShow) as problem:
            return away(request, problem)
        if reading.found and not reading.unmatched and all(c.item.row.pick for c in reading.found):
            return fix_page(request, error="You chose every episode here yourself, so there is nothing "
                                           "left to match.", status=409)
        group = library_group(reading.show, store, make_tmdb())
        if not group.ready:
            return RedirectResponse("/fix" if group.problem == A_MOVIE else "/fix/show", 303)
        batch = runner.start(names_in=reading.show.root)
        if batch and runner.names_in != reading.show.root:  # another one was running already
            return fix_page(request, status=409, error="The app hasn’t started on this show, because it matches one thing at "
                                                       "a time. Press Match again when it has finished.")
        return RedirectResponse(f"/batch/{batch}?watching=1&names=1", 303) if batch else after(False)

    def show_page(request: Request, q: str = "", show_id: int | None = None, error: str = ""):
        try:
            show = read().show
        except (InputUnavailable, NotAShow) as problem:
            return away(request, problem)
        tmdb, group = make_tmdb(), Group("", None, (), (), ())
        guess = without_year(show.name)
        try:
            group = library_group(show, store, tmdb)
            guess = group.show if group.ready else guess
            if not q and show_id is None and not store.get_choice(str(show.root)):
                show_id = (guess_show(show.name, tmdb) or {}).get("id")
        except ServiceError as problem:
            error = error or str(problem)
        return page(request, "group.html", folder=show.root, files=show.videos, back="/fix",
                    **show_choices(store, tmdb, str(show.root), guess, group.seasons, q, show_id,
                                   error or ("" if group.ready else group.problem)))

    @app.get("/fix/show")
    def choose_show(request: Request, q: str = "", show: int | None = None):
        return show_page(request, q.strip(), show)

    @app.post("/fix/show")
    def save_choice(request: Request, tmdb_id: Annotated[int, Form()], show: Annotated[str, Form()],
                    seasons: Annotated[list[int], Form()] = []):
        folder = root()
        if folder is None:
            return RedirectResponse("/fix", 303)
        if problem := save_show(store, make_tmdb(), str(folder), tmdb_id, show, seasons):
            return show_page(request, show, tmdb_id, problem)
        for row in store.review_rows():  # an episode of another show can't be meant any more
            if row.pick and folder in row.file.path.parents and row.group["tmdb_id"] != tmdb_id:
                store.set_pick(row.id, None)
        return RedirectResponse("/fix", 303)

    def with_ticks(form: FormData) -> tuple[Reading, list[int], list[int]]:
        """The folder after saving the form's ticks, the ticked files, and those with a newer match."""
        reading = read()
        ticked, stale = choosing.save_ticks(store, form, reading.items)
        return read() if form.getlist("row") else reading, ticked, stale

    @app.post("/fix/open")
    def open_row(request: Request, form: Sent):
        try:
            with_ticks(form)
        except (InputUnavailable, NotAShow) as problem:
            return away(request, problem)
        id, closed = str(form.get("open", "")), str(form.get("close", ""))
        return RedirectResponse(f"/fix?open={id}" if id.isdigit()
                                else f"/fix#file-{closed}" if closed.isdigit() else "/fix", 303)

    @app.post("/fix/{id}/pick")
    def pick(request: Request, id: int, form: Sent):
        try:
            reading, _, _ = with_ticks(form)
        except (InputUnavailable, NotAShow) as problem:
            return away(request, problem)
        row = find_row([change.item.row for change in reading.found], id)
        try:
            choosing.choose(store, make_tmdb(), row, form, lambda chosen: name_for(reading.show)(row, chosen) or library_path(
                reading.show.name, chosen, row.file.path.suffix))
        except (CannotName, ServiceError) as error:
            return fix_page(request, id, str(error), 400, at=choosing.question_of(error, False))
        return RedirectResponse(f"/fix#file-{id}", 303)

    @app.post("/fix/{id}/clear")
    def clear(request: Request, id: int, form: Sent):
        try:
            reading, _, _ = with_ticks(form)
        except (InputUnavailable, NotAShow) as problem:
            return away(request, problem)
        find_row([change.item.row for change in reading.found], id)
        store.set_pick(id, None)
        return RedirectResponse(f"/fix#file-{id}", 303)

    @app.get("/fix/{id}/frame/{number}.jpg")
    @on_its_own
    def frame(id: int, number: int):
        folder = root()
        return choosing.frame(pictures, find_row([row for row in store.review_rows()
                                                  if folder and folder in row.file.path.parents], id), number)

    def plans_for(reading: Reading, ids: Collection[int]) -> list[Planned]:
        """Raises MovesPaused if the list of protected folders can't be read."""
        moving = {name_key(path) for move in store.moves(*OPEN_MOVES)
                  for path in (move.source, move.destination)}
        return plan(ids, reading.found, reading.show, mover.read_protected(data_dir), moving)

    def check_page(request: Request, reading: Reading, plans: Sequence[Planned], error: str = "",
                   status: int = 200):
        ready = [one for one in plans if not one.problem]
        moving = {change.old for one in ready for change in one.changes}
        changes = [change for one in plans for change in one.changes]

        def in_the_way(one: Planned) -> int | None:
            """The file on the list that a problem names, if it isn't one of these."""
            return next((change.item.id for change in reading.found if change not in one.changes
                         and f"“{change.old.name}”" in one.problem), None)
        return page(request, "fix_check.html", status, error=error, folder=reading.show.root,
                    ready=ready, stuck=[one for one in plans if one.problem], digest=digest(plans),
                    many=len(changes), away=sum(change.new.parent != change.old.parent for change in changes),
                    plans=plans, differ=_differ, one_episode=one_episode, swaps=swaps, in_the_way=in_the_way, reason=in_new_words,
                    inside=lambda path: path.relative_to(reading.show.root),
                    staying=[(path, why) for path, why in reading.show.strays
                             if any(path.parent == video.parent and subtitle_ending(video, path.name)
                                    for video in moving)],
                    amount=count_text(sum(len(one.changes) for one in ready),
                                      sum(len(one.subtitles) for one in ready)))

    @app.post("/fix/check")
    def check(request: Request, form: Sent):
        if store.fix_sets(*OPEN_FIXES):
            return RedirectResponse("/fix", 303)
        try:
            reading, ticked, stale = with_ticks(form)
            plans = plans_for(reading, ticked)
        except (InputUnavailable, NotAShow) as problem:
            return away(request, problem)
        except MovesPaused as problem:
            return fix_page(request, error=f"{problem}.", status=409)
        if stale or not plans:
            return fix_page(request, error=stale_or_none(stale), status=409)
        return check_page(request, reading, plans)

    @app.post("/fix/approve")
    def approve(request: Request, form: Sent):
        if store.fix_sets(*OPEN_FIXES):
            return RedirectResponse("/fix", 303)
        ids = {int(id) for id in form.getlist("file") if str(id).isdigit()}
        try:
            reading = read()
            plans = plans_for(reading, ids)
            ready = [one for one in plans if not one.problem]
            if not plans:  # sent twice, so the names are right by now
                return RedirectResponse("/fix", 303)
            if digest(plans) != form.get("digest"):
                return check_page(request, reading, plans, "Something changed since you looked, so "
                                  "nothing was renamed. Check the names again.", 409)
            if not ready:
                return check_page(request, reading, plans, "None of these can be renamed as they are.",
                                  409)
            marker = write_marker(reading.show.root)
            store.add_fixes([_as_set(one, reading.show, marker) for one in ready])
        except (InputUnavailable, NotAShow) as problem:
            return away(request, problem)
        except MovesPaused as problem:
            return fix_page(request, error=f"{problem}.", status=409)
        except sqlite3.Error:
            return fix_page(request, error=f"{NO_NOTES}. Nothing was renamed.", status=409)
        except AlreadyMoving:
            return RedirectResponse("/fix", 303)
        return after(fixes.start(), renamed=True)

    def write_marker(folder: Path) -> str:
        """Lets the app tell later that this is the right drive. Written only before a rename."""
        try:
            return mover.write_marker(folder)
        except (OSError, ValueError):
            raise MovesPaused("The app can't save files in this folder, so nothing was renamed") from None

    @app.post("/fix/continue")
    def carry_on():
        return after(fixes.start(), renamed=True)

    @app.post("/fix/cancel")
    def cancel():
        return after(fixes.cancel_waiting())

    @app.post("/fix/quiet")
    def stop_reminding():
        forget_waiting(store)
        return RedirectResponse("/", 303)

    @app.post("/fix/{id}/finish")
    def finish(id: int):
        return after(fixes.finish(id), renamed=True)

    @app.post("/fix/{id}/forget")
    def forget(id: int):
        return after(fixes.forget(id))

    @app.post("/fix/{id}/back")
    def put_back(id: int):
        return after(fixes.put_back(id))


def _place(file: NameFix) -> str:
    if file.place is None:
        return "Can't be found"
    return ("Has its new name" if file.place == file.new else "Has its old name"
            if file.place == file.old else f"Has a temporary name, {file.place.name}")


def _progress(sets: Sequence[FixSet], latest: int) -> tuple[int, int]:
    videos = [file for one in sets if one.approval == latest and one.status != "cancelled"
              for file in one.files if file.video]
    return sum(file.place == file.new for file in videos), len(videos)


def _as_set(one: Planned, show: ShowFolder, marker: str) -> FixSet:
    videos = [NameFix(0, change.old, change.new, temp_path(change.old), change.old,
                      change.item.row.file.size, change.item.row.file.mtime_ns,
                      pick_of(change.item.row).codes,
                      "you" if change.item.row.pick else "match", True) for change in one.changes]
    subtitles = [NameFix(0, file.path, new, temp_path(file.path), file.path, file.size, file.mtime_ns,
                         (), "match", False) for file, new in one.subtitles]
    return FixSet(0, 0, show.root, marker, show.name, one.changes[0].item.row.group["tmdb_id"],
                  (*videos, *subtitles))
