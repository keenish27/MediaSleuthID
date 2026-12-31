"""The page where people build their own naming pattern, in setup and in Settings."""

from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .naming import APPS, PLEX_FLAT, CannotName
from .own_names import EPISODE, FLAT_START, KEYWORDS, MOVIE, OWN, STARTS, TOP, Names, OwnNames, check, examples
from .store import Store

PLACES = {"/setup/pattern": True, "/settings/naming/pattern": False}  # whether it is a step of setup


def add_pattern_pages(app: FastAPI, page: Callable, store: Store, names: Callable[[], Names],
                      saved_own: Callable[[], OwnNames | None]) -> None:

    def starting() -> tuple[str, str]:
        """The saved pattern, or a copy of the names in use."""
        if own := saved_own():
            return own.episode, own.movie
        return FLAT_START if names() is PLEX_FLAT else STARTS[store.get_setting("naming") or "plex"]

    def result(kind: str, text: str) -> dict:
        checked, shown = check(kind, text), []
        problem = checked.problem
        if not problem:
            try:
                shown = examples(kind, checked.text)
            except CannotName as error:
                problem = str(error)
        return {"kind": kind, "problem": problem, "warnings": checked.warnings, "folders": shown,
                "text": text if problem else checked.text}

    def builder(request: Request, texts: tuple[str, str], status: int = 200, filled: str = "",
                old: tuple[str, str] | None = None, refused: bool = False):
        return page(request, "pattern.html", status, setup=PLACES[request.url.path], here=request.url.path,
                    boxes=[result(kind, text) for kind, text in zip((EPISODE, MOVIE), texts)], keywords=KEYWORDS, top=TOP,
                    filled=filled, old=old, refused=refused, using=store.get_setting("naming") == OWN)

    def show(request: Request):
        return builder(request, starting())

    def send(request: Request, episode: Annotated[str, Form()] = "", movie: Annotated[str, Form()] = "",
             old_episode: Annotated[str, Form()] = "", old_movie: Annotated[str, Form()] = "",
             do: Annotated[str, Form()] = "save"):
        texts = episode, movie
        if do in STARTS:
            return builder(request, STARTS[do], filled=APPS[do].app, old=texts)
        if do == "back":
            return builder(request, (old_episode, old_movie))
        if do == "show":
            return builder(request, texts)
        if do != "save":
            raise HTTPException(400, "There is no such button.")
        boxes = [result(kind, text) for kind, text in zip((EPISODE, MOVIE), texts)]
        if any(box["problem"] for box in boxes):
            return builder(request, texts, 409, refused=True)
        store.set_setting("own_episode", boxes[0]["text"])
        store.set_setting("own_movie", boxes[1]["text"])
        store.set_setting("naming", OWN)
        return RedirectResponse("/setup/folders" if PLACES[request.url.path] else "/settings?saved=pattern", 303)

    for path in PLACES:
        app.get(path)(show)
        app.post(path)(send)

    @app.post("/pattern/example")
    def example(request: Request, kind: Annotated[str, Form()], text: Annotated[str, Form()] = ""):
        if kind not in KEYWORDS:
            raise HTTPException(400, "There is no such pattern.")
        return page(request, "_pattern_result.html", box=result(kind, text))
