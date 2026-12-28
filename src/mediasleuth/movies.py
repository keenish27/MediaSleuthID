"""Decide which movie a file is. No file or network access of its own.

The candidates come from a search on the file's name, so the right movie may not be among
them. Only the title on screen and known subtitles can show that, so a match is strong only
with one of those two.
"""

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePath

from .matching import (CLEAR_DIALOGUE, CLUE_LABELS, FEWEST_WORDS, SIMILAR_LENGTH, SPOKEN_STRONG_DIALOGUE,
                       SPOKEN_STRONG_MARGIN, STRONG_DIALOGUE, STRONG_MARGIN, TOO_LONG, dialogue_score, disagreement,
                       words)
from .models import Clue, FileClues, MatchResult, Movie, Reference, ScreenLine
from .screen import _frames, _plain, credits_allow, credits_fit, title_clue, title_in_name

LENGTH_FITS_MIN = 3.0  # TMDB gives whole minutes, and releases differ a little
TOO_SHORT = 0.6  # of the movie's length
SHORTEST_MOVIE_MIN = 40  # anything shorter may be an extra with a short film's title
References = Mapping[str, Sequence[Reference]]  # by Movie.code

NO_CLUE = "Nothing in the video says which movie this is. This guess comes from its name and length."
NO_LENGTH_FITS = ("None of the movies found has about this length. "
                  "It may be an extra, or one part of a movie.")
_MUCH_SHORTER = "Much shorter than this movie. It may be an extra, or one part of it."
_MUCH_LONGER = "Much longer than this movie. It may hold two."
_MOST_LINES = 8  # of a title
_CREDITS = "The writer and director are those of"
_ORDER = ("title", "credits", "subtitles", "length")


@dataclass(frozen=True)
class _Evidence:
    clues: tuple[Clue, ...]
    allowed: frozenset[str] | None  # movies the credits don't rule out; None without credits
    scores: dict[str, float]  # dialogue in common, for the movies compared

    def of(self, kind: str) -> Clue | None:
        return next((clue for clue in self.clues if clue.kind == kind), None)


def judge(key: str, clues: FileClues, candidates: Sequence[Movie], references: References) -> MatchResult:
    by_code = {movie.code: movie for movie in candidates}
    found = _gather(clues, candidates, references)
    verdict, code, reason = _verdict(clues, candidates, by_code, found)
    others = {c: score for c, score in found.scores.items() if c != code and score > 0}
    runner_up = max(others, key=others.get, default=None)
    return MatchResult(key, by_code.get(code), verdict == "strong", found.scores.get(code, 0.0),
                       by_code.get(runner_up), others.get(runner_up, 0.0), reason, verdict == "likely",
                       found.clues, clues.duration_s)


def next_download(clues: FileClues, candidates: Sequence[Movie], references: References,
                  unavailable: Collection[str]) -> Movie | None:
    """The likeliest movie whose subtitles could settle this file."""
    if len(words(clues.text)) < FEWEST_WORDS:
        return None
    found = _gather(clues, candidates, references)
    verdict, *_ = _verdict(clues, candidates, {movie.code: movie for movie in candidates}, found)
    if verdict == "strong" or found.of("subtitles"):
        return None
    named = {clue.code for clue in found.clues if clue.kind != "length"}
    left = [movie for movie in by_length(clues, candidates)
            if movie.code not in references and movie.code not in unavailable]
    if not worth_hearing(clues, candidates):
        return None
    return min(left, key=lambda movie: movie.code not in named, default=None)


def worth_hearing(clues: FileClues, candidates: Sequence[Movie]) -> bool:
    """Whether to spend time or downloads on it. A short file must fit a movie known to be short."""
    long_enough = clues.duration_s is None or clues.duration_s / 60 >= SHORTEST_MOVIE_MIN
    return any(long_enough or movie.runtime_min for movie in by_length(clues, candidates))


def settle_copies(results: Sequence[MatchResult]) -> list[MatchResult]:
    """Two files can't both be the same movie. A strong match beats a likely one; equals beat no one."""
    settled = []
    for result in results:
        rivals = [other for other in results if other is not result and result.episode
                  and other.episode and other.episode.code == result.episode.code
                  and (other.strong or other.likely and not result.strong)]
        if (result.strong or result.likely) and rivals:
            other = min(rivals, key=lambda rival: (not rival.strong, rival.file_key))
            result = replace(result, strong=False, likely=False,
                             reason=f"Same movie as {_other_name(other.file_key, result.file_key)}")
        settled.append(result)
    return settled


