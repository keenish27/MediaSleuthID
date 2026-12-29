"""Run the app: python -m mediasleuth

Forgot the password: python -m mediasleuth reset-password
"""

import shutil
import socket
import sys
from collections.abc import Callable
from getpass import getpass
from pathlib import Path

import uvicorn

from .copies import FOLDER, Copies, put_back
from .login import hash_password, problems_with
from .server import PORT, Server
from .start_check import problems
from .store import Store
from .tidy import keep_tidy
from .web import create_app

USAGE = """To start the app: python -m mediasleuth
If you forgot your password: python -m mediasleuth reset-password"""


def reset_password(data_dir: Path, ask: Callable[[str], str]) -> str:
    """Asks for a new password. Returns what to say at the end. The app may be running."""
    if not (data_dir / "app.db").is_file():
        return "There is no app data here." + (
            "" if data_dir.is_absolute() else " Run this in the folder you start MediaSleuthID from.")
    store = Store(data_dir / "app.db")
    if not (account := store.account()):
        return "There is no login yet. Open the app to create one."
    name = account[0]
    print(f"Username: {name}\nWhat you type isn’t shown.")
    while problems := problems_with(name, password := ask("New password: "), ask("New password again: ")):
        print(*problems.values(), sep="\n")
    store.change_account(name, hash_password(password))
    return f"Password changed for {name}. Every browser was signed out."


def main(typed: list[str] | None = None) -> None:
    typed = sys.argv[1:] if typed is None else typed
    server = Server.from_env()
    if typed == ["reset-password"]:
        try:
            print(reset_password(server.data, getpass))
        except KeyboardInterrupt, EOFError:
            raise SystemExit("\nNothing was changed.") from None
        return
    if typed:
        raise SystemExit(USAGE)
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} isn't installed. On a Mac: brew install ffmpeg")
    # take the address first, so a second copy can't mark the first one's batch as interrupted
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((server.address, PORT))
        listener.listen()
    except OSError:
        raise SystemExit(f"Port {PORT} is in use. Is MediaSleuthID already running?") from None
    if server.production and not server.first_login_guarded and (found := problems(server)):
        raise SystemExit("\n".join(found))
    if server.production and (done := put_back(server.data)):
        print(done, flush=True)
    app = create_app(server.data, server=server)
    if server.production:
        Copies(app.state.store, server.data / FOLDER).keep_saving()
    keep_tidy(app.state.store)
    https = {}
    if server.own_https:
        from .certificate import ready  # only the server version has what it needs
        https = {"ssl_certfile": ready(server.key_file.with_name("https.pem")), "proxy_headers": False}
    print("MediaSleuthID is running" if server.production else f"MediaSleuthID is at http://{server.address}:{PORT}",
          flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="warning", **https)).run(sockets=[listener])


if __name__ == "__main__":
    main()
