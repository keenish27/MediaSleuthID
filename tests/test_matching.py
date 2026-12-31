from dataclasses import replace

import pytest

from helpers import another, half, rewrap, summary, talk, talk_words, to_srt
from mediasleuth.matching import (CREDITS_NARROW, StopDownloads, dialogue_score, disagreement, last_cue_seconds, length_clue,
                                  match_with_downloads, solve, summary_scores, words)
from mediasleuth.models import Credit, Episode, FileClues, Reference, ScreenLine


def season(overviews=None, count=15, runtimes=None):
    overviews, runtimes = overviews or {}, runtimes or {}
    return [Episode(1, n, f"Title {n}", overviews.get(n, ""), runtimes.get(n))
            for n in range(1, count + 1)]


def clues(srt, duration=None, problem=None):
    return FileClues(duration, srt, problem)


def refs(*numbers):
    """Two separate versions of each, since one isn't enough without credits."""
    return {f"S01E{n:02d}": [talk(n), another(n)] for n in numbers}


ALL = range(1, 16)


# --- text and scores

def test_words_drops_srt_noise():
    srt = "1\n00:00:01,000 --> 00:00:02,000\n<i>[DOOR SLAMS] It's</i> - fine!\n"
    assert words(srt) == ["its", "fine"]


def test_words_keeps_spoken_numbers():
    srt = "1\n00:00:01,000 --> 00:00:02,000\nCount to\n10\n\n2\n00:00:03,000 --> 00:00:04,000\n24 hours\n"
    assert words(srt) == ["count", "to", "10", "24", "hours"]


def test_words_handles_windows_line_endings_and_curly_apostrophes():
    srt = "1\r\n00:00:01,000 --> 00:00:02,000\r\n(sighs) Don\u2019t\r\n\r\n"
    assert words(srt) == ["dont"]


def test_same_dialogue_split_differently_scores_high():
    assert dialogue_score(talk(1), rewrap(1)) > 0.95


def test_different_dialogue_scores_low():
    assert dialogue_score(talk(1), talk(2)) < 0.05


def test_empty_dialogue_scores_zero():
    assert dialogue_score("", talk(1)) == 0.0


def test_too_little_dialogue_scores_zero():
    assert dialogue_score(talk(1, n=30), talk(1)) == 0.0


def test_summary_scores_weigh_the_words_found():
    episodes = season({1: "walrus piano", 2: "walrus kettle"}, count=3)
    said = "1\n00:00:01,000 --> 00:00:02,000\nthe piano\n"
    scores = summary_scores(said, episodes)
    # piano is in one of two overviews: ln(3); walrus is in both: ln(1.5)
    assert scores["S01E01"] == pytest.approx(1.0986 / (1.0986 + 0.4055), abs=1e-3)
    assert scores["S01E02"] == 0.0 and scores["S01E03"] == 0.0


def test_last_cue_seconds():
    srt = "1\n00:00:01,000 --> 00:00:02,000\nhi\n\n2\n01:02:03,500 --> 01:02:04,500\nbye\n"
    assert last_cue_seconds(srt) == 3724.5
    assert last_cue_seconds("nothing here") is None


# --- solve

def test_solve_one_disc_against_full_season():
    results = solve({"a": clues(talk(3)), "b": clues(talk(4))}, season(), refs(*ALL))
    assert [(r.episode.number, r.strong) for r in results] == [(3, True), (4, True)]


def test_last_one_left_is_a_guess_not_strong():
    results = solve({"a": clues(talk(1)), "b": clues(talk(2))}, season(count=2), refs(1))
    assert results[0].strong
    assert results[1].episode.number == 2 and results[1].strong is False
    assert "only episode left" in results[1].reason


def test_no_evidence_gives_no_guess():
    results = solve({"a": clues(talk(99))}, season(), refs(*ALL))
    assert results[0].episode is None and not results[0].strong


def test_two_close_episodes_are_unsure():
    references = refs(*ALL) | {"S01E02": talk(1)}
    results = solve({"a": clues(talk(1))}, season(), references)
    assert not results[0].strong and "too close" in results[0].reason


def test_two_strong_files_for_one_episode_are_both_unsure():
    results = solve({"/in/a.mkv": clues(talk(1)), "/in/b.mkv": clues(talk(1))}, season(), refs(*ALL))
    assert not any(r.strong or r.likely for r in results)
    assert [r.episode.number for r in results] == [1, 1]
    assert "b.mkv" in results[0].reason and "a.mkv" in results[1].reason


def test_duplicate_in_another_disc_folder_is_told_apart():
    results = solve({"/in/D1/t00.mkv": clues(talk(1)), "/in/D2/t00.mkv": clues(talk(1))},
                    season(), refs(*ALL))
    assert "D1/t00.mkv" in results[1].reason


def test_runtime_alone_is_never_enough():
    results = solve({"a": clues(talk(1), duration=1800)}, season(runtimes={4: 30}), {})
    assert not results[0].strong and results[0].episode is None


def test_more_files_than_episodes():
    results = solve({"a": clues(talk(1)), "b": clues(talk(50)), "c": clues(talk(51))},
                    season(count=1), refs(1))
    assert [r.strong for r in results] == [True, False, False]
    assert results[1].episode is None and results[2].episode is None


def test_no_episodes_at_all():
    results = solve({"a": clues(talk(1))}, [], {})
    assert results[0].episode is None and not results[0].strong


def test_problem_is_the_reason():
    results = solve({"a": clues("", problem="No English text subtitles")}, season(), refs(*ALL))
    assert results[0].reason == "No English text subtitles" and not results[0].strong


def test_close_summaries_are_not_likely():
    results = solve({"a": clues(talk(7))}, season({7: summary(7), 8: summary(7)}), {})
    assert not results[0].likely


def test_two_files_with_same_likely_episode_are_not_likely():
    results = solve({"a": clues(talk(7)), "b": clues(talk(7))},
                    season({n: summary(n) for n in ALL}), {})
    assert not any(r.likely for r in results)


def test_common_words_do_not_make_a_match():
    results = solve({"a": clues(talk(7))}, season({n: summary(7) for n in ALL}), {})
    assert not results[0].likely


def test_compared_reference_that_disagrees_is_not_likely():
    # the summary says E07, but E07's real subtitles don't match
    results = solve({"a": clues(talk(7))}, season({n: summary(n) for n in ALL}),
                    {"S01E07": talk(70)})
    assert not results[0].likely


# --- clues that need no subtitles

