"""The check for parts of the package that should be renewed."""

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "packaging"))
import newer

DOCKERFILE = "FROM python:3.14.1-slim@sha256:aa AS start\nARG PARTS_FROM=2030-01-01\n"


def answers(flaw=None, newest="1.0", digest="sha256:aa"):
    def ask(address, question=None):
        if "querybatch" in address:
            return {"results": [{"vulns": [{"id": "FLAW-1"}]} if flaw else {} for _ in question["queries"]]}
        if "/vulns/" in address:
            return {"summary": "It leaks", "affected": [{"package": {"name": "some_library"}, "ranges": [
                {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, flaw]}]}]}
        return {"digest": digest, "info": {"version": newest}}
    return ask


def check(day=date(2030, 2, 1), **found):
    return newer.check({"some-library": "1.0"}, DOCKERFILE, day, answers(**found))


def test_nothing_to_do():
    assert check() == ([], [])


@pytest.mark.parametrize("day, old", [(date(2030, 3, 2), False), (date(2030, 3, 3), True)])
def test_old_parts_must_be_renewed(day, old):
    assert bool(check(day)[0]) is old


def test_a_flaw_counts_once_there_is_a_fix():
    to_do, _ = check(flaw={"fixed": "1.1"})
    assert len(to_do) == 1 and "FLAW-1" in to_do[0] and "1.1" in to_do[0]
    to_do, to_know = check(flaw={"last_affected": "1.0"})
    assert not to_do and "no fix yet" in to_know[0]


def test_newer_versions_are_only_good_to_know():
    to_do, to_know = check(newest="2.0", digest="sha256:bb")
    assert not to_do and len(to_know) == 2 and "2.0" in to_know[0] and "3.14-slim" in to_know[1]
