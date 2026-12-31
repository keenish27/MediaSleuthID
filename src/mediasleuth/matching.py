"""Decide which episode each file is. No file or network access of its own.

Each clue names one episode it clearly favours. A match is strong when one clue is
enough alone, or when two separate kinds agree; one weaker clue makes it likely.
"""

import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePath
from statistics import median

from scipy.optimize import linear_sum_assignment

from .models import Clue, Episode, FileClues, MatchResult, Reference, Title
from .screen import credits_allow, credits_clue, credits_fit, named_episodes, title_clue, title_in_name

STRONG_DIALOGUE = 0.35
STRONG_MARGIN = 0.15
GUESS_DIALOGUE = 0.05
GUESS_SUMMARY = 0.20
LIKELY_SUMMARY = 0.50
LIKELY_MARGIN = 0.20
SPOKEN_STRONG_DIALOGUE = 0.35
SPOKEN_STRONG_MARGIN = 0.15
SPOKEN_LIKELY_SUMMARY = 0.50
SPOKEN_LIKELY_MARGIN = 0.20
LENGTH_FITS_MIN = 1.0
LENGTH_CLEAR_MIN = 3.0
TOO_LONG = 1.6
HALF_LENGTH = 0.3, 0.65  # one of two halves, as a share of the length on TMDB, which can include ads
BOTH_HALVES = 0.65, 1.15  # the two together
HALVES_APART = 0.25  # how far apart they are in the whole episode's dialogue, as a share of it
CREDITS_BACKUP_MAX = 3
CLEAR_DIALOGUE = 0.55  # a match below this is checked against other episodes first
OTHERS_TO_CHECK = 2
SIMILAR_LENGTH = 0.75  # shorter text's share of the longer one's words
FEWEST_WORDS = 300  # with less dialogue than this, downloads aren't worth it
MAX_TRIES_PER_FILE = 5  # downloads for one file in one run, second versions included
MAX_VERSIONS = 2  # subtitle files tried for one episode
MAX_CHECKED = 5  # the same, from a service without a limit
MAX_LOOKS = 10  # more versions from that service for a file that none so far fits
MAX_BACKUPS = 2  # downloads from the service with a limit, for a file that the other one didn't settle
OTHER_TEXT = 0.35  # less alike than this, two subtitle files can't be of the same episode
SAME_TEXT = 0.97  # at least this alike, two subtitle files are copies of each other

WAITING = "Waiting for subtitles"  # the reason saved with a result; saved ones have it, so it stays
NEEDS_SUBTITLES = "Needs subtitles"  # what the user reads: nothing goes on by itself, so it isn't "waiting"
CLUE_LABELS = {"title": "Title card", "credits": "Credits", "shared credits": "Credits",
               "summary": "Dialogue", "subtitles": "Dialogue", "length": "Length"}
_ALONE = {"title": "The title card matches", "credits": "The credits fit only this episode",
          "subtitles": "Dialogue matches this episode's known subtitles"}
_LIKELY = {"title": "Title card fits this episode. Not confirmed.",
           "credits": "Credits fit this episode. Not confirmed.",
           "summary": "Dialogue fits this episode's summary. Not confirmed."}
_NARROWING = {"length", "shared credits"}  # too weak to count without another kind
HOLDS_TWO = "It may hold two episodes: it runs much longer than this one"
NOT_CHOSEN = "which isn't in the chosen season"
TOO_CLOSE = "Two episodes scored too close together"
CONTRADICTED = "The subtitles listed for {} don't agree with each other"
HALF = ("This looks like part {} of 2. “{}” has the other part: each is about half as long as TMDB says, and they "
        "say different things")
HALF_BY_NAME = "The order goes by the file names, so check which part comes first"
ONLY_LEFT = "It's the only episode left"
NOTHING_COMPARED = "No known subtitles have been compared yet"
CREDITS_NARROW = "The credits rule out some episodes, but nothing tells the others apart"
NO_MATCH = "Dialogue didn't match any episode well"

_TIME = r"(\d+):(\d\d):(\d\d)[,.](\d+)"
_CUE_HEADER = re.compile(rf"^(?:[ \t]*\d+[ \t]*\n)?[ \t]*{_TIME}[ \t]*-->.*$", re.MULTILINE)
_CUE_END = re.compile(rf"-->[ \t]*{_TIME}")
_TAG = re.compile(r"<[^<>]*>|\{[^{}]*\}")
_BRACKETED = re.compile(r"\[[^\[\]]{0,200}\]|\([^()]{0,200}\)")
_APOSTROPHE = re.compile("['\u2018\u2019\u02bc`]")
_WORD = re.compile(r"[^\W_]+")


# --- text

def words(srt: str) -> list[str]:
    """The spoken words: no cue numbers, times, tags or [sound effects]."""
    text = srt.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "")
    text = _CUE_HEADER.sub(" ", text)
    text = _BRACKETED.sub(" ", _TAG.sub("", text))
    return _WORD.findall(_APOSTROPHE.sub("", text).lower())


def last_cue_seconds(srt: str) -> float | None:
    ends = [int(h) * 3600 + int(m) * 60 + int(s) + float(f"0.{fraction}")
            for h, m, s, fraction in _CUE_END.findall(srt)]
    return max(ends, default=None)


def halves(srt: str) -> tuple[str, str]:
    """The subtitles of two stories in one file, split at the middle of the time."""
    end = last_cue_seconds(srt)
    for cue in _CUE_HEADER.finditer(srt) if end else ():
        h, m, s, fraction = cue.groups()
        if int(h) * 3600 + int(m) * 60 + int(s) + float(f"0.{fraction}") >= end / 2:
            return srt[:cue.start()], srt[cue.start():]
    return srt, ""


# --- scores

def _sequences(srt: str) -> set[tuple[str, ...]]:
    spoken = words(srt)
    return set(zip(spoken, spoken[1:], spoken[2:]))