SHOW = "Some Show"
PEOPLE = {1: ("Dee One", "Wyn One"), 2: ("Dee Two", "Wyn Two"), 3: ("Dee Two", "Wyn Two"),
          4: ("Dee Four", "Wyn Four"), 5: ("Dee Four", "Wyn Four"), 6: ("Dee Four", "Wyn Four"),
          7: ("Dee Four", "Wyn Four")}
NAMES = {1: "It Runs Deeper", 2: "Stormed", 3: "Flight of the Pelican"}


def credited(number_in_season=1, overviews=None, runtimes=None):
    """Seven episodes: E01's credits are its own, E02-E03 share theirs, and so do E04-E07."""
    overviews, runtimes = overviews or {}, runtimes or {}
    return [Episode(number_in_season, n, NAMES.get(n, f"Quite Another Name {n}"), overviews.get(n, ""),
                    runtimes.get(n), (Credit(d, "director"), Credit(w, "writer")))
            for n, (d, w) in PEOPLE.items()]


def own_credits():
    """Three episodes that each have credits of their own."""
    return [episode for episode in credited() if episode.number in (1, 2, 4)]


def seen(*texts, spoken=None, dialogue="", duration=None):
    lines = tuple(ScreenLine(text, 2.0 * n) for n, frame in enumerate(texts)
                  for text in frame.split(" | "))
    return FileClues(duration, dialogue, None if dialogue else "No English text subtitles",
                     lines, spoken)


def by(number):
    director, writer = PEOPLE[number]
    return f"written by | {writer}", f"directed by | {director}"


SPOKEN = {n: summary(n) for n in range(1, 8)}


def one(file, episodes, references=None, **more):
    [result] = solve({"/in/a.mkv": file}, episodes, references or {}, SHOW, **more)
    return result


def test_title_card_alone_is_strong_without_subtitles():
    r = one(seen("IT RUNS DEEPER"), credited())
    assert r.strong and r.episode.number == 1 and r.dialogue == 0
    assert [c.kind for c in r.clues] == ["title"] and "title card" in r.reason.lower()


def test_unique_credits_alone_are_strong():
    r = one(seen(*by(1)), credited())
    assert r.strong and r.episode.number == 1 and "credits" in r.reason.lower()


def test_credits_from_unchosen_season_are_unsure():
    r = one(seen(*by(1), spoken=talk(3)), credited(2, SPOKEN)[1:],
            whole_show=credited(1)[:1] + credited(2)[1:])
    assert not r.strong and not r.likely
    assert "S01E01" in r.reason and "chosen season" in r.reason


def test_shared_credits_rule_out_other_episodes():
    # the summaries can't tell E01 from E05, but the credits rule out E01
    r = one(seen(*by(5), spoken=talk(9)), credited(overviews={1: summary(9), 5: summary(9)}))
    assert r.likely and r.episode.number == 5


def test_credits_shared_by_two_back_up_a_summary():
    r = one(seen(*by(2), spoken=talk(3)), credited(overviews=SPOKEN))
    assert r.strong and r.episode.number == 3


def test_credits_shared_by_four_do_not():
    r = one(seen(*by(5), spoken=talk(5)), credited(overviews=SPOKEN))
    assert r.likely and not r.strong and r.episode.number == 5


def test_shared_credits_alone_are_unsure():
    r = one(seen(*by(2)), credited())
    assert not r.strong and not r.likely


def test_summary_from_speech_alone_is_likely():
    r = one(seen(spoken=talk(5)), credited(overviews=SPOKEN))
    assert r.likely and not r.strong and r.episode.number == 5


def test_credits_with_missing_tmdb_data_are_likely():
    episodes = credited() + [Episode(1, 8, "No credits listed", "", None)]
    r = one(seen(*by(1)), episodes)
    assert r.likely and not r.strong and r.episode.number == 1


def test_one_word_title_alone_is_likely():
    r = one(seen("STORMED"), credited())
    assert r.likely and not r.strong and r.episode.number == 2
    assert r.reason == "Title card fits this episode. Not confirmed."


def test_one_word_title_and_summary_are_strong():
    assert one(seen("STORMED", spoken=talk(2)), credited(overviews=SPOKEN)).strong


LONG_SEVENTH = {**dict.fromkeys(range(1, 7), 44), 7: 87}


def test_length_and_summary_agreeing_is_strong():
    r = one(seen(spoken=talk(7), duration=87 * 60), credited(overviews=SPOKEN, runtimes=LONG_SEVENTH))
    assert r.strong and {c.kind for c in r.clues} == {"summary", "length"}


def test_length_that_disagrees_is_shown_but_does_not_overrule():
    r = one(seen(*by(1), duration=44 * 60),
            credited(runtimes={**dict.fromkeys(range(1, 7), 88), 7: 44}))
    assert r.strong and r.episode.number == 1 and "length" in {c.kind for c in r.clues}


def test_length_alone_is_never_strong_or_likely():
    r = one(seen(duration=87 * 60), credited(runtimes=LONG_SEVENTH))
    assert not r.strong and not r.likely


def test_length_and_shared_credits_are_not_strong():
    runtimes = {**dict.fromkeys(range(1, 8), 44), 2: 87}
    r = one(seen(*by(2), duration=87 * 60), credited(runtimes=runtimes))
    assert not r.strong


def minutes(*runtimes):
    return [Episode(1, n, f"T{n}", "", m) for n, m in enumerate(runtimes, 1)]


def test_length_clue_needs_a_clear_gap():
    assert length_clue(87 * 60, minutes(44, 44, 87)).code == "S01E03"
    assert length_clue(28.2 * 60, minutes(28, 29, 32)) is None
    assert length_clue(60 * 60, minutes(44, 44, 87)) is None
    assert length_clue(87 * 60, minutes(44, None, 87)) is None
    assert length_clue(None, minutes(44, 87)) is None


def test_double_length_file_is_not_strong_or_likely():
    runtimes = dict.fromkeys(range(1, 8), 22)
    r = one(seen(*by(1), duration=44 * 60), credited(runtimes=runtimes))
    assert not r.strong and not r.likely and r.episode.number == 1
    assert "may hold two episodes" in r.reason


def test_clues_that_disagree_are_unsure_and_named():
    r = one(seen("FLIGHT OF THE PELICAN", *by(1)), credited())
    assert not r.strong and not r.likely
    assert all(text in r.reason for text in ("S01E03", "S01E01", "Title card", "Credits"))


def test_subtitles_and_speech_are_one_clue():
    r = one(seen(dialogue=talk(5), spoken=talk(5)), credited(overviews=SPOKEN))
    assert r.likely and [c.kind for c in r.clues] == ["summary"]


