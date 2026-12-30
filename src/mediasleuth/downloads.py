"""One batch's subtitles: the free service first, then OpenSubtitles if there is a key."""

import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from .limit import LIMIT_REACHED, Reset, forget, learn
from .matching import SAME_TEXT, StopDownloads, dialogue_score
from .models import Movie, NoUsableSubtitles, Reference, SubtitleSource, Title
from .store import Store
from .subvault import NAME as SUBVAULT
from .tmdb import ServiceError

ASK_AGAIN_S = 7 * 86400  # before asking again about an episode without usable subtitles
FREE = "free"  # the service without a key
KEYED = ""


def none_key(tmdb_id: int, code: str, service: str = KEYED) -> str:
    return f"{service and service + ':'}no-subtitles-by-title:{tmdb_id}:{code}"


def no_others_key(tmdb_id: int, code: str, service: str = KEYED) -> str:
    return f"{service and service + ':'}no-other-subtitles-by-title:{tmdb_id}:{code}"


@dataclass
class _Service:
    name: str
    make: Callable[[], SubtitleSource | None]
    source: SubtitleSource | None = None
    stopped: str = ""

    def ready(self) -> SubtitleSource:
        if self.source is None:
            self.source = self.make()
        return self.source


class Downloads:
    """A service that failed isn't asked again. The other one carries on."""

    def __init__(self, make_free: Callable[[], SubtitleSource] | None, make_keyed: Callable[[], SubtitleSource | None],
                 has_key: bool, store: Store, log: Callable[[str], None]):
        self._free = _Service(FREE, make_free) if make_free else None
        self._keyed = _Service(KEYED, make_keyed) if has_key else None
        self._store, self._log = store, log
        self.stopped: str | None = None  # why some subtitles that are wanted couldn't be asked for
        self.wants_key = False  # some could only have come from OpenSubtitles, and there is no key
        self.resets_at: str | None = None
        self.resets_utc: float | None = None  # only if the exact moment is known
        self.resets = Reset()

    @property
    def left(self) -> int | None:
        return self._keyed.source.remaining if self._keyed and self._keyed.source else None

    def _services(self, episode: Title) -> list[_Service]:
        free = None if isinstance(episode, Movie) else self._free
        return [service for service in (free, self._keyed) if service]

    def _none_known(self, service: _Service, tmdb_id: int, episode: Title, another: bool) -> bool:
        key = no_others_key if another else none_key
        return bool(self._store.get_cached(key(tmdb_id, episode.code, service.name), ASK_AGAIN_S))

    def unavailable(self, tmdb_id: int, episodes: Sequence[Title], another: bool = False) -> set[str]:
        """Episodes recently found to have no usable subtitles, or with `another`, none that aren't saved already."""
        found = set()
        for episode in episodes:
            services = self._services(episode)
            if services and all(self._none_known(s, tmdb_id, episode, another) for s in services):
                found.add(episode.code)
                self.wants_key |= not self._keyed and not another
        return found

    def fetch(self, tmdb_id: int, episode: Title, another: bool = False,
              named: Callable[[str], Collection[str]] | None = None) -> Reference | None:
        """The episode's subtitles, or with `another`, a version that isn't saved yet.

        `named` gives the codes of the episodes that a release's name says it is. Raises StopDownloads when a service
        that might have them can't be asked now.
        """
        failed = ""
        for service in self._services(episode):
            if self._none_known(service, tmdb_id, episode, another):
                continue
            if not service.stopped:
                reference = self._ask(service, tmdb_id, episode, another, named)
                if reference is not None:
                    return reference
            failed = service.stopped or failed
        if failed:
            self.stopped = failed
            raise StopDownloads
        if not self._keyed and not another:
            self.wants_key = True
        self._log(f"No {'other ' if another else ''}subtitles {'exist' if self._keyed else 'found without an OpenSubtitles key'} "
                  f"for {episode.short}")
        return None

    def confirm(self, tmdb_id: int, episode: Title, copy: bool,
                named: Callable[[str], Collection[str]] | None = None) -> Reference | None:
        """Another version from the free service only, if it has one. With `copy`, its text may be saved already.

        Raises StopDownloads when it can't be asked now."""
        if not self._free or not copy and self._none_known(self._free, tmdb_id, episode, True):
            return None
        reference = None if self._free.stopped else self._ask(self._free, tmdb_id, episode, True, named, copy)
        if reference is None and self._free.stopped:
            raise StopDownloads
        return reference

    def back_up(self, tmdb_id: int, episode: Title, second: bool = False,
                named: Callable[[str], Collection[str]] | None = None) -> Reference | None:
        """A first version from OpenSubtitles, or a `second`, if there is a key. Raises StopDownloads when it can't be
        asked now."""
        saved = self._store.get_references(tmdb_id, episode.code)
        if (not self._keyed or self._none_known(self._keyed, tmdb_id, episode, bool(saved))
                or sum(not r.release.startswith(SUBVAULT + " ") for r in saved) > second):
            return None
        reference = None if self._keyed.stopped else self._ask(self._keyed, tmdb_id, episode, bool(saved), named)
        if reference is None and self._keyed.stopped:
            self.stopped = self._keyed.stopped
            raise StopDownloads
        return reference

    def _ask(self, service: _Service, tmdb_id: int, episode: Title, another: bool,
             named: Callable[[str], Collection[str]] | None, copy: bool = False) -> Reference | None:
        """None if there are none, or if the service stopped."""
        versions = self._store.get_references(tmdb_id, episode.code) if another else []
        skip = {r.release for r in versions}
        if named:  # it can also be saved under another number
            skip |= {release for release in self._store.saved_releases(tmdb_id) if episode.code in named(release)}
        try:
            reference = service.ready().fetch(tmdb_id, episode, skip, named)
            while service.name == FREE and not copy and reference and any(
                    dialogue_score(reference.srt, saved.srt) >= SAME_TEXT for saved in versions):
                skip.add(reference.release)  # a copy proves nothing more
                reference = service.ready().fetch(tmdb_id, episode, skip, named)
        except ServiceError as error:
            service.stopped = str(error)
            self._log(service.stopped)
            return None
        except StopDownloads as stop:
            service.stopped = LIMIT_REACHED
            self._learn_reset(stop)
            return None
        except NoUsableSubtitles:  # a problem with this episode, so the rest carry on
            self._log(f"{episode.short}: the subtitle files found couldn't be used")
            reference = None
        if reference is None:
            key = no_others_key if another else none_key
            self._store.set_cached(key(tmdb_id, episode.code, service.name), {"none": True})
            return None
        self._store.save_reference(tmdb_id, episode.code, reference.srt, reference.release)
        left = "" if service.source.remaining is None else f", {service.source.remaining} downloads left"
        if service is self._keyed:
            forget(self._store)
        self._log(f"Downloaded subtitles for {episode.short}: "
                  f"{' '.join(reference.release.split()) or 'unnamed release'}{left}")
        return reference

    def _learn_reset(self, stop: StopDownloads) -> None:
        self.resets_at = getattr(stop, "reset_time", None)
        self.resets = learn(self._store, getattr(stop, "resets_utc", None), self.resets_at)
        self.resets_utc = None if self.resets.about else self.resets.at
        when = (f"It resets in {self.resets_at}." if self.resets_at else "Try again tomorrow." if self.resets.at is None else
                f"It resets at {time.strftime('%Y-%m-%d %H:%M', time.localtime(self.resets.at))}.")
        self._log(f"{LIMIT_REACHED} {when}")