def _overlap(a: set, b: set) -> float:
    smaller = min(len(a), len(b))
    return len(a & b) / smaller if smaller >= 50 else 0.0


def dialogue_score(a: str, b: str) -> float:
    """How much of the shorter text's 3-word sequences the other one shares."""
    return _overlap(_sequences(a), _sequences(b))


def summary_scores(dialogue: str, episodes: list[Episode]) -> dict[str, float]:
    """Share of each overview's words that are spoken; rarer words count more."""
    overviews = {e.code: {w for w in words(e.overview) if len(w) >= 4} for e in episodes}
    written = sum(1 for e in episodes if e.overview.strip())
    uses = Counter(word for overview in overviews.values() for word in overview)
    spoken = set(words(dialogue))
    scores = {}
    for code, overview in overviews.items():
        weights = {word: math.log((written + 1) / uses[word]) for word in overview}
        total = sum(weights.values())
        found = sum(weight for word, weight in weights.items() if word in spoken)
        scores[code] = found / total if total else 0.0
    return scores


def disagreement(said: Iterable[tuple[str, str]]) -> str:
    """What each kind of clue points to, naming each kind once."""
    kinds: dict[str, dict[str, None]] = {}
    for kind, answer in said:
        kinds.setdefault(kind.capitalize(), {})[answer] = None
    return " ".join(["The clues disagree.", *(f"{kind}: {' and '.join(answers)}." for kind, answers in kinds.items())])


def length_clue(duration_s: float | None, episodes: list[Episode]) -> Clue | None:
    """The one episode of this length, when every other is clearly different."""
    if duration_s is None or len(episodes) < 2 or any(e.runtime_min is None for e in episodes):
        return None
    length = duration_s / 60
    nearest, *others = sorted(episodes, key=lambda e: abs(e.runtime_min - length))
    if (abs(nearest.runtime_min - length) > LENGTH_FITS_MIN
            or any(abs(e.runtime_min - length) < LENGTH_CLEAR_MIN for e in others)):
        return None
    return Clue("length", nearest.code,
                f"{length:.0f} minutes; TMDB says {nearest.runtime_min}", False)


# --- solving

Known = str | Reference
References = Mapping[str, Known | Sequence[Known]]  # by episode code


@dataclass
class _Version:
    """One set of known subtitles for an episode, scored against every file."""

    sequences: set[tuple[str, ...]]
    word_count: int
    scores: dict[str, float]
    copy: bool  # the same text as an earlier version
    titled: bool  # its file's name has the episode's title
    misfiled: bool = False  # really another episode's
    srt: str = ""


