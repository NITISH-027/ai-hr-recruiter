from __future__ import annotations

import hashlib
import hmac
import json

from app.scoring.rubric import load_all
from tests.conftest import DEMO, REVIEW_AUTH, to_review

SECRET = "test-retell-secret"
CRITERIA = {c.id for c in load_all()[0].criteria}


def _approved(review, path=DEMO / "arjun_mehta.txt"):
    application_id = to_review(review, path)
    draft = review.post(f"/applications/{application_id}/drafts", json={"kind": "interview_invite"},
                        headers=REVIEW_AUTH).json()
    approval = review.post("/approvals", json={
        "application_id": application_id, "reviewer_id": "nitish",
        "decision": "approve", "draft_id": draft["id"]}, headers=REVIEW_AUTH)
    assert approval.status_code == 201
    return application_id


def _sign(raw: bytes) -> str:
    return hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()


def test_an_interview_needs_an_approved_invite(review):
    application_id = to_review(review, DEMO / "priya_raman.txt")
    response = review.post(f"/applications/{application_id}/interviews", json={}, headers=REVIEW_AUTH)
    assert response.status_code == 409


def test_questions_come_from_the_gaps(review):
    application_id = _approved(review, DEMO / "dev_kapoor.txt")
    body = review.post(f"/applications/{application_id}/interviews", json={}, headers=REVIEW_AUTH).json()
    assert 1 <= len(body["questions"]) <= 5
    assert all(q["criterion_id"] in CRITERIA for q in body["questions"])
    assert any(q["no_claim"] for q in body["questions"])
    assert all(q["text"] for q in body["questions"])


def test_webhook_rejects_a_bad_signature(review):
    application_id = _approved(review)
    interview = review.post(f"/applications/{application_id}/interviews", json={}, headers=REVIEW_AUTH).json()
    payload = {"event": "call_analyzed", "call_id": interview["provider_call_id"],
               "transcript": [{"role": "candidate", "content": "I have used Python."}]}
    raw = json.dumps(payload).encode()
    response = review.post("/webhooks/retell", content=raw,
                           headers={"content-type": "application/json", "x-retell-signature": "nope"})
    assert response.status_code == 401


def test_transcript_lands_on_the_same_scorecard_line(review, env):
    application_id = _approved(review)
    interview = review.post(f"/applications/{application_id}/interviews", json={}, headers=REVIEW_AUTH).json()
    payload = {
        "event": "call_analyzed",
        "call_id": interview["provider_call_id"],
        "transcript": [
            {"role": "agent", "content": "You wrote: Owned the payments service in Python for four years. Walk me through it.",
             "start_ms": 0, "end_ms": 4000},
            {"role": "candidate", "content": "I have used Python and Postgres.", "start_ms": 4000, "end_ms": 9000},
        ],
    }
    raw = json.dumps(payload).encode()
    response = review.post("/webhooks/retell", content=raw,
                           headers={"content-type": "application/json", "x-retell-signature": _sign(raw)})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["merged_score_run_id"]
    assert body["claims"] >= 1

    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    rows = {row["criterion_id"]: row for row in card["criteria"]}
    assert rows["BE-PY-PROD"]["quote"], "the resume quote must still be on the line"
    assert rows["BE-PY-PROD"]["interview_quote"], "the transcript quote must be on the same line"

    with env.db.tx() as conn:
        merged = conn.execute(
            "SELECT * FROM criterion_score WHERE score_run_id = ? AND criterion_id = 'BE-PY-PROD'",
            (body["merged_score_run_id"],),
        ).fetchone()
        # resume level 3, interview level 1 -> 50/50 -> 2.0
        assert merged["level"] == 2.0
        assert "resume 3 / interview 1" in merged["note"]


def test_interview_evidence_ignores_the_interviewers_words(review, env):
    application_id = _approved(review)
    interview = review.post(f"/applications/{application_id}/interviews", json={}, headers=REVIEW_AUTH).json()
    payload = {
        "event": "call_analyzed",
        "call_id": interview["provider_call_id"],
        "transcript": [
            {"role": "agent", "content": "You wrote: Owned the payments service in Python for four years."},
            {"role": "candidate", "content": "Yes, that is right."},
        ],
    }
    raw = json.dumps(payload).encode()
    response = review.post("/webhooks/retell", content=raw,
                           headers={"content-type": "application/json", "x-retell-signature": _sign(raw)})
    assert response.status_code == 200
    with env.db.tx() as conn:
        transcript_claims = conn.execute(
            "SELECT quote FROM claim WHERE application_id = ? AND source = 'transcript' AND dropped = 0",
            (application_id,),
        ).fetchall()
        assert all("Owned the payments service" not in row["quote"] for row in transcript_claims)
