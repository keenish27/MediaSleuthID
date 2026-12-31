"""Follow docker/README.md word for word with the built package, then use the app as an owner would.

    python packaging/trial_compose.py IMAGE

Needs docker with compose, and only the standard library. The videos, the show and its subtitles are made up.
"""

import hashlib
import html
import http.client
import json
import os
import random
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from trial import MADE_UP, PASSWORD, docker, healthy, ok

HOME = Path(__file__).resolve().parents[1]
OURS, NAME = "ghcr.io/keenish27/mediasleuthid", "mediasleuthid"
ONLINE = "https://raw.githubusercontent.com/keenish27/MediaSleuthID/main/"
SHOW, TITLES = "Night Show", {1: "Pilot", 2: "The Lamp", 3: "Low Tide"}
SEED = """
import json, os, sys
from pathlib import Path
import httpx
from mediasleuth.store import Store
from mediasleuth.tmdb import Tmdb
made = json.load(sys.stdin)

def answer(request):
    path = request.url.path
    if path.endswith("/search/tv"):
        return httpx.Response(200, json={"results": [{"id": 1, "name": made["show"], "first_air_date": "2001-01-01"}]})
    if "/season/" in path:
        return httpx.Response(200, json={"episodes": [
            {"episode_number": int(n), "name": title, "overview": ""} for n, title in made["titles"].items()]})
    return httpx.Response(200, json={"name": made["show"], "first_air_date": "2001-01-01", "seasons": [
        {"season_number": 1, "episode_count": len(made["titles"]), "name": "Season 1"}]})

store = Store(Path(os.environ["MEDIASLEUTH_DATA"]) / "app.db")
tmdb = Tmdb("MADEUP", store, httpx.Client(transport=httpx.MockTransport(answer)))
tmdb.search_show(made["show"]), tmdb.show(1), tmdb.seasons(1), tmdb.episodes(1, 1)
for n, srt in made["subtitles"].items():
    store.save_reference(1, f"S01E{int(n):02d}", srt, "made up")
"""


def subtitles(number: int) -> str:
    words = ["".join(random.Random(n).choices("abcdefghijklmnopqrstuvwxyz", k=7)) for n in range(1500)]
    said = random.Random(-number).choices(words, k=600)
    return "\n".join(f"{n + 1}\n00:{n * 3 // 60:02d}:{n * 3 % 60:02d},000 --> 00:{n * 3 // 60:02d}:{n * 3 % 60 + 2:02d},000\n"
                     f"{' '.join(said[n * 8:n * 8 + 8])}\n" for n in range(75))


class Browser:
    """Goes straight to the app, and accepts the certificate that nobody vouches for."""

    def __init__(self, port: int = 8484):
        self.port, self.cookie = port, ""

    def ask(self, path: str, form: list | dict | None = None, **headers: str) -> tuple[int, str, str]:
        to = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=60, context=ssl._create_unverified_context())
        headers = {"Host": "192.168.1.20:8484", "Cookie": self.cookie} | headers
        if form is not None:
            headers |= {"Content-Type": "application/x-www-form-urlencoded", "Origin": f"https://{headers['Host']}"}
        to.request("GET" if form is None else "POST", path, urllib.parse.urlencode(form) if form is not None else None, headers)
        answer = to.getresponse()
        if cookie := answer.headers.get("Set-Cookie"):
            assert "secure" in cookie.lower(), "the cookie isn't marked Secure"
            self.cookie = cookie.partition(";")[0]
        return answer.status, answer.headers.get("Location", ""), answer.read().decode()

    def press(self, page: str, action: str) -> tuple[int, str, str]:
        """Sends the form on this page with that address, with every file on it selected."""
        found = re.search(rf'<form[^>]*action="{re.escape(action)}".*?</form>', self.ask(page)[2] if page[0] == "/" else page, re.S)
        ok(f"the page has the form {action}", found)
        fields = [{name: html.unescape(value) for name, value in re.findall(r'([\w-]+)="([^"]*)"', tag)} | {"on": " checked" in tag}
                  for tag in re.findall(r"<input[^>]*>", found[0])]
        return self.ask(action, [(field["name"], field.get("value", "")) for field in fields
                                 if field.get("type") not in ("checkbox", "radio") or field["on"] or field.get("name") == "tick"])


def until(what: str, happened: Callable[[], object], seconds: int = 120) -> None:
    for _ in range(seconds * 2):
        if happened():
            return ok(what, True)
        time.sleep(0.5)
    ok(what, False)