class _Table:
    """Every file scored against every episode; references can be added one by one."""

    def __init__(self, files: dict[str, FileClues], episodes: list[Episode],
                 references: References, show: str, whole_show: list[Episode] | None, more_to_come: bool = False):
        """With `more_to_come`, versions vote on an episode only once `no_more_of` or MAX_CHECKED says all are in."""
        self.files, self.episodes = files, episodes
        self.by_code = {e.code: e for e in episodes}
        self.compared: set[str] = set()
        self.dialogue = {key: dict.fromkeys(self.by_code, 0.0) for key in files}
        self.summary = {key: summary_scores(c.text, episodes) for key, c in files.items()}
        self._spoken = {key: _sequences(c.text) for key, c in files.items()}
        self.word_count = {key: len(words(c.text)) for key, c in files.items()}
        self._holders: dict[tuple[str, ...], list[str]] = {}  # which files say each sequence
        for key, spoken in self._spoken.items():
            for sequence in spoken:
                self._holders.setdefault(sequence, []).append(key)
        self._alike: dict[tuple[int, int], float] = {}  # by the ids of two versions, which last as long as the table
        self.show = show
        self.versions: dict[str, list[_Version]] = {}
        self.misnumbered: dict[str, tuple[str, ...]] = {}  # whose subtitles were named as other episodes
        self._elsewhere = Counter()  # how many of those were tried for each
        self.no_more: set[tuple[str, bool]] = set()  # what to_confirm asked for, and there was none
        self.more_to_come = more_to_come
        self.complete: set[str] = set()  # episodes with every version in
        self.voted: set[str] = set()  # episodes whose versions contradicted each other, decided by a vote
        self.no_others: set[str] = set()  # episodes with no more versions to try
        self.unavailable: set[str] = set()  # episodes whose subtitles can't be had
        whole_show = whole_show or episodes
        self.regular = regular = [e for e in whole_show if e.season or e.code in self.by_code]
        self._fixed: dict[str, list[Clue]] = {}  # clues that no download can change
        self.elsewhere: dict[str, Clue] = {}  # title cards of episodes in unchosen seasons
        self.fit: dict[str, frozenset[str]] = {}  # episodes the credits fit, in any season
        self.allow: dict[str, frozenset[str]] = {}  # those, and any whose credits TMDB lacks
        for key, file in files.items():
            lines = file.screen or ()
            title = title_clue(lines, regular, show)
            if title and title.code not in self.by_code:
                if title.alone:
                    self.elsewhere[key] = title
                title = None
            found = [title, credits_clue(lines, episodes, whole_show),
                     length_clue(file.duration_s, episodes)]
            self._fixed[key] = [clue for clue in found if clue]
            fit = credits_fit(lines, whole_show)
            if fit:  # credits that fit nothing at all are ignored
                self.fit[key] = fit
                self.allow[key] = fit | credits_allow(lines, regular)
        self._lead = self._leads_over_other_seasons(regular)
        for code, found in references.items():
            for known in [found] if isinstance(found, Known) else found:
                self.add_reference(code, known)

    def _leads_over_other_seasons(self, regular: list[Episode]) -> dict[str, dict[str, float]]:
        if all(e.code in self.by_code for e in regular):
            return {}
        leads = {}
        for key, file in self.files.items():
            scores = summary_scores(file.text, regular)
            elsewhere = max((score for code, score in scores.items() if code not in self.by_code
                             and (key not in self.allow or code in self.allow[key])), default=0.0)
            leads[key] = {code: scores.get(code, 0.0) - elsewhere for code in self.by_code}
        return leads

    def add_reference(self, code: str, known: Known) -> None:
        if code not in self.by_code:
            return
        srt, name = (known, "") if isinstance(known, str) else (known.srt, known.release)
        named = [e.code for e in named_episodes(name, self.regular)]  # sites can number episodes in another order
        if named and code not in named:
            self.misnumbered[code] = tuple(named)
            self._elsewhere[code] += 1
        if len(named) == 2:
            for other, part in zip(named, halves(srt)):
                self._add_version(other, part, False)
        elif named:
            self._add_version(named[0], srt, True)
        else:
            self._add_version(code, srt, title_in_name(name, self.by_code[code], self.regular, self.show))

    def _in_files(self, sequences: set[tuple[str, ...]]) -> dict[str, float]:
        """What _overlap gives for each file, but in one pass: a long show has hundreds of files and versions."""
        shared = Counter(key for sequence in sequences for key in self._holders.get(sequence, ()))
        smaller = {key: min(len(spoken), len(sequences)) for key, spoken in self._spoken.items()}
        return {key: shared[key] / n if n >= 50 else 0.0 for key, n in smaller.items()}

    def _likeness(self, a: _Version, b: _Version) -> float:
        pair = (id(a), id(b)) if id(a) < id(b) else (id(b), id(a))
        if pair not in self._alike:
            self._alike[pair] = _overlap(a.sequences, b.sequences)
        return self._alike[pair]

    def _add_version(self, code: str, srt: str, titled: bool) -> None:
        if code not in self.by_code:
            return
        sequences, versions = _sequences(srt), self.versions.setdefault(code, [])
        version = _Version(
            sequences, len(words(srt)),
            self._in_files(sequences),
            any(_overlap(sequences, v.sequences) >= SAME_TEXT for v in versions),
            titled, srt=srt)
        version.misfiled = any(score >= self._enough(key) and self._ruled_out(key, code)
                               for key, score in version.scores.items())
        versions.append(version)
        self._set_strays_aside(code)

    def no_more_of(self, wanted: tuple[str, bool], stopped: bool = False) -> None:
        """There is no more of what to_confirm asked for, or with `stopped`, it can't be had now."""
        self.no_more.add(wanted)
        if wanted[1] and not stopped:
            self.complete.add(wanted[0])
            self._set_strays_aside(wanted[0])

    def _set_strays_aside(self, code: str) -> None:
        for changed in {code} | self._find_strays():
            kept = [v for v in self.versions[changed] if not v.misfiled]
            if kept:
                self.compared.add(changed)
                for key in self.files:
                    self.dialogue[key][changed] = max(v.scores[key] for v in kept)

    def _contradicted(self, code: str) -> list[_Version]:
        """Versions that can't be of the same episode, so at least one is filed under the wrong one."""
        kept = [v for v in self.versions.get(code, ()) if not v.misfiled and not v.copy]
        return [v for v in kept if any(
            self._likeness(v, w) < OTHER_TEXT and 2 * min(v.word_count, w.word_count) >= max(v.word_count, w.word_count)
            for w in kept if w is not v)]

    def _find_strays(self) -> set[str]:
        """Set aside contradicted versions that are outvoted, or that have the text of an episode whose own versions agree.

        One against one settles nothing: if a release has two episodes swapped, each has the other's text.
        Returns the codes that had such a version.
        """
        doubted = {code: found for code in self.versions if len(self.versions[code]) > 1 and (found := self._contradicted(code))}
        outvoted = [(code, v) for code, found in doubted.items() if self._all_in(code) for v in found if self._outvoted(code, v)]
        self.voted |= {code for code, _ in outvoted}
        strays = outvoted + [(code, v) for code, found in doubted.items() for v in found if any(
            self._likeness(v, w) >= STRONG_DIALOGUE for other, versions in self.versions.items()
            if other != code and other not in doubted and other not in self.voted and self._all_in(other)
            and sum(not w.misfiled for w in versions) > 1
            for w in versions if not w.misfiled)]
        for code, stray in strays:
            for version in self.versions[code]:  # its copies too, which contradict nothing by themselves
                version.misfiled |= version is stray or self._likeness(version, stray) >= SAME_TEXT
        return {code for code, _ in strays}

    def _all_in(self, code: str) -> bool:
        return not self.more_to_come or code in self.complete or len(self.versions[code]) >= MAX_CHECKED

    def _in_doubt(self, code: str) -> bool:
        """Whether its versions contradict each other, or those of such an episode have the same text as its own."""
        return bool(self._contradicted(code)) or any(
            self._likeness(v, w) >= STRONG_DIALOGUE
            for other in self.versions if other != code for v in self._contradicted(other)
            for w in self.versions[code] if not w.misfiled)

    def _outvoted(self, code: str, version: _Version) -> bool:
        """Copies count here: each is another release that has this text under this number."""
        def votes(v: _Version) -> int:
            return sum(self._likeness(v, w) >= STRONG_DIALOGUE for w in kept)

        kept = [v for v in self.versions[code] if not v.misfiled]
        return any(votes(w) > votes(version) for w in kept if self._likeness(version, w) < OTHER_TEXT)

    def _unclear(self, key: str, code: str) -> bool:
        """Whether only a contradicted version fits this file, and nothing else says it is that episode."""
        enough, doubted = self._enough(key), self._contradicted(code)
        return (bool(doubted) and not self._backed_up(key, code)
                and all(v in doubted for v in self.versions[code] if not v.misfiled and v.scores[key] >= enough))

    def to_confirm(self, key: str) -> tuple[str, bool] | None:
        """An episode whose subtitles fit this file but need another version to be trusted.

        The second value says whether a copy of a saved text will do, which it does to outvote a contradicted one.
        """
        for code in self._fitting(key):
            wanted = code, self._in_doubt(code)
            if len(self.versions[code]) < MAX_CHECKED and wanted not in self.no_more and (wanted[1] or not self._confirmed(code)):
                return wanted
        return None

    def _fitting(self, key: str) -> list[str]:
        return sorted((code for code in self.versions if self.dialogue[key][code] >= self._enough(key)),
                      key=lambda code: -self.dialogue[key][code])

    def _fit_no_file(self, key: str, left_out: Collection[str]) -> list[str]:
        """Episodes this file could be whose subtitles so far fit no file, so they may be the wrong ones."""
        found = [code for code in self.allowed(key) if self.versions.get(code) and code not in left_out
                 and not self._confirmed(code)
                 and not any(self.dialogue[k][code] >= self._enough(k) for k in self.files)]
        return sorted(found, key=lambda code: (-self.rank(key, code), code))

    def to_replace(self, key: str, taken: Collection[str]) -> str | None:
        """An episode to get another version of, for a file that nothing fits."""
        if self._fitting(key):
            return None
        return next((code for code in self._fit_no_file(key, taken) if len(self.versions[code]) < MAX_CHECKED
                     and (code, False) not in self.no_more), None)

    def to_back_up(self, key: str, taken: Collection[str], asked: Collection[tuple[str, bool]]) -> tuple[str, bool] | None:
        """An episode that a version from another service could settle this file with.

        The second value says whether versions contradict each other, so that a second one may be needed to decide.
        """
        fitting = self._fitting(key)
        for code in fitting:
            wanted = code, bool(self._contradicted(code))
            if code not in taken and wanted not in asked and (wanted[1] or not self._confirmed(code)):
                return wanted
        if fitting:
            return None
        return next(((code, False) for code in self._fit_no_file(key, taken) if (code, False) not in asked), None)

    def _enough(self, key: str) -> float:
        return STRONG_DIALOGUE if self.files[key].dialogue else SPOKEN_STRONG_DIALOGUE

    def _ruled_out(self, key: str, code: str) -> bool:
        allow = self.allow.get(key)
        return (allow is not None and code not in allow
                or any(c.kind == "title" and c.alone and c.code != code
                       and (allow is None or c.code in allow) for c in self._fixed[key]))

    def _ruled_out_matches(self, key: str) -> dict[str, int]:
        """Episodes this file's credits or title rule out, though their subtitles match it.

        The number is how many separate versions match.
        """
        found = Counter(code for code, versions in self.versions.items()
                        if self._ruled_out(key, code) for v in versions
                        if not v.copy and v.scores[key] >= self._enough(key))
        return dict(found)

    def _disputes(self, key: str) -> dict[str, int]:
        """Those that could still be right. Subtitles numbered in another order are not: this file's credits then agree
        with its own subtitles, or the credits of this file and of another one name an episode each."""
        found = self._ruled_out_matches(key)
        own = self._credited(key)
        if own and any(c.kind == "subtitles" and c.alone and c.code == own for c in self.clues(key)):
            return {}
        return {code: number for code, number in found.items()
                if not own or not any(self._is_that_episode(other, code, own) for other in self.files if other != key)}

    def _credited(self, key: str) -> str | None:
        """The episode the credits prove."""
        return next((c.code for c in self._fixed[key] if c.kind == "credits" and c.alone), None)

    def _is_that_episode(self, key: str, code: str, instead_of: str) -> bool:
        """Two files that seem swapped don't count: TMDB could have their credits the wrong way round."""
        return (self._credited(key) == code and instead_of not in self._ruled_out_matches(key)
                and all(v.scores[key] < self._enough(key) for v in self.versions[code] if v.misfiled))

    def misfiled(self) -> frozenset[str]:
        return frozenset(code for code, versions in self.versions.items()
                         if any(v.misfiled for v in versions))

    def can_try_another(self, code: str) -> bool:
        return 0 < self.tried(code) < MAX_VERSIONS and code not in self.no_others

    def tried(self, code: str) -> int:
        return len(self.versions.get(code, ())) + self._elsewhere[code]

    def _backed_up(self, key: str, code: str) -> bool:
        """Subtitles can be filed under the wrong episode, so one set isn't enough alone.

        Credits that fit many episodes would fit the wrong one just as well. Where versions contradict each other, more
        of them isn't enough either: several releases can have the same two episodes swapped.
        """
        fit = self.allow.get(key, frozenset())
        if code in fit and len(fit) <= CREDITS_BACKUP_MAX:
            return True
        summary = self._summary_clue(key)
        if summary and summary.code == code:
            return True
        if code in self.voted or self._contradicted(code):
            return False
        matching = [v for v in self.versions[code]
                    if not v.misfiled and v.scores[key] >= self._enough(key)]
        return any(v.titled for v in matching) or sum(not v.copy for v in matching) > 1

    def _confirmed(self, code: str) -> bool:
        """Whether two separate versions agree with each other, so they are surely its own."""
        kept = [v for v in self.versions[code] if not v.misfiled and not v.copy]
        return any(self._likeness(a, b) >= STRONG_DIALOGUE
                   for n, a in enumerate(kept) for b in kept[:n])

    def doubtful(self, key: str) -> list[str]:
        """Episodes this file points to whose subtitles so far match no file, likeliest first."""
        fit = self.fit.get(key, frozenset())
        named = {c.code for c in self._fixed[key] if c.kind == "title"}
        named |= {c.code for c in [self._summary_clue(key)] if c}
        if len(fit) <= CREDITS_BACKUP_MAX:
            named |= fit
        found = [code for code in named & self.allowed(key)
                 if self.can_try_another(code) and not self._confirmed(code)
                 and not any(self.dialogue[k][code] >= self._enough(k) for k in self.files)]
        return sorted(found, key=lambda code: (-self._rank_before_dialogue(key, code), code))

    def allowed(self, key: str) -> set[str]:
        """Episodes the credits don't rule out; empty when they fit another season only."""
        return set(self.by_code) & self.allow[key] if key in self.allow else set(self.by_code)

    def rank(self, key: str, code: str) -> float:
        """Orders guesses and downloads; never decides a match."""
        return self.dialogue[key][code] + self._rank_before_dialogue(key, code)

    def _rank_before_dialogue(self, key: str, code: str) -> float:
        closeness = 0.0
        duration, runtime = self.files[key].duration_s, self.by_code[code].runtime_min
        if duration is not None and runtime is not None:
            closeness = max(0.0, 1 - abs(duration / 60 - runtime) / 10)
        title = any(c.kind == "title" and c.code == code for c in self._fixed[key])
        credited = code in self.fit.get(key, ())
        return (1.0 * title + 0.5 * credited + 0.05 * self.summary[key][code]
                + 0.02 * closeness)

    def _similar_length(self, key: str, code: str) -> bool:
        best = max((v for v in self.versions[code] if not v.misfiled),
                   key=lambda v: v.scores[key])
        counts = self.word_count[key], best.word_count
        return min(counts) >= SIMILAR_LENGTH * max(counts)

    def _rivals(self, key: str, code: str) -> list[str]:
        """The likeliest other episodes, to compare before trusting a doubtful match."""
        others = [c for c in self.by_code if c in self.allowed(key) and c != code
                  and (c in self.compared or c not in self.unavailable
                       and (not self.tried(c) or self.can_try_another(c)))]
        others.sort(key=lambda c: -self._rank_before_dialogue(key, c))
        return others[:OTHERS_TO_CHECK]

    def _checked(self, key: str, code: str) -> bool:
        rivals = self._rivals(key, code)
        enough = min(OTHERS_TO_CHECK, len(self.allowed(key) - {code}))
        return len(rivals) >= enough and self.compared.issuperset(rivals)

    def _subtitles_clue(self, key: str, code: str, share: float) -> Clue:
        detail = f"{share:.0%} of the dialogue matches known subtitles"
        if not self._similar_length(key, code):
            return Clue("subtitles", code, f"{detail}, but they are a different length", False)
        if share < CLEAR_DIALOGUE and not self._checked(key, code):
            return Clue("subtitles", code, f"{detail}, but similar episodes weren't compared",
                        False)
        if not self._backed_up(key, code):
            return Clue("subtitles", code, f"{detail}, but nothing else backs it up", False)
        return Clue("subtitles", code, detail, True)

    def points_to(self, key: str, code: str) -> bool:
        summary = self._summary_clue(key)
        return (summary is not None and summary.code == code
                or any(c.kind == "title" and c.code == code for c in self._fixed[key]))

    def next_check(self, key: str) -> str | None:
        """An episode to compare because the best match by subtitles is doubtful."""
        for clue in self.clues(key):
            if clue.kind == "subtitles" and (
                    not self._similar_length(key, clue.code)
                    or self.dialogue[key][clue.code] < CLEAR_DIALOGUE):
                return next((c for c in self._rivals(key, clue.code) if c not in self.compared),
                            None)
        return None

    def top_three(self, key: str) -> list[tuple[str, float, float]]:
        likeliest = sorted(self.by_code, key=lambda code: -self.rank(key, code))[:3]
        return [(c, self.dialogue[key][c], self.summary[key][c]) for c in likeliest]

    def clues(self, key: str) -> list[Clue]:
        """Everything that clearly favours one episode, strongest first."""
        found = list(self._fixed[key])
        (code, first), (_, second) = self._best_two(self.dialogue[key])
        enough = self._enough(key)
        if first >= enough and first - second >= (
                STRONG_MARGIN if self.files[key].dialogue else SPOKEN_STRONG_MARGIN) and not self._unclear(key, code):
            found.append(self._subtitles_clue(key, code, first))
        summary = self._summary_clue(key)
        # its real subtitles say more than its summary
        if summary and not (summary.code in self.compared and (
                self.dialogue[key][summary.code] < enough
                or any(c.kind == "subtitles" and c.code != summary.code for c in found))):
            found.append(summary)
        fit = self.allow.get(key, frozenset())
        if 2 <= len(fit) <= CREDITS_BACKUP_MAX:
            backed = [c.code for c in found if c.kind not in _NARROWING and c.code in fit
                      and (c.kind != "subtitles" or self._backed_up(key, c.code))]
            if backed:
                found.append(Clue("shared credits", backed[0],
                                  f"The credits fit only {', '.join(sorted(fit))}", False))
        order = list(CLUE_LABELS)
        return sorted(found, key=lambda clue: order.index(clue.kind))

    def _summary_clue(self, key: str) -> Clue | None:
        """The summary that clearly fits best, in the chosen seasons and in every other one."""
        allowed, spoken = self.allowed(key), not self.files[key].dialogue
        (code, first), (_, second) = self._best_two(
            {c: score for c, score in self.summary[key].items() if c in allowed})
        margin = SPOKEN_LIKELY_MARGIN if spoken else LIKELY_MARGIN
        lead = min(first - second, self._lead[key][code] if code and self._lead else 1.0)
        if first < (SPOKEN_LIKELY_SUMMARY if spoken else LIKELY_SUMMARY) or lead < margin:
            return None
        return Clue("summary", code, f"{first:.0%} of the summary's words are spoken", False)

    def settled(self, key: str) -> bool:
        """Whether more downloads couldn't help, apart from those next_check asks for."""
        clues = self.clues(key)
        if self._disputes(key) and any(c.alone and c.code not in self.compared | self.unavailable
                                       for c in clues):
            return False  # subtitles of the episode it names could settle the disagreement
        return any(clue.alone or clue.kind == "subtitles" for clue in clues)

    def _judge(self, key: str, clues: list[Clue]) -> tuple[str, str | None, str]:
        """(strong, likely or unsure, episode code, reason), looking at this file alone."""
        if key in self.fit and not self.allowed(key):
            return "unsure", None, (f"The credits fit {', '.join(sorted(self.fit[key]))}, {NOT_CHOSEN}")
        if key in self.elsewhere:
            return "unsure", None, (f"The title card fits {self.elsewhere[key].code}, {NOT_CHOSEN}")
        naming = [c for c in clues if c.kind not in _NARROWING]
        if not naming:
            return "unsure", None, ""
        code = naming[0].code
        agreeing = [c for c in clues if c.code == code]
        kinds = list(dict.fromkeys(CLUE_LABELS[c.kind].lower() for c in agreeing))
        said = [(CLUE_LABELS[c.kind], c.code) for c in naming]
        disagree = len({c.code for c in naming}) > 1
        if key in self.allow and not self.allow[key].issuperset(c.code for c in naming):
            fit = sorted(self.fit[key])
            said += [("Credits", other) for other in (fit if len(fit) <= CREDITS_BACKUP_MAX else ["others"])]
            disagree = True
        if disputes := self._disputes(key):
            # one version may be filed wrongly, if two kinds of clue or its own subtitles say so
            backed = len(kinds) > 1 or any(c.kind == "subtitles" for c in agreeing)
            said += [("Dialogue", other) for other in sorted(disputes)]
            disagree = disagree or not backed or max(disputes.values()) > 1
        if disagree:
            return "unsure", None, disagreement(said)
        if self._too_long(key, code):
            return "unsure", code, HOLDS_TWO
        alone = [c for c in naming if c.alone]
        if alone:
            return "strong", code, _ALONE[alone[0].kind]
        if len(kinds) > 1:  # a summary and known subtitles are both dialogue, so one kind
            return "strong", code, f"Separate clues agree: {' and '.join(kinds)}"
        by_subtitles = next((c for c in naming if c.kind == "subtitles"), None)
        return "likely", code, (f"{by_subtitles.detail}. Not confirmed." if by_subtitles
                                else _LIKELY[naming[0].kind])

    def _too_long(self, key: str, code: str) -> bool:
        duration, runtime = self.files[key].duration_s, self.by_code[code].runtime_min
        return bool(duration and runtime and duration / 60 >= TOO_LONG * runtime)

    def solve(self) -> list[MatchResult]:
        if not self.files or not self.episodes:
            return [MatchResult(key, None, False, 0.0, None, 0.0, c.problem or NO_MATCH,
                                duration_s=c.duration_s)
                    for key, c in self.files.items()]
        clues = {key: self.clues(key) for key in self.files}
        judged = {key: self._judge(key, clues[key]) for key in self.files}
        parts = self._parts(judged)
        for key, (part, reason) in parts.items():
            judged[key] = ("part", self._claim(key, judged[key]), reason)
        # one file for each episode; a strong claim beats a likely one, equal claims beat no one
        for kind in ("strong", "likely"):
            claims: dict[str, list[str]] = {}
            for key, (verdict, code, _) in judged.items():
                if verdict == kind:
                    claims.setdefault(code, []).append(key)
            rivals = [key for key, (verdict, _, _) in judged.items() if verdict == "likely"]
            for code, keys in claims.items():
                losers = keys if len(keys) > 1 else []
                if kind == "strong":
                    losers = losers + [key for key in rivals if judged[key][1] == code]
                for key in losers:
                    other = min(k for k in keys if k != key)
                    judged[key] = ("unsure", code, f"Same episode as {other_name(other, key)}")

        taken = {code for verdict, code, _ in judged.values() if verdict in ("strong", "part")}
        guesses = self._guess([key for key, (verdict, code, _) in judged.items() if code is None],
                              taken)
        free = set(self.by_code) - taken
        unsettled = [key for key, (verdict, _, _) in judged.items() if verdict not in ("strong", "part")]
        only_left = next(iter(free)) if len(free) == 1 and len(unsettled) == 1 else None

        results = []
        for key, file in self.files.items():
            verdict, code, reason = judged[key]
            if code is None:
                guess = guesses.get(key)
                fallback = NO_MATCH if self.compared else NOTHING_COMPARED
                if key in self.allow and not self.allow[key].issuperset(self.by_code):
                    fallback = CREDITS_NARROW
                named = guess in {c.code for c in clues[key] if c.kind not in _NARROWING}
                if guess is None or (not named and self.dialogue[key][guess] < GUESS_DIALOGUE
                                     and self.summary[key][guess] < GUESS_SUMMARY):
                    guess = only_left if key not in self.allow or only_left in self.allow[key] else None
                    fallback = ONLY_LEFT if guess else fallback
                likeliest = max(self.dialogue[key], key=self.dialogue[key].get)
                if self.dialogue[key][likeliest] >= STRONG_DIALOGUE:
                    fallback = (HOLDS_TWO if guess and self._too_long(key, guess) else
                                CONTRADICTED.format(likeliest) if self._unclear(key, likeliest) else TOO_CLOSE)
                unread = file.problem if not file.spoken else None
                code, reason = guess, reason or unread or fallback
            result = self._result(key, code, reason, "likely" if key in parts else verdict, clues[key])
            results.append(replace(result, part=parts[key][0]) if key in parts else result)
        return results

    def _claim(self, key: str, judged: tuple[str, str | None, str]) -> str | None:
        """The episode a file seems to be. Subtitles of only one half can keep the other from being sure."""
        verdict, code, reason = judged
        if verdict != "unsure":
            return code
        (best, first), (_, second) = self._best_two(self.dialogue[key])
        fits = not reason and first >= self._enough(key) and first - second >= STRONG_MARGIN
        return best if fits and not self._ruled_out(key, best) else None

    def _parts(self, judged: Mapping[str, tuple[str, str | None, str]]) -> dict[str, tuple[int, str]]:
        """Which part each file is, and why, wherever two files are the halves of one episode."""
        claims: dict[str, list[str]] = {}
        for key in self.files:
            if code := self._claim(key, judged[key]):
                claims.setdefault(code, []).append(key)
        found = {}
        for code, keys in claims.items():
            if len(keys) != 2 or not self._are_halves(code, *keys):
                continue
            pair, by_name = self._in_order(code, *keys)
            for part, (key, other) in enumerate((pair, pair[::-1]), 1):
                reason = HALF.format(part, other_name(other, key))
                found[key] = part, f"{reason}. {HALF_BY_NAME}" if by_name else reason
        return found

    def _are_halves(self, code: str, a: str, b: str) -> bool:
        runtime, lengths = self.by_code[code].runtime_min, [self.files[key].duration_s for key in (a, b)]
        if not runtime or not all(lengths) or min(self.word_count[a], self.word_count[b]) < FEWEST_WORDS:
            return False
        shares = [length / 60 / runtime for length in lengths]
        return (all(HALF_LENGTH[0] <= share <= HALF_LENGTH[1] for share in shares)
                and BOTH_HALVES[0] <= sum(shares) <= BOTH_HALVES[1]
                and _overlap(self._spoken[a], self._spoken[b]) < OTHER_TEXT)  # else they are copies

    def _in_order(self, code: str, a: str, b: str) -> tuple[tuple[str, str], bool]:
        """The first half, then the second. Also whether only the file names say so."""
        for version in self.versions.get(code, ()):
            if version.misfiled or any(version.scores[key] < self._enough(key) for key in (a, b)):
                continue
            spoken = words(version.srt)
            said = list(zip(spoken, spoken[1:], spoken[2:]))
            middle = [median([at for at, sequence in enumerate(said) if sequence in self._spoken[key]]) for key in (a, b)]
            if abs(middle[0] - middle[1]) >= HALVES_APART * len(said):
                return ((a, b) if middle[0] < middle[1] else (b, a)), False
        first, second = sorted((a, b), key=lambda key: [int(text) if text.isdigit() else text.casefold()
                                                        for text in re.split(r"(\d+)", key)])
        return (first, second), True

    def _guess(self, keys: list[str], taken: set[str]) -> dict[str, str]:
        """The best overall fit for the files left over, one episode each."""
        codes = [code for code in self.by_code if code not in taken]
        if not keys or not codes:
            return {}
        ranks = [[self.rank(key, code) for code in codes] for key in keys]
        rows, columns = linear_sum_assignment(ranks, maximize=True)
        guesses = {keys[row]: codes[column] for row, column in zip(rows, columns)}
        for row, key in enumerate(keys):  # equal files get equal guesses, whatever their order
            if ranks.count(ranks[row]) > 1:
                guesses[key] = codes[ranks[row].index(max(ranks[row]))]
        return guesses

    @staticmethod
    def _best_two(scores: dict[str, float]) -> list[tuple[str | None, float]]:
        ordered = sorted(scores.items(), key=lambda item: -item[1])[:2]
        return ordered + [(None, 0.0)] * (2 - len(ordered))

    def _result(self, key: str, code: str | None, reason: str, verdict: str,
                clues: list[Clue]) -> MatchResult:
        return result_of(key, verdict, code, reason, self.by_code, self.dialogue[key], clues, self.files[key].duration_s)


