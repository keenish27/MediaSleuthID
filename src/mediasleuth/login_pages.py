"""Create your login, and Sign in. Until then every other address leads there."""

import unicodedata
from collections.abc import Callable
from typing import Annotated
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse, Response

from .login import STAY_S, Login, TooManyGuesses, WrongLogin, problems_with, same_name

CREATE, SIGN_IN, SIGN_OUT = "/account", "/signin", "/signout"
CHANGE_NAME, CHANGE_PASSWORD = "/settings/username", "/settings/password"
WITH_COPY = (SIGN_IN, CHANGE_PASSWORD)  # the only pages that may run copy.js
WRONG = "That username and password don’t match."
NOT_CURRENT = "That isn’t your current password."
WAIT = "Too many wrong tries. Wait a minute, then try again."


def own_page(address: str) -> str:
    """Where to go after signing in: this address if it is a page of the app, else Home."""
    if (not address.startswith("/") or address.startswith("//") or "\\" in address
            or any(unicodedata.category(letter) == "Cc" for letter in address)
            or address.partition("?")[0] in (CREATE, SIGN_IN, SIGN_OUT)):
        return "/"
    return address


def set_cookie(request: Request, response: Response, login: Login, token: str) -> None:
    response.set_cookie(login.cookie, token, max_age=STAY_S, path="/", httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")


def add_login_pages(app: FastAPI, page: Callable, login: Login, has_files: Callable[[], bool],
                    may_create: Callable[[], bool]) -> Callable:
    """Returns what decides, before any page runs, where someone must go first."""

    def sent_away(request: Request) -> Response | None:
        path = request.scope["path"]
        request.state.user = login.user(request.cookies.get(login.cookie))
        if request.state.user or path.startswith("/static/"):
            return None
        if not login.exists():
            # a server's gateway guards this address, and could take another spelling of it for another page
            plain = request.scope.get("raw_path", b"").partition(b"?")[0] == CREATE.encode()
            return None if path == CREATE and plain else RedirectResponse(CREATE, 303)
        if path == SIGN_IN:
            return None
        if request.method not in ("GET", "HEAD"):
            if path == CREATE:
                return RedirectResponse(f"{SIGN_IN}?made=1", 303)
            return RedirectResponse(f"{SIGN_IN}?ended=1", 303)
        query = request.scope["query_string"].decode("latin-1")
        wanted = own_page(quote(path) + (f"?{query}" if query else ""))
        return RedirectResponse(SIGN_IN if wanted == "/" else f"{SIGN_IN}?next={quote(wanted, safe='/')}", 303)

    def enter(request: Request, token: str, to: str) -> Response:
        response = RedirectResponse(to, 303)
        set_cookie(request, response, login, token)
        return response

    @app.get(CREATE)
    def create_page(request: Request):
        if request.state.user:
            return RedirectResponse("/", 303)
        if not may_create():
            return page(request, "late.html", 403)
        return page(request, "account.html", problems={}, username="", has_files=has_files())

    @app.post(CREATE)
    def create(request: Request, username: Annotated[str, Form()] = "", password: Annotated[str, Form()] = "",
               again: Annotated[str, Form()] = ""):
        if request.state.user:
            return RedirectResponse("/", 303)
        if not may_create():
            return page(request, "late.html", 403)
        if problems := problems_with(username, password, again):
            return page(request, "account.html", 409, problems=problems, username=username, has_files=has_files())
        try:  # pressing the button twice comes here twice
            return enter(request, login.create(username, password) or login.sign_in(username, password), "/")
        except WrongLogin, TooManyGuesses:
            return RedirectResponse(f"{SIGN_IN}?made=1", 303)

    @app.get(SIGN_IN)
    def sign_in_page(request: Request, next: str = "", ended: str = "", out: str = "", made: str = ""):
        if request.state.user:
            return RedirectResponse("/", 303)
        return page(request, "signin.html", next=own_page(next), username="", ended=bool(ended), out=bool(out),
                    made=bool(made))

    @app.post(SIGN_IN)
    def sign_in(request: Request, username: Annotated[str, Form()] = "", password: Annotated[str, Form()] = "",
                next: Annotated[str, Form()] = ""):
        try:
            return enter(request, login.sign_in(username, password), own_page(next))
        except WrongLogin:
            return page(request, "signin.html", 409, problem=WRONG, next=own_page(next), username=username)
        except TooManyGuesses as wait:
            response = page(request, "signin.html", 429, problem=WAIT, next=own_page(next), username=username)
            response.headers["Retry-After"] = str(wait.seconds)
            return response

    @app.post(SIGN_OUT)
    def sign_out(request: Request):
        login.sign_out(request.cookies[login.cookie])
        response = RedirectResponse(f"{SIGN_IN}?out=1", 303)
        response.delete_cookie(login.cookie, path="/")
        return response

    def refused(request: Request, template: str, problems: dict, status: int = 409, **shown):
        return page(request, template, status, problems=problems, **shown)

    def changed(request: Request, template: str, current: str, name: str, new: str, **shown):
        try:
            login.change(request.cookies[login.cookie], current, name, new)
        except WrongLogin:
            return refused(request, template, {"current": NOT_CURRENT}, **shown)
        except TooManyGuesses as wait:
            response = refused(request, template, {"current": WAIT}, 429, **shown)
            response.headers["Retry-After"] = str(wait.seconds)
            return response
        return RedirectResponse(f"/settings?saved={'password' if new else 'username'}", 303)

    @app.get(CHANGE_NAME)
    def username_page(request: Request):
        return page(request, "change_username.html", username=request.state.user, problems={})

    @app.post(CHANGE_NAME)
    def change_username(request: Request, username: Annotated[str, Form()] = "", current: Annotated[str, Form()] = ""):
        # the password stays, so only what is said about the username counts
        problems = {name: text for name, text in problems_with(username, "", "").items() if name == "username"}
        if current and same_name(current, username):
            problems["username"] = "Your password can’t be your username."
        if problems:
            return refused(request, "change_username.html", problems, username=username)
        return changed(request, "change_username.html", current, username, "", username=username)

    @app.get(CHANGE_PASSWORD)
    def password_page(request: Request):
        return page(request, "change_password.html", problems={})

    @app.post(CHANGE_PASSWORD)
    def change_password(request: Request, current: Annotated[str, Form()] = "", password: Annotated[str, Form()] = "",
                        again: Annotated[str, Form()] = ""):
        if problems := problems_with(request.state.user, password, again):
            return refused(request, "change_password.html", problems)
        return changed(request, "change_password.html", current, request.state.user, password)

    return sent_away