def files(folder: Path) -> dict[str, str]:
    """Every file and folder a person would see, and what is in it."""
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "folder"
            for path in sorted(folder.rglob("*")) if not path.name.startswith(".")}


def use(one: Browser, run: Callable, videos: Path, plex: Path, inside: tuple[str, str]) -> None:
    """The first visit up to an undone rename and move. `inside` is what the app calls `videos` and `plex`."""
    own, library = f"{inside[0]}/MediaSleuthID", inside[1]
    ok("a first visit leads to the login page", one.ask("/")[:2] == (303, "/account"))
    ok("another website is refused", one.ask("/", Host="evil.example")[0] == 403)
    ok("the login is made", one.ask("/account", {"username": "Trial", "password": PASSWORD, "again": PASSWORD})[0] == 303)
    ok("the attached folder is offered by its name", re.search(r">\s*Plex\s*<", one.ask("/browse?use=finished")[2]))
    beside = urllib.parse.quote(library.rpartition("/")[0], safe="")
    ok("the place that holds it can't be opened", one.ask(f"/browse?use=finished&path={beside}")[0] == 403)
    ok("nor chosen", one.ask("/settings", {"section": "finished", "folder": library.rpartition("/")[0]})[0] == 403)
    ok("Input is in the videos folder and Finished is the library",
       one.ask("/setup/folders", {"input": f"{own}/Input", "finished": library})[:2] == (303, "/setup/keys"))
    ok("a made-up key is saved", one.ask("/settings", {"section": "keys", "tmdb_key": MADE_UP["tmdb_key"]})[0] == 200)
    run("python", "-c", SEED, given=json.dumps({
        "show": SHOW, "titles": TITLES, "subtitles": {number: subtitles(number) for number in TITLES}}))

    def video(number: int, to: Path, at: str) -> None:
        to.parent.mkdir(parents=True, exist_ok=True)
        run("ffmpeg", "-v", "error", "-f", "srt", "-i", "-", "-f", "lavfi", "-i", f"color=c=black:s=160x120:d={225 + number}:r=1",
            "-map", "1:v", "-map", "0:s", "-c:v", "mpeg4", "-c:s", "srt", at, given=subtitles(number))
    season = f"TV Shows/{SHOW}/Season 01"
    names = {number: f"{season}/{SHOW} - S01E{number:02d} - {title}.mkv" for number, title in TITLES.items()}
    disc = "Input/Night Show S1 D1/t00.mkv"
    for number, wrong in ((1, 2), (2, 1)):  # each has the other's name
        video(number, plex / names[wrong], f"{library}/{names[wrong]}")
    video(3, videos / "MediaSleuthID" / disc, f"{own}/{disc}")
    before = files(plex), files(videos)

    ok("Fix names takes a show in the library",
       one.ask("/settings", {"section": "names", "folder": f"{library}/TV Shows/{SHOW}"})[:2] == (303, "/fix"))
    one.press("/fix", "/fix/match")
    until("it finds both wrong names", lambda: "Names to fix (2)" in one.ask("/fix")[2])
    checked = one.press("/fix", "/fix/check")[2]
    one.press(checked, "/fix/approve")
    swapped = before[0] | {names[1]: before[0][names[2]], names[2]: before[0][names[1]]}
    until("the two files get each other's names", lambda: files(plex) == swapped)
    until("the page says so", lambda: "2 files renamed" in one.ask("/fix?renamed=1")[2])
    one.press("/fix?renamed=1", "/history/undo-names")
    until("undo gives the old names back", lambda: files(plex) == before[0])

    one.ask("/go", {})
    until("the disc's file is matched", lambda: "S01E03" in one.ask("/review")[2])
    checked = one.press("/review", "/review/check")[2]
    one.press(checked, "/review/approve")
    until("it moves to the library under its name", lambda: names[3] in files(plex) and disc not in files(videos / "MediaSleuthID"))
    until("the move is done", lambda: 'action="/history/undo"' in one.ask("/moves")[2])
    one.press("/moves", "/history/undo")
    until("undo brings it back, and nothing else changed", lambda: (files(plex), files(videos)) == before)
    ok("the videos folder has no Plex folder", not (videos / "Plex").exists())


