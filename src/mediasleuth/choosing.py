"""Choosing a show, an episode, a movie or a name by hand, for the Review and Fix names pages."""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import Response
from starlette.datastructures import FormData

from .episode_list import known, shelves
from .fixes import Change
from .home import length_text
from .media import read_duration
from .lengths import Lengths
from .models import Movie, Pick, ReviewRow, VideoFile
from .movies import _MUCH_SHORTER
from .names import edition_from, guesses_from, movie_guesses, part_of
from .naming import LONGEST_EDITION, MOST_PARTS, BadEdition, CannotName, movie_path
from .pictures import FRAMES, Pictures
from .review import Item, Planned, clue_lines, describe, dialogue_lines, is_movie, pick_of, reason_of, screen_lines
from .store import Store
from .subvault import NAME as SUBVAULT
from .tmdb import ServiceError, Tmdb


KEEP_A_DAY = "private, max-age=86400"
FILM_ICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 18"><path fill="none" stroke="#8a7a66" d="M11 5h10v8H11z'
              'M13 5v8M19 5v8"/></svg>')  # a strip of film, for a video that can't be read
NO_PICTURE = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180"><rect width="320" height="180" fill="#0b0e14"/>'
              '<text x="160" y="96" text-anchor="middle" font-family="sans-serif" font-size="18" fill="#fff">'
              'No picture available</text></svg>')


def save_ticks(store: Store, form: FormData, items: Callable[[Collection[int]], Sequence[Item]]
               ) -> tuple[list[int], list[int]]:
    """Remember the form's ticks. Returns the ticked files, and those whose match is newer."""
    shown = {int(id) for id in form.getlist("row") if str(id).isdigit()}
    # one box can stand for several files
    ticks = {int(id) for ids in form.getlist("tick") for id in str(ids).split() if id.isdigit()} & shown
    fresh = [item for item in items(shown) if form.get(f"seen-{item.id}") == item.seen]
    store.set_ticked({item.id: None if (item.id in ticks) == item.default else item.id in ticks
                      for item in fresh if item.can_tick})
    stale = ticks - {item.id for item in fresh}
    return sorted(ticks - stale), sorted(stale)


def stale_or_none(stale: Sequence[int]) -> str:
    return ("The match for an included file has changed. Look at it again." if stale
            else "Select at least one file first.")


class Unanswered(CannotName):
    """The question about the movie has no answer."""


def question_of(error: Exception, movie: bool) -> str:
    """Which question of the page a problem is about, or empty."""
    if not isinstance(error, CannotName):
        return ""
    if not movie:
        return "episode"
    return "movie" if isinstance(error, Unanswered) else "edition" if isinstance(error, BadEdition) else "is"


def find_row(rows: Sequence[ReviewRow], id: int) -> ReviewRow:
    for row in rows:
        if row.id == id:
            return row
    raise HTTPException(404, "That file isn't on the review list any more.")


def sources(store: Store, item: Item) -> list[str]:
    """The services that gave the subtitles this match was compared with."""
    result, show = item.row.result, item.row.group.get("tmdb_id")
    if not result.episode or not result.dialogue:
        return []
    saved = store.get_references(result.episode.tmdb_id if is_movie(item.row) else show, result.episode.code)
    return sorted({SUBVAULT if known.release.startswith(SUBVAULT + " ") else "OpenSubtitles" for known in saved}, reverse=True)


def reason(store: Store, item: Item) -> str:
    if item.row.pick or item.row.result.episode and not item.guesses:
        return item.why
    return reason_of(item.row.result, store.get_clues(item.row.file))


