"""Match movies one file at a time: look it up, read it, and download subtitles only if needed."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePath

from .matching import MAX_TRIES_PER_FILE, WAITING, StopDownloads, verdict
from .models import FileClues, MatchResult, Movie, Reference, VideoFile
from .movies import by_length, judge, next_download, settle_copies, worth_hearing
from .names import guesses_from, part_of
from .reading import add_reading, file_name
from .store import Store
from .tmdb import ServiceError, Tmdb

A_PART = "The name says this is part {} of a movie. Choose the movie and the part."
NO_HINT = "The file and folder names don't say which movie this is. Choose it yourself."


@dataclass(frozen=True)
class Matched:
    file: VideoFile
    result: MatchResult
    not_compared: tuple[str, ...]  # movies whose subtitles could still be compared
    failed: bool = False  # TMDB couldn't be asked, so this says nothing about an earlier result


def match_movies(files: Sequence[VideoFile], clues: dict[str, FileClues], tmdb: Tmdb, store: Store, downloads,
                 read_screen: Callable[[Path], tuple], read_speech: Callable[[Path], str] | None,
                 confirm_likely: bool, log: Callable[[str], None],
                 progress: Callable[[int, int, str], None]) -> list[Matched]:
    """`downloads` is the batch's subtitle source, as in runner.py. read_speech None: never listen."""
    found = []
    for number, file in enumerate(files):

        def read(field: str, reader: Callable, doing: str, done: str) -> None:
            add_reading(clues, [file], field, reader, doing, done, store.add_reading, log,
                        lambda _done, _total, label: progress(number, len(files), label))

        progress(number, len(files), f"Looking up {file_name(file)}")
        candidates, problem, failed = _candidates(file, tmdb)
        if candidates:
            log(f"{file_name(file)}: could be {', '.join(movie.short for movie in candidates)}")
        read("screen", read_screen, "Reading on-screen text in", "read the picture")
        references = {movie.code: saved for movie in candidates
                      if (saved := store.get_references(movie.tmdb_id, movie.code))}

        part = part_of(file.path.stem)

        def result() -> MatchResult:
            known = clues[file.key]
            return judge(file.key, replace(known, duration_s=None) if part else known,  # a part's length says nothing
                         candidates, references)

        if (read_speech and not part and worth_hearing(clues[file.key], candidates)
                and not clues[file.key].dialogue and not result().strong):
            read("spoken", read_speech, "Listening to", "listened to the speech")
        if part:  # the user says which movie and part it is, so it isn't worth a download
            final = replace(result(), strong=False, likely=False, reason=A_PART.format(part),
                            duration_s=clues[file.key].duration_s)
        else:
            final = _download(result, clues[file.key], candidates, references, downloads, confirm_likely)
        if problem:
            final = replace(final, reason=clues[file.key].problem if final.duration_s is None
                            and clues[file.key].problem else problem)
        found.append(Matched(file, final, tuple(
            movie.short for movie in by_length(clues[file.key], candidates) if movie.code not in references), failed))
    settled = settle_copies([one.result for one in found])
    progress(len(files), len(files), "Comparing movies")
    for one, result in zip(found, settled):
        for clue in result.clues:
            log(f"{file_name(one.file)}: {clue.kind}: {clue.detail}")
        log(f"{file_name(one.file)}: {result.episode.short if result.episode else 'no guess'}, "
            f"{verdict(result)}")
    return [replace(one, result=result) for one, result in zip(found, settled)]


def _candidates(file: VideoFile, tmdb: Tmdb) -> tuple[list[Movie], str, bool]:
    """The movies it could be, why there are none, and whether that is because TMDB failed."""
    names = [file.path.stem, *([PurePath(file.folder).name] if file.folder else [])]
    guesses = guesses_from(names)
    if not guesses:
        return [], NO_HINT, False
    try:
        candidates = tmdb.candidates(names)
    except ServiceError as error:
        return [], str(error), True
    return candidates, "" if candidates else (
        f"TMDB has no movie called “{guesses[0].title}”. Choose it yourself."), False


def _download(judged: Callable[[], MatchResult], clues: FileClues, candidates: Sequence[Movie],
              references: dict[str, Sequence[Reference]], downloads, confirm_likely: bool) -> MatchResult:
    """Compare known subtitles until the file is settled. What is downloaded is added to `references`."""
    asked: set[str] = {code for movie in candidates
                       for code in downloads.unavailable(movie.tmdb_id, [movie])}
    result = judged()
    for _ in range(MAX_TRIES_PER_FILE):
        if result.strong or result.likely and not confirm_likely:
            break
        wanted = next_download(clues, candidates, references, asked)
        if wanted is None:
            break
        try:
            known = downloads.fetch(wanted.tmdb_id, wanted)
        except StopDownloads:
            return replace(result, likely=False, reason=WAITING)
        asked.add(wanted.code)
        if known is not None:
            references[wanted.code] = [known]
            result = judged()
    return result
