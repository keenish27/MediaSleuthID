"""Whether parts of the package should be renewed.

    python3 packaging/newer.py

Lists newer versions, and fails if something should be done: a known flaw has a fix, or the parts are old. Debian's
packages, such as ffmpeg, only get their fixes when all parts are made anew. Needs only the standard library.
"""

import json
import re
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OLD_DAYS = 60
PINNED = re.compile(r"^([\w.-]+)==([\w.]+)", re.MULTILINE)


def ask(address: str, question: dict | None = None) -> dict:
    data = json.dumps(question).encode() if question else None
    request = urllib.request.Request(address, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


def fixed_in(flaw: dict, name: str) -> list[str]:
    """The versions that fix it. Empty while there is no fix."""
    same = re.compile(r"[-_.]+")
    return sorted({event["fixed"] for found in flaw.get("affected", [])
                   if same.sub("-", found["package"]["name"]).lower() == same.sub("-", name).lower()
                   for span in found.get("ranges", []) if span["type"] == "ECOSYSTEM"
                   for event in span["events"] if "fixed" in event})


def check(pinned: dict[str, str], dockerfile: str, today: date, ask=ask) -> tuple[list[str], list[str]]:
    """What to do, and what is only good to know."""
    to_do, to_know = [], []
    made = date.fromisoformat(re.search(r"^ARG PARTS_FROM=(\S+)", dockerfile, re.MULTILINE)[1])
    if (days := (today - made).days) > OLD_DAYS:
        to_do.append(f"The parts are {days} days old. Set PARTS_FROM in the Dockerfile to today")

    asked = [{"package": {"name": name, "ecosystem": "PyPI"}, "version": version} for name, version in pinned.items()]
    answers = ask("https://api.osv.dev/v1/querybatch", {"queries": asked})["results"]
    for (name, version), answer in zip(pinned.items(), answers, strict=True):
        for known in answer.get("vulns", []):
            flaw = ask(f"https://api.osv.dev/v1/vulns/{known['id']}")
            text = f"{name} {version} has a known flaw, {known['id']}: {flaw.get('summary', 'no summary')}"
            if fixes := fixed_in(flaw, name):
                to_do.append(f"{text}. Fixed in {', '.join(fixes)}")
            else:
                to_know.append(f"{text}. There is no fix yet")

    for name, version in pinned.items():
        newest = ask(f"https://pypi.org/pypi/{name}/json")["info"]["version"]
        if newest != version:
            to_know.append(f"{name} {version}: {newest} is out")
    tag, digest = re.search(r"^FROM python:(\S+)@(\S+)", dockerfile, re.MULTILINE).groups()
    general = re.sub(r"^(\d+\.\d+)\.\d+", r"\1", tag)
    if ask(f"https://hub.docker.com/v2/repositories/library/python/tags/{general}")["digest"] != digest:
        to_know.append(f"python {tag}: a newer {general} is out")
    return to_do, to_know


def main() -> None:
    lists = "".join((ROOT / "packaging" / name).read_text() for name in ("constraints.txt", "intel.txt"))
    to_do, to_know = check(dict(PINNED.findall(lists)), (ROOT / "Dockerfile").read_text(), date.today())
    print("Good to know:", *(to_know or ["everything is the newest version"]), sep="\n  ")
    if to_do:
        raise SystemExit("\n  ".join(["To do:", *to_do]))
    print("Nothing has to be done.")


if __name__ == "__main__":
    main()
