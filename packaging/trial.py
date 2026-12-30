"""Try the built package with made-up videos, the way a server would run it.

    python packaging/trial.py IMAGE

Needs docker, and only the standard library. Everything is made in a temporary folder and removed afterwards.
"""

import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

NAME, PORT, HOST = "mediasleuth-trial", 18484, "umbrel.local:8484"
GIVEN = "My made-up & test"  # the folder with videos, as it is called outside the container
LIMITS = ("--memory", "2g", "--cpu-shares", "512", "--init", "--user", "1000:1000",
          "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true")
SAID = "The quick brown fox jumps over the lazy dog. Every ship in the harbor waited for the morning tide."
MADE_UP = {"tmdb_key": "MADEUPTMDBKEY", "os_key": "MADEUPOSKEY", "os_login": "none"}
PASSWORD = "correct horse battery"


def docker(*words: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *words], capture_output=True, text=True)
    if check and done.returncode:
        raise SystemExit(f"docker {' '.join(words)}\n{done.stdout}\n{done.stderr}")
    return done.stdout + done.stderr


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


class Browser:
    """Speaks as the server's gateway does for a browser."""

    def __init__(self):
        self.cookie, self.open = "", urllib.request.build_opener(NoRedirect).open

    def ask(self, path: str, form: dict | None = None, host: str = HOST, scheme: str = "https"):
        body = urllib.parse.urlencode(form).encode() if form is not None else None
        headers = {"Host": host, "X-Forwarded-Proto": scheme, "Origin": f"{scheme}://{host}", "Cookie": self.cookie}
        try:
            answer = self.open(urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", body, headers), timeout=30)
        except urllib.error.HTTPError as error:
            answer = error
        if cookie := answer.headers.get("Set-Cookie"):
            assert "secure" in cookie.lower(), "the cookie isn't marked Secure"
            self.cookie = cookie.partition(";")[0]
        return answer.status, answer.headers.get("Location", ""), answer.read().decode()


def ok(what: str, right: object) -> None:
    print(f"{'ok  ' if right else 'FAIL'}  {what}", flush=True)
    if not right:
        print(docker("logs", NAME, check=False))
        raise SystemExit(1)


def start(image: str, place: Path) -> None:
    docker("run", "--detach", "--name", NAME, *LIMITS, "--publish", f"127.0.0.1:{PORT}:8484",
           "--env", "MEDIASLEUTH_NAME=Umbrel", "--env", "MEDIASLEUTH_GATEWAY=umbrel",
           *(word for name, inside in (("data", "data"), ("secret", "secret"), (GIVEN, "videos"))
             for word in ("--volume", f"{place / name}:/{inside}")), image)
    for _ in range(60):
        if docker("inspect", "--format", "{{.State.Running}}", NAME).strip() != "true":
            ok("the app keeps running", False)
        try:
            if Browser().ask("/signin")[0] < 400:
                return
        except OSError:
            pass
        time.sleep(1)
    ok("the app answers within a minute", False)


def healthy(name: str) -> bool:
    for _ in range(60):
        if docker("inspect", "--format", "{{.State.Health.Status}}", name).strip() == "healthy":
            return True
        time.sleep(1)
    return False


def stop() -> str:
    logs = docker("logs", NAME, check=False)
    docker("stop", "--time", "30", NAME)
    docker("rm", NAME)
    return logs


def words_heard(speech: str) -> str:
    """What the listening worker heard, from what it printed."""
    return " ".join(line[2] for line in json.loads(speech.strip().splitlines()[-1])).lower().strip()


def heard_enough(heard: str) -> bool:
    """The made-up voice is hard to follow, so three of these are enough."""
    return sum(word in heard for word in ("fox", "lazy dog", "ship", "harbor", "morning")) > 2


def readers(image: str, videos: Path) -> None:
    """ffmpeg, reading text on screen and listening, without any network."""
    def run(*words: str) -> tuple[str, float]:
        began = time.monotonic()
        said = subprocess.run(["docker", "run", "--rm", "--network", "none", *LIMITS, "--volume", f"{videos}:/videos",
                               image, *words], capture_output=True, text=True)
        if said.returncode:
            raise SystemExit(f"{words}\n{said.stdout}\n{said.stderr}")
        return said.stdout, time.monotonic() - began

    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=640x480:d=30:r=5",
        "-f", "lavfi", "-i", f"flite=text='{SAID}'",
        "-vf", "drawtext=text='THE HARBOR LIGHT':fontcolor=white:fontsize=48:x=(w-tw)/2:y=(h-th)/2:enable='between(t,4,12)'",
        "-c:v", "mpeg4", "-c:a", "aac", "/videos/made-up.mkv")
    screen, seconds = run("python", "-m", "mediasleuth.worker", "screen", "/videos/made-up.mkv")
    ok(f"reads the title on screen, in {seconds:.0f} s", "HARBOR" in screen.upper())
    print(f"      {json.loads(screen)[1]}")
    speech, seconds = run("python", "-m", "mediasleuth.worker", "speech", "/videos/made-up.mkv", "/opt/speech", "1")
    heard = words_heard(speech)
    ok(f"hears what is said, in {seconds:.0f} s", heard_enough(heard))
    print(f"      heard: {heard}")