# --- clues

def _gather(clues: FileClues, candidates: Sequence[Movie], references: References) -> _Evidence:
    lines = clues.screen or ()
    titled, allowed = _titled(clues, candidates), None
    found, named = [], None
    if fit := credits_fit(lines, list(candidates)):  # credits that fit nothing at all are ignored
        allowed = fit | credits_allow(lines, list(candidates))
        found.append(_only(candidates, allowed, "credits", _CREDITS))
        named = _by_credits(titled, candidates, fit)
        if named and not found[0]:
            found = [_only([named], fit, "credits", _CREDITS)]
    found.append(_title(clues, titled, named))
    close = {movie.code for movie in candidates if _off_by(clues, movie) <= LENGTH_FITS_MIN}
    if clues.duration_s and any(movie.runtime_min for movie in candidates if movie.code in close):
        found.append(_only(candidates, close, "length", "The length fits only"))
    scores = {movie.code: max(dialogue_score(clues.text, known.srt) for known in references[movie.code])
              for movie in candidates if references.get(movie.code)}
    found = [clue for clue in found if clue]
    if subtitles := _subtitles(clues, candidates, references, scores, {clue.code for clue in found}):
        found.append(subtitles)
    return _Evidence(tuple(sorted(found, key=lambda clue: _ORDER.index(clue.kind))), allowed, scores)


def _titled(clues: FileClues, candidates: Sequence[Movie]) -> dict[Movie, Clue]:
    """Movies whose title is on screen. Sequels' titles are alike, so exact ones come first."""
    lines = _with_joined(clues.screen or ())
    on_screen = {movie: clue for movie in candidates if (clue := title_clue(lines, [movie], ""))}
    shown = {_plain(text) for frame in _frames(lines)
             for text in (*frame, *(a + b for a, b in zip(frame, frame[1:])))}
    exact = [movie for movie in on_screen if _plain(movie.title) in shown]
    left = exact or list(on_screen)
    left = [movie for movie in left if not any(
        _plain(movie.title) != _plain(other.title) and _plain(movie.title) in _plain(other.title)
        for other in left)]
    # TMDB lists many short films with a well-known title, and a long file can't be one of those
    possible = [movie for movie in left if not (clues.duration_s and movie.runtime_min
                                                and clues.duration_s / 60 / movie.runtime_min >= TOO_LONG)]
    return {movie: on_screen[movie] for movie in possible or left}


def _with_joined(lines: Sequence[ScreenLine]) -> tuple[ScreenLine, ...]:
    """Adds what three or more lines of a frame say together, for a title with a word on each line."""
    joined = {"".join(frame[first:last]) for frame in _frames(lines)
              for first in range(len(frame)) for last in range(first + 3, min(first + _MOST_LINES, len(frame)) + 1)
              if all(len(_plain(text)) > 1 for text in frame[first:last])}  # scattered letters are misreadings
    return (*lines, *(ScreenLine(text, -1.0 - number) for number, text in enumerate(sorted(joined))))


def _by_credits(titled: Collection[Movie], candidates: Sequence[Movie], fit: Collection[str]) -> Movie | None:
    """The one movie with its title on screen that the credits fit.

    None if it could be a sequel instead, whose title is the same with something added.
    """
    fits = [movie for movie in titled if movie.code in fit]
    if len(fits) != 1:
        return None
    title = _plain(fits[0].title)
    others = [movie for movie in candidates if movie not in titled and title in _plain(movie.title)]
    if any(movie.code in fit or not movie.credits and _plain(movie.title).startswith(title)
           for movie in others):
        return None
    return fits[0]


def _title(clues: FileClues, titled: Mapping[Movie, Clue], named: Movie | None) -> Clue | None:
    """The movie whose title is on screen. If several share it, credits or else the length may tell."""
    if len(titled) == 1:
        return next(iter(titled.values()))
    if named is None:
        close = [movie for movie in titled if _off_by(clues, movie) <= LENGTH_FITS_MIN]
        if len(close) != 1 or not clues.duration_s or (close[0].runtime_min or 0) < SHORTEST_MOVIE_MIN:
            return None
        named = close[0]
    return replace(titled[named], alone=False)


def _only(candidates: Sequence[Movie], codes: Collection[str], kind: str, says: str) -> Clue | None:
    fits = [movie for movie in candidates if movie.code in codes]
    return Clue(kind, fits[0].code, f"{says} {fits[0].short}", False) if len(fits) == 1 else None


