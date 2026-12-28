"""Settings: one list of what everything is set to, and a page for each setting."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .keys import NAMES, Keys
from .opensubs import LoginRefused
from .store import Store
from .tmdb import ServiceError


@dataclass(frozen=True)
class Choice:
    """A setting with two possible values, saved as "1" or "0"."""
    slug: str
    field: str
    name: str
    about: str
    first: tuple[str, str]  # what "1" is called, and what it does
    second: tuple[str, str]
    usual: str = "0"


CHOICES = {choice.slug: choice for choice in (
    Choice("movies", "movie_folders", "Movie filing", "How movies are put in the Finished folder. Movies in several "
           "parts, and extras, always get a folder. Files already in Finished stay where they are.",
           ("A folder for each movie", "Movies/Moth (1995)/Moth (1995).mkv"),
           ("Straight in Movies", "Movies/Moth (1995).mkv"), "1"),
    Choice("listening", "use_speech", "Listen when there are no subtitles",
           "The app can listen to a file when its title and credits aren’t enough.",
           ("On", "Takes a few minutes a file. The sound never leaves the computer that runs the app."),
           ("Off", "Files without subtitles are matched only by what is on screen, so more end up Unsure."), "1"),
    Choice("likely", "confirm_likely", "Use subtitles to confirm Likely matches",
           "Subtitles can turn a Likely match into a Strong one.",
           ("On", "Uses more of your daily downloads."),
           ("Off", "Downloads are used only when nothing else fits.")),
    Choice("limit", "continue_waiting", "Carry on when the download limit resets",
           "OpenSubtitles allows a number of downloads a day. Files that need more wait.",
           ("On", "The app matches waiting files by itself after the reset. It never moves anything. "
                  "It must be running and its computer awake."),
           ("Off", "Files wait until you press Match.")))}
LOGIN_SAVED = {"username": "Username changed.", "password": "Password changed. Other browsers were signed out."}
SERVICES = {"tmdb": "TMDB", "opensubtitles": "OpenSubtitles"}


def is_on(store: Store, choice: Choice) -> bool:
    # an empty value was saved by older versions, and means off
    value = store.get_setting(choice.field)
    return (choice.usual if value is None else value) == "1"


def add_settings_pages(app: FastAPI, page: Callable, store: Store, keys: Keys, default_input: Path,
                       test_mode: bool, input_is_protected: Callable[[], bool], speech_notice: Callable[[], str],
                       model_folder: Path, set_timer: Callable[[], None],
                       make_tmdb: Callable, make_source: Callable) -> tuple[Callable, Callable]:
    """Returns what shows the list and what saves keys, for the forms that `web` answers."""

    def the_list(request: Request, checks=(), saved: str = "", error: str = ""):
        return page(request, "settings.html", input_dir=store.get_setting("input_dir") or default_input,
                    finished_dir=store.get_setting("finished_dir"), input_is_protected=input_is_protected(),
                    keys_lost=keys.lost, choices=[(choice, (choice.first if is_on(store, choice) else choice.second)[0])
                             for choice in CHOICES.values()],
                    services=[(slug, name, bool(keys.get("tmdb_key" if slug == "tmdb" else "os_key")))
                              for slug, name in SERVICES.items()],
                    speech_notice=speech_notice(), runs=len(store.batches()), checks=checks, saved=saved, error=error)

    def one_page(request: Request, name: str, checks=(), status: int = 200, **problems: str):
        return page(request, "setting.html", status, slug=name, choice=CHOICES.get(name), service=SERVICES.get(name),
                    on=name in CHOICES and is_on(store, CHOICES[name]), checks=checks,
                    entered={key for key in NAMES if keys.get(key)},
                    os_login=keys.os_login, problems=problems,
                    speech_notice=speech_notice(), model_folder=model_folder)

    def check(*services: str) -> list[tuple[bool, str]]:
        checks = []
        if "tmdb" in services:
            try:
                make_tmdb().check()
                checks.append((True, "TMDB works"))
            except ServiceError as error:
                checks.append((False, str(error)))
        if "opensubtitles" in services:
            try:
                left = make_source().remaining
                checks.append((True, "OpenSubtitles accepted the key. It says how many downloads are "
                                     "left after the first one" if left is None
                               else f"OpenSubtitles works, {left} downloads left today"))
            except LoginRefused as error:
                checks.append((False, error.help(keys.get("os_user") or "")))
            except ServiceError as error:
                checks.append((False, str(error)))
        return checks

    @app.get("/settings")
    def show_settings(request: Request, saved: str = ""):
        return the_list(request, saved=f"{CHOICES[saved].name} saved." if saved in CHOICES else LOGIN_SAVED.get(saved, ""))

    @app.post("/settings/test")
    def test_services(request: Request):
        return the_list(request, checks=check(*SERVICES))

    @app.get("/settings/{name}")
    def show_setting(request: Request, name: str):
        if name not in CHOICES and name not in SERVICES and name != "look" and not (
                name == "accuracy" and test_mode):
            raise HTTPException(404, "There is no such setting.")
        return one_page(request, name)

    @app.post("/settings/{name}")
    def save_choice(name: str, value: Annotated[str, Form()]):
        if name not in CHOICES:
            raise HTTPException(404, "There is no such setting.")
        if value not in ("0", "1"):
            raise HTTPException(400, "Choose one of the two.")
        store.set_setting(CHOICES[name].field, value)
        set_timer()
        return RedirectResponse(f"/settings?saved={name}", 303)

    def save_keys(request: Request, service: str, forget: str, test: bool, enter: Callable[[], None]):
        if forget:
            if forget not in NAMES:
                raise HTTPException(400, "There is no such key.")
            keys.forget(forget)
            return the_list(request, saved="Key removed.")
        enter()
        if service == "opensubtitles" and (problems := keys.login_problems()):
            return one_page(request, service, status=409, **problems)
        checks = check(*([service] if service in SERVICES else SERVICES)) if test else []
        if service == "opensubtitles" and checks and checks[0][1].startswith(LoginRefused.STARTS):
            return one_page(request, service, status=409, login=checks[0][1])
        if service in SERVICES and not all(works for works, _ in checks):
            return one_page(request, service, checks, 409)
        return the_list(request, saved="" if test else "Keys entered.", checks=checks)

    return the_list, save_keys