def test_speech_uses_its_own_limits(monkeypatch):
    monkeypatch.setattr("mediasleuth.matching.SPOKEN_LIKELY_SUMMARY", 1.1)
    monkeypatch.setattr("mediasleuth.matching.SPOKEN_STRONG_DIALOGUE", 1.1)
    assert not one(seen(spoken=talk(5)), credited(overviews=SPOKEN)).likely
    assert not one(seen(spoken=talk(5)), credited(), refs(5)).strong
    assert one(seen(dialogue=talk(5)), credited(), refs(5)).strong


def test_strong_file_beats_a_likely_one_for_the_same_episode():
    sure, maybe = solve({"/in/a.mkv": seen(*by(1)), "/in/b.mkv": seen(spoken=talk(1))},
                        credited(overviews=SPOKEN), {}, SHOW)
    assert sure.strong and not maybe.likely and "a.mkv" in maybe.reason


def test_file_order_never_changes_the_match():
    files = {"/in/a.mkv": seen(*by(2)), "/in/b.mkv": seen(*by(3)), "/in/c.mkv": seen(*by(1)),
             "/in/d.mkv": seen(spoken=talk(5)), "/in/e.mkv": seen(spoken=talk(5)),
             "/in/f.mkv": seen(spoken=talk(60)), "/in/g.mkv": seen()}
    episodes = credited(overviews=SPOKEN)
    forward = {r.file_key: r for r in solve(files, episodes, {}, SHOW)}
    backward = {r.file_key: r for r in solve(dict(reversed(files.items())), episodes, {}, SHOW)}
    assert forward == backward


# --- match_with_downloads

def test_strong_file_downloads_nothing():
    fetch = Fetcher()
    with_downloads({"a": seen(*by(1), spoken=talk(1))}, credited(), {}, fetch, show=SHOW)
    assert fetch.calls == []


def test_file_with_only_speech_can_download():
    outcome = with_downloads({"a": seen(spoken=talk(4))}, credited(), {}, Fetcher(), show=SHOW)
    assert outcome.results[0].strong and outcome.results[0].episode.number == 4


def test_only_episodes_the_credits_allow_are_downloaded():
    fetch = Fetcher()
    outcome = with_downloads({"a": seen(*by(6), spoken=talk(99))}, credited(), {}, fetch, show=SHOW)
    assert set(fetch.calls) == {"S01E04", "S01E05", "S01E06", "S01E07"}
    assert not outcome.results[0].strong


def test_duplicates_ask_for_no_more_downloads():
    fetch = Fetcher()
    with_downloads({"/a.mkv": clues(talk(7)), "/b.mkv": clues(talk(7))}, season(SUMMARIES), {}, fetch)
    assert fetch.calls == ["S01E07"]


class Fetcher:
    def __init__(self, have=ALL, stop_at=None):
        self.have, self.stop_at, self.calls = have, stop_at, []

    def __call__(self, episode):
        self.calls.append(episode.code)
        if self.stop_at and len(self.calls) >= self.stop_at:
            raise StopDownloads
        return (Reference(talk(episode.number), episode.title)  # the name has the title
                if episode.number in self.have else None)

    def other(self, episode):
        """A second version; not counted in `calls`, which is about episodes."""
        return another(episode.number) if episode.number in self.have else None


def with_downloads(files, episodes, saved, fetch, **more):
    """match_with_downloads, where every episode has a second version."""
    return match_with_downloads(files, episodes, saved, fetch, fetch_other=fetch.other, **more)


SUMMARIES = {n: summary(n) for n in ALL}


def test_good_summary_needs_one_download():
    outcome = with_downloads({"a": clues(talk(7))}, season(SUMMARIES), {}, Fetcher())
    assert set(outcome.downloaded) == {"S01E07"} and outcome.results[0].strong


def test_skip_likely_needs_no_download():
    outcome = with_downloads({"a": clues(talk(7))}, season(SUMMARIES), {}, Fetcher(),
                             skip_likely=True)
    r = outcome.results[0]
    assert outcome.downloaded == [] and r.episode.number == 7 and r.likely and not r.strong
    assert r.reason == "Dialogue fits this episode's summary. Not confirmed."


def test_wrong_first_guess_tries_the_next():
    outcome = with_downloads(
        {"a": clues(talk(7))}, season({8: summary(7), 7: half(7)}), {}, Fetcher())
    assert outcome.downloaded == ["S01E08", "S01E08", "S01E07"] and outcome.results[0].strong


CARD_TITLES = ("Harbor Lantern", "Crimson Bicycle", "Velvet Thunder", "Frozen Orchard", "Silent Trumpet",
               "Golden Compass", "Paper Dragon", "Broken Mirror", "Midnight Carousel", "Copper Canyon",
               "Hollow Mountain", "Wandering Sailor")


def named_season(count, overviews=None):
    return [replace(e, title=name) for e, name in zip(season(overviews, count), CARD_TITLES)]


def sure_files(*numbers):
    """Files with a title card, so each has a sure match before anything is downloaded."""
    return {f"sure{n}": seen(CARD_TITLES[n - 1].upper()) for n in numbers}


def test_episodes_without_a_sure_match_are_tried_first():
    fetch = Fetcher()
    files = sure_files(*range(1, 12)) | {"open": clues(talk(12))}
    outcome = with_downloads(files, named_season(12), {}, fetch)
    assert set(fetch.calls) == {"S01E12"} and outcome.results[-1].strong


def test_episodes_with_a_sure_match_are_still_tried_last():
    fetch = Fetcher(have=(1, 2))
    files = sure_files(1, 2) | {"open": clues(talk(99))}
    with_downloads(files, named_season(4), {}, fetch)
    assert set(fetch.calls[:2]) == {"S01E03", "S01E04"} and {"S01E01", "S01E02"} <= set(fetch.calls)


def test_a_summary_that_clearly_fits_goes_before_an_unclaimed_episode():
    fetch = Fetcher()
    files = sure_files(1) | {"open": clues(talk(1))}
    with_downloads(files, named_season(4, {1: summary(1)}), {}, fetch)
    assert fetch.calls[0] == "S01E01"


def test_one_download_is_compared_with_all_files():
    outcome = with_downloads(
        {"a": clues(talk(1)), "b": clues(talk(2))},
        season({2: summary(1), 1: half(1)}), {}, Fetcher())
    assert set(outcome.downloaded) == {"S01E01", "S01E02"}
    assert all(r.strong for r in outcome.results)


def test_unmatchable_file_stops_after_five():
    outcome = with_downloads({"a": clues(talk(99))}, season(SUMMARIES), {}, Fetcher())
    assert len(outcome.downloaded) == 5 and not outcome.results[0].strong
    assert not outcome.stopped


