"""First setup, in four short steps: a look, the app that plays the videos, two folders, two keys."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .keys import NAMES, Keys
from .naming import APPS, USUAL_APP
from .own_names import OWN
from .opensubs import BAD_KEY as BAD_OS_KEY
from .opensubs import IN_SETTINGS, LOGIN_NEEDED, LoginRefused, OpenSubs
from .store import Store
from .tmdb import BAD_KEY, DOWN, ServiceError, Tmdb

COPY_AGAIN = "Copy it again from your {} account, with nothing before or after it."


def add_setup_pages(app: FastAPI, page: Callable, store: Store, keys: Keys, default_input: Path,
                    default_finished: Path, allowed_folder: Callable[[str], Path],
                    input_problem: Callable[[Path, str | None], str], use_input: Callable[[Path], str],
                    make_suggested: Callable[[Path], None],
                    set_finished: Callable[[Path, str | None], str], enter_keys: Callable,
                    make_tmdb: Callable[[], Tmdb], make_source: Callable[[], OpenSubs]) -> None:

    @app.get("/setup")
    def look_step(request: Request):
        return page(request, "setup_look.html", again=store.get_setting("input_dir") and not store.get_setting("setup_at_folders"))

    @app.get("/setup/app")
    def app_step(request: Request):
        return page(request, "setup_app.html", now=store.get_setting("naming") or USUAL_APP)

    @app.post("/setup/app")
    def save_app(value: Annotated[str, Form()]):
        if value == OWN:
            return RedirectResponse("/setup/pattern", 303)
        if value not in APPS:
            raise HTTPException(400, "Choose one of the three.")
        store.set_setting("naming", value)
        return RedirectResponse("/setup/folders", 303)

    def folders_page(request: Request, input_dir: str = "", finished_dir: str = "", error: str = "",
                     status: int = 200):
        input_dir = input_dir or str(store.input_folder())
        finished_dir = finished_dir or store.get_setting("finished_dir") or str(default_finished)
        made = {name: Path(folder) not in (default_input, default_finished) or Path(folder).is_dir()
                for name, folder in (("input_made", input_dir), ("finished_made", finished_dir))}
        return page(request, "setup_folders.html", status, error=error, input_dir=input_dir,
                    finished_dir=finished_dir, **made)

    @app.get("/setup/folders")
    def folders_step(request: Request):
        return folders_page(request)

    @app.post("/setup/folders")
    def save_folders(request: Request, input: Annotated[str, Form()], finished: Annotated[str, Form()]):
        """Both folders are saved, or neither."""
        new, done = allowed_folder(input), allowed_folder(finished)
        make_suggested(new), make_suggested(done)
        problem = input_problem(new, str(done))
        if not problem and str(done) != store.get_setting("finished_dir"):
            problem = set_finished(done, str(new))
        if problem := problem or use_input(new):
            return folders_page(request, input, finished, problem, 409)
        store.set_setting("setup_at_folders", "")
        return RedirectResponse("/setup/keys", 303)

    def keys_page(request: Request, status: int = 200, **problems: str):
        return page(request, "setup_keys.html", status, entered={name for name in NAMES if keys.get(name)},
                    os_login=keys.os_login,
                    problems=problems)

    @app.get("/setup/keys")
    def keys_step(request: Request):
        return keys_page(request)

    @app.post("/setup/keys")
    def save_keys(request: Request, tmdb_key: Annotated[str, Form()] = "", os_key: Annotated[str, Form()] = "",
                  os_user: Annotated[str, Form()] = "", os_password: Annotated[str, Form()] = "",
                  os_login: Annotated[str, Form()] = "", forget: Annotated[str, Form()] = ""):
        if forget in NAMES:
            keys.forget(forget)
            return keys_page(request)
        enter_keys(tmdb_key, os_key, os_user, os_password, os_login)
        problems = {}
        if not keys.get("tmdb_key"):
            problems["tmdb"] = "Enter your TMDB key, or press Skip for now."
        else:
            try:
                make_tmdb().check()
            except ServiceError as error:
                if str(error) == BAD_KEY:
                    keys.forget("tmdb_key")
                    problems["tmdb"] = f"TMDB didn’t accept this key. {COPY_AGAIN.format('TMDB')}"
                else:
                    problems["down"] = "TMDB" if str(error) == DOWN else str(error)
        if missing := keys.login_problems():
            problems |= missing
        elif keys.get("os_key"):
            try:
                make_source()
            except ServiceError as error:
                if str(error) == BAD_OS_KEY:
                    keys.forget("os_key")
                    problems["os"] = f"OpenSubtitles didn’t accept this key. {COPY_AGAIN.format('OpenSubtitles')}"
                elif isinstance(error, LoginRefused):
                    problems["login"] = error.help(keys.get("os_user") or "")
                elif str(error) == LOGIN_NEEDED:
                    problems["login"] = str(error).replace(IN_SETTINGS, "")
                else:
                    problems["down"] = "TMDB and OpenSubtitles" if "down" in problems else "OpenSubtitles"
        if problems:
            return keys_page(request, 409, **problems)
        return RedirectResponse(f"/?ready={'both' if keys.get('os_key') else 'tmdb'}", 303)