def result_of(key: str, verdict: str, code: str | None, reason: str, by_code: Mapping[str, Title],
              scores: Mapping[str, float], clues: Iterable[Clue], duration_s: float | None) -> MatchResult:
    """`scores` is the dialogue in common with each title compared. The best of the others is the runner-up."""
    others = {c: score for c, score in scores.items() if c != code and score > 0}
    runner_up = max(others, key=others.get, default=None)
    return MatchResult(key, by_code.get(code), verdict == "strong", scores.get(code, 0.0),
                       by_code.get(runner_up), others.get(runner_up, 0.0), reason, verdict == "likely",
                       tuple(clues), duration_s)


def other_name(other: str, key: str) -> str:
    """Folders often hold files of the same name, so add the folder when they are equal."""
    a, b = PurePath(other), PurePath(key)
    return f"{a.parent.name}/{a.name}" if a.name == b.name else a.name


def solve(files: dict[str, FileClues], episodes: list[Episode],
          references: References, show: str = "",
          whole_show: list[Episode] | None = None) -> list[MatchResult]:
    """`episodes` are the chosen seasons; `whole_show` is every season, to judge credits."""
    return _Table(files, episodes, references, show, whole_show).solve()


class StopDownloads(Exception):
    """Raised by fetch when these subtitles can't be had now. Others may still be."""