def test_saved_references_are_not_fetched_again():
    saved = refs(7)
    outcome = with_downloads({"a": clues(talk(7))}, season(SUMMARIES), saved, Fetcher())
    assert outcome.downloaded == [] and outcome.results[0].strong


def test_given_references_are_not_modified():
    saved = {}
    with_downloads({"a": clues(talk(7))}, season(SUMMARIES), saved, Fetcher())
    assert saved == {}


def test_missing_subtitles_move_on_to_next():
    fetch = Fetcher(have=())
    outcome = with_downloads({"a": clues(talk(7))}, season(SUMMARIES), {}, fetch)
    assert len(fetch.calls) == len(set(fetch.calls)) == 5
    assert fetch.calls[0] == "S01E07" and outcome.downloaded == []


def test_file_without_dialogue_downloads_nothing():
    fetch = Fetcher()
    with_downloads({"a": clues("", problem="No English text subtitles")},
                         season(SUMMARIES), {}, fetch)
    assert fetch.calls == []


def test_stop_keeps_what_was_found():
    outcome = with_downloads({"a": clues(talk(1)), "b": clues(talk(2))},
                             season(SUMMARIES), refs(1), Fetcher(stop_at=1))
    assert outcome.stopped and [r.strong for r in outcome.results].count(True) == 1
    assert outcome.results[1].reason == "Waiting for subtitles"
    assert outcome.results[1].episode.number == 2 and not outcome.results[1].likely


def test_unavailable_episodes_are_not_asked_for():
    fetch = Fetcher()
    outcome = with_downloads({"a": clues(talk(7))}, season(SUMMARIES), {}, fetch,
                             unavailable={"S01E07"})
    assert "S01E07" not in fetch.calls and len(fetch.calls) == 5
    assert outcome.results[0].episode.number == 7  # still the best guess


# --- safety rules for known subtitles

def longer(number, extra):
    """The episode's own words, then `extra` words from elsewhere."""
    return to_srt(talk_words(number) + talk_words(900, extra))


def mixed(number, share):
    """`share` of this episode's 600 words, then words from elsewhere."""
    own = round(600 * share)
    return to_srt(talk_words(number)[:own] + talk_words(901, 600 - own))


def test_subtitles_of_a_different_length_are_not_strong():
    r = one(clues(longer(1, 600)), season(), refs(*ALL))
    assert r.episode.number == 1 and r.likely and not r.strong
    assert "different length" in r.reason
    assert one(clues(longer(1, 60)), season(), refs(*ALL)).strong


def test_much_longer_known_subtitles_are_not_strong_either():
    r = one(clues(talk(1)), season(), {**refs(*range(2, 16)), "S01E01": longer(1, 600)})
    assert not r.strong and r.episode.number == 1


def test_different_length_and_summary_are_still_one_clue():
    r = one(clues(longer(7, 600)), season({n: summary(n) for n in ALL}), refs(*ALL))
    assert r.likely and not r.strong


def test_different_length_with_credits_that_fit_two_is_strong():
    r = one(seen(*by(2), spoken=longer(3, 600)), credited(), refs(*range(1, 8)))
    assert r.strong and r.episode.number == 3


def test_middling_match_checks_two_more_episodes_first():
    outcome = with_downloads({"a": clues(mixed(7, 0.45))}, season(SUMMARIES), {}, Fetcher())
    assert outcome.downloaded[0] == "S01E07" and len(set(outcome.downloaded)) == 3
    assert outcome.results[0].strong and outcome.results[0].episode.number == 7


def test_high_match_needs_no_more_checks():
    outcome = with_downloads({"a": clues(mixed(7, 0.9))}, season(SUMMARIES), {}, Fetcher())
    assert set(outcome.downloaded) == {"S01E07"} and outcome.results[0].strong


def test_middling_match_gives_way_to_a_better_one():
    # E08's subtitles are a different episode that shares scenes with E07
    def fetch(episode):
        return mixed(7, 0.45) if episode.number == 8 else Reference(
            talk(episode.number), episode.title)
    fetch.other = lambda episode: None if episode.number == 8 else another(episode.number)
    outcome = with_downloads({"a": clues(talk(7))}, season({8: summary(7), 7: half(7)}),
                             {}, fetch)
    assert outcome.results[0].strong and outcome.results[0].episode.number == 7


def test_middling_match_is_checked_even_when_likely_is_enough():
    outcome = with_downloads({"a": clues(mixed(7, 0.45))}, season(), {}, Fetcher(),
                             skip_likely=True, unavailable={
                                       f"S01E{n:02d}" for n in ALL if n not in (7, 8, 9)})
    assert outcome.results[0].strong and set(outcome.downloaded) == {"S01E07", "S01E08", "S01E09"}


def test_middling_match_that_cannot_be_checked_is_not_strong():
    others = {f"S01E{n:02d}" for n in ALL if n != 7}
    outcome = with_downloads({"a": clues(mixed(7, 0.45))}, season(), {}, Fetcher(),
                             unavailable=others)
    assert set(outcome.downloaded) == {"S01E07"} and not outcome.results[0].strong


def test_middling_match_waits_when_downloads_stop():
    outcome = with_downloads({"a": clues(mixed(7, 0.45))}, season(), refs(7),
                             Fetcher(stop_at=1), skip_likely=True)
    r = outcome.results[0]
    assert outcome.stopped and not r.strong and r.reason == "Waiting for subtitles"


def test_different_length_checks_two_more_then_stops():
    outcome = with_downloads({"a": clues(longer(7, 600))}, season(SUMMARIES), refs(7),
                             Fetcher(), skip_likely=True)
    assert len(outcome.downloaded) == 2 and outcome.results[0].likely


def test_very_little_dialogue_downloads_nothing():
    fetch = Fetcher()
    with_downloads({"a": clues(talk(7, n=250))}, season(), {}, fetch)
    assert fetch.calls == []
    with_downloads({"a": clues(talk(7, n=350))}, season(), {}, fetch)
    assert fetch.calls


# --- subtitles filed under the wrong episode

class Library:
    """Gives each episode's versions in turn; `first` and `other` are the two fetchers."""

    def __init__(self, versions):
        self.versions, self.calls = {k: list(v) for k, v in versions.items()}, []

    def first(self, episode):
        self.calls.append(episode.number)
        return self._next(episode)

    def other(self, episode):
        self.calls.append(-episode.number)  # negative for another version
        return self._next(episode)

    def _next(self, episode):
        left = self.versions.get(episode.number)
        return left.pop(0) if left else None