def _off_by(clues: FileClues, movie: Movie) -> float:
    """Minutes between the two lengths. An unknown one could be anything, so it counts as equal."""
    if clues.duration_s is None or movie.runtime_min is None:
        return 0.0
    return abs(clues.duration_s / 60 - movie.runtime_min)


def _subtitles(clues: FileClues, candidates: Sequence[Movie], references: References,
               scores: dict[str, float], named: Collection[str]) -> Clue | None:
    enough, margin = ((STRONG_DIALOGUE, STRONG_MARGIN) if clues.dialogue
                      else (SPOKEN_STRONG_DIALOGUE, SPOKEN_STRONG_MARGIN))
    ranked = Counter(scores).most_common(2)
    if not ranked or ranked[0][1] < enough or len(ranked) > 1 and ranked[0][1] - ranked[1][1] < margin:
        return None
    code, share = ranked[0]
    movie = next(movie for movie in candidates if movie.code == code)
    known = max(references[code], key=lambda one: dialogue_score(clues.text, one.srt))
    counts = len(words(clues.text)), len(words(known.srt))
    detail = f"{share:.0%} of the dialogue matches the known subtitles of {movie.short}"
    if min(counts) < SIMILAR_LENGTH * max(counts):
        return Clue("subtitles", code, f"{detail}, but they are a different length", False)
    if share < CLEAR_DIALOGUE:
        return Clue("subtitles", code, f"{detail}, which isn't enough to be sure", False)
    if code not in named and not title_in_name(known.release, movie, list(candidates), ""):
        return Clue("subtitles", code, f"{detail}, but nothing else backs it up", False)
    return Clue("subtitles", code, detail, True)


# --- the verdict

def _verdict(clues: FileClues, candidates: Sequence[Movie], by_code: Mapping[str, Movie],
             found: _Evidence) -> tuple[str, str | None, str]:
    """(strong, likely or unsure, the movie's code, reason)"""
    naming = [clue for clue in found.clues if clue.kind != "length"]
    if not naming:
        guess = next(iter(by_length(clues, candidates)), None)
        reason = clues.problem if clues.duration_s is None and clues.problem else (
            NO_CLUE if guess else NO_LENGTH_FITS)
        return "unsure", guess and guess.code, reason
    code = naming[0].code
    ruled_out = found.allowed is not None and any(clue.code not in found.allowed for clue in naming)
    if ruled_out or len({clue.code for clue in naming}) > 1:
        said = [(CLUE_LABELS[clue.kind], by_code[clue.code].short) for clue in naming]
        if ruled_out and not found.of("credits"):
            said.append(("Credits", "another one"))
        return "unsure", None, disagreement(said)
    movie = by_code[code]
    if movie.runtime_min and clues.duration_s is not None:
        share = clues.duration_s / 60 / movie.runtime_min
        if share < TOO_SHORT or share >= TOO_LONG:
            return "unsure", code, _MUCH_SHORTER if share < TOO_SHORT else _MUCH_LONGER
    title, credits, subtitles = (found.of(kind) for kind in ("title", "credits", "subtitles"))
    length = found.of("length")
    if subtitles and subtitles.alone:
        return "strong", code, "Dialogue matches this movie's known subtitles"
    length_agrees = length is not None and length.code == code
    another_fits = length is not None and not length_agrees  # such as a sequel whose number wasn't read
    feature = (movie.runtime_min or 0) >= SHORTEST_MOVIE_MIN
    if title and not another_fits and (credits or title.alone and length_agrees and feature):
        return "strong", code, f"Separate clues agree: title card and {'credits' if credits else 'length'}"
    if subtitles:
        return "likely", code, f"{subtitles.detail}. Not confirmed."
    if title:
        return "likely", code, "The title card fits this movie. Not confirmed."
    return "likely", code, "The credits fit this movie. Not confirmed."


def by_length(clues: FileClues, candidates: Sequence[Movie]) -> list[Movie]:
    """Movies the file isn't far too short or long for. Those of the same length come first."""
    minutes = clues.duration_s and clues.duration_s / 60
    fits = [movie for movie in candidates if minutes is None or movie.runtime_min is None
            or TOO_SHORT <= minutes / movie.runtime_min < TOO_LONG]
    return sorted(fits, key=lambda movie: movie.runtime_min is None or _off_by(clues, movie) > LENGTH_FITS_MIN)


def _other_name(other: str, key: str) -> str:
    """Folders often hold files of the same name, so add the folder when they are equal."""
    a, b = PurePath(other), PurePath(key)
    return f"{a.parent.name}/{a.name}" if a.name == b.name else a.name