def open_item(store: Store, tmdb: Tmdb, item: Item, approved: Mapping[str, Path],
              others: Sequence[Item | Change] = ()) -> dict:
    """What the page of one file shows: pictures, clues, and the episodes to choose from."""
    row = item.row
    episodes, problem = [], ""
    try:
        episodes = [e for season in row.group["seasons"]
                    for e in tmdb.episodes(row.group["tmdb_id"], season)]
    except ServiceError as error:
        problem = str(error)
    clues = store.get_clues(row.file)
    first = [*(row.pick.episodes[:1] if row.pick else ()), *item.guesses]
    guesses = list(dict.fromkeys(e.code for e in first))
    about = known(item, others, {code.partition("-pt")[0] for code in approved})
    return {"id": row.id, "file": row.file.path.name, "problem": problem, "question": _question(item),
            "guesses": [e for code in guesses for e in episodes if e.code == code],
            "shelves": shelves(episodes, guesses, row.file.path.name, about),
            "notes": {**about.given_up, **about.taken}, "seasons": len(row.group["seasons"]),
            "chosen": [e.code for e in _answer(item)], "suggested": _suggested(item),
            "clues": clue_lines(row.result, clues, episodes, row.group["missing_references"]),
            "typed": row.pick.typed if row.pick else "",
            "part": row.pick.part if row.pick else row.result.part, "parts": range(1, MOST_PARTS + 1),
            "lines": dialogue_lines(clues.text) if clues else [],
            "frames": range(1, FRAMES + 1) if row.result.duration_s else ()}


def _answer(item: Item) -> tuple:
    """What is chosen when the file is opened. Nothing for an Unsure file, so no guess is saved by habit."""
    if item.row.pick:
        return item.row.pick.episodes
    return item.guesses[:1] if item.kind in ("Strong", "Likely") else ()


def _question(item: Item) -> str:
    """What the page asks about: the user's choice or the best guess. Empty if there is neither."""
    pick = item.row.pick
    if pick:
        return "" if pick.typed or not pick.episodes else describe(pick)
    return item.guesses[0].label if item.guesses else ""


def _suggested(item: Item) -> str:
    """What "I don't know" would say no to."""
    pick = item.row.pick
    if pick:
        return "" if pick.typed or pick.part else " + ".join(e.short for e in pick.episodes)
    return item.guesses[0].short if item.guesses else ""


def _say_no(store: Store, row: ReviewRow) -> None:
    store.add_history("rejected", row.file.path.name, f"Not {describe(pick_of(row))}")
    store.reject([row.id])


def choose(store: Store, tmdb: Tmdb, row: ReviewRow, form: FormData,
           check: Callable[[Pick], object]) -> None:
    """Save the form's choice. `check` raises CannotName or ServiceError if it can't be a name."""
    code, typed = str(form.get("episode", "")), str(form.get("typed", "")).strip()
    if code == "unknown":
        return _say_no(store, row)
    if code not in ("", "typed") and row.pick and typed == row.pick.typed:
        typed = ""  # the field still holds the name chosen before
    chosen = _choice(tmdb, row, code, typed, form.get("next") == "1")
    if form.get("split") == "1" and not chosen.typed:
        part = str(form.get("part", ""))
        if not (part.isascii() and part.isdigit()):
            raise CannotName("Choose which part this is.")
        chosen = replace(chosen, part=int(part))
    check(chosen)
    store.set_pick(row.id, chosen)
    name = " + ".join(e.code for e in chosen.episodes) or f"“{chosen.typed}”"
    name += f", part {chosen.part}" if chosen.part else ""
    store.add_history("chosen", row.file.path.name, f"You chose {name}")


def _choice(tmdb: Tmdb, row: ReviewRow, code: str, typed: str, with_next: bool) -> Pick:
    if code in ("", "typed"):
        if not typed:
            raise CannotName("Choose an episode, or type a name.")
        return Pick(typed=typed)
    if typed:
        raise CannotName("Choose an episode or type a name, not both.")
    offered = [e for season in row.group["seasons"] for e in tmdb.episodes(row.group["tmdb_id"], season)]
    found = [e for e in offered if e.code == code]
    if not found:
        raise CannotName("That episode isn't in the seasons chosen for this file.")
    if with_next:
        after = [e for e in offered if (e.season, e.number) == (found[0].season, found[0].number + 1)]
        if not after:
            raise CannotName("There is no next episode in that season.")
        found += after
    return Pick(tuple(found))