def download(files, episodes, versions, **more):
    library = Library(versions)
    outcome = match_with_downloads(files, episodes, {}, library.first, show=SHOW,
                                   fetch_other=library.other, **more)
    return outcome, library.calls


def test_subtitles_without_credits_are_not_strong_alone():
    r = one(clues(talk(3)), season(), {"S01E03": talk(3)})
    assert r.likely and not r.strong and "nothing else backs it up" in r.reason


def test_two_separate_subtitles_that_agree_are_strong():
    assert one(clues(talk(3)), season(), {"S01E03": [talk(3), another(3)]}).strong


def test_a_copy_of_the_same_subtitles_does_not_count():
    r = one(clues(talk(3)), season(), {"S01E03": [talk(3), rewrap(3)]})
    assert r.likely and not r.strong


def test_a_lightly_edited_copy_does_not_count():
    edited = to_srt([f"fixed{n}" if n % 120 == 0 else word for n, word in enumerate(talk_words(3))])
    r = one(clues(talk(3)), season(), {"S01E03": [talk(3), edited]})
    assert r.likely and not r.strong


def test_credits_that_fit_few_episodes_back_up_subtitles():
    for number in (1, 2):  # credits of its own, and shared by two
        code = f"S01E{number:02d}"
        assert one(seen(*by(number), spoken=talk(number)), credited(), {code: talk(number)}).strong
    r = one(seen(*by(5), spoken=talk(5)), credited(), {"S01E05": talk(5)})  # shared by four
    assert r.likely and not r.strong and "nothing else backs it up" in r.reason


TITLED = [Episode(1, 1, "The Lost Harbor", "", None), Episode(1, 2, "Quiet Water (1)", "", None),
          Episode(1, 3, "Quiet Water (2)", "", None), Episode(1, 4, "Pilot", "", None),
          Episode(1, 5, "The Lost Harbor Returns", "", None)]


@pytest.mark.parametrize(("number", "release", "strong"), [
    (1, "Show.S01E01.The.Lost.Harbor.DVDRip", True),
    (1, "Show.S01E01.DVDRip", False),
    (5, "Show 105 The Lost Harbor Returns", True),    # the longer title is the one meant
    (1, "Show 101 The Lost Harbor Returns", False),   # E05's title on E01's subtitles
    (2, "Show.S01E02.Quiet.Water.DVDRip", False),     # both parts have this title
    (4, "Show.S01E04.Pilot.DVDRip", False),           # too short to trust
])
def test_title_in_the_subtitle_files_name_backs_it_up(number, release, strong):
    r = one(clues(talk(number)), TITLED, {f"S01E{number:02d}": Reference(talk(number), release)})
    assert r.strong is strong and r.likely is not strong and r.episode.number == number


def test_the_shows_own_name_backs_up_nothing():
    episodes = [Episode(1, 1, "Some Show", "", None), Episode(1, 2, "Other Things", "", None)]
    assert one(clues(talk(1)), episodes, {"S01E01": Reference(talk(1), "Some.Show.S01E01")}).likely


def test_a_title_on_subtitles_that_do_not_match_backs_up_nothing():
    held = [Reference(talk(9), "Show The Lost Harbor"), Reference(talk(1), "Show.S01E01")]
    found = one(clues(talk(1)), TITLED, {"S01E01": held})
    assert not found.strong and not found.likely
    assert found.reason == "The subtitles listed for S01E01 don't agree with each other"


def test_a_clear_summary_backs_up_subtitles():
    r = one(clues(talk(3)), season(SUMMARIES), {"S01E03": talk(3)})
    assert r.strong and r.episode.number == 3


def test_a_summary_of_another_episode_does_not():
    # E12's subtitles filed under E01, as with "Missing Ferry"
    r = one(clues(talk(12)), season(SUMMARIES), {"S01E01": talk(12)})
    assert not r.strong


def test_replacements_count_towards_five_downloads():
    versions = {n: [talk(n)] for n in range(1, 16)} | {7: [talk(70), another(70)]}
    _, calls = download({"a": clues(talk(7))}, season(SUMMARIES), versions)
    assert len(calls) == 5 and -7 in calls


def test_no_second_set_is_fetched_just_to_back_up_a_match():
    outcome, calls = download({"a": clues(talk(7), 1500)}, season(runtimes={7: 25}),
                              {7: [talk(7), another(7)]})
    assert calls == [7] and outcome.results[0].likely


def test_subtitles_the_credits_rule_out_are_never_a_match():
    # E01's subtitles are really E05's; this file's credits allow only E04 to E07
    r = one(seen(*by(5), spoken=talk(5)), credited(), {"S01E01": talk(5)})
    assert not r.strong and not r.likely and "S01E01" not in {c.code for c in r.clues}


def test_misfiled_subtitles_are_replaced():
    files = {"a": seen(*by(5), spoken=talk(5)), "b": seen(*by(2), spoken=talk(2))}
    outcome, calls = download(files, credited(), {
        4: [talk(4)], 5: [Reference(talk(5), "Quite Another Name 5")], 6: [talk(6)], 7: [talk(7)],
        2: [talk(5), talk(2)], 3: [talk(3)]})
    a, b = outcome.results
    assert a.strong and a.episode.number == 5
    assert b.strong and b.episode.number == 2 and calls.count(-2) == 1
    assert outcome.misfiled == {"S01E02"}


def test_misfiled_subtitles_do_not_disturb_the_file_they_match():
    files = {"a": seen(*by(2), spoken=talk(3)), "b": seen(*by(1))}
    r = solve(files, credited(overviews=SPOKEN), {"S01E05": talk(3)}, SHOW)[0]
    assert r.strong and r.episode.number == 3


def test_subtitles_that_contradict_a_lone_title_card_are_unsure():
    # the title may be on a prop, so matching subtitles are not simply thrown away
    r = one(seen("FLIGHT OF THE PELICAN", spoken=talk(3)), credited(), {"S01E05": talk(3)})
    assert not r.strong and not r.likely
    assert "disagree" in r.reason and "S01E03" in r.reason and "S01E05" in r.reason


def test_subtitles_that_contradict_lone_credits_are_unsure():
    r = one(seen(*by(1), spoken=talk(5)), credited(), {"S01E05": talk(5)})
    assert not r.strong and not r.likely and "disagree" in r.reason


def test_credits_overrule_subtitles_that_another_files_credits_claim():
    # numbered in another order: E01's subtitles are filed under E02, and E02's under E04
    files = {"a": seen(*by(1), spoken=talk(1)), "b": seen(*by(2), spoken=talk(2)), "c": seen(*by(4))}
    misnumbered = {"S01E02": [talk(1), another(1)], "S01E04": talk(2)}
    a, b, c = solve(files, own_credits(), misnumbered, SHOW)
    assert [r.episode.number for r in (a, b, c)] == [1, 2, 4] and a.strong and b.strong and c.strong


