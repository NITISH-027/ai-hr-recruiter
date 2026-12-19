from __future__ import annotations

import sqlite3

import pytest

from app.extraction.extractor import extract_application
from app.extraction.model import parse_extraction_payload
from app.intake import ingest
from app.service import run_extraction
from tests.conftest import DEMO, ROLE
from tests.doubles import CountingModel, FabricatingModel, VerdictModel


def _ingest(env, path=DEMO / "arjun_mehta.txt"):
    with env.db.tx() as conn:
        return ingest(conn, role_id=ROLE, filename=path.name, data=path.read_bytes(), storage_dir=env.tmp / "s")


def test_every_kept_claim_is_a_verbatim_substring_at_its_span(env):
    result = _ingest(env)
    with env.db.tx() as conn:
        outcome = extract_application(conn, application_id=result.application_id, rubric=env.rubric,
                                      model=env.model)
        document = conn.execute("SELECT text FROM document WHERE id = ?", (result.document_id,)).fetchone()
        assert outcome.claims
        for claim in outcome.claims:
            start, end = claim["span"]
            assert document["text"][start:end] == claim["quote"]
            assert len(claim["quote"]) >= 20
            assert claim["strength"] in ("explicit", "implied", "listed")


def test_fabricated_quote_is_dropped_with_a_reason(env):
    result = _ingest(env)
    with env.db.tx() as conn:
        outcome = extract_application(conn, application_id=result.application_id, rubric=env.rubric,
                                      model=FabricatingModel())
        reasons = [d["reason"] for d in outcome.dropped]
        assert any("quote_not_found" in reason for reason in reasons)
        # The real quote from the same model still lands.
        assert any(c["criterion_id"] == "BE-API" for c in outcome.claims)
        rows = conn.execute("SELECT * FROM claim WHERE application_id = ? AND dropped = 1",
                            (result.application_id,)).fetchall()
        assert rows and all(row["drop_reason"] for row in rows)


def test_model_cannot_return_a_verdict_field(env):
    payload = {"claims": [
        {"criterion_id": "BE-PY-PROD", "statement": "x", "quote": "y" * 30, "score": 95},
        {"criterion_id": "BE-API", "statement": "x", "quote": "z" * 30, "recommendation": "hire"},
    ]}
    parsed = parse_extraction_payload(payload)
    assert len(parsed.claims) == 2
    assert all(c.rejected_reason for c in parsed.claims)
    assert any(a["kind"] == "model_returned_verdict_field" for a in parsed.anomalies)


def test_verdict_model_claims_are_stored_as_dropped(env):
    result = _ingest(env)
    with env.db.tx() as conn:
        outcome = extract_application(conn, application_id=result.application_id, rubric=env.rubric,
                                      model=VerdictModel())
        assert any("verdict" in d["reason"] for d in outcome.dropped)


def test_database_trigger_rejects_a_claim_that_is_not_verbatim(env):
    result = _ingest(env)
    with env.db.tx() as conn:
        with pytest.raises(sqlite3.IntegrityError) as error:
            conn.execute(
                "INSERT INTO claim (id, application_id, document_id, source, criterion_id, statement, quote,"
                " page, span_start, span_end, strength, extractor_version, dropped, created_at)"
                " VALUES ('c1',?,?,'resume','BE-PY-PROD','s','this text is not in the document',1,0,30,"
                " 'explicit','test',0,'2026-12-19T00:00:00+00:00')",
                (result.application_id, result.document_id),
            )
        assert "verbatim" in str(error.value)


def test_dropped_claim_requires_a_reason(env):
    result = _ingest(env)
    with env.db.tx() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO claim (id, application_id, document_id, source, criterion_id, statement, quote,"
                " page, strength, extractor_version, dropped, created_at)"
                " VALUES ('c2',?,?,'resume','BE-PY-PROD','s','q',1,'explicit','test',1,'2026-12-19T00:00:00+00:00')",
                (result.application_id, result.document_id),
            )


def test_two_passes_are_cached(env):
    result = _ingest(env)
    model = CountingModel()
    with env.db.tx() as conn:
        extract_application(conn, application_id=result.application_id, rubric=env.rubric, model=model)
        extract_application(conn, application_id=result.application_id, rubric=env.rubric, model=model)
        assert model.extract_calls == 1
        assert model.classify_calls == 1


def test_short_quote_is_dropped(env):
    from app.extraction.model import ExtractionResponse, RawClaim

    class ShortQuoteModel:
        model_id = "short-1"
        prompt_version = "short-v1"

        def extract(self, masked_text, criteria):
            return ExtractionResponse(claims=[RawClaim(criterion_id="BE-PY-PROD", statement="s", quote="Python")])

        def classify(self, masked_text, claims, criteria):
            return ["explicit"]

    result = _ingest(env)
    with env.db.tx() as conn:
        outcome = extract_application(conn, application_id=result.application_id, rubric=env.rubric,
                                      model=ShortQuoteModel())
        assert outcome.claims == []
        assert any("quote_not_found" in d["reason"] for d in outcome.dropped)


def test_unknown_criterion_is_dropped(env):
    from app.extraction.model import ExtractionResponse, RawClaim

    class WrongCriterionModel:
        model_id = "wrong-1"
        prompt_version = "wrong-v1"

        def extract(self, masked_text, criteria):
            return ExtractionResponse(claims=[RawClaim(
                criterion_id="BE-NOT-A-CRITERION", statement="s",
                quote="Owned the payments service in Python for four years", strength="explicit")])

        def classify(self, masked_text, claims, criteria):
            return ["explicit"]

    result = _ingest(env)
    with env.db.tx() as conn:
        outcome = extract_application(conn, application_id=result.application_id, rubric=env.rubric,
                                      model=WrongCriterionModel())
        assert any("unknown_criterion" in d["reason"] for d in outcome.dropped)


def test_reextraction_is_refused_after_approval(review):
    from tests.conftest import REVIEW_AUTH, to_review

    application_id = to_review(review, DEMO / "arjun_mehta.txt")
    draft = review.post(f"/applications/{application_id}/drafts", json={"kind": "interview_invite"},
                        headers=REVIEW_AUTH).json()
    review.post("/approvals", json={"application_id": application_id, "reviewer_id": "nitish",
                                    "decision": "approve", "draft_id": draft["id"]}, headers=REVIEW_AUTH)
    response = review.post(f"/applications/{application_id}/extract", headers=REVIEW_AUTH)
    assert response.status_code == 409
