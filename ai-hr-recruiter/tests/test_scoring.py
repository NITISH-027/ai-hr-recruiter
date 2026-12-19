from __future__ import annotations

import sqlite3

import pytest

from app.scoring.levels import evaluate, months_in
from app.scoring.rubric import load_all
from app.scoring.scorer import compute, score_from_levels
from app.service import run_extraction, run_scoring
from app.intake import ingest
from tests.conftest import DEMO, REVIEW_AUTH, ROLE, to_review

RUBRIC = load_all()[0]
CRITERIA = {c.id: c for c in RUBRIC.criteria}


def claim(criterion_id, quote, strength="explicit", cid=None):
    return {"id": cid or f"c-{criterion_id}-{abs(hash(quote)) % 10000}", "criterion_id": criterion_id,
            "quote": quote, "strength": strength, "dropped": 0, "span_start": 0}


def test_formula_reproduces_the_documents_worked_example():
    levels = {"BE-PY-PROD": 3, "BE-API": 2, "BE-DB": 1, "BE-TEST": 0,
              "BE-DEPLOY": 2, "BE-DOMAIN": 1, "BE-OWN": 2, "BE-WRITE": 2}
    result = score_from_levels(RUBRIC, levels)
    assert result.score == 59.3


def test_must_have_at_level_one_blocks_regardless_of_total():
    claims = [
        claim("BE-PY-PROD", "Skills: Python, Postgres, Docker, pytest", "listed"),
        claim("BE-API", "Designed the public API and its versioning scheme, documented the trade-off"),
        claim("BE-DB", "Led a migration of the ledger schema to Postgres with zero downtime"),
        claim("BE-TEST", "Introduced a pytest suite with 84 percent coverage"),
        claim("BE-DEPLOY", "Ran the CI/CD pipeline and the incident review"),
        claim("BE-DOMAIN", "Owned the payments service in Python for four years"),
        claim("BE-OWN", "Mentored three engineers and decided the incident review process"),
        claim("BE-WRITE", "Owned the payments service in Python for 40,000 requests a day"),
    ]
    result = compute(RUBRIC, claims, "text")
    assert result.must_have_pass is False
    assert result.blocked_by == ["BE-PY-PROD"]


@pytest.mark.parametrize("quote,expected", [
    ("Owned the payments service in Python for four years", 3),
    ("Owned the payments service in Python for three years", 3),
    ("Owned the payments service in Python for two years", 2),
    ("Built a service in Python", 2),
    ("Ran a service in Python for 18 months", 2),
])
def test_production_python_ladder(quote, expected):
    outcome = evaluate(CRITERIA["BE-PY-PROD"], [claim("BE-PY-PROD", quote)], "text")
    assert outcome.level == expected


def test_listed_only_is_level_one():
    outcome = evaluate(CRITERIA["BE-PY-PROD"], [claim("BE-PY-PROD", "Python, Postgres, Redis", "listed")], "text")
    assert outcome.level == 1
    assert "skills list" in (outcome.missing_evidence or "")


def test_no_claim_is_level_zero():
    outcome = evaluate(CRITERIA["BE-PY-PROD"], [], "text")
    assert outcome.level == 0
    assert outcome.no_evidence if hasattr(outcome, "no_evidence") else outcome.level == 0


def test_api_design_needs_the_trade_off_for_level_three():
    without = evaluate(CRITERIA["BE-API"], [claim("BE-API", "Designed the REST API for the reporting service")], "")
    with_tradeoff = evaluate(
        CRITERIA["BE-API"],
        [claim("BE-API", "Designed the public API and its versioning scheme, and documented the trade-off")], "")
    assert without.level == 2
    assert with_tradeoff.level == 3


def test_testing_level_three_needs_an_outcome():
    basic = evaluate(CRITERIA["BE-TEST"], [claim("BE-TEST", "Wrote unit tests for the reporting service")], "")
    outcome = evaluate(CRITERIA["BE-TEST"],
                       [claim("BE-TEST", "Introduced a pytest suite with 84 percent coverage")], "")
    assert basic.level == 2
    assert outcome.level == 3


def test_duration_parser():
    assert months_in("four years") == 48
    assert months_in("3.5 years") == 42
    assert months_in("18 months") == 18
    assert months_in("no duration here") is None


def test_written_communication_counts_metric_claims_across_the_document():
    all_claims = [
        claim("BE-PY-PROD", "Owned the payments service in Python for 40,000 requests a day"),
        claim("BE-DB", "Led a migration across 12 services with zero downtime"),
    ]
    outcome = evaluate(CRITERIA["BE-WRITE"], [], "text", all_claims)
    assert outcome.level == 3


def test_scorer_is_deterministic(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="arjun_mehta.txt",
                        data=(DEMO / "arjun_mehta.txt").read_bytes(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=RUBRIC, model=env.model)
        first = run_scoring(conn, application_id=result.application_id, rubric=RUBRIC)
        second = run_scoring(conn, application_id=result.application_id, rubric=RUBRIC)
        assert first["score"] == second["score"]
        runs = conn.execute("SELECT * FROM score_run WHERE application_id = ?", (result.application_id,)).fetchall()
        assert len(runs) == 2, "re-scoring creates a new run and never overwrites the old one"
        levels = [
            [row["level"] for row in conn.execute(
                "SELECT level FROM criterion_score WHERE score_run_id = ? ORDER BY criterion_id", (run["id"],))]
            for run in runs
        ]
        assert levels[0] == levels[1]


def test_score_run_stores_all_five_versions(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="fatima_sheikh.pdf",
                        data=(DEMO / "fatima_sheikh.pdf").read_bytes(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=RUBRIC, model=env.model)
        scored = run_scoring(conn, application_id=result.application_id, rubric=RUBRIC)
        run = conn.execute("SELECT * FROM score_run WHERE id = ?", (scored["score_run_id"],)).fetchone()
        for field in ("document_sha256", "rubric_version", "scorer_version", "extractor_version",
                      "model_id", "prompt_version"):
            assert run[field], f"{field} must be recorded on every score run"


def test_a_score_cannot_exist_without_a_quote(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="arjun_mehta.txt",
                        data=(DEMO / "arjun_mehta.txt").read_bytes(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=RUBRIC, model=env.model)
        scored = run_scoring(conn, application_id=result.application_id, rubric=RUBRIC)
        with pytest.raises(sqlite3.IntegrityError) as error:
            conn.execute(
                "INSERT INTO criterion_score (score_run_id, criterion_id, level, weight, evidence_claim_ids,"
                " no_evidence) VALUES (?, 'BE-TEST', 3, 10, '[]', 0)",
                (scored["score_run_id"],),
            )
        assert "evidence" in str(error.value)


def test_evidence_must_point_at_a_kept_claim(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="arjun_mehta.txt",
                        data=(DEMO / "arjun_mehta.txt").read_bytes(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=RUBRIC, model=env.model)
        scored = run_scoring(conn, application_id=result.application_id, rubric=RUBRIC)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO criterion_score (score_run_id, criterion_id, level, weight, evidence_claim_ids,"
                " no_evidence) VALUES (?, 'BE-TEST', 2, 10, '[\"no-such-claim\"]', 0)",
                (scored["score_run_id"],),
            )


def test_scorecard_carries_a_quote_on_every_non_zero_line(review):
    application_id = to_review(review, DEMO / "arjun_mehta.txt")
    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    for row in card["criteria"]:
        if row["level"] > 0:
            assert row["quote"], f"{row['criterion_id']} has level {row['level']} with no quote"
            assert row["source_page"] >= 1
    assert card["versions"]["rubric_version"] == "1.0.0"