def test_credits_do_not_overrule_subtitles_that_match_both_files():
    files = {"a": seen(*by(1), spoken=talk(1)), "b": seen(*by(2), spoken=talk(1))}
    a, _ = solve(files, own_credits(), {"S01E02": talk(1)}, SHOW)
    assert not a.strong and "disagree" in a.reason


def test_two_files_that_seem_swapped_stay_unsure():
    # wrong subtitles look the same as credits that TMDB has the wrong way round
    files = {"a": seen(*by(1), spoken=talk(1)), "b": seen(*by(2), spoken=talk(2))}
    for r in solve(files, own_credits(), {"S01E02": talk(1), "S01E01": talk(2)}, SHOW):
        assert not r.strong and "disagree" in r.reason


def test_two_separate_versions_are_never_overruled():
    r = one(seen(*by(1), spoken=talk(1)), credited(overviews=SPOKEN), refs(5) | {
        "S01E05": [talk(1), another(1)]})
    assert not r.strong and not r.likely and "disagree" in r.reason


def test_credits_and_summary_overrule_one_misfiled_version():
    r = one(seen(*by(1), spoken=talk(1)), credited(overviews=SPOKEN), {"S01E05": talk(1)})
    assert r.strong and r.episode.number == 1


def test_its_own_subtitles_overrule_one_misfiled_version():
    r = one(seen(*by(1), spoken=talk(1)), credited(), {"S01E01": talk(1), "S01E05": talk(1)})
    assert r.strong and r.episode.number == 1


def test_credits_and_its_own_subtitles_overrule_two_misfiled_versions():
    r = one(seen(*by(1), spoken=talk(1)), credited(), {"S01E01": talk(1), "S01E05": [talk(1), another(1)]})
    assert r.strong and r.episode.number == 1


def test_a_title_and_a_summary_do_not_overrule_two_misfiled_versions():
    r = one(seen("IT RUNS DEEPER", spoken=talk(1)), credited(overviews=SPOKEN), {"S01E05": [talk(1), another(1)]})
    assert not r.strong and "disagree" in r.reason


def test_the_named_episode_is_downloaded_to_settle_a_disagreement():
    library = Library({1: [talk(1)]})
    outcome = match_with_downloads({"a": seen(*by(1), spoken=talk(1))}, credited(),
                                   {"S01E05": talk(1)}, library.first, show=SHOW,
                                   fetch_other=library.other)
    assert library.calls == [1] and outcome.results[0].strong


def test_a_disagreement_that_stays_uses_one_download():
    library = Library({n: [talk(n), another(n)] for n in range(1, 8)})
    outcome = match_with_downloads({"a": seen(*by(1), spoken=talk(5))}, credited(),
                                   {"S01E05": talk(5)}, library.first, show=SHOW,
                                   fetch_other=library.other)
    assert library.calls == [1] and not outcome.results[0].strong


def test_a_title_the_credits_rule_out_is_unsure():
    r = one(seen("FLIGHT OF THE PELICAN", *by(4)), credited())
    assert not r.strong and not r.likely and "disagree" in r.reason and "S01E03" in r.reason


def test_a_title_shared_with_another_season_is_no_clue():
    chosen = [Episode(1, 7, "The Lost Harbor (1)", "", None), Episode(1, 6, "Quiet Water Rising", "", None)]
    whole = chosen + [Episode(2, 1, "The Lost Harbor (2)", "", None)]
    assert one(seen("THE LOST HARBOR"), chosen).strong
    assert not one(seen("THE LOST HARBOR"), chosen, whole_show=whole).strong


def test_a_title_from_another_season_is_unsure_and_named():
    whole = credited() + [Episode(2, 1, "The Lost Harbor", "", None,
                                  (Credit("Zed Zimmer", "director"), Credit("Yan Yates", "writer")))]
    r = one(seen("THE LOST HARBOR", *by(1)), credited(), whole_show=whole)
    assert not r.strong and not r.likely and "S02E01" in r.reason


def test_an_unchosen_episode_without_credits_makes_credits_likely():
    whole = credited() + [Episode(2, 1, "Unlisted People Here", "", None)]
    r = one(seen(*by(1)), credited(), whole_show=whole)
    assert r.likely and not r.strong
    specials = credited() + [Episode(0, 1, "Unlisted Special Here", "", None)]
    assert one(seen(*by(1)), credited(), whole_show=specials).strong


def test_an_episode_without_credits_is_not_ruled_out():
    episodes = credited() + [Episode(1, 8, "Unlisted People Here", "", None)]
    r = one(seen(*by(1), spoken=talk(8)), episodes, refs(8))
    assert not r.strong and not r.likely and "S01E08" in r.reason


def test_checking_a_doubtful_match_keeps_to_the_version_cap():
    held = {"S01E05": mixed(5, 0.45), "S01E04": [talk(1), another(1)], "S01E06": talk(6), "S01E07": talk(7)}
    held["S01E04"].append(longer(1, 200))
    files = {"a": seen(*by(4), spoken=talk(5)), "b": seen(*by(1), spoken=talk(1))}
    library = Library({n: [talk(n), another(n)] for n in range(1, 8)})
    match_with_downloads(files, credited(), held, library.first, show=SHOW,
                         fetch_other=library.other)
    assert -4 not in library.calls


def test_subtitles_that_miss_a_well_supported_file_are_replaced():
    # credits shared by two and the summary say E03, but its first subtitles match nothing
    files = {"a": seen(*by(2), spoken=talk(3))}
    library = Library({3: [talk(3)]})
    outcome = match_with_downloads(files, credited(overviews=SPOKEN), {"S01E03": talk(77)},
                                   library.first, show=SHOW, fetch_other=library.other)
    assert library.calls == [-3] and outcome.results[0].strong


def test_other_versions_known_not_to_exist_are_not_asked_for():
    _, calls = download({"a": clues(talk(7))}, season(SUMMARIES), {7: [talk(7)]},
                        no_others={"S01E07"})
    assert calls == [7]


def test_file_with_a_second_version_to_come_waits_when_downloads_stop():
    def stop(episode):
        raise StopDownloads
    outcome = match_with_downloads({"a": clues(talk(7))}, season(SUMMARIES), {"S01E07": talk(70)},
                                   Fetcher(), fetch_other=stop)
    assert outcome.stopped and outcome.results[0].reason == "Waiting for subtitles"


# --- summaries of other seasons

