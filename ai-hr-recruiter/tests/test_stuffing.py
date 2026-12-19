"""Keyword stuffing, made legible.

The claim these tests protect is narrow and checkable: a line under a skills or
requirements heading is a claim, not a record of work, so it can reach level 1 and
no further. A resume that is nothing but the job advertisement's own words
therefore cannot out-score a resume that describes the work.
"""
from __future__ import annotations

import pathlib

import pytest

from app.extraction import stuffing
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.scoring.rubric import load_all
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"


def _score(env, name: str):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                        storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        scored = run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        rows = conn.execute(
            "SELECT criterion_id, level, reason_code, note FROM criterion_score WHERE score_run_id = ?",
            (scored["score_run_id"],),
        ).fetchall()
        card = conn.execute("SELECT 1").fetchone()
        return scored, {row["criterion_id"]: dict(row) for row in rows}, result.application_id


def test_a_skills_line_is_detected_as_a_list_not_work():
    text = ("Skills: Python, Postgres, Docker, Kubernetes, Terraform\n"
            "\nExperience\nBuilt the billing service in Python.")
    assert stuffing.block_kind(text, "Skills: Python, Postgres, Docker, Kubernetes, Terraform") == "skills"
    assert stuffing.block_kind(text, "Built the billing service in Python.") is None


def test_a_pasted_requirements_block_is_detected():
    text = "Experience\nBuilt the ledger service.\n\nRequirements\n5+ years of production Python experience."
    assert stuffing.block_kind(text, "5+ years of production Python experience.") == "requirements"


def test_a_keyword_wall_is_found_and_a_sentence_is_not():
    rubric = load_all()[0]
    wall = "Skills: Python, Postgres, Docker, Kubernetes, Terraform, pytest, payments, billing"
    found = stuffing.walls(wall, rubric.criteria)
    assert found and found[0]["term_count"] >= 4
    prose = "Built the Python service that settles payments, and ran it on Kubernetes for two years."
    assert stuffing.walls(prose, rubric.criteria) == []


def test_a_stuffed_resume_scores_far_below_a_worked_one(env):
    stuffed, stuffed_rows, _ = _score(env, "stuffed_resume.txt")
    worked, worked_rows, _ = _score(env, "almost_one_away.txt")
    assert stuffed["score"] < worked["score"] - 40
    # every criterion the stuffing touched landed at level 1
    listed = [row for row in stuffed_rows.values() if row["reason_code"] == "listed_only"]
    assert len(listed) >= 5
    assert all(row["level"] == 1 for row in listed)


def test_the_ladder_explains_itself_in_words(env):
    _, rows, _ = _score(env, "stuffed_resume.txt")
    api_row = rows["BE-API"]
    assert api_row["reason_code"] == "listed_only"
    assert "list" in api_row["note"].lower()


def test_a_stuffed_resume_is_blocked_on_its_must_haves(env):
    scored, _, _ = _score(env, "stuffed_resume.txt")
    assert scored["must_have_pass"] is False
    assert set(scored["blocked_by"]) == {"BE-PY-PROD", "BE-API"}


def test_the_ui_shows_the_level_and_the_reason(env):
    from fastapi.testclient import TestClient
    from app.gate.transport import ConsoleTransport
    from app.ui_api import create_app

    _, _, application_id = _score(env, "stuffed_resume.txt")
    ui_dir = env.tmp / "no-ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"),
                     ui_dir=ui_dir)
    with TestClient(app) as client:
        detail = client.get(f"/api/candidates/{application_id}").json()
    row = next(item for item in detail["criteria"] if item["key"] == "BE-API")
    assert row["level"] == 1
    assert row["level_label"] == "listed only"
    assert row["reason_code"] == "listed_only"
    assert row["stuffed"] is True
    assert row["what_would_raise"]
    assert detail["stuffing"]["count"] >= 1
    assert "no work behind them" in detail["stuffing"]["note"]
