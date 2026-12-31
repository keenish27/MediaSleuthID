"""The three looks. One set of pages serves them all; a look brings only colors, icons and drawings."""

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from markupsafe import Markup, escape

STATIC = Path(__file__).parent / "static"


@dataclass(frozen=True)
class Look:
    slug: str
    name: str
    line: str


LOOKS = (
    Look("case-board", "The Case Board", "Photos, folders and red string on a detective’s wall."),
    Look("night-shift", "Night Shift", "One warm lamp in a blue night."),
    Look("paperback", "The Paperback", "A 1950s mystery cover, cut from paper."))
DEFAULT = LOOKS[0].slug
STEPS = (("Match", "match"), ("Review", "review"), ("New names", "check-names"))
CLUES = (("title-card", "Title card"), ("credits", "Credits"), ("what-is-said", "What is said"),
         ("length", "Length"))


def look_of(value: str | None) -> Look:
    return next((look for look in LOOKS if look.slug == value), LOOKS[0])


def _version() -> str:
    """Changes with the files, so a browser never keeps old ones."""
    found = hashlib.sha256()
    for path in sorted(path for path in STATIC.rglob("*") if path.is_file()):
        found.update(path.read_bytes())
    return found.hexdigest()[:12]


VERSION = _version()


@cache
def _icons(slug: str) -> dict:
    return json.loads((STATIC / slug / "icons.json").read_text())


def _slug(text: str) -> str:
    return re.sub(r"\W+", "-", text.lower()).strip("-")


