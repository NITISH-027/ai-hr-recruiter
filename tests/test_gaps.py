"""Employment gaps: read as a fact, never scored.

The last test in this file is the one that matters. It replaces the gap reader
with a function that raises, and then scores a resume with a two-year gap in it.
If the score still comes out, nothing in the arithmetic reads employment dates.
"""
from __future__ import annotations

import pathlib

import pytest

from app import experience
from app.intake import ingest
from app.service import run_extraction, run_scoring
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"


def _run(env, name: str):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                        storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        scored = run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        return scored, result.application_id


def test_a_gap_is_read_from_the_dates():
    text = (CASES / "gap_resume.txt").read_text()
    found = experience.gaps(text)
    assert len(found) == 1
    assert found[0]["months"] == 27
    assert found[0]["from"] == "Aug 2019"


def test_a_continuous_history_has_no_gap():
    assert experience.gaps((CASES / "gap_twin.txt").read_text()) == []


def test_present_and_since_are_understood():
    spans = experience.periods("Engineer, Acme, Jan 2015 to Dec 2018\nBuilder, Beta, since 2020")
    assert len(spans) == 2
    assert spans[1].open_ended is True
    assert spans[1].start == (2020, 1)


def test_short_breaks_are_not_gaps():
    text = "Engineer, Acme, Jan 2020 to Mar 2021\nEngineer, Beta, May 2021 to Dec 2022"
    assert experience.gaps(text) == []


def test_a_gap_is_shown_as_a_fact_and_says_it_is_not_scored(env):
    scored, application_id = _run(env, "gap_resume.txt")
    with env.db.tx() as conn:
        from app import service
        card = service.scorecard(conn, application_id)
    assert card["gap_facts"]["has_gap"] is True
    assert card["gap_facts"]["longest_months"] == 27
    assert "not scored" in card["gap_facts"]["note"].lower()


def test_the_same_resume_with_and_without_the_gap_scores_identically(env):
    gap, _ = _run(env, "gap_resume.txt")
    twin, _ = _run(env, "gap_twin.txt")
    assert gap["score"] == twin["score"]
    assert gap["must_have_pass"] == twin["must_have_pass"]


def test_scoring_never_reads_the_gap_reader(env, monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("scoring must not read employment dates")

    monkeypatch.setattr(experience, "facts", explode)
    scored, _ = _run(env, "gap_resume.txt")
    assert scored["score"] > 0
