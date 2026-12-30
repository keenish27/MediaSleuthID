"""Made-up subtitles for tests."""

import html
import re
import random
import string


def _vocabulary() -> list[str]:
    rng = random.Random(0)
    found: dict[str, None] = {}
    while len(found) < 2000:
        found["".join(rng.choices(string.ascii_lowercase, k=rng.randint(5, 9)))] = None
    return list(found)


VOCABULARY = _vocabulary()


def _time(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole // 60 % 60:02d}:{whole % 60:02d},000"


def to_srt(tokens: list[str], per_cue: int = 8, seconds_per_cue: float = 3) -> str:
    cues = []
    for number, start in enumerate(range(0, len(tokens), per_cue)):
        begin = number * seconds_per_cue
        cues.append(f"{number + 1}\n{_time(begin)} --> {_time(begin + 2)}\n"
                    f"{' '.join(tokens[start:start + per_cue])}\n")
    return "\n".join(cues)


def talk_words(seed: int, n: int = 600) -> list[str]:
    return random.Random(seed).choices(VOCABULARY, k=n)


def talk(seed: int, n: int = 600, **layout) -> str:
    return to_srt(talk_words(seed, n), **layout)


def rewrap(seed: int) -> str:
    """The same words as talk(seed), split into cues differently."""
    return to_srt(talk_words(seed), per_cue=5, seconds_per_cue=2)


def another(seed: int) -> str:
    """A separate transcript of talk(seed): every 25th word differs."""
    return to_srt([f"other{n}" if n % 25 == 0 else word
                   for n, word in enumerate(talk_words(seed))])


def distinct(seed: int, count: int = 20) -> list[str]:
    return list(dict.fromkeys(talk_words(seed)))[:count]


def summary(seed: int) -> str:
    """20 distinct words from talk(seed)."""
    return " ".join(distinct(seed))


def half(seed: int) -> str:
    """10 words from talk(seed) and 10 outside the vocabulary."""
    return " ".join(distinct(seed, 10) + [f"zzzz{letter * 3}" for letter in "abcdefghij"])


def words(page) -> str:
    """What a page says, without its tags, on one line and with straight apostrophes."""
    text = html.unescape(re.sub(r"<[^>]*>", "", getattr(page, "text", page)))
    return re.sub(r"\s+", " ", text.replace("\u200b", "").replace("’", "'"))


def newest_group(tester) -> str:
    """History after pressing Open on the newest group."""
    page = tester.page("/history")
    first = re.search(r'<a class="btn oc" href="([^"]*)"', page)
    return tester.page(html.unescape(first[1])) if first else page