def open_movie(store: Store, tmdb: Tmdb, item: Item, approved: Callable[[int], dict[str, Path]],
               q: str = "") -> dict:
    """What _choose_movie.html shows. Without `q`, it searches for what the file's name says."""
    row, pick, problem = item.row, item.row.pick, ""
    guess = next(iter(guesses_from(row.file.names)), None)
    edition = pick.edition if pick else edition_from(row.file.names)
    known = [*(pick.episodes if pick else ()), *item.guesses]
    chosen = next(iter(_answer(item)), None)
    movies = {movie.tmdb_id: {"id": movie.tmdb_id, "label": movie.label, "overview": movie.overview}
              for movie in known}
    try:
        found = tmdb.search_movie(q or guess.title, None if q else guess.year) if q or guess else []
        if q and not found:  # a year typed after the title finds nothing on TMDB
            found = [one for typed in movie_guesses(q) for one in tmdb.search_movie(typed.title, typed.year)]
        if q and not found:
            problem = f"TMDB has no movie called “{q}”."
        for one in found:
            movies.setdefault(one["id"], {"id": one["id"], "overview": one["overview"], "label": Movie(
                one["id"], one["name"], one["year"], "", None).label})
    except ServiceError as error:
        problem = str(error)
    for id, movie in movies.items():  # a show can have the same number
        [code] = Pick((Movie(id, "", None, "", None),), edition=edition).codes
        movie["finished"] = any(done == code or done.startswith(f"{code}-pt") for done in approved(id))
    short = row.result.reason == _MUCH_SHORTER and not pick
    clues, part = store.get_clues(row.file), pick.part if pick else part_of(row.file.path.stem)
    return {"id": row.id, "file": row.file.path.name, "problem": problem, "movies": list(movies.values()),
            "question": _question(item), "known": [movie.tmdb_id for movie in known], "searched": bool(q),
            "chosen": chosen.tmdb_id if chosen else known[0].tmdb_id if short and known else None, "short": short,
            "lasts": length_text(row.result.duration_s),
            "movie_lasts": length_text((getattr(known[0], "runtime_min", None) or 0) * 60) if known else "", "suggested": _suggested(item),
            "clues": clue_lines(row.result, clues, (), row.group["missing_references"], movie=True),
            "typed": pick.typed if pick else "", "part": part, "edition": edition, "longest_edition": LONGEST_EDITION,
            "what": "extra" if pick and pick.typed else "part" if part else
                    "" if short else "whole",
            "parts": range(1, MOST_PARTS + 1), "q": q or (guess.title if guess else ""),
            "lines": dialogue_lines(clues.text) if clues else [],
            "screen": screen_lines(clues) if clues else [],
            "frames": range(1, FRAMES + 1) if row.result.duration_s else ()}


def answers(form: FormData) -> dict:
    """What a refused form for a movie had filled in, over what open_movie says."""
    movie, part = str(form.get("movie", "")), str(form.get("part", ""))
    return {"chosen": int(movie) if movie.isascii() and movie.isdigit() else None, "what": str(form.get("is", "")),
            "typed": str(form.get("typed", "")).strip(), "edition": _sent_edition(form)} | (
                {"part": int(part)} if part.isascii() and part.isdigit() else {})


def _sent_edition(form: FormData) -> str:
    """What was typed, or the name inside Plex's label if that was pasted."""
    typed = " ".join(str(form.get("edition", "")).split())
    return edition_from([typed]) if typed.lower().startswith("{edition-") else typed


def new_search(row: ReviewRow, form: FormData) -> str:
    """The text to search for, when the Enter key sent the form after it was changed."""
    q = str(form.get(f"q-{row.id}", "")).strip()
    return q if not form.get("use") and q != str(form.get(f"q-was-{row.id}", "")).strip() else ""


def choose_movie(store: Store, tmdb: Tmdb, row: ReviewRow, form: FormData) -> None:
    """Save the form's choice. Raises CannotName or ServiceError if it can't be used."""
    sent, what = str(form.get("movie", "")), form.get("is")
    if sent == "unknown":
        return _say_no(store, row)
    typed = str(form.get("typed", "")).strip() if what == "extra" else ""
    part = str(form.get("part", "")) if what == "part" else ""
    if not what and row.result.reason == _MUCH_SHORTER:
        raise CannotName("Choose whether this is the whole movie, one part of it or an extra.")
    if not (sent.isascii() and sent.isdigit()):
        raise Unanswered("Choose which movie this extra belongs to." if what == "extra" else "Choose a movie.")
    if what == "part" and not (part.isascii() and part.isdigit()):
        raise CannotName("Choose which part this is.")
    if what == "extra" and not typed:
        raise CannotName("Type a name for the extra.")
    known = [*(row.pick.episodes if row.pick else ()), row.result.episode, row.result.runner_up]
    movie = next((movie for movie in known if movie and movie.tmdb_id == int(sent)), None)
    chosen = Pick((movie or tmdb.movie(int(sent)),), typed, int(part) if part else None,
                  _sent_edition(form))
    movie_path(chosen.episodes[0], row.file.path.suffix, typed, chosen.part, edition=chosen.edition)
    store.set_pick(row.id, chosen)
    store.add_history("chosen", row.file.path.name, f"You chose {describe(chosen)}")


