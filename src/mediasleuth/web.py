"""The web page. Files move only through moves.py, after the user approves them."""

import os
import re
import threading
import time
from dataclasses import replace
from pathlib import Path, PurePath
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import opensubs, subvault
from .allowance import Allowance
from .choosing import FILM_ICON, KEEP_A_DAY, picture, save_show, show_choices
from .fix_pages import add_fix_pages
from .history_pages import add_history_pages
from .home import (Action, Ask, Job, Matching, State, after_name, ask_of, by_need, doing_now, files as files_text, folders_of, jobs, matching_now,
                   open_names, opening, sentence, solved, when)
from .keys import NEEDS_LOGIN, Keys, SavedKeys
from .lengths import Lengths
from .library import NotAShow, read_show
from .limit import DAY_S, LIMIT_REACHED, message, reset_of, when_again
from .login import Login
from .login_pages import WITH_COPY, add_login_pages, set_cookie
from .looks import LOOKS, STATIC, Kit, look_of
from .matching import NEEDS_SUBTITLES
from .models import FixSet, MatchResult, Move, ReviewRow, VideoFile
from .mover import MovesPaused, check_marker, is_protected, may_be_protected, read_protected, write_marker
from .moves import Moves, seen_kept
from .names import movie_guesses, parse_folder_name
from .naming import movie_names
from .names_waiting import names_waiting
from .naming import name_key
from .opensubs import LOGIN_NEEDED, NO_KEY as NO_OS_KEY, OpenSubs, explained
from .own_names import MOTH, OWN, SAMPLE_EDITION, TOP, Names, OwnNames
from .pattern_pages import add_pattern_pages
from .pictures import Pictures, on_its_own
from .reading import file_name
from .renamer import Renamer
from .review import CHOICE, Item, decided_by, evidence_of, is_movie, kind_of, size_text
from .review_pages import WAIT_FOR_KEPT_S, add_review_pages
from .runner import Group, Runner, build_groups, leave_alone, movie_mark, not_alone
from .scan import VIDEO_EXTENSIONS, InputUnavailable, scan_input
from .show_run import Part, ShowRun, Whole
from .settings_pages import add_settings_pages
from .server import Server, host_allowed
from .setup_pages import add_setup_pages
from .speech import MODEL, NO_MODEL, has_model, read_speech
from .store import OPEN_FIXES, OPEN_MOVES, Store
from .subvault import Subvault
from .tmdb import NO_KEY, ServiceError, Tmdb

KEEP = "max-age=31536000, immutable"  # for fixed files, whose address changes with them
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}  # on someone's own computer
HOME, DRIVES = Path.home(), Path("/Volumes")
WAIT_FOR_LENGTHS_S = 0.4  # so that most show the first time
SETUP_AT_FOLDERS = "setup_at_folders"  # set while someone is choosing folders for the first time
MOST_NAMED = 10  # video files named in the folder chooser
OUTAGES = {opensubs.DOWN, opensubs.BUSY, subvault.DOWN, subvault.BUSY}
READY = {"both": "Both keys work.",
         "tmdb": "The TMDB key works."}
SEPARATE = "Input and Finished must be separate folders, and neither can be inside the other."
HALF_LOGIN = ("Enter both the OpenSubtitles username and password in Settings, or remove "
              "the one that is there.")
LOGIN_FIRST = ("Your OpenSubtitles key needs a login. Enter your username and password in Settings, or say "
               "there that the key works without one.")
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'self'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "Cache-Control": "no-store", "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff"}


LIVE = '<script src="/static/live.js?'  # Kit.live writes it
FOLDS = '<script src="/static/folds.js?'  # Kit.folds writes it
PATTERN = '<script src="/static/pattern.js?'  # Kit.pattern writes it
CLOCK = '<time datetime="'  # a moment that the browser tells by its own clock
MOST_FIELDS = 100_000  # Review sends up to three for each file, and the usual limit is 1,000
MOST_BYTES, MOST_FROM_A_STRANGER = 20_000_000, 50_000  # a form is held in memory, so nobody may fill that


def said(text: object) -> str:
    """The app's words with curly apostrophes. A name with an apostrophe of its own stays as it is."""
    kind = Markup if isinstance(text, Markup) else str
    text = re.sub(r"(?<=n)'(?=t\b)|(?<=\b[Ii]t)'(?=s\b)", "’", str(text or ""))
    return kind(text.replace("show's folder", "show’s folder"))


class _LongForm(Request):
    def form(self, **limits):
        return super().form(**{**limits, "max_fields": MOST_FIELDS})


