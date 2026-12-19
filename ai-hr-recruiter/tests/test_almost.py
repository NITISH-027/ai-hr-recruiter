"""The Almost list: who was one criterion away, and what would change it."""
from __future__ import annotations

import pathlib

from app import almost, service
from app.intake import ingest
from app.service import run_extraction, run_scoring
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"


def _ingest(env, name: str):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                        storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        return result.application_id


def _almost(env):
    with env.db.tx() as conn:
        rows = conn.execute("SELECT * FROM application WHERE deleted_at IS NULL").fetchall()
        return almost.find(conn, rows, rubric_for=service.rubric_for, scorecard=service.scorecard,
                           name_of=lambda text, email: (text.splitlines()[0] if text else "Candidate"))


def test_a_candidate_one_must_have_away_is_listed(env):
    application_id = _ingest(env, "almost_one_away.txt")
    rows = _almost(env)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == application_id
    assert row["held_back"]["criterion_id"] == "BE-API"
    assert row["held_back"]["level"] == 1
    assert "listed only" in row["held_back"]["reason"].lower()
    assert row["would_score"] > row["score"]


def test_the_list_says_what_would_change_it_and_what_to_ask(env):
    _ingest(env, "almost_one_away.txt")
    row = _almost(env)[0]
    assert row["evidence_needed"]
    assert "endpoint" in row["evidence_needed"].lower() or "schema" in row["evidence_needed"].lower()
    assert row["question"]


def test_a_candidate_two_must_haves_away_is_not_almost(env):
    _ingest(env, "stuffed_resume.txt")
    assert _almost(env) == []


def test_a_candidate_with_no_blocking_issue_is_not_almost(env):
    _ingest(env, "gap_resume.txt")
    assert _almost(env) == []


def test_the_almost_list_is_empty_when_nothing_is_close(env):
    assert _almost(env) == []