def frame(pictures: Pictures, row: ReviewRow, number: int) -> Response:
    if not 1 <= number <= FRAMES or not row.result.duration_s:
        raise HTTPException(404, "There is no such picture.")
    file = row.file
    try:
        return picture(pictures.make(file.path, file.size, file.mtime_ns, number, row.result.duration_s))
    except OSError:
        raise HTTPException(404, "Couldn't read a picture from this file.") from None


def frame_there(pictures: Pictures, plan: Planned) -> Response:
    """The file that already has the name, at the moment of the new file's own picture on the same page. A file that
    ends before that is shown at the same share of its length."""
    path, old, share = plan.destination, plan.existing, 2 / (FRAMES + 1)
    length = plan.item.row.result.duration_s
    try:
        try:
            if not length:
                raise OSError("The new file's length isn't known")
            return picture(pictures.make_at(path, old.size, old.mtime_ns, length * share))
        except OSError:
            if not (own := read_duration(path)):
                raise
            return picture(pictures.make_at(path, old.size, old.mtime_ns, own * share))
    except OSError:
        return Response(NO_PICTURE, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


def picture_since(pictures: Pictures, lengths: Lengths, saved_as: tuple[Path, int, int],
                  places: Sequence[tuple[Path | None, int]]) -> Response:
    """The picture of a file that got a new name or place. If none is saved, it is made from the file where it is now:
    the first of `places` that holds it, each with the file's time there."""
    if (found := pictures.get(*saved_as, 2)) is not None:
        return picture(found)
    _, size, _ = saved_as
    for place, mtime_ns in places:
        try:
            if place is None or ((info := place.stat()).st_size, info.st_mtime_ns) != (size, mtime_ns):
                continue
            if seconds := lengths.one(VideoFile(place, "", size, mtime_ns)):
                return picture(pictures.make(*saved_as, 2, seconds, now_at=place))
        except OSError:
            continue
    return Response(FILM_ICON, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


def picture(found: bytes | None) -> Response:
    """A picture the browser may keep for a day. Its address changes with the file."""
    if found is None:
        raise HTTPException(404, "There is no such picture.")
    return Response(found, media_type="image/jpeg", headers={"Cache-Control": KEEP_A_DAY})


def show_choices(store: Store, tmdb: Tmdb, folder: str, guess: str, seasons: Collection[int | None],
                 q: str = "", show_id: int | None = None, error: str = "") -> dict:
    """What group.html shows. `folder` is what the choice is saved under."""
    choice = store.get_choice(folder)
    if choice and choice.get("kind") == "movie":
        choice = None
    shows, listed, episodes, show, picked = [], [], [], None, set()
    try:
        if choice and not q:
            show = {"id": choice["tmdb_id"], "name": choice["show"], "year": None}
            picked = set(choice["seasons"])
        else:
            shows = tmdb.search_show(q or guess)
            show = next((s for s in shows if s["id"] == show_id), shows[0] if shows else None)
            picked = set(seasons)
        if show:
            listed = tmdb.seasons(show["id"])
            for season in listed:  # also saves the list, so it works without a key later
                if season["number"] in picked:
                    episodes += tmdb.episodes(show["id"], season["number"])
    except ServiceError as problem:
        error = error or str(problem)
    return {"q": q or guess, "shows": shows, "show": show, "seasons": listed, "picked": picked,
            "episodes": episodes, "error": error}


def save_show(store: Store, tmdb: Tmdb, folder: str, tmdb_id: int, show: str,
              seasons: Sequence[int]) -> str:
    """Returns what is wrong with the choice, if anything."""
    if not seasons:
        return "Choose at least one season."
    try:  # every season, since credits are judged against the whole show
        for season in {s["number"] for s in tmdb.seasons(tmdb_id)} | set(seasons):
            tmdb.episodes(tmdb_id, season)
    except ServiceError as error:
        return str(error)
    store.set_choice(folder, {"tmdb_id": tmdb_id, "show": show, "seasons": sorted(set(seasons))})
    return ""