class _LongFormRoute(APIRoute):
    """Lets every page send a form about thousands of files, but not one of any size."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def handle_long(request: Request):
            most, taken = MOST_BYTES if request.state.user else MOST_FROM_A_STRANGER, 0

            async def receive():
                nonlocal taken
                message = await request.receive()
                taken += len(message.get("body", b""))
                if taken > most:
                    raise HTTPException(413, "That form is too large.")
                return message
            return await handle(_LongForm(request.scope, receive))
        return handle_long


def _list_of(path: str) -> str:
    """Where to go when a browser reopens the address of a sent form. Phones do that with tabs left in the background."""
    first, *rest = path.strip("/").split("/")
    if first in ("review", "fix"):
        return f"/{first}?open={rest[0]}" if rest and rest[0].isdigit() else f"/{first}?reopened=1"
    return f"/{first}" if first in ("moves", "history", "logs", "settings") else "/"


FIRST_LOGIN_S = 3600  # whoever opens the app first makes the login, so that isn't left open for long


def create_app(data_dir: Path, runner: Runner | None = None,
               client: httpx.Client | None = None, server: Server | None = None) -> FastAPI:
    server = server or Server.from_env()
    started = time.monotonic()  # some small computers set their clock only after the start
    data_dir = Path(data_dir).resolve()
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    own = server.videos / "MediaSleuthID" if server.production else data_dir
    default_input, default_finished = own / "Input", own / "Finished"
    if not server.production:  # there, the folder that holds them can still be changed
        default_input.mkdir(exist_ok=True)

    store = Store(data_dir / "app.db", default_input)
    keys = SavedKeys(store, server.key_file) if server.production else Keys()
    login = Login(store)
    pictures = Pictures(data_dir / "pictures")
    lengths = Lengths(store)
    http = client or httpx.Client()  # shared, since each new client reloads certificates

    def make_tmdb() -> Tmdb:
        return Tmdb(keys.get("tmdb_key"), store, http)

    def opensubtitles_problem() -> str:
        if not keys.get("os_key"):
            return ""
        if bool(keys.get("os_user")) != bool(keys.get("os_password")):
            return HALF_LOGIN
        return LOGIN_FIRST if keys.os_login == NEEDS_LOGIN and not keys.get("os_user") else ""

    def make_source() -> OpenSubs:
        if not keys.get("os_key"):
            raise ServiceError(NO_OS_KEY)
        if problem := opensubtitles_problem():
            raise ServiceError(problem)
        source = OpenSubs(*(keys.get(name) for name in ("os_key", "os_user", "os_password")),
                          client=client, told=allowance.learn)
        source.login()
        return source

    allowance = Allowance(store, keys, make_source)
    keys.on_other_account = allowance.forget

    model_folder = server.model or data_dir / "models" / MODEL
    busy = threading.Lock()  # a batch and moves never run together
    runner = runner or Runner(store, make_tmdb, make_source,
                              read_speech=lambda path: read_speech(path, model_folder), busy=busy,
                              make_free=lambda: Subvault(make_tmdb().tvdb_id, http), has_key=lambda: bool(keys.get("os_key")))
    moves = Moves(store, data_dir, busy)
    moves.settle()
    fixes = Renamer(store, data_dir, busy)
    fixes.settle_soon()
    templates = Jinja2Templates(Path(__file__).parent / "templates")
    templates.env.filters["said"] = said

    def saved_own() -> OwnNames | None:
        episode, movie = store.get_setting("own_episode"), store.get_setting("own_movie")
        return OwnNames(episode, movie) if episode and movie else None

    def names() -> Names:
        if store.get_setting("naming") == OWN and (own := saved_own()):
            return own
        return movie_names(store.get_setting("naming"), store.is_on("movie_folders"))

    def called(folder: Path) -> str:
        """A folder's name alone. The shared one has another name in here than outside."""
        return server.folder_name if server.production and folder == server.videos.resolve() else folder.name or str(folder)

    templates.env.globals.update(mode=server.mode, looks=LOOKS, server=server, called=called,
                                 has_os_key=lambda: bool(keys.get("os_key")), uses_subvault=lambda: store.is_on("use_subvault"),
                                 names=names, saved_own=saved_own, moth=MOTH, sample_edition=SAMPLE_EDITION)
    app = FastAPI(title="MediaSleuthID", docs_url=None, redoc_url=None, openapi_url=None)
    app.router.route_class = _LongFormRoute
    app.state.login = login
    app.state.store, app.state.keys, app.state.runner, app.state.moves = store, keys, runner, moves
    app.state.fixes, app.state.pictures, app.state.lengths = fixes, pictures, lengths
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def page(request: Request, name: str, status: int = 200, **values) -> HTMLResponse:
        kit = Kit(look_of(store.get_setting("look")), server.shown)
        response = templates.TemplateResponse(request, name, {"kit": kit, **values}, status_code=status)
        text = response.body.decode()
        request.state.live = LIVE in text or FOLDS in text or PATTERN in text  # text of the user's is escaped, so only the app can write this
        request.state.clock = CLOCK in text
        if request.state.clock:
            text = text.replace("</head>", f"{kit.clock()}</head>", 1)
        elif not server.production:
            return response
        return HTMLResponse(server.words(text) if server.production else text, status)

    @app.middleware("http")
    async def only_this_site(request: Request, call_next):
        """Another website open in the same browser must not reach this app, nor anyone who isn't signed in."""
        host = request.headers.get("host", "")
        origin, reads = request.headers.get("origin"), request.method in ("GET", "HEAD")
        no = PlainTextResponse("Not allowed from here.", status_code=403)
        if not (host_allowed(host, server.hosts) if server.production else host.partition(":")[0] in ALLOWED_HOSTS):
            return no
        if server.production:  # a gateway that takes https says so
            if (request.scope["scheme"] if server.own_https else request.headers.get("x-forwarded-proto")) != "https":
                query = request.scope["query_string"].decode("latin-1")
                address = f"https://{host}{quote(request.scope['path'])}" + (f"?{query}" if query else "")
                return RedirectResponse(address, 307) if reads else no
            request.scope["scheme"] = "https"
        if request.method != "GET" and origin is not None and origin != f"{request.scope['scheme']}://{host}":
            return no
        response = await run_in_threadpool(sent_away, request) or await call_next(request)
        kept = response.headers.get("cache-control")  # only pictures and fixed files say so
        response.headers.update(_HEADERS)
        if request.url.path in WITH_COPY or (
                getattr(request.state, "clock", False) and not request.state.live):
            response.headers["Content-Security-Policy"] = "script-src 'self'; " + _HEADERS["Content-Security-Policy"]
        elif getattr(request.state, "live", False):
            response.headers["Content-Security-Policy"] = ("script-src 'self'; connect-src 'self'; "
                                                           + _HEADERS["Content-Security-Policy"])
        if kept == KEEP_A_DAY:
            response.headers["Cache-Control"] = kept
        if request.url.path.startswith("/static/") and response.status_code in (200, 304):
            response.headers["Cache-Control"] = KEEP
        if request.state.user and "text/html" in response.headers.get("content-type", ""):
            set_cookie(request, response, login, request.cookies[login.cookie])  # 90 days from now
        return response

    @app.exception_handler(StarletteHTTPException)
    async def plain_error(request: Request, error: StarletteHTTPException):
        if error.status_code == 405 and request.method == "GET":
            return RedirectResponse(_list_of(request.url.path), 303)
        message = {"Method Not Allowed": "That can’t be done from here.",
                   "Not Found": "There is no page at this address."}.get(error.detail, error.detail)
        return page(request, "error.html", error.status_code, message=message,
                    missing=error.status_code == 404)

    @app.exception_handler(RequestValidationError)
    async def bad_address(request: Request, error: RequestValidationError):
        return page(request, "error.html", 400, message="That address or form isn't valid.")

    sent_away = add_login_pages(app, page, login, lambda: bool(store.get_setting("input_dir")),
                                lambda: server.first_login_guarded or time.monotonic() - started < FIRST_LOGIN_S)

    def may_open(path: Path) -> bool:
        if server.production:
            return server.may_open(path)
        return any(path == root or root in path.parents for root in (HOME.resolve(), DRIVES, data_dir))

    def allowed_folder(text: str) -> Path:
        """Resolve links first, so a link can't lead outside."""
        try:
            path = Path(text).resolve()
        except (OSError, ValueError):
            raise HTTPException(400, "That isn't a folder.") from None
        if not may_open(path):
            raise HTTPException(403, "That folder is outside the places this app may open.")
        return path

    def overlaps(folder: Path, other: str | None) -> bool:
        return bool(other) and (is_protected(folder, [Path(other)]) or is_protected(Path(other), [folder]))

    def apart(new: Path, finished: Path) -> bool:
        """On a server, Input may stand beside TV Shows and Movies in the Finished folder, since a drive's top level is
        often the library. It is never in a folder the app fills."""
        if not overlaps(new, str(finished)):
            return True
        if not server.production:
            return False
        inside = new.resolve().relative_to(finished.resolve()).parts if (
            finished.resolve() in new.resolve().parents) else ()
        return bool(inside) and not inside[0].startswith(".") and inside[0].casefold() not in ("tv shows", "movies")

    separate = SEPARATE if not server.production else (
        "Input and Finished must be separate folders. Input can be beside TV Shows and Movies, but not inside them, "
        "and Finished can’t be inside Input.")

    def use_input(folder: Path) -> str:
        """Use this folder for new videos. Returns what is wrong with it, if anything."""
        marker = ""
        if server.production:  # an empty folder can be left where a drive was
            try:
                marker = write_marker(folder)
            except OSError, ValueError:
                return f"The app can't save files in {folder}"
        store.set_setting("input_dir", str(folder))
        store.set_setting("input_marker", marker)
        return ""

    def make_suggested(folder: Path) -> None:
        if folder in (default_input, default_finished):
            folder.mkdir(parents=server.production, exist_ok=True)

    def input_problem(folder: Path, finished: str | None) -> str:
        try:
            os.listdir(folder)
        except OSError:
            return f"Can't reach the folder {folder}"
        if server.production and folder.resolve() == server.videos.resolve() and not server.attached():
            return ("That is the whole folder you gave the app. Choose a folder inside it for Input, "
                    "so that there is room for Finished beside it.")
        if finished and not apart(folder, Path(finished)):
            return separate
        if overlaps(folder, names := store.get_setting("names_dir")):
            return (f"The show's folder chosen on the Fix names page, {names}, is that folder, or one of them "
                    "is inside the other. Choose another folder here, or another show there first.")
        return ""

    def library_above(folder: Path) -> Path | None:
        """The folder that holds the user's TV Shows and Movies, if they opened one of those as Finished."""
        above, name = folder.parent, folder.name.casefold()
        if above in (HOME.resolve(), DRIVES) or not may_open(above) or name not in ("tv shows", "movies"):
            return None
        try:
            beside = {entry.name.casefold() for entry in os.scandir(above)}
            own = {entry.name.casefold() for entry in os.scandir(folder)}
        except OSError:
            return None
        return above if "tv shows" in beside and not own & {"tv shows", "movies"} else None

    def above_disc(folder: Path, folders: list[Path], videos: list[Path]) -> Path | None:
        """The folder that is more likely Input, if this one looks like a disc's."""
        above = folder.parent
        whole = (server.videos.resolve(),) if server.production else (HOME.resolve(), DRIVES)
        return above if videos and not folders and above not in whole and may_open(above) else None

    def set_finished(folder: Path, input_dir: str | None = None) -> str:
        """Use this folder for finished files. Returns what is wrong with it, if anything."""
        now = input_dir or store.get_setting("input_dir")
        if now and not apart(Path(now), folder):
            return separate
        if store.moves(*OPEN_MOVES):
            return "Some moves are still waiting. Finish or cancel them on the Moves page first."
        try:
            if is_protected(folder, read_protected(data_dir)):
                return "That folder is protected, so nothing can be moved into it."
            marker = write_marker(folder)
        except MovesPaused as problem:
            return f"{problem}."
        except (OSError, ValueError):
            return f"The app can't save files in {folder}"
        store.set_setting("finished_dir", str(folder))
        store.set_setting("finished_marker", marker)
        return ""

    def staying(before: str | None, now: Path) -> str:
        """What a new Finished folder means for the videos in the old one."""
        if not before or Path(before) == now or not any(os.path.isdir(Path(before, name)) for name in TOP.values()):
            return ""
        return f" New files go there. Videos already in {server.shown(before)} stay where they are."

    if not store.get_setting("finished_dir") and not server.production:
        default_finished.mkdir(exist_ok=True)
        set_finished(default_finished)

    def input_is_protected() -> bool:
        input_dir = store.get_setting("input_dir")
        return bool(input_dir) and may_be_protected(Path(input_dir), data_dir)

    def input_marker() -> str:
        return store.get_setting("input_marker") or ""

    def scanned_groups(unreadable: list[str]) -> tuple[list[Group], list[VideoFile]]:
        """The groups in Input, and the files the user said to leave alone."""
        found = scan_input(Path(store.get_setting("input_dir")), unreadable, input_marker())
        asked = not_alone(found, store)
        return build_groups(asked, store, make_tmdb()), [file for file in found if file not in asked]

    def missing_keys() -> list[str]:
        missing = [] if keys.get("tmdb_key") else [NO_KEY]
        return missing + [problem for problem in [opensubtitles_problem()] if problem]

    def uses_speech() -> bool:
        return store.is_on("use_speech")

    def speech_notice() -> str:
        return NO_MODEL if uses_speech() and not has_model(model_folder) else ""

    # --- home

    @app.get("/")
    def home(request: Request, ready: str = "", answered: str | None = None, still: int = 0):
        """`answered` is the folder the user just said something about. `still` stops the page from updating itself."""
        if store.get_setting(SETUP_AT_FOLDERS):
            return RedirectResponse("/setup/folders", 303)
        input_dir = store.get_setting("input_dir")
        if not input_dir:
            return RedirectResponse("/setup", 303)
        unreadable: list[str] = []
        latest = store.latest_batch_id()
        try:
            (groups, alone), away = scanned_groups(unreadable), False
        except InputUnavailable:
            groups, alone, away = [], [], True
        fix_sets, found_moves = store.fix_sets(), store.moves()
        if not (groups or alone or unreadable or away or latest or found_moves or fix_sets):
            return page(request, "first.html", input_dir=input_dir, has_tmdb=bool(keys.get("tmdb_key")),
                        ready=READY.get(ready, ""))
        reviewed = on_review(away)
        files = [file for group in groups for file in group.files]
        known = lengths.of([file for file in files if file.key not in reviewed], WAIT_FOR_LENGTHS_S) | {
            key: item.row.result.duration_s for key, (item, _) in reviewed.items()}
        state = state_now(input_dir, groups, away, reviewed, tuple(unreadable), found_moves, fix_sets)
        cards = cards_of(groups, reviewed, known, Matching(latest, state.doing, runner.only, runner.now) if state.matching else None,
                         answered)
        first, lines = opening(state)
        if state.matching and not state.names and (busy_with := [card.title for card in cards if card.busy]):
            first = replace(first, title=f"Matching {busy_with[0]}", now=after_name(first.now), about=busy_with[0])
        says_left = not (state.keys or state.limit or state.limit_over)  # those messages say enough
        if says_left and not state.matching:
            allowance.check_soon()
        return page(request, "home.html", input_dir=input_dir, first=first, lines=lines, away=away,
                    sections=by_need(cards, bool(state.matching)),
                    alone=folders_of(alone, size_text, lengths.of(alone)),
                    ready=READY.get(ready, ""), working=bool(state.matching or state.moving or state.renaming),
                    still=still, names_waiting=state.names_waiting, names_dir=state.names_dir, open_names=open_names,
                    downloads=allowance.note() if says_left else None,
                    checking=says_left and allowance.asking, solved=solved(found_moves, fix_sets, store.history()),
                    kept=seen_kept(found_moves, WAIT_FOR_KEPT_S), size_text=size_text)

    @app.post("/downloads/check")
    def check_downloads(back: Annotated[str, Form()] = ""):
        allowance.check()
        return RedirectResponse("/settings#keys" if back == "settings" else "/#new", 303)

    def on_review(away: bool = False) -> dict[str, tuple[Item, int]]:
        """Each file's item and section on Review. An outdated match is no match."""
        return {item.row.file.key: (item, number) for number, section in enumerate(review_sections(), 1)
                for item in section.items if away or not item.stopped}

    def cards_of(groups: list[Group], reviewed: dict[str, tuple[Item, int]], known: dict[str, float | None],
                 matching: Matching | None, answered: str | None = None) -> list[Job]:
        return jobs(groups, reviewed, known, size_text, lambda folder: movie_mark(folder, store), movie_named, matching,
                    answered)

    def being_matched(batch: dict, names: bool) -> tuple[str, list[Job]]:
        """What the running matching is about: a title if it is one thing, and a card for each show or movie."""
        if names:
            return runner.names_in.name, []
        if not store.get_setting("input_dir"):
            return "", []
        try:
            groups, _ = scanned_groups([])
        except InputUnavailable:
            return "", []
        cards = [card for card in cards_of(groups, on_review(), {}, Matching(batch["id"], batch["label"], runner.only, runner.now))
                 if card.in_match]
        now = [card.title for card in cards if len(cards) == 1 or card.busy]
        return now[0] if now else "", cards

    def runs_now(batch: dict) -> bool:
        return batch["status"] == "running" and batch["id"] == store.latest_batch_id()

    def show_run(batch: dict) -> ShowRun | None:
        return runner.show if runs_now(batch) else None

    def whole_of(batch: dict) -> Whole | None:
        """How far the running matching is. None in the moment before the app knows its files."""
        return runner.whole if runs_now(batch) else None

    def movie_named(folder: str) -> str:
        """The movie on TMDB with exactly this folder's name, or empty."""
        for guess in movie_guesses(PurePath(folder).name):
            try:
                found = make_tmdb().search_movie(guess.title, guess.year)
            except ServiceError:
                return ""
            for movie in found:
                if name_key(movie["name"]) == name_key(guess.title):
                    return f"{movie['name']} ({movie['year']})" if movie["year"] else movie["name"]
        return ""

    @app.get("/input/picture")
    @on_its_own
    def input_picture(file: str):
        root = store.input_folder()
        try:
            path = (root / file).resolve()
            if root.resolve() not in path.parents or path.suffix.lower() not in VIDEO_EXTENSIONS:
                raise HTTPException(404, "There is no such picture.")
            info = path.stat()
            video = VideoFile(root / file, "", info.st_size, info.st_mtime_ns)
            if not (seconds := lengths.one(video)):
                return Response(FILM_ICON, media_type="image/svg+xml")
            return picture(pictures.make(video.path, video.size, video.mtime_ns, 2, seconds))
        except FileNotFoundError, ValueError:
            raise HTTPException(404, "There is no such picture.") from None
        except OSError:
            return Response(FILM_ICON, media_type="image/svg+xml")

    @app.get("/batch/{batch_id}/picture/{number}.jpg")
    @on_its_own
    def show_picture(batch_id: int, number: int):
        """A picture from a file of the show that is being matched. The address changes with the matching."""
        run = show_run(existing_batch(batch_id))
        if not run or number >= len(run.files):
            raise HTTPException(404, "There is no such picture.")
        video = run.files[number]
        try:
            if seconds := lengths.one(video):
                return picture(pictures.make(video.path, video.size, video.mtime_ns, 2, seconds))
        except OSError:
            pass
        return Response(FILM_ICON, media_type="image/svg+xml")

    def state_now(input_dir: str, groups: list[Group], away: bool, reviewed: dict[str, tuple[Item, int]],
                  unreadable: tuple[str, ...], found_moves: list[Move], fix_sets: list[FixSet]) -> State:
        items = [item for item, _ in reviewed.values()]
        kinds = [item.kind for item in items]
        sure = sum(item.kind == "Strong" and item.default for item in items)
        waiting, chosen = kinds.count(NEEDS_SUBTITLES), kinds.count(CHOICE)
        latest = store.latest_batch_id()
        stopped, resets = why_waiting([item.row for item in items if item.kind == NEEDS_SUBTITLES])
        batch = store.batch(latest) if latest else {"status": "", "done": 0, "total": 0, "label": ""}
        of_names = runner.names_in if latest and batch["status"] == "running" else None
        approval = max((move.approval for move in found_moves), default=0)
        now = [move for move in found_moves if move.approval == approval or move.status in OPEN_MOVES]
        stuck = [group for group in groups if not group.ready]
        try:
            check_marker(Path(store.get_setting("finished_dir") or ""), store.get_setting("finished_marker") or "")
            finished_away = False
        except MovesPaused:
            finished_away = True
        unfinished = fixes.running or any(one.status in OPEN_FIXES for one in fix_sets)
        checked = None if of_names or unfinished else names_waiting(store, fix_sets)
        if checked and may_be_protected(Path(checked.root), data_dir):  # the app won't rename there
            checked = None
        return State(
            input_dir, bool(keys.get("tmdb_key")), latest, batch["status"],
            (batch["done"], batch["total"]) if batch["status"] == "running" else None, batch["label"],
            (sum(move.status == "moved" for move in now), len(now)) if moves.running else None,
            fixes.running, away, sum(move.status in OPEN_MOVES for move in found_moves),
            any(one.status in OPEN_FIXES for one in fix_sets), finished_away,
            sure, chosen, len(items) - sure - chosen - waiting, waiting,
            sum(file.key not in reviewed for group in groups if group.ready for file in group.files),
            tuple(Ask(group.title, ask, group.folders[0], len(group.files)) for group in stuck if (ask := ask_of(group))),
            next((group.problem for group in stuck if not ask_of(group)), ""),
            resets, opensubtitles_problem(), speech_notice(), unreadable, stopped == LIMIT_REACHED and bool(resets), stopped == LIMIT_REACHED and not resets,
            server.key_once,
            stopped == LOGIN_NEEDED and not keys.get("os_user"), of_names.name if of_names else "",
            whole_of(batch) if latest else None, checked, store.get_setting("names_dir") or "",
            stopped if stopped in OUTAGES else "")

    def why_waiting(rows: list[ReviewRow]) -> tuple[str, str]:
        """What stopped the subtitles for these files, if it can still be so. For a limit that hasn't reset yet, also when
        they can be matched again."""
        now = time.time()
        if limits := [reset_of(row.group, store.batch(row.batch_id)) for row in rows if row.group.get("stopped") == LIMIT_REACHED]:
            left = [reset for reset in limits if not reset.over(now)]
            return LIMIT_REACHED, when_again(max(left, key=lambda reset: reset.at or 0), now) if left else ""
        for row in rows:
            batch = store.batch(row.batch_id)
            if row.group.get("stopped") and not (batch and now - batch["started_at"] > DAY_S):
                return row.group["stopped"], ""
        return "", ""

    # --- settings

    @app.post("/settings")
    def save_settings(
            request: Request, section: Annotated[str, Form()], folder: Annotated[str, Form()] = "",
            forget: Annotated[str, Form()] = "", test: Annotated[str, Form()] = "",
            back: Annotated[str, Form()] = "", service: Annotated[str, Form()] = "",
            tmdb_key: Annotated[str, Form()] = "", os_key: Annotated[str, Form()] = "",
            os_user: Annotated[str, Form()] = "", os_password: Annotated[str, Form()] = "",
            os_login: Annotated[str, Form()] = "", sure: Annotated[str, Form()] = ""):
        def done(saved: str):
            if back == "setup" and first_time:
                store.set_setting(SETUP_AT_FOLDERS, "1")
            return RedirectResponse("/setup/folders", 303) if back == "setup" else settings_page(
                request, saved=saved)

        def refused(problem: str, folder: str, use: str):
            """Setup shows the problem where the folder was chosen."""
            return browse_page(request, folder, use, problem, 409, back) if back == "setup" else settings_page(
                request, error=problem)

        first_time = not store.get_setting("input_dir")
        if section == "folder":
            chosen = allowed_folder(folder)
            make_suggested(chosen)
            if problem := input_problem(chosen, store.get_setting("finished_dir")):
                return refused(problem, folder, "input")
            left = left_behind(store.get_setting("input_dir"), chosen)
            if problem := use_input(chosen):
                return refused(problem, folder, "input")
            return done(f"Input folder saved.{left}")
        if section == "finished":
            chosen = allowed_folder(folder)
            make_suggested(chosen)
            if not sure and library_above(chosen):  # the page offers the folder above it
                return browse_page(request, folder, "finished", status=409, back=back)
            before = store.get_setting("finished_dir")
            if problem := set_finished(chosen):
                return refused(problem, folder, "finished")
            return done(f"Finished folder saved.{staying(before, chosen)}")
        if section == "names":
            chosen = allowed_folder(folder)
            if overlaps(chosen, store.get_setting("input_dir")):
                return browse_page(request, folder, "names", "This folder and Input can't be the same, or "
                                   "one inside the other. Files in Input are matched from Home.", 409)
            try:
                read_show(chosen)
            except InputUnavailable:
                raise HTTPException(404, f"Can't reach the folder {chosen}") from None
            except NotAShow as problem:
                return browse_page(request, folder, "names", str(problem), 409)
            store.set_setting("names_dir", str(chosen))
            return RedirectResponse("/fix", 303)
        if section == "forget":
            keys.clear()
            return settings_page(request, saved="Keys forgotten.")
        if section != "keys":
            raise HTTPException(400, "Unknown settings section.")
        return save_keys(request, service, forget, bool(test),
                         lambda: enter_keys(tmdb_key, os_key, os_user, os_password, os_login))

    def left_behind(old: str | None, new: Path) -> str:
        """What to say about the files in the Input folder used until now."""
        try:
            n = len(scan_input(Path(old))) if old and Path(old) != new else 0
        except InputUnavailable:
            return ""
        return "" if not n else (f" {files_text(n)} {'is' if n == 1 else 'are'} still in the old folder, {old}. "
                                 f"Choose it again to go on with {'it' if n == 1 else 'them'}.")

    def enter_keys(tmdb_key: str, os_key: str, os_user: str, os_password: str, os_login: str = "") -> None:
        """An empty field keeps what was entered before."""
        typed = {"tmdb_key": tmdb_key.strip(), "os_key": os_key.strip(),
                 "os_user": os_user.strip(), "os_password": os_password}
        for name, value in typed.items():
            if value:
                keys.set(name, value)
        keys.answer(os_login)  # last, so that a login typed for a key that needs none isn't kept

    @app.post("/look")
    def choose_look(look: Annotated[str, Form()], back: Annotated[str, Form()] = ""):
        if look not in {known.slug for known in LOOKS}:
            raise HTTPException(400, "There is no such look.")
        store.set_setting("look", look)
        return RedirectResponse("/setup" if back == "setup" else "/settings/look", 303)

    @app.get("/browse")
    def browse(request: Request, path: str = "",
               use: Literal["input", "finished", "names"] = "input",
               back: Literal["", "setup"] = ""):
        return browse_page(request, path, use, back=back)

    def browse_page(request: Request, path: str, use: str, error: str = "", status: int = 200, back: str = ""):
        def all_places(problem: str = "", status: int = 200):
            suggested = {"input": default_input, "finished": default_finished}.get(use)
            return page(request, "browse.html", status, here=None, places=places(suggested), suggested=suggested,
                        use=use, back=back, error=problem)

        if not path:
            return all_places()
        here = allowed_folder(path)
        try:
            inside = sorted((p for p in here.iterdir() if not p.name.startswith(".")), key=lambda p: p.name.lower())
            folders = [p for p in inside if p.is_dir()]
        except OSError:
            if here not in (default_input, default_finished) or here.exists():
                return all_places(f"Can't open the folder {here}. Check that its drive is connected, or choose another "
                                  "place.", 404)
            inside = folders = []  # the app makes it when it is used
        above = library_above(here) if use == "finished" else None
        crumbs = [folder for folder in (*reversed(here.parents), here) if may_open(folder)]
        videos = [p for p in inside if p.suffix.lower() in VIDEO_EXTENSIONS and p not in folders]
        return page(request, "browse.html", status, here=here, crumbs=crumbs, use=use, back=back, folders=folders,
                    videos=videos, shown=[(p.name, size_of(p)) for p in videos[:MOST_NAMED]], error=error,
                    above=above, discs=above_disc(here, folders, videos) if use == "input" else None)

    def places(suggested: Path | None) -> list[tuple[Path, str, str, str]]:
        """Where a folder can be: its path, name, a note and an icon. Drives are listed without asking them anything."""
        found = [(suggested, suggested.name, "Suggested. It belongs to the app and is ready to use.",
                  "input-folder" if suggested == default_input else "finished-folder")] if suggested else []
        if server.production:
            given = f"The folder you gave the app{' in ' + server.name if server.name else ''}"
            return [*found, (server.videos, server.folder_name, given, "drive"),
                    *((folder, folder.name, "Another folder you gave the app", "drive") for folder in server.attached())]
        found += [(HOME / name, name, "", "show-folder") for name in ("Movies", "Downloads", "Desktop", "Documents")
                  if (HOME / name).is_dir()]
        try:
            drives = sorted(entry.name for entry in os.scandir(DRIVES)
                            if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."))
        except OSError:
            drives = []
        found += [(DRIVES / name, name, "Drive or network share", "drive") for name in drives]
        return [*found, (HOME, "Somewhere else on this computer", "", "show-folder")]

    def size_of(path: Path) -> str:
        try:
            return size_text(path.stat().st_size)
        except OSError:
            return ""

    # --- choosing a show and season

    def group_page(request: Request, folder: str, q: str = "", show_id: int | None = None,
                   error: str = ""):
        try:
            found = scan_input(store.input_folder(), None, input_marker())
        except InputUnavailable:
            raise HTTPException(404, "Can't reach the Input folder") from None
        files = [f for f in found if f.folder == folder]
        files = (not_alone(files, store) if not folder else []) or files
        below = [f for f in found if folder and PurePath(folder) in PurePath(f.folder).parents]
        if not files and not below:
            raise HTTPException(404, "There is no folder with that name in Input.")
        above = [str(parent) for parent in PurePath(folder).parents if parent.name]
        movies = {"mark": movie_mark(folder, store), "above": above[0] if above else "",
                  "inside": len(below) if files else 0}
        if not folder or not files:  # only movies can be here
            return page(request, "group.html", folder=folder, files=files or below, back="/", movies=movies,
                        movies_only=True, error=error)
        guess = parse_folder_name(PurePath(folder).name)
        return page(request, "group.html", folder=folder, files=files, back="/", movies=movies,
                    movies_only=False,
                    **show_choices(store, make_tmdb(), folder, guess.show, {guess.season}, q, show_id, error))

    @app.get("/group/{folder:path}")
    def show_group(request: Request, folder: str, q: str = "", show: int | None = None):
        return group_page(request, folder, q.strip(), show)

    @app.post("/group/{folder:path}")
    def save_group(request: Request, folder: str, tmdb_id: Annotated[int | None, Form()] = None,
                   show: Annotated[str, Form()] = "", seasons: Annotated[list[int], Form()] = [],
                   kind: Annotated[Literal["tv", "movie", "none", "alone", "ask"], Form()] = "tv"):
        if kind in ("alone", "ask"):
            try:
                here = scan_input(store.input_folder(), None, input_marker()) if kind == "alone" else []
            except InputUnavailable:
                raise HTTPException(404, "Can’t reach the Input folder") from None
            leave_alone(folder, {file.path.name for file in here if file.folder == folder}, store)
            return RedirectResponse("/", 303)
        if folder and kind != "none":
            leave_alone(folder, (), store)  # now the user says what the folder holds
        if kind == "movie":
            store.set_choice(folder, {"kind": "movie"})
        elif kind == "none":
            if movie_mark(folder, store) == folder:
                store.clear_choice(folder)
        elif tmdb_id is None:
            raise HTTPException(400, "Choose a show first.")
        elif problem := save_show(store, make_tmdb(), folder, tmdb_id, show, seasons):
            return group_page(request, folder, show, tmdb_id, problem)
        input_dir = store.input_folder()
        for row in store.review_rows():  # a choice can't be meant for another show, or for a movie and an episode
            if row.pick and input_dir in row.file.path.parents and (
                    is_movie(row) != (movie_mark(row.file.folder, store) is not None)
                    or tmdb_id is not None and row.file.folder == folder and row.group["tmdb_id"] != tmdb_id):
                store.set_pick(row.id, None)
        return RedirectResponse(f"/?answered={quote(folder, safe='')}#c-{quote(folder, safe='')}", 303)

    # --- batches

    @app.post("/go")
    def go(folder: Annotated[list[str] | None, Form()] = None, file: Annotated[list[str] | None, Form()] = None,
           new: Annotated[str, Form()] = ""):
        """Match everything in Input, or only some folders, some files, or what isn't on Review yet.

        Home shows the progress. There is none while files are being moved or renamed.
        """
        chosen = None
        if folder is not None or file is not None or new:
            try:
                found = not_alone(scan_input(store.input_folder(), [], input_marker()), store)
            except InputUnavailable:
                found = []
            listed = {item.row.file.key for section in review_sections() for item in section.items
                      if not item.stopped} if new else set()
            chosen = {one.key for one in found if one.key not in listed and (
                folder is None and file is None or one.folder in (folder or ()) or file_name(one) in (file or ()))}
            if not chosen:
                return RedirectResponse("/", 303)
        if runner.start(only=chosen) is None:
            return RedirectResponse("/fix" if fixes.running else "/moves", 303)
        return RedirectResponse("/", 303)

    @app.post("/test/fetch-all")
    def fetch_all():
        batch = runner.start(fetch_all=True)
        return RedirectResponse(f"/batch/{batch}" if batch else "/moves", 303)

    def existing_batch(batch_id: int) -> dict:
        batch = store.batch(batch_id)
        if batch is None:
            raise HTTPException(404, "There is no batch with that number.")
        return batch

    @app.get("/batch/{batch_id}")
    def show_batch(request: Request, batch_id: int, watching: int = 0, still: int = 0, names: int = 0):
        """`still` stops the page from updating itself. `names` says it was started on Fix names."""
        batch = existing_batch(batch_id)
        running = batch["status"] == "running"
        saved = store.results(batch_id)
        run = show_run(batch)
        matched = str(runner.names_in or "") if runs_now(batch) else saved[0]["group"].get("names_in") if saved else ""
        names = bool(matched or names and not runs_now(batch))
        chosen = store.get_setting("names_dir")
        elsewhere = matched and matched != chosen
        if watching and not still and batch["status"] == "done" and saved and not elsewhere:
            return RedirectResponse("/fix" if names else "/review", 303)
        about, cards = being_matched(batch, names) if running else ("", [])
        about = run.name if run else about
        whole = whole_of(batch)

        def parts_of(card: Job) -> list[Part]:
            """The parts of the show on this card, if the app knows them."""
            group = whole.group_of([file.path for file in card.files]) if whole and card.busy else None
            return [] if group is None else whole.parts(group)
        now = sentence(whole.text) if whole else matching_now(batch["label"])
        return page(request, "batch.html", run=run, whole=whole, parts_of=parts_of, about=about, cards=cards, batch=batch, when=when(batch["started_at"]), running=running, still=still, names=names,
                    matching_now=after_name(now) if about else now, doing_now=doing_now(batch["label"]),
                    elsewhere=PurePath(matched).name if elsewhere else "",
                    back_to=open_names("Open Fix names", matched or chosen, chosen) if names else Action("Review matches", "/review"),
                    finished=watching and batch["status"] == "done" and saved,
                    entries=[] if running or watching else [_entry(e, batch) for e in saved],
                    recent=store.read_log(batch_id)[-5:])

    @app.get("/batch/{batch_id}/log")
    def show_log(request: Request, batch_id: int):
        return page(request, "log.html", batch=(batch := existing_batch(batch_id)), when=when(batch["started_at"]),
                    lines=store.read_log(batch_id))

    @app.get("/batch/{batch_id}/log.txt")
    def download_log(batch_id: int):
        existing_batch(batch_id)
        return PlainTextResponse("\n".join(store.read_log(batch_id)) + "\n", headers={
            "Content-Disposition": f'attachment; filename="mediasleuth-batch-{batch_id}.txt"'})

    add_setup_pages(app, page, store, keys, default_input, default_finished, allowed_folder, input_problem,
                    use_input, make_suggested, set_finished, enter_keys, make_tmdb, make_source)
    settings_page, save_keys = add_settings_pages(
        app, page, store, keys, not server.production, input_is_protected, speech_notice, model_folder,
        runner.set_timer, make_tmdb, make_source, allowance, names)
    add_pattern_pages(app, page, store, names, saved_own)
    review_sections = add_review_pages(app, page, store, data_dir, make_tmdb, runner, moves, pictures,
                                        speech_notice, names)
    add_fix_pages(app, page, store, data_dir, make_tmdb, runner, fixes, missing_keys, pictures, may_open, names)
    add_history_pages(app, page, store, moves, fixes, pictures, lengths)
    return app


def _entry(saved: dict, batch: dict) -> dict:
    rows = [_row(result) for result in saved["results"]]
    group = saved["group"]
    notice = explained(group.get("stopped") or "")
    if notice == LIMIT_REACHED:
        notice = message(reset_of(group, batch), time.time())
    waiting = any(row["kind"] == NEEDS_SUBTITLES for row in rows) if rows else group["missing_references"]
    if not waiting:
        notice = ""  # downloads stopped, but nothing here needed them
    counts = {kind: sum(row["kind"] == kind for row in rows)
              for kind in ("Strong", "Likely", "Unsure", NEEDS_SUBTITLES)}
    return {**group, "rows": rows, "notice": notice,
            "counts": {kind: count for kind, count in counts.items() if count}}


def _row(result: MatchResult) -> dict:
    path = PurePath(result.file_key)
    return {"file": path.name, "folder": path.parent.name, "kind": kind_of(result), "result": result,
            "decided_by": decided_by(result), "evidence": evidence_of(result)}
