import pytest

from helpers import another, talk
from mediasleuth.downloads import Downloads
from mediasleuth.limit import LIMIT_REACHED
from mediasleuth.matching import StopDownloads
from mediasleuth.models import Episode, Movie, NoUsableSubtitles, Reference
from mediasleuth.opensubs import QuotaReached
from mediasleuth.store import Store
from mediasleuth.tmdb import ServiceError

ONE, TWO = Episode(1, 1, "First Light", "", 30), Episode(1, 2, "Second Tide", "", 30)
MOVIE = Movie(5, "Harbor", "2001", "", 90, ())
SHOW = 7589


class Source:
    """Gives `versions` in order, or raises what is among them."""

    def __init__(self, *versions, remaining=None):
        self.versions, self.remaining, self.asked = versions, remaining, []

    def fetch(self, tmdb_id, episode, skip=(), named=None):
        self.asked.append(episode.code)
        for version in self.versions:
            if isinstance(version, Exception):
                raise version
            if version.release not in skip:
                return version
        return None


FREE, KEYED = Reference(talk(1), "Free one"), Reference(another(1), "Keyed one")


@pytest.fixture
def desk(tmp_path):
    class Desk:
        store, lines = Store(tmp_path / "app.db"), []

        def open(self, free, keyed=None):
            return Downloads(lambda: free, lambda: keyed, keyed is not None, self.store, self.lines.append)

        @property
        def log(self):
            return "\n".join(self.lines)
    desk = Desk()
    desk.lines = []
    return desk


def test_the_free_service_comes_first_and_spares_the_limit(desk):
    keyed = Source(KEYED, remaining=9)
    assert desk.open(Source(FREE), keyed).fetch(SHOW, ONE) == FREE
    assert not keyed.asked and desk.store.get_references(SHOW, ONE.code) == [FREE]


@pytest.mark.parametrize("free", [Source(), Source(NoUsableSubtitles()), Source(ServiceError("Down."))])
def test_the_other_service_helps_when_the_free_one_cannot(desk, free):
    downloads = desk.open(free, Source(KEYED))
    assert downloads.fetch(SHOW, ONE) == KEYED and not downloads.stopped


def test_another_version_comes_from_the_other_service_when_the_free_one_has_no_more(desk):
    downloads = desk.open(Source(FREE), Source(KEYED))
    downloads.fetch(SHOW, ONE)
    assert downloads.fetch(SHOW, ONE, another=True) == KEYED


def test_a_copy_of_the_saved_text_is_no_other_version(desk):
    second = Reference(another(1), "Free three")
    downloads = desk.open(Source(FREE, Reference(talk(1), "Free two"), second))
    downloads.fetch(SHOW, ONE)
    assert downloads.fetch(SHOW, ONE, another=True) == second


def test_the_free_service_goes_on_after_the_limit(desk):
    class OnlyTwo(Source):
        def fetch(self, tmdb_id, episode, skip=(), named=None):
            return super().fetch(tmdb_id, episode, skip) if episode == TWO else None
    keyed = Source(QuotaReached("7 hours"))
    downloads = desk.open(OnlyTwo(FREE), keyed)
    with pytest.raises(StopDownloads):
        downloads.fetch(SHOW, ONE)
    assert downloads.stopped == LIMIT_REACHED and downloads.resets_at == "7 hours"
    assert downloads.fetch(SHOW, TWO) == FREE and keyed.asked == [ONE.code]


def test_a_service_that_is_down_is_asked_once_and_named(desk):
    free = Source(ServiceError("Subvault is down."))
    downloads = desk.open(free)
    for episode in (ONE, TWO):
        with pytest.raises(StopDownloads):
            downloads.fetch(SHOW, episode)
    assert free.asked == [ONE.code] and downloads.stopped == "Subvault is down."
    assert not downloads.unavailable(SHOW, [ONE, TWO])  # nothing was learned about them


def test_without_a_key_nothing_waits_and_a_key_added_later_is_used(desk):
    downloads = desk.open(Source())
    assert downloads.fetch(SHOW, ONE) is None
    assert downloads.wants_key and not downloads.stopped and "without an OpenSubtitles key" in desk.log
    again = desk.open(Source())
    assert again.unavailable(SHOW, [ONE, TWO]) == {ONE.code} and again.wants_key
    keyed = desk.open(Source(), Source(KEYED))
    assert not keyed.unavailable(SHOW, [ONE]) and keyed.fetch(SHOW, ONE) == KEYED and not keyed.wants_key


def test_a_movie_is_only_asked_for_with_a_key(desk):
    free = Source(FREE)
    without = desk.open(free)
    assert without.fetch(5, MOVIE) is None and without.wants_key and not free.asked
    assert not without.unavailable(5, [MOVIE])
    assert desk.open(free, Source(KEYED)).fetch(5, MOVIE) == KEYED


def test_none_is_remembered_for_each_service(desk):
    free, keyed = Source(), Source()
    assert desk.open(free, keyed).fetch(SHOW, ONE) is None
    later = desk.open(free, keyed)
    assert later.unavailable(SHOW, [ONE]) == {ONE.code}
    later.fetch(SHOW, ONE)
    assert len(free.asked) == len(keyed.asked) == 1


def test_only_the_service_with_a_limit_reports_what_is_left(desk):
    downloads = desk.open(Source(), Source(KEYED, remaining=4))
    assert downloads.left is None
    downloads.fetch(SHOW, ONE)
    assert downloads.left == 4 and "4 downloads left" in desk.log


def test_a_second_look_never_uses_the_service_with_a_limit(desk):
    keyed = Source(KEYED)
    downloads = desk.open(Source(FREE, Reference(talk(1), "Free two")), keyed)
    downloads.fetch(SHOW, ONE)
    assert downloads.confirm(SHOW, ONE, copy=False) is None
    assert downloads.confirm(SHOW, ONE, copy=True).release == "Free two"
    assert downloads.confirm(SHOW, ONE, copy=True) is None and not keyed.asked


def test_opensubtitles_backs_up_an_episode_once(desk):
    keyed = Source(KEYED)
    desk.store.save_reference(SHOW, ONE.code, talk(1), "Subvault DVDRip [x]")
    downloads = desk.open(Source(), keyed)
    assert downloads.back_up(SHOW, ONE).release == "Keyed one"
    assert downloads.back_up(SHOW, ONE) is None and len(keyed.asked) == 1


def test_no_backup_without_a_key(desk):
    downloads = desk.open(Source(FREE))
    assert downloads.back_up(SHOW, ONE) is None and downloads.stopped is None


def test_a_backup_at_the_limit_says_so(desk):
    downloads = desk.open(Source(FREE), Source(QuotaReached("5 hours")))
    with pytest.raises(StopDownloads):
        downloads.back_up(SHOW, ONE)
    assert downloads.stopped == LIMIT_REACHED


def test_a_second_backup_only_when_versions_contradict_each_other(desk):
    keyed = Source(KEYED, Reference(talk(2), "Keyed two"), Reference(talk(3), "Keyed three"))
    downloads = desk.open(Source(), keyed)
    given = [downloads.back_up(SHOW, ONE, second) for second in (False, False, True, True)]
    assert [one and one.release for one in given] == ["Keyed one", None, "Keyed two", None]