@dataclass(frozen=True)
class Outcome:
    results: list[MatchResult]
    downloaded: list[str]
    stopped: bool
    # file key -> its three likeliest episodes as (code, dialogue, summary)
    top_scores: dict[str, list[tuple[str, float, float]]] = field(default_factory=dict)
    # files that used every try while more episodes were left
    out_of_tries: frozenset[str] = frozenset()
    nothing_left: frozenset[str] = frozenset()  # and the others all have a sure match with another file
    misfiled: frozenset[str] = frozenset()  # episodes with subtitles that weren't theirs
    misnumbered: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # and those their names gave
    compared: frozenset[str] = frozenset()  # episodes that subtitles were found for


def match_with_downloads(files: dict[str, FileClues], episodes: list[Episode],
                         references: References, fetch: Callable[[Episode], Known | None],
                         skip_likely: bool = False, unavailable: Collection[str] = (),
                         show: str = "", whole_show: list[Episode] | None = None,
                         fetch_other: Callable[[Episode], Known | None] | None = None,
                         no_others: Collection[str] = (),
                         confirm: Callable[[Episode, bool], Known | None] | None = None,
                         backup: Callable[[Episode, bool], Known | None] | None = None) -> Outcome:
    """Download subtitles only to confirm the likeliest episodes of unsettled files.

    `unavailable` holds codes recently found to have no usable subtitles, and `no_others`
    those with no more versions. `fetch_other` gets a version not tried yet, and `confirm` one that uses up no limit,
    which may be a copy of a saved one if its second argument says so. `backup` gets one from the service with a
    limit, for files that the other one didn't settle. Its second argument allows a second one. All of them raise
    StopDownloads when they can't be asked now.
    """
    table = _Table(files, episodes, references, show, whole_show, more_to_come=bool(confirm))
    asked = table.unavailable = set(unavailable)
    table.no_others = set(no_others if fetch_other else table.by_code)
    tries = dict.fromkeys(files, 0)
    downloaded: list[str] = []
    results = table.solve()
    row = {key: number for number, key in enumerate(files)}

    def not_compared(key: str) -> list[str]:
        return [e.code for e in episodes if e.code in table.allowed(key)
                and e.code not in table.compared
                and (table.can_try_another(e.code) if table.tried(e.code) else e.code not in asked)]

    def next_download(key: str, passed: Collection[tuple[str, bool]] = ()) -> tuple[str, bool] | None:
        """An episode, and whether to get another version of its subtitles. `passed` are left out."""
        result = results[row[key]]
        if result.strong or result.part or table.word_count[key] < FEWEST_WORDS:
            return None
        check = table.next_check(key)
        if check and (check, table.tried(check) > 0) not in passed:
            return check, table.tried(check) > 0
        if (skip_likely and result.likely) or table.settled(key):
            return None
        doubtful = [code for code in table.doubtful(key) if (code, True) not in passed]
        left = [code for code in not_compared(key) if (code, table.tried(code) > 0) not in passed]
        if doubtful and (not left or table.points_to(key, doubtful[0])):
            return doubtful[0], True
        taken = {r.episode.code for r in results if r.strong or r.part}  # last, because even a sure match can be wrong
        code = max(left, key=lambda code: (code not in taken or table.points_to(key, code), table.rank(key, code)),
                   default=None)
        return (code, table.tried(code) > 0) if code else None

    def add(code: str, known: Known | None) -> None:
        nonlocal results
        if known is not None:
            downloaded.append(code)
            table.add_reference(code, known)
            results = table.solve()

    def get_another(wanted: tuple[str, bool]) -> None:
        nonlocal results
        known, stopped = None, False
        try:
            known = confirm(table.by_code[wanted[0]], wanted[1])
        except StopDownloads:
            stopped = True
        if known is None:
            table.no_more_of(wanted, stopped)
            results = table.solve()
        add(wanted[0], known)

    postponed: set[tuple[str, bool]] = set()

    def compare_likeliest() -> None:
        progress = True
        while progress:
            progress = False
            for key in files:
                if (confirm and not (results[row[key]].strong or results[row[key]].part) and table.word_count[key] >= FEWEST_WORDS
                        and (doubted := table.to_confirm(key))):
                    progress = True
                    get_another(doubted)
                    continue
                wanted = next_download(key, postponed)
                if wanted is None or tries[key] >= MAX_TRIES_PER_FILE:
                    continue
                code, other = wanted
                progress = True
                try:
                    known = (fetch_other if other else fetch)(table.by_code[code])
                except StopDownloads:
                    postponed.add(wanted)
                    continue
                asked.add(code)
                if other and known is None:
                    table.no_others.add(code)
                tries[key] += 1
                add(code, known)

    looked, backed_up = Counter(), Counter()  # how often for each file
    asked_backup: set[tuple[str, bool]] = set()
    waiting: set[str] = set()

    def look_further() -> bool:
        """One more version for a file that isn't settled. The service without a limit is asked first."""
        taken = {r.episode.code for r in results if r.strong or r.part}
        open_files = [key for key in files if not (results[row[key]].strong or results[row[key]].part) and table.word_count[key] >= FEWEST_WORDS]
        for key in open_files if confirm else ():
            if not results[row[key]].likely and looked[key] < MAX_LOOKS and (code := table.to_replace(key, taken)):
                looked[key] += 1
                get_another((code, False))
                return True
        for key in open_files if backup else ():
            if (results[row[key]].likely and skip_likely or backed_up[key] >= MAX_BACKUPS
                    or not (wanted := table.to_back_up(key, taken, asked_backup))):
                continue
            asked_backup.add(wanted)
            code, contradicted = wanted
            try:
                known = backup(table.by_code[code], contradicted)
                backed_up[key] += known is not None
                add(code, known)
            except StopDownloads:
                waiting.add(key)
            return True
        return False

    compare_likeliest()
    while look_further():
        compare_likeliest()
    if postponed:
        results = [replace(r, reason=WAITING, likely=False)
                   if (wanted := next_download(r.file_key)) is not None
                   and (tries[r.file_key] < MAX_TRIES_PER_FILE or wanted in postponed) else r for r in results]
    results = [replace(r, reason=WAITING) if r.file_key in waiting and not (r.strong or r.likely) else r for r in results]
    out_of_tries = frozenset(key for key in files if tries[key] >= MAX_TRIES_PER_FILE
                             and next_download(key) is not None)
    taken = {result.episode.code for result in results if result.strong or result.part}
    nothing_left = frozenset(key for key in out_of_tries if taken.issuperset(not_compared(key))
                             and not table.next_check(key) and not table.doubtful(key))
    return Outcome(results, downloaded, bool(postponed or waiting), {key: table.top_three(key) for key in files},
                   out_of_tries - nothing_left, nothing_left, table.misfiled(), table.misnumbered,
                   frozenset(table.versions) | frozenset(table.misnumbered))


def verdict(result: MatchResult) -> str:
    if result.reason == WAITING and not result.strong:
        return "not settled. It needs subtitles to compare with, and they couldn't be downloaded."
    return f"{'strong' if result.strong else 'likely' if result.likely else 'unsure'}. {result.reason}"