class Kit:
    """What the pages draw with, in one look. The drawings come from the app's own files."""

    clue_names = CLUES

    def __init__(self, look: Look, shown: Callable[[object], str] = str):
        self.shown = shown  # how a path is written
        self.look = look
        self._icons = _icons(look.slug)
        self.logo = Markup(self._icons["logo"])

    def file(self, name: str, look: Look | None = None) -> str:
        return f"/static/{(look or self.look).slug}/{name}?v={VERSION}"

    def shared(self, name: str) -> str:
        return f"/static/{name}?v={VERSION}"

    def live(self, seconds: int) -> Markup:
        """For the head of a page that shows work going on: it brings itself up to date. Without scripts it loads again."""
        return Markup('<script src="{0}" data-seconds="{1}" defer></script>'
                      '<noscript><meta http-equiv="refresh" content="{1}"></noscript>').format(self.shared("live.js"), seconds)

    def ticks(self) -> Markup:
        return Markup('<script src="{}" defer></script>').format(self.shared("ticks.js"))

    def folds(self) -> Markup:
        """For the head of a page with groups of files that fold away."""
        return Markup('<script src="{}" defer></script>').format(self.shared("folds.js"))

    def pattern(self) -> Markup:
        return Markup('<script src="{}" defer></script>').format(self.shared("pattern.js"))

    def clock(self) -> Markup:
        """For the head of a page that names a moment."""
        return Markup('<script src="{}" defer></script>').format(self.shared("clock.js"))

    def icon(self, name: str, cls: str = "") -> Markup:
        return Markup('<svg class="ic {}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">{}</svg>'
                      ).format(cls, Markup(self._icons["icon"][name]))

    def sure(self, kind: str, word: str = "") -> Markup:
        return Markup('<span class="sure s-{}">{}<span>{}</span></span>').format(
            _slug(kind), Markup(self._icons["sure"][kind]), word or kind)

    def clue(self, kind: str, state: str) -> Markup:
        return Markup(self._icons["clue"][f"{kind} {state}"])

    def clues(self, marks: Sequence[tuple[str, str]]) -> Markup:
        return Markup('<span class="clues" aria-hidden="true">{}</span>').format(
            Markup("").join(self.clue(kind, state) for kind, state in marks))

    def art(self, name: str, width: int, height: int, look: Look | None = None) -> Markup:
        """A drawing that needs no words, in its light or dark version."""
        return Markup('<picture><source media="(prefers-color-scheme:dark)" srcset="{}">'
                      '<img src="{}" alt="" width="{}" height="{}"></picture>').format(
            self.file(f"art/{name}-dark.svg", look), self.file(f"art/{name}.svg", look), width, height)

    def preview(self, look: Look) -> Markup:
        return self.art("band-a", 1100, 340, look)

    def name(self, text: object) -> Markup:
        """A file or folder name that may break after _ or /, but not inside "Season 01"."""
        safe = str(escape(self.shown(text)))
        first = re.match(r"/[^/]+", safe)
        start, rest = (first[0], safe[len(first[0]):]) if first else ("", safe)
        rest = re.sub(r"([_/])", r"\1<wbr>", rest)
        rest = re.sub(r"(Season \d+)", r'<span class="nb">\1</span>', rest)  # copied, it is the same text
        return Markup((f'<span class="nb">{start}</span>' if start else "") + rest)

    def path(self, text: object) -> Markup:
        return Markup("<code>{}</code>").format(self.name(text))

    def steps(self, now: int, last: str = "Move") -> Markup:
        """Where you are, from 1 to 4. 5 means everything is finished."""
        names = (*STEPS, (last, _slug(last)))
        items = []
        for number, (name, icon) in enumerate(names, 1):
            state = "done" if number < now else "now" if number == now else "next"
            check = Markup('<span class="ck">{}</span>').format(self.icon("check")) if number < now else ""
            items.append(Markup(
                '<li class="{}"{}><span class="sg">{}{}</span><span class="sw"><span class="n">{}</span> {}{}'
                "</span></li>").format(
                state, Markup(' aria-current="step"') if number == now else "", self.icon(icon), check,
                number, name, Markup('<span class="vh">, finished</span>') if number < now else ""))
        line = "Done" if now > 4 else Markup("Step {} of 4: <b>{}</b>").format(now, names[now - 1][0])
        return Markup('<div class="stepbox"><ol class="steps" aria-label="Steps">{}</ol>'
                      '<p class="stepline" aria-hidden="true">{}</p></div>').format(Markup("").join(items), line)

    def tip(self, label: str, parts: Sequence[tuple], number: str = "") -> Markup:
        """A question mark that opens a short text. Each part is a heading with a text or a list."""
        id, body = f"tip-{_slug(label)}{number}", Markup("")
        for heading, text in parts:
            if isinstance(text, str):
                text = Markup("<span>{}</span>").format(text)
            else:
                text = Markup('<span class="tl" role="list">{}</span>').format(Markup("").join(
                    Markup('<span class="tr" role="listitem">{}<span><b>{}:</b> {}</span></span>').format(*line)
                    for line in text))
            body += Markup("<strong>{}</strong>{}").format(heading, text)
        return Markup(
            '<span class="tipwrap"><button type="button" class="tip" popovertarget="{0}" '
            'aria-label="Help: {1}">{2}</button><span class="tipbox" id="{0}" popover role="note">{3}'
            '<button type="button" class="btn small" popovertarget="{0}" popovertargetaction="hide">Close'
            "</button></span></span>").format(id, label, self.icon("help"), body)

    def sure_tip(self, *more: tuple, label: str = "How sure and clues", number: object = "") -> Markup:
        def mark(kind: str) -> Markup:
            return Markup(self._icons["sure"][kind])

        return self.tip(label, [
            ("How sure", [
                (mark("Strong"), "Strong", "a clear clue, or two that agree."),
                (mark("Likely"), "Likely", "one clue points to this answer, but nothing confirms it."),
                (mark("Unsure"), "Unsure", "the clues are missing, tied or disagree.")]),
            ("Clues", [
                (self.clue("title-card", "full"), "Full", "settles it by itself."),
                (self.clue("title-card", "half"), "Half", "points to this answer, but isn’t enough alone."),
                (self.clue("title-card", "none"), "Empty",
                 "no help. Nothing was found, it fits several answers, or it wasn’t needed."),
                (self.clue("title-card", "cross"), "Crossed", "points to another answer.")]),
            *more], str(number))