def main(image: str) -> None:
    docker("tag", image, f"{OURS}:latest")
    commands = [line.strip().replace(ONLINE, f"file://{urllib.parse.quote(str(HOME))}/")
                for line in (HOME / "docker/README.md").read_text().partition("## Install")[2].partition("\n## ")[0].splitlines()
                if line.startswith("       ")]
    ok("the directions have four commands", len(commands) == 4)
    with tempfile.TemporaryDirectory() as made:
        place, videos, plex = Path(made) / "mediasleuthid", Path(made) / "my videos", Path(made) / "drive/plex"
        plex.mkdir(parents=True)

        def sh(command: str, right: bool = True, given: str | None = None, **env: str) -> str:
            done = subprocess.run(["sh", "-c", command], cwd=place if place.exists() else made, capture_output=True, text=True,
                                  input=given, env=os.environ | env)
            if right != (done.returncode == 0):
                raise SystemExit(f"FAIL  {command} ended with {done.returncode}\n{done.stdout}\n{done.stderr}"
                                 f"\n{docker('logs', NAME, check=False)}")
            return done.stdout + done.stderr

        def run(*words: str, given: str) -> None:
            done = subprocess.run(["docker", "compose", "exec", "-T", NAME, *words], cwd=place, capture_output=True, text=True,
                                  input=given)
            ok(f"{words[0]} works in the container {done.stderr[-2000:]}".strip(), done.returncode == 0)

        def answers() -> bool:
            try:
                return Browser().ask("/signin")[0] < 400
            except (OSError, http.client.HTTPException):
                return False

        *prepare, start = commands
        for command in prepare:
            sh(command)
        settings, compose = place / ".env", place / "compose.yml"
        text = settings.read_text()
        for name, value in (("VIDEOS", str(videos)), ("PUID", str(os.getuid())), ("PGID", str(os.getgid()))):
            text = re.sub(rf"(?m)^{name}=.*$", f"{name}={value}", text)
        settings.write_text(text)
        example = "      # - {type: bind, source: /mnt/library/plex,"
        ok("compose.yml has the example of another folder", compose.read_text().count(example) == 1)
        compose.write_text(compose.read_text().replace(example, f'      - {{type: bind, source: "{plex}",'))
        try:
            sh(start, right=False)
            ok("a videos folder that doesn't exist is an error, and isn't made", not videos.exists())
            videos.mkdir()

            sh(start, PUID="4321", PGID="4321")
            until("as another user, the app says why it can't start",
                  lambda: "set PUID and PGID" in docker("logs", NAME, check=False))
            sh(start, PUID="0", PGID="0")
            until("it refuses to run as root", lambda: "not as root" in docker("logs", NAME, check=False))

            sh(start)
            until("the app answers", answers, 60)
            ok(f"as user {os.getuid()}", docker("exec", NAME, "id", "-u").strip() == str(os.getuid()))
            try:
                plain = http.client.HTTPConnection("127.0.0.1", 8484, timeout=10)
                plain.request("GET", "/account", headers={"X-Forwarded-Proto": "https"})
                plain.getresponse()
                ok("plain http isn't answered", False)
            except (OSError, http.client.HTTPException):
                ok("plain http isn't answered", True)
            one = Browser()
            use(one, run, videos, plex, ("/videos", "/library/Plex"))
            until("the container says it is healthy", lambda: healthy(NAME))

            certificate = (place / "secret/https.pem").read_bytes()
            subprocess.run(["docker", "build", "--quiet", "--tag", f"{OURS}:latest", "-"], check=True, text=True,
                           input=f"FROM {image}\nLABEL made.up=newer\n")
            sh(start)  # `docker compose pull` would bring the published version, not this one
            until("a newer version answers", answers, 60)
            ok("it is the newer one", "newer" in docker("inspect", "--format", "{{json .Config.Labels}}", NAME))
            ok("the login and folders are still there", "Sign out" in one.ask("/settings")[2])
            ok("with the same certificate", (place / "secret/https.pem").read_bytes() == certificate)
            sh("docker compose restart")
            until("it answers after a restart", answers, 60)
            leaked = [str(path) for folder in (place, videos, plex) for path in folder.rglob("*")
                      if path.is_file() and path.suffix != ".mkv" and MADE_UP["tmdb_key"].encode() in path.read_bytes()]
            ok("the key can't be read in any file, nor in the log",
               not leaked and MADE_UP["tmdb_key"] not in docker("logs", NAME))
        finally:
            sh("docker compose down")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