def test_summary_must_beat_other_seasons_too():
    mine, others = credited(overviews=SPOKEN), credited(2, {4: summary(5)})
    r = one(seen(spoken=talk(5)), mine, whole_show=mine + others)
    assert not r.likely and not r.strong


def test_specials_do_not_count_as_another_season():
    mine, specials = credited(overviews=SPOKEN), credited(0, {4: summary(5)})
    assert one(seen(spoken=talk(5)), mine, whole_show=mine + specials).likely


def test_seasons_the_credits_rule_out_do_not_count():
    mine = credited(overviews=SPOKEN)
    other = [Episode(2, 1, "Elsewhere", summary(5), None,
                     (Credit("Dee Far", "director"), Credit("Wyn Far", "writer")))]
    assert one(seen(*by(5), spoken=talk(5)), mine, whole_show=mine + other).likely


def test_disagreement_names_each_kind_of_clue_once():
    said = [("title card", "S01E01"), ("dialogue", "S01E04"), ("dialogue", "S01E01"), ("dialogue", "S01E04")]
    assert disagreement(said) == "The clues disagree. Title card: S01E01. Dialogue: S01E04 and S01E01."
    assert disagreement([("credits", "others")]) == "The clues disagree. Credits: others."


def test_credits_that_only_narrow_it_down_are_the_reason():
    [result] = solve({"a": seen(*by(6), spoken=talk(99))}, credited(), {}, SHOW)
    assert not (result.strong or result.likely) and result.reason == CREDITS_NARROW


# --- versions that contradict each other

PLAIN = [Episode(1, n, "", "", None) for n in range(1, 5)]
FIRST, SECOND = Reference(talk(1), "Release A"), Reference(another(1), "Release B")


def matched(files, listed, confirm, **options):
    return match_with_downloads({name: clues(talk(n)) for name, n in files.items()}, PLAIN, listed, lambda episode: None,
                                True, fetch_other=lambda episode: None, confirm=confirm, **options)


class More:
    """Gives each episode's further versions once."""

    def __init__(self, **versions):
        self.versions, self.asked = versions, []

    def __call__(self, episode, copy):
        self.asked.append((episode.code, copy))
        left = self.versions.get(episode.code)
        return left.pop(0) if left else None


def test_a_lone_match_is_confirmed_by_another_version():
    more = More(S01E01=[SECOND])
    assert matched({"a": 1}, {"S01E01": [FIRST]}, more).results[0].strong
    assert more.asked == [("S01E01", False)]


def test_a_lone_match_stays_likely_when_there_is_no_other_version():
    more = More()
    assert matched({"a": 1}, {"S01E01": [FIRST]}, more).results[0].likely
    assert more.asked == [("S01E01", False)]


def test_a_version_of_another_episode_takes_the_likely_match_back():
    [found] = matched({"a": 1}, {"S01E02": [FIRST]}, More(S01E02=[Reference(talk(2), "B")])).results
    assert not found.strong and not found.likely
    assert found.reason == "The subtitles listed for S01E02 don't agree with each other"


def test_a_release_with_two_episodes_swapped_decides_nothing():
    listed = {"S01E01": [Reference(talk(2), "A")], "S01E02": [Reference(talk(1), "A")]}
    more = More(S01E01=[Reference(talk(1), "B")], S01E02=[Reference(talk(2), "B")])
    assert not any(r.strong or r.likely for r in matched({"a": 1, "b": 2}, listed, more).results)


def test_two_more_releases_outvote_the_one_with_swapped_episodes():
    listed = {"S01E01": [Reference(talk(2), "A")], "S01E02": [Reference(talk(1), "A")]}
    more = More(**{f"S01E0{n}": [Reference(talk(n), "B"), Reference(talk(n), "C")] for n in (1, 2)})
    found = matched({"a": 1, "b": 2}, listed, more)
    assert [r.episode.number for r in found.results if r.likely or r.strong] == [1, 2]
    assert found.misfiled == {"S01E01", "S01E02"}


def swapped(*releases):
    """Each release's versions of episodes 1 and 2. In a lower case one, they have each other's text."""
    def one(n, release):
        real = n if release.isupper() else 3 - n
        return Reference((talk if release in "aA" else another)(real), f"Release {release}")
    return {f"S01E0{n}": [one(n, release) for release in releases] for n in (1, 2)}


def test_every_version_is_in_before_a_vote_decides():
    """Two releases have the episodes swapped, and the fourth one listed makes it a tie."""
    more = More(**swapped("a", "b", "B"))
    found = matched({"a": 1, "b": 2}, swapped("A"), more)
    assert not any(r.strong or r.likely for r in found.results)
    assert not found.misfiled


def test_an_episode_that_agrees_with_itself_waits_for_the_vote_on_its_neighbor():
    """Its own two versions are both from releases with the episodes swapped."""
    first, second = swapped("a", "b"), swapped("A", "a", "b", "B")
    listed = {"S01E01": first["S01E01"], "S01E02": second["S01E02"][:2]}
    more = More(S01E01=swapped("A", "B")["S01E01"], S01E02=second["S01E02"][2:])
    assert not any(r.strong or r.likely for r in matched({"a": 1, "b": 2}, listed, more).results)


def test_a_vote_alone_is_never_strong():
    found = matched({"a": 1, "b": 2}, swapped("A"), More(**swapped("a", "B")))
    assert [(r.episode.number, r.likely, r.strong) for r in found.results] == [(1, True, False), (2, True, False)]


def test_a_copy_of_an_outvoted_version_is_set_aside_with_it():
    more = More(S01E01=[SECOND], S01E02=[Reference(talk(1), "B"), *(Reference(talk(2), name) for name in "CDE")])
    [found] = matched({"a": 1}, {"S01E01": [FIRST], "S01E02": [Reference(talk(1), "A")]}, more).results
    assert found.episode.number == 1 and (found.likely or found.strong)


def test_a_vote_and_a_summary_are_strong():
    told = [Episode(1, 1, "", summary(1), None), *PLAIN[1:]]
    [found] = match_with_downloads({"a": clues(talk(1))}, told, {"S01E01": [FIRST, SECOND, WRONG]}, lambda episode: None,
                                   True, fetch_other=lambda episode: None, confirm=More()).results
    assert found.strong


def test_no_vote_when_the_service_stops_before_every_version_is_in():
    def stops(episode, copy):
        raise StopDownloads
    [found] = matched({"a": 1}, {"S01E01": [FIRST, SECOND, WRONG]}, stops).results
    assert not (found.strong or found.likely)


