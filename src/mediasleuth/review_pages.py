"""The pages for reviewing matches, approving them, and following the moves."""

import os
import secrets
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import choosing, mover
from .choosing import find_row, stale_or_none
from .home import group_page
from .media import read_duration
from .models import Move, Replace, ReviewRow
from .mover import MovesPaused
from .moves import Moves, seen_kept
from .naming import CannotName, name_key, tv_path
from .pictures import Pictures
from .review import (Item, Planned, Section, blocked, build, is_movie, pick_of, plan_moves, same_answers, size_text, something_new,
                     title_id)
from .opensubs import explained
from .runner import LIMIT_REACHED, Runner, movie_mark
from .store import OPEN_MOVES, AlreadyMoving, Store
from .tmdb import ServiceError, Tmdb

REPLACED = ".mediasleuth-replaced"
WAIT_FOR_KEPT_S = 0.5  # the drive with the replaced files may be asleep or away


def add_review_pages(app: FastAPI, page: Callable, store: Store, data_dir: Path,
                     make_tmdb: Callable[[], Tmdb], runner: Runner, moves: Moves, pictures: Pictures,
                     speech_notice: Callable[[], str]) -> Callable[[], list[Section]]:
    """Returns what lists the files on Review, for Home."""

    def input_folder() -> Path:
        return Path(store.get_setting("input_dir") or data_dir / "Input")

    def input_away() -> bool:
        try:
            os.listdir(input_folder())
        except OSError:
            return True
        return False

    def rows() -> list[ReviewRow]:
        """Files of the current Input folder that aren't being moved."""
        input_dir = input_folder()
        moving = {move.review_id for move in store.moves(*OPEN_MOVES)}
        return [row for row in store.review_rows()
                if row.id not in moving and input_dir in row.file.path.parents]

    def sections() -> list[Section]:
        return build(rows(), store.approved_codes,
                     lambda folder: movie_mark(folder, store) is not None, input_away(), store.get_choice)

    def items(ids: Sequence[int]) -> list[Item]:
        return [item for section in sections() for item in section.items if item.id in ids]

    def own_folder() -> bool:
        """Whether each movie gets a folder of its own."""
        return store.get_setting("movie_folders") != "0"

    def changes(section: Section) -> list[str]:
        """The folders whose pages say what the section's files are. "" is for loose files."""
        if section.group.get("kind") != "movie":
            return [folder for folder in section.group["folders"] if folder]
        folders = dict.fromkeys(item.row.file.folder for item in section.items)
        return list(dict.fromkeys(movie_mark(folder, store) or folder for folder in folders))

    # --- the list

    def review_page(request: Request, open_id: int | None = None, error: str = "",
                    nothing_new: bool = False, status: int = 200, finished_problem: bool = False, q: str = "",
                    filled: dict | None = None, reopened: bool = False):
        found = sections()
        for item in (item for section in found for item in section.items if item.id == open_id):
            return file_page(request, item, error, nothing_new, status, q, filled or {})
        latest, away = store.latest_batch_id(), input_away()
        batch = store.batch(latest) if latest else None
        listed = [item for section in found for item in section.items]
        gone = {row.id: row.file.path.name for row in rows()}
        for item in listed:
            gone.pop(item.id, None)
        return page(request, "review.html", status, sections=found, error=error, reopened=reopened,
                    finished_problem=finished_problem, away=away, gone=[] if away else list(gone.values()),
                    total=len(listed), ticked=sum(item.ticked for item in listed), reason=lambda item: choosing.reason(store, item),
                    speech=speech_notice() if any(item.kind == "Unsure" for item in listed) else "",
                    changes=changes, same=same_answers(listed), undone=undone(listed), batch=batch, notices=notices(latest), open_moves=len(store.moves(*OPEN_MOVES)))

    def undone(listed: Sequence[Item]) -> int:
        """How many files aren't selected because the user undid their move."""
        latest = {move.review_id: move.status for move in reversed(store.moves())}
        return sum(item.row.ticked is False and latest.get(item.id) == "undone" for item in listed)

    def file_page(request: Request, item: Item, error: str, nothing_new: bool, status: int, q: str, filled: dict):
        """Everything about one file, and the question what it is."""
        movie, folder = is_movie(item.row), item.row.file.folder
        opened = (choosing.open_movie(store, make_tmdb(), item, store.approved_codes, q) | filled if movie else
                  choosing.open_item(store, make_tmdb(), item, store.approved_codes(item.row.group["tmdb_id"])) | filled)
        opened["error"] = error
        return page(request, "one.html", status, item=item, opened=opened, movies=movie, nothing_new=nothing_new,
                    away=input_away(), reason=choosing.reason(store, item), prefix="/review", back="Review",
                    folder_page=group_page(folder))

    def notices(batch_id: int | None) -> dict[str, str]:
        """By section title: why some of its files still need subtitles, and what to do."""
        found = {}
        for saved in store.results(batch_id) if batch_id else []:
            group = saved["group"]
            text = explained(group.get("stopped") or "")
            if text == LIMIT_REACHED:
                text += f" It resets in {group['resets_at']}." if group["resets_at"] else " Try again tomorrow."
                if runner.continues_at:
                    text += (f" The app carries on with them by itself after "
                             f"{time.strftime('%H:%M', time.localtime(runner.continues_at))}, if it’s "
                             f"running and its computer is awake.")
                else:
                    text += " Press Match again after that."
            elif text:
                text += " After that, press Match again."
            found[group["title"]] = text
        return found

    async def save_ticks(request: Request) -> tuple[list[int], list[int]]:
        return choosing.save_ticks(store, await request.form(), items)

    @app.get("/review")
    def show_review(request: Request, open: int | None = None, q: str = "", reopened: int = 0):
        return review_page(request, open, q=q.strip(), reopened=bool(reopened))

    @app.post("/review/open")
    async def open_row(request: Request, open: Annotated[int, Form()] = 0, close: Annotated[int, Form()] = 0):
        await save_ticks(request)
        if not open:
            return RedirectResponse(f"/review#file-{close}" if close else "/review", 303)
        return reopened(open, str((await request.form()).get(f"q-{open}", "")).strip())

    def reopened(id: int, q: str) -> RedirectResponse:
        search = f"&{urlencode({'q': q})}" if q else ""
        return RedirectResponse(f"/review?open={id}{search}", 303)

    @app.post("/review/again")
    async def again(request: Request):
        """Match everything in Input that isn't settled, without losing what is selected."""
        await save_ticks(request)
        return follow(runner.start())

    def follow(batch: int | None) -> RedirectResponse:
        return RedirectResponse(f"/batch/{batch}?watching=1" if batch else "/moves", 303)

    # --- choosing an episode or movie

    @app.post("/review/{id}/pick")
    async def pick(request: Request, id: int):
        await save_ticks(request)
        row = find_row(rows(), id)
        tmdb, form = make_tmdb(), await request.form()
        if is_movie(row) and (q := choosing.new_search(row, form)):
            return reopened(id, q)
        try:
            if is_movie(row):
                choosing.choose_movie(store, tmdb, row, form)
                return RedirectResponse(f"/review#file-{id}", 303)
            choosing.choose(store, tmdb, row, form, lambda chosen: tv_path(
                tmdb.show(row.group["tmdb_id"]), chosen, row.file.path.suffix))
        except (CannotName, ServiceError) as error:
            return review_page(request, id, str(error), status=400, q=str(form.get(f"q-{id}", "")).strip(),
                               filled=(choosing.answers(form) if is_movie(row) else {})
                               | {"at": choosing.question_of(error, is_movie(row))})
        return RedirectResponse(f"/review#file-{id}", 303)

    @app.post("/review/{id}/clear")
    async def clear(request: Request, id: int):
        await save_ticks(request)
        find_row(rows(), id)
        store.set_pick(id, None)
        return RedirectResponse(f"/review#file-{id}", 303)

    @app.get("/review/{id}/frame/{number}.jpg")
    def frame(id: int, number: int):
        return choosing.frame(pictures, find_row(rows(), id), number)

    @app.get("/review/{id}/taken.jpg")
    def frame_there(id: int):
        """The file in Finished that already has this file's new name."""
        find_row(rows(), id)
        try:
            [one] = plan([id])
        except (MovesPaused, ValueError):
            one = None
        if not one or not one.existing:
            raise HTTPException(404, "There is no such picture.")
        return choosing.frame_there(pictures, one)

    @app.post("/review/rerun")
    async def rerun(request: Request, only: Annotated[int, Form()]):
        """Match one file again."""
        await save_ticks(request)
        find_row(rows(), only)
        chosen = [item for item in items([only]) if not item.row.pick]
        if not chosen:
            return review_page(request, only, "Your own choices are final. Undo your choice first to "
                                              "have the app match this file again.", status=409)
        listens = store.get_setting("use_speech") != "0"
        new = [item for item in chosen if something_new(
            item.row, store.get_choice(item.row.file.folder), store.get_clues(item.row.file), listens,
            movie_mark(item.row.file.folder, store) is not None)]
        if not new and (await request.form()).get("anyway") != "1":
            return review_page(request, only, nothing_new=True)
        batch = runner.start(only={item.row.file.key for item in chosen})
        return follow(batch)

    # --- approving

    def plan(ids: Sequence[int]) -> list[Planned]:
        """Raises MovesPaused when Finished can't be used."""
        finished = Path(store.get_setting("finished_dir") or "")
        if not store.get_setting("finished_dir"):
            raise MovesPaused("Choose a Finished folder in Settings first")
        mover.check_marker(finished, store.get_setting("finished_marker") or "")
        chosen = items(ids)
        tmdb, shows = make_tmdb(), {}
        for tmdb_id in {item.row.group["tmdb_id"] for item in chosen} - {None}:
            try:
                shows[tmdb_id] = tmdb.show(tmdb_id)
            except ServiceError as error:
                shows[tmdb_id] = str(error)
        return plan_moves(chosen, shows, finished, mover.read_protected(data_dir),
                          store.moves("moved"), store.moves(*OPEN_MOVES), store.open_names(), own_folder())

    def check_page(request: Request, ids: Sequence[int], error: str = "", status: int = 200):
        plans = plan(ids)
        lengths = {p.item.id: read_duration(p.destination) for p in plans if p.existing}
        finished = Path(store.get_setting("finished_dir"))
        ready = sorted((p for p in plans if not p.problem and not p.existing), key=lambda p: name_key(p.destination))
        folders = {}
        for one in ready:
            folders.setdefault(one.destination.parent.relative_to(finished), []).append(one)
        return page(request, "check.html", status, plans=plans, error=error, lengths=lengths,
                    finished=finished, size_text=size_text, inside=lambda p: p.relative_to(finished),
                    ready=ready, folders=folders,
                    taken=[p for p in plans if not p.problem and p.existing],
                    stuck=blocked(plans), count_stuck=sum(bool(p.problem) for p in plans))

    @app.post("/review/check")
    async def check(request: Request):
        ticked, stale = await save_ticks(request)
        if stale or not ticked:
            return review_page(request, error=stale_or_none(stale), status=409)
        try:
            return check_page(request, ticked)
        except MovesPaused as problem:
            return review_page(request, error=f"{problem}.", status=409, finished_problem=True)

    @app.post("/review/approve")
    async def approve(request: Request):
        form = await request.form()
        ids = [int(id) for id in form.getlist("file") if str(id).isdigit()]
        replacing = {int(id) for id in form.getlist("replace") if str(id).isdigit()}
        if not ids:
            return review_page(request, error="Nothing was selected, so nothing moved.", status=409)
        if len(items(ids)) != len(set(ids)):  # sent twice, or already dealt with
            return RedirectResponse("/moves", 303)
        try:
            plans = plan(ids)
            if any(str(p.destination) != form.get(f"to-{p.item.id}")
                   or (p.existing.seen if p.existing else "") != form.get(f"old-{p.item.id}", "")
                   for p in plans):
                return check_page(request, ids, "Something changed since you looked, so nothing was "
                                                "moved. Check the names again.", 409)
            wanted = [_as_move(p) for p in plans
                      if not p.problem and (not p.existing or p.item.id in replacing)]
            if not wanted:
                return check_page(request, ids, "None of these files can move as they are.", 409)
            marker = mark_input()
            approval = store.add_moves([replace(move, input_marker=marker) for move in wanted])
        except MovesPaused as problem:
            return review_page(request, error=f"{problem}.", status=409, finished_problem=True)
        except AlreadyMoving:
            return RedirectResponse("/moves", 303)
        for move in store.moves():
            if move.approval == approval:
                store.add_history("approved", move.source.name, f"To {move.destination}"
                                  + (", replacing the file there" if move.replace else ""), move.id)
        moved = {move.review_id for move in wanted}
        return after_moves(moves.start(), [id for id in ids if id not in moved])

    def mark_input() -> str:
        """Lets Undo tell that Input is the right folder. Written only when a file will leave it."""
        try:
            return mover.write_marker(Path(store.get_setting("input_dir") or data_dir / "Input"))
        except (OSError, ValueError):
            raise MovesPaused("The app can't save files in the Input folder, so nothing can move "
                              "out of it") from None

    def after_moves(done: bool, stayed: Sequence[int] = ()) -> RedirectResponse:
        """`stayed` are files that were on the same page of names, but keep their place in Input."""
        query = ({} if done or moves.running else {"busy": 1}) | (
            {"stayed": ",".join(map(str, stayed))} if stayed else {})
        return RedirectResponse("/moves" + (f"?{urlencode(query)}" if query else ""), 303)

    def _as_move(plan: Planned) -> Move:
        row, old = plan.item.row, plan.existing
        keep_at = (Path(store.get_setting("finished_dir"), REPLACED,
                        secrets.token_hex(8) + plan.destination.suffix))
        return Move(0, row.id, row.file.path, plan.destination, row.file.size, row.file.mtime_ns,
                    title_id(row), pick_of(row).codes,
                    old and Replace(old.size, old.mtime_ns, keep_at), "you" if row.pick else "match")

    # --- moves

    @app.get("/moves")
    def show_moves(request: Request, busy: int = 0, stayed: str = ""):
        found = store.moves()
        latest = max((move.approval for move in found), default=0)
        listed = [move for move in found if move.approval == latest or move.status in OPEN_MOVES]
        listed.sort(key=lambda move: name_key(move.destination))
        finished = Path(store.get_setting("finished_dir") or "/")
        ids = {int(id) for id in stayed.split(",") if id.isdigit()}
        return page(request, "moves.html", listed=listed, moves=moves, inside=lambda path: path.relative_to(finished) if finished in path.parents else path,
                    stayed=[] if moves.running or not ids else why_stayed(ids),
                    left=sum(len(section.items) for section in sections()),
                    finished=finished, size_text=size_text,
                    kept=[] if moves.running else seen_kept([move for move in listed if move.status == "moved"], WAIT_FOR_KEPT_S),
                    pictured=lambda move: move.status in ("moved", "undone") or pictures.has(move.source, move.size, move.mtime_ns),
                    busy=busy and not moves.running, running=moves.running,
                    waiting=[move for move in listed if move.status == "waiting"],
                    unsettled=[move for move in listed if move.status in ("moving", "undoing")],
                    done=sum(move.status == "moved" for move in listed))

    def why_stayed(ids: Collection[int]) -> list[tuple[Item, str]]:
        """Files that weren't moved with the others, and why."""
        try:
            return [(one.item, one.problem or "Its name is already taken." if one.problem or one.existing else
                     "It wasn’t moved with the others.") for one in plan(list(ids))]
        except MovesPaused:
            return [(item, "It wasn’t moved with the others.") for item in items(list(ids))]

    @app.post("/moves/continue")
    def carry_on():
        return after_moves(moves.start())

    @app.post("/moves/cancel")
    def cancel():
        return after_moves(moves.cancel_waiting())

    @app.post("/moves/{id}/finish")
    def finish(id: int):
        return after_moves(moves.finish(id))

    @app.post("/moves/{id}/keep-both")
    def keep_both(id: int):
        return after_moves(moves.keep_both(id))

    @app.post("/moves/{id}/dismiss")
    def dismiss(id: int):
        moves.dismiss(id)
        return RedirectResponse("/moves", 303)

    return sections