def main(image: str) -> None:
    ok("runs as an ordinary user", docker("run", "--rm", image, "id", "-u").strip() == "1000")
    with tempfile.TemporaryDirectory() as made:
        place = Path(made)
        for name in ("data", "secret", GIVEN):
            (place / name).mkdir()
        subprocess.run(["sudo", "chown", "-R", "1000:1000", made], check=True)
        subprocess.run(["sudo", "chmod", "755", made], check=True)
        try:
            failed = []
            for part, given in ((readers, place / GIVEN), (try_the_app, place)):  # the second runs either way
                try:
                    part(image, given)
                except SystemExit as problem:
                    print(problem, flush=True)
                    failed.append(part.__name__)
            if failed:
                raise SystemExit(f"failed: {', '.join(failed)}")
        finally:
            docker("rm", "--force", NAME, check=False)
            subprocess.run(["sudo", "chown", "-R", str(os.getuid()), made], check=True)


def pages_during_a_match(one: Browser) -> None:
    cores = docker("exec", NAME, "python", "-c", "import os; from mediasleuth import worker; worker.keep_to_few_cores(); "
                                                 "print(os.cpu_count(), len(os.sched_getaffinity(0)))").split()
    ok(f"reading keeps to {cores[1]} of {cores[0]} cores", int(cores[1]) == min(2, int(cores[0])))
    docker("exec", "--detach", NAME, "sh", "-c", "while nice -n 10 python -m mediasleuth.worker speech /videos/made-up.mkv "
                                                 "/opt/speech 1 >/dev/null 2>&1; do touch /tmp/read; done")
    took = []
    for _ in range(40):
        began = time.monotonic()
        status = one.ask("/settings")[0]
        took.append(time.monotonic() - began if status == 200 else 99)
        time.sleep(0.5)
    ok("a video was read meanwhile", docker("exec", NAME, "ls", "/tmp/read", check=False).strip() == "/tmp/read")
    ok(f"pages open during a match, in {sorted(took)[20]:.2f} s and at most {max(took):.2f}", max(took) < 2)


def try_the_app(image: str, place: Path) -> None:
    start(image, place)
    one = Browser()
    ok("a first visit leads to the login page", one.ask("/")[:2] == (303, "/account"))
    ok("plain http goes to https", one.ask("/", scheme="http")[:2] == (307, f"https://{HOST}/"))
    ok("another website is refused", one.ask("/", host="evil.example")[0] == 403)
    ok("the login is made", one.ask("/account", {"username": "Trial", "password": PASSWORD, "again": PASSWORD})[0] == 303)
    ok("nobody can make a second one", Browser().ask("/account", {
        "username": "Other", "password": PASSWORD, "again": PASSWORD})[1].startswith("/signin"))
    own = "/videos/MediaSleuthID"
    page = html.unescape(re.sub(r"<[^>]*>", "", one.ask("/setup/folders")[2]))
    ok("the shared folder has the name it was given", f"{GIVEN}/MediaSleuthID/Input" in page)
    status, to, _ = one.ask("/setup/folders", {"input": f"{own}/Input", "finished": f"{own}/Finished"})
    ok("the folders are chosen and made", (status, to) == (303, "/setup/keys")
       and docker("exec", NAME, "ls", own).split() == ["Finished", "Input"])
    ok("made-up keys are saved", one.ask("/settings", {"section": "keys", **MADE_UP})[0] == 200)
    logs = stop()

    start(image, place)
    page = one.ask("/settings")[2]
    ok("the container says it is healthy", healthy(NAME))
    ok("the login and the keys are there after a restart", "Saved on your Umbrel" in page and "Enter your keys" not in page)
    time.sleep(2)
    copies = docker("exec", NAME, "ls", "/data/copies").split()
    ok("today's copy of the data was made", len(copies) == 1 and re.fullmatch(r"app-[\d-]+\.db", copies[0]))
    leaked = docker("exec", NAME, "sh", "-c", "grep -rlE 'MADEUP' /data /secret /tmp /videos || true").strip()
    ok("the keys can't be read in any file", leaked == "")
    logs += docker("logs", NAME)
    ok("nor in the log", "MADEUP" not in logs and PASSWORD not in logs)
    print(docker("stats", "--no-stream", "--format", "memory while idle: {{.MemUsage}}", NAME).strip())
    pages_during_a_match(one)
    logs = stop()

    # what a restored backup holds: the copies, but not the live database or the encryption key
    subprocess.run(["sudo", "sh", "-c", f"rm -f {place}/data/app.db {place}/data/app.db-wal {place}/data/app.db-shm "
                                        f"{place}/secret/key"], check=True)
    start(image, place)
    page = one.ask("/settings")[2]
    ok("after a restore the folders and login are back", "MediaSleuthID" in page and "Sign out" in page)
    ok("and the app asks for the keys again", "Enter your keys again" in page)
    stop()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