def test_it_stops_asking_for_versions_at_some_point():
    many = [Reference(talk(n), f"R{n}") for n in range(2, 15)]
    more = More(S01E01=many)
    matched({"a": 1}, {"S01E01": [FIRST]}, more)
    assert len(more.asked) == 4


def test_a_stray_version_is_set_aside_when_the_others_agree_on_its_real_episode():
    listed = {"S01E02": [Reference(talk(1), "A"), Reference(talk(2), "B")], "S01E01": [FIRST, SECOND]}
    found = matched({"a": 1}, listed, More())
    assert found.results[0].strong and found.results[0].episode.number == 1
    assert found.misfiled == {"S01E02"}


def test_a_short_piece_contradicts_nothing():
    piece = Reference("\n\n".join(talk(3).split("\n\n")[:20]), "Foreign lines")
    [found] = matched({"a": 1}, {"S01E01": [FIRST]}, More(S01E01=[piece])).results
    assert found.likely and found.episode.number == 1


# --- when the first service doesn't settle a file

WRONG = Reference(talk(70), "Wrong")


def test_another_version_is_tried_when_none_fits_any_file():
    """Nothing points to the episode, so only its misfit gives it away."""
    more = More(S01E03=[Reference(talk(3), "Right"), Reference(another(3), "Right too")])
    [found] = matched({"a": 3}, {f"S01E0{n}": [Reference(talk(n if n != 3 else 70), f"R{n}")] for n in range(1, 5)}, more).results
    assert found.likely and found.episode.number == 3


def test_a_version_that_fits_another_file_is_no_misfit():
    more = More()
    listed = {"S01E01": [FIRST, SECOND], "S01E02": [WRONG]}
    matched({"a": 1, "b": 4}, listed, more)
    assert "S01E01" not in [code for code, _ in more.asked]


def test_looking_for_a_version_that_fits_ends():
    more = More(**{f"S01E0{n}": [Reference(talk(n * 100 + k), f"{n}-{k}") for k in range(20)] for n in range(1, 5)})
    matched({"a": 50}, {"S01E01": [WRONG]}, more)
    assert len(more.asked) <= 10


def backed(files, listed, *found, skip_likely=True, more=None):
    asked, found = [], list(found)

    def backup(episode, contradicted):
        asked.append(episode.code)
        given = found.pop(0) if found else None
        if given is StopDownloads:
            raise StopDownloads
        return given
    outcome = match_with_downloads({name: clues(talk(n)) for name, n in files.items()}, PLAIN, listed, lambda episode: None,
                                   skip_likely, fetch_other=lambda episode: None, confirm=more or More(), backup=backup)
    return outcome, asked


def test_a_strong_match_needs_no_backup():
    assert backed({"a": 1}, {"S01E01": [FIRST, SECOND]})[1] == []


def test_a_likely_match_uses_the_backup_only_if_the_user_wants():
    outcome, asked = backed({"a": 1}, {"S01E01": [FIRST]}, SECOND)
    assert outcome.results[0].likely and asked == []
    outcome, asked = backed({"a": 1}, {"S01E01": [FIRST]}, SECOND, skip_likely=False)
    assert outcome.results[0].strong and asked == ["S01E01"]


def test_an_unsure_match_uses_the_backup():
    """The two versions contradict each other, and the backup's agrees with one."""
    outcome, asked = backed({"a": 1}, {"S01E01": [FIRST, WRONG]}, SECOND)
    assert outcome.results[0].likely and asked == ["S01E01"]


def test_a_misfit_is_backed_up_when_the_first_service_has_no_more():
    outcome, asked = backed({"a": 1}, {"S01E01": [WRONG]}, FIRST)
    assert not outcome.results[0].likely and asked == ["S01E01"] * 2  # one against one settles nothing
    outcome, asked = backed({"a": 1}, {"S01E01": [WRONG]}, FIRST, SECOND)
    assert outcome.results[0].likely and asked == ["S01E01"] * 2


def test_the_backup_is_asked_after_the_first_service():
    outcome, asked = backed({"a": 1}, {"S01E01": [WRONG]}, more=More(S01E01=[FIRST, SECOND]))
    assert outcome.results[0].likely and asked == []


def test_the_backup_is_asked_about_each_episode_a_file_fits():
    """Two releases have the episodes swapped, so the second file fits both, and settling one leaves it tied."""
    def later(reference):  # the same episode, cut a little differently
        return Reference(reference.srt.split("\n\n", 1)[1], reference.release + " later")
    right, wrong = swapped("B"), swapped("b")
    one, two = right["S01E01"][0], Reference(talk(2), "Release B")
    listed = {"S01E01": [one, replace(one, release="B again"), wrong["S01E01"][0], later(wrong["S01E01"][0])],
              "S01E02": [two, replace(two, release="B again"), Reference(talk(1), "b"), later(Reference(talk(1), "b"))]}
    outcome, asked = backed({"a": 1, "b": 2}, listed, Reference(talk(2), "Keyed"), None, Reference(talk(1), "Keyed"))
    assert list(dict.fromkeys(asked)) == ["S01E02", "S01E01"]
    assert [(r.episode.number, r.likely, r.strong) for r in outcome.results] == [(1, True, False), (2, True, False)]


def test_at_most_two_backups_for_a_file():
    listed = {f"S01E0{n}": [Reference(talk(n * 10), f"R{n}")] for n in range(1, 5)}
    assert len(backed({"a": 50}, listed, *(Reference(talk(n), str(n)) for n in range(61, 69)))[1]) == 2


@pytest.mark.parametrize("listed, kind", [([WRONG], "waiting"), ([FIRST], "likely")])
def test_at_the_limit_an_unsure_file_waits_and_a_likely_one_stays(listed, kind):
    outcome, _ = backed({"a": 1}, {"S01E01": listed}, StopDownloads, skip_likely=False)
    [found] = outcome.results
    assert found.likely == (kind == "likely") and (found.reason == "Waiting for subtitles") == (kind == "waiting")


def test_scores_are_the_same_as_comparing_each_pair():
    """The table compares every file in one pass. Short texts have too little to compare."""
    files = {"whole": talk(1), "separate": another(1), "part": talk(1, 300), "short": talk(1, 40), "none": "", "other": talk(2)}
    listed = {"S01E01": [another(1)], "S01E02": [talk(2, 200)], "S01E03": [talk(3, 45)]}
    outcome = match_with_downloads({name: clues(srt) for name, srt in files.items()}, PLAIN[:3], listed, lambda episode: None)
    for name, srt in files.items():
        for code, dialogue, _ in outcome.top_scores[name]:
            assert dialogue == dialogue_score(srt, listed[code][0]), (name, code)
