"""Settings: one list of what everything is set to, and a page for each setting."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .allowance import Allowance
from .keys import NAMES, Keys
from .naming import APPS, PLEX, PLEX_FLAT, USUAL_APP
from .opensubs import LoginRefused
from .own_names import OWN, Names
from .store import Store
from .tmdb import ServiceError


@dataclass(frozen=True)
class Choice:
    """A setting with two possible values, saved as "1" or "0"."""
    slug: str
    field: str
    name: str
    about: str
    first: tuple[str, str]
    second: tuple[str, str]


CHOICES = {choice.slug: choice for choice in (
    Choice("movies", "movie_folders", "Movie filing", "How movies are put in the Finished folder. Movies in several "
           "parts, and extras, always get a folder. An edition, such as Extended Edition, goes in the names too. "
           "Files already in Finished stay where they are.",
           ("A folder for each movie", "Movies/Moth (1995)/Moth (1995).mkv"),
           ("Straight in Movies", "Movies/Moth (1995).mkv")),
    Choice("listening", "use_speech", "Listen when there are no subtitles",
           "The app can listen to a file when its title and credits aren’t enough.",
           ("On", "Takes a few minutes a file. The sound never leaves the computer that runs the app."),
           ("Off", "Files without subtitles are matched only by what is on screen, so more end up Unsure.")),
    Choice("likely", "confirm_likely", "Use subtitles to confirm Likely matches",
           "Subtitles can turn a Likely match into a Strong one.",
           ("On", "Takes longer, and can use more OpenSubtitles downloads."),
           ("Off", "OpenSubtitles is kept for files that would be Unsure.")),
    Choice("subvault", "use_subvault", "Subvault",
           "A free source of subtitles for TV shows. It needs no key.",
           ("On", "The app asks it first. It gets the show’s TheTVDB number, season and episode, never file names."),
           ("Off", "The app doesn’t contact it. TV shows then need an OpenSubtitles key for subtitles. "
                   "Ones already saved are still used.")),
    Choice("limit", "continue_waiting", "Carry on when the download limit resets",
           "OpenSubtitles allows a number of downloads a day. Files that need more wait.",
           ("On", "The app matches waiting files by itself after the reset. It never moves anything. "
                  "It must be running and its computer awake."),
           ("Off", "Files wait until you press Match.")))}
OTHERS_SAVED = {"naming": "Naming pattern saved.", "pattern": "Naming pattern saved.", "username": "Username changed.",
                "password": "Password changed. Other browsers were signed out."}
SERVICES = {"tmdb": "TMDB", "opensubtitles": "OpenSubtitles"}
KEY_OF = {"tmdb": "tmdb_key", "opensubtitles": "os_key"}
CALLED = {"tmdb_key": "TMDB key", "os_key": "OpenSubtitles key", "os_user": "OpenSubtitles username",
          "os_password": "OpenSubtitles password"}


def add_settings_pages(app: FastAPI, page: Callable, store: Store, keys: Keys,
                       test_mode: bool, input_is_protected: Callable[[], bool], speech_notice: Callable[[], str],
                       model_folder: Path, set_timer: Callable[[], None],
                       make_tmdb: Callable, make_source: Callable, allowance: Allowance, names: Callable[[], Names]) -> tuple[Callable, Callable]:
    """Returns what shows the list and what saves keys, for the forms that `web` answers."""

    def the_list(request: Request, checks=(), saved: str = "", error: str = "", new_names: bool = False):
        return page(request, "settings.html", input_dir=store.input_folder(),
                    finished_dir=store.get_setting("finished_dir"), input_is_protected=input_is_protected(),
                    keys_lost=keys.lost, new_names=new_names, choices=[(choice, (choice.first if store.is_on(choice.field) else choice.second)[0])
                             for choice in CHOICES.values()],
                    entered={slug for slug, key in KEY_OF.items() if keys.get(key)},
                    speech_notice=speech_notice(), downloads=allowance.note(), runs=len(store.batches()), checks=checks, saved=saved, error=error)

    def one_page(request: Request, name: str, checks=(), status: int = 200, **problems: str):
        return page(request, "setting.html", status, slug=name, choice=CHOICES.get(name), service=SERVICES.get(name),
                    on=name in CHOICES and store.is_on(CHOICES[name].field), checks=checks,
                    entered={key for key in NAMES if keys.get(key)},
                    os_login=keys.os_login, problems=problems, app_word=app_word(),
                    filing_fixed=filing_fixed(), straight=not store.is_on("movie_folders"),
                    speech_notice=speech_notice(), model_folder=model_folder)

    def app_word() -> str:
        word = store.get_setting("naming") or USUAL_APP
        return USUAL_APP if word == OWN and names() in (PLEX, PLEX_FLAT) else word  # its pattern is gone

    def filing_fixed() -> bool:
        return names() not in (PLEX, PLEX_FLAT)

    def wanted() -> list[str]:
        return ["tmdb", *(["opensubtitles"] if keys.get("os_key") else [])]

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
        return the_list(request, saved=f"{CHOICES[saved].name} saved." if saved in CHOICES else OTHERS_SAVED.get(saved, ""),
                        new_names=saved == "pattern")

    @app.post("/settings/test")
    def test_services(request: Request):
        return the_list(request, checks=check(*wanted()))

    @app.get("/settings/{name}")
    def show_setting(request: Request, name: str):
        if name not in CHOICES and name not in SERVICES and name not in ("look", "naming") and not (
                name == "accuracy" and test_mode):
            raise HTTPException(404, "There is no such setting.")
        return one_page(request, name)

    @app.post("/settings/{name}")
    def save_choice(name: str, value: Annotated[str, Form()]):
        if name == "naming":
            if value not in (*APPS, OWN):
                raise HTTPException(400, "Choose one of the three.")
            if value == OWN and not store.get_setting("own_episode"):
                return RedirectResponse("/settings/naming/pattern", 303)
            shows_change = value != app_word() and OWN in (value, app_word())
            store.set_setting("naming", value)
            return RedirectResponse(f"/settings?saved={'pattern' if shows_change else 'naming'}", 303)
        if name not in CHOICES:
            raise HTTPException(404, "There is no such setting.")
        if name == "movies" and filing_fixed():  # sent from a page that was open before the change
            return RedirectResponse("/settings/movies", 303)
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
            return the_list(request, saved=f"{CALLED[forget]} removed.")
        enter()
        if service == "opensubtitles" and (problems := keys.login_problems()):
            return one_page(request, service, status=409, **problems)
        checks = check(*([service] if service in SERVICES else wanted())) if test else []
        if service == "opensubtitles" and checks and checks[0][1].startswith(LoginRefused.STARTS):
            return one_page(request, service, status=409, login=checks[0][1])
        if service in SERVICES and not all(works for works, _ in checks):
            return one_page(request, service, checks, 409)
        return the_list(request, saved="" if test else "Keys entered.", checks=checks)

    return the_list, save_keys
