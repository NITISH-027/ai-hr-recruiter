from __future__ import annotations

from tests.conftest import DEMO, MAILER_AUTH, REVIEW_AUTH, to_review, upload


def test_health(review):
    body = review.get("/health").json()
    assert body["status"] == "ok"
    assert body["extractor"] == "stub"
    assert body["model_id"] == "stub-rules-1"


def test_requests_without_a_credential_are_refused(review):
    assert review.get("/applications").status_code == 403
    assert review.get("/applications", headers={"Authorization": "Bearer wrong"}).status_code == 403


def test_scorecard_before_scoring_is_a_404(review):
    application_id = upload(review, DEMO / "arjun_mehta.txt")["application_id"]
    assert review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).status_code == 404


def test_unknown_application_is_a_404(review):
    assert review.get("/applications/nope", headers=REVIEW_AUTH).status_code == 404


def test_rubrics_are_listed(review):
    body = review.get("/rubrics", headers=REVIEW_AUTH).json()
    assert body[0]["role"] == "senior-backend-engineer-python"
    assert body[0]["total_weight"] == 100


def test_full_flow_end_to_end(review, mailer, outbox):
    application_id = to_review(review, DEMO / "fatima_sheikh.pdf")
    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    assert card["score"] > 0
    assert card["must_have_pass"] is True
    assert card["blocked_by"] == []
    assert card["versions"]["model_id"] == "stub-rules-1"
    assert len(card["criteria"]) == 8
    assert card["claimed_not_evidenced"], "a strong resume still lists claimed-but-not-evidenced lines"

    draft = review.post(f"/applications/{application_id}/drafts", json={"kind": "interview_invite"},
                        headers=REVIEW_AUTH).json()
    assert "{{" not in draft["body"] and "{" not in draft["body"]
    approval = review.post("/approvals", json={
        "application_id": application_id, "reviewer_id": "nitish",
        "decision": "approve", "draft_id": draft["id"]}, headers=REVIEW_AUTH).json()
    sent = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
    assert sent.status_code == 200
    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    assert card["state"] == "sent"
    assert card["approval"]["decision"] == "approve"


def test_a_blocked_candidate_shows_why(review):
    application_id = to_review(review, DEMO / "rohit_verma.pdf")
    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    assert card["must_have_pass"] is False
    assert "BE-PY-PROD" in card["blocked_by"]
    blocked = [row for row in card["criteria"] if row["criterion_id"] in card["blocked_by"]]
    for row in blocked:
        assert row["level"] < 2
        assert row["missing_evidence"]


def test_claimed_not_evidenced_carries_quotes(review):
    application_id = to_review(review, DEMO / "priya_raman.txt")
    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    for item in card["claimed_not_evidenced"]:
        assert item["quote"]
        assert item["strength"] in ("listed", "implied")


def test_scorecard_access_is_audited(review, env):
    application_id = to_review(review, DEMO / "dev_kapoor.txt")
    review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH)
    events = review.get(f"/applications/{application_id}/audit", headers=REVIEW_AUTH).json()
    assert any(event["action"] == "scorecard_viewed" for event in events)
