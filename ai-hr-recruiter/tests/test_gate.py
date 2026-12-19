from __future__ import annotations

import json

import pytest

from app.gate.drafts import draft_hash
from app.pipeline import graph
from tests.conftest import DEMO, MAILER_AUTH, REVIEW_AUTH, to_review


def _approve(review, application_id, kind="interview_invite", reviewer="nitish"):
    draft = review.post(f"/applications/{application_id}/drafts", json={"kind": kind},
                        headers=REVIEW_AUTH).json()
    approval = review.post("/approvals", json={
        "application_id": application_id, "reviewer_id": reviewer,
        "decision": "approve", "draft_id": draft["id"]}, headers=REVIEW_AUTH)
    assert approval.status_code == 201, approval.text
    return draft, approval.json()


def test_the_graph_registry_has_no_send_capability():
    graph.assert_no_send_capability()
    assert graph.capabilities() <= {"read", "compute", "draft"}
    assert "network_write" not in graph.capabilities()


def test_the_review_app_has_no_send_route(review):
    response = review.post("/sends", json={"approval_id": "anything"}, headers=MAILER_AUTH)
    assert response.status_code in (404, 405)


def test_review_api_module_cannot_reach_the_send_service():
    from app import review_api

    assert not hasattr(review_api, "sends"), "the review app must not import the send service"


def test_mailer_token_is_rejected_by_the_review_app(review):
    assert review.get("/applications", headers=MAILER_AUTH).status_code == 403


def test_review_token_is_rejected_by_the_mailer(mailer):
    assert mailer.post("/sends", json={"approval_id": "x"}, headers=REVIEW_AUTH).status_code == 403


def test_approve_then_send(review, mailer, outbox):
    application_id = to_review(review, DEMO / "arjun_mehta.txt")
    draft, approval = _approve(review, application_id)
    response = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["message_id"].startswith("console-")
    assert body["idempotent_replay"] is False
    lines = outbox.read_text().strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["to"] == "arjun.mehta@example.com"
    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    assert card["state"] == "sent"


def test_a_retry_cannot_produce_a_second_email(review, mailer, outbox):
    application_id = to_review(review, DEMO / "priya_raman.txt")
    _, approval = _approve(review, application_id)
    first = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH).json()
    second = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH).json()
    assert second["idempotent_replay"] is True
    assert second["message_id"] == first["message_id"]
    assert len(outbox.read_text().strip().splitlines()) == 1


def test_a_draft_edited_after_approval_cannot_be_sent(review, mailer, outbox):
    application_id = to_review(review, DEMO / "fatima_sheikh.pdf")
    draft, approval = _approve(review, application_id)
    edited = review.patch(f"/drafts/{draft['id']}",
                          json={"body": "We would like to offer you the role at a higher salary."},
                          headers=REVIEW_AUTH)
    assert edited.status_code == 200
    assert edited.json()["sha256"] != draft["sha256"]
    response = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
    assert response.status_code == 409
    assert "draft_changed" in response.json()["detail"]
    assert not outbox.exists() or outbox.read_text().strip() == ""


def test_an_expired_approval_is_refused(review, mailer, env, outbox):
    application_id = to_review(review, DEMO / "meera_nair.docx")
    _, approval = _approve(review, application_id)
    with env.db.tx() as conn:
        conn.execute("UPDATE approval SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (approval["id"],))
    response = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
    assert response.status_code == 409
    assert "approval_expired" in response.json()["detail"]


def test_a_hold_cannot_send(review, mailer):
    application_id = to_review(review, DEMO / "sara_iyer.txt")
    approval = review.post("/approvals", json={
        "application_id": application_id, "reviewer_id": "nitish", "decision": "hold"},
        headers=REVIEW_AUTH).json()
    response = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
    assert response.status_code == 409
    assert "not_an_approval" in response.json()["detail"]


def test_a_rejection_is_a_human_decision_and_sends_nothing(review, mailer, outbox):
    application_id = to_review(review, DEMO / "rohit_verma.pdf")
    response = review.post("/approvals", json={
        "application_id": application_id, "reviewer_id": "nitish", "decision": "reject",
        "note": "not this role"}, headers=REVIEW_AUTH)
    assert response.status_code == 201
    card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
    assert card["state"] == "closed"
    assert not outbox.exists()


def test_approval_needs_a_person(review):
    application_id = to_review(review, DEMO / "dev_kapoor.txt")
    response = review.post("/approvals", json={
        "application_id": application_id, "reviewer_id": "  ", "decision": "hold"}, headers=REVIEW_AUTH)
    assert response.status_code == 409


def test_approving_without_a_draft_is_refused(review):
    application_id = to_review(review, DEMO / "dev_kapoor.txt")
    response = review.post("/approvals", json={
        "application_id": application_id, "reviewer_id": "nitish", "decision": "approve"}, headers=REVIEW_AUTH)
    assert response.status_code == 409


def test_a_draft_from_another_application_is_refused(review):
    first = to_review(review, DEMO / "arjun_mehta.txt")
    second = to_review(review, DEMO / "priya_raman.txt")
    draft = review.post(f"/applications/{first}/drafts", json={"kind": "hold"}, headers=REVIEW_AUTH).json()
    response = review.post("/approvals", json={
        "application_id": second, "reviewer_id": "nitish", "decision": "approve", "draft_id": draft["id"]},
        headers=REVIEW_AUTH)
    assert response.status_code == 409


def test_a_suppressed_recipient_is_refused(review, mailer, env):
    application_id = to_review(review, DEMO / "anil_kumar.txt")
    _, approval = _approve(review, application_id)
    with env.db.tx() as conn:
        conn.execute("INSERT INTO suppression (email, reason, created_at) VALUES (?,?,?)",
                     ("anil.kumar@example.com", "asked not to be contacted", "2026-12-19T00:00:00+00:00"))
    response = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
    assert response.status_code == 409
    assert "suppressed" in response.json()["detail"]


def test_a_changed_recipient_is_refused(review, mailer, env):
    application_id = to_review(review, DEMO / "anil_kumar.txt")
    draft, approval = _approve(review, application_id)
    with env.db.tx() as conn:
        conn.execute("UPDATE draft SET recipient = ?, sha256 = ? WHERE id = ?",
                     ("someone.else@example.com",
                      draft_hash("someone.else@example.com", draft["subject"], draft["body"]), draft["id"]))
    response = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
    assert response.status_code == 409
    assert "recipient_changed" in response.json()["detail"]


def test_unknown_approval_is_refused(mailer):
    response = mailer.post("/sends", json={"approval_id": "no-such-approval"}, headers=MAILER_AUTH)
    assert response.status_code == 409
    assert "unknown_approval" in response.json()["detail"]


def test_the_pause_survives_a_restart(env):
    from fastapi.testclient import TestClient

    from app.review_api import create_app
    from tests.conftest import upload

    with TestClient(create_app(env.settings, env.db)) as first:
        application_id = upload(first, DEMO / "arjun_mehta.txt")["application_id"]
        assert first.post(f"/applications/{application_id}/extract", headers=REVIEW_AUTH).status_code == 200
        assert first.post(f"/applications/{application_id}/score", headers=REVIEW_AUTH).status_code == 200

    # New process, same database: the gate is still paused and still workable.
    with TestClient(create_app(env.settings, env.db)) as second:
        card = second.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH)
        assert card.status_code == 200
        assert card.json()["state"] == "awaiting_review"
        draft = second.post(f"/applications/{application_id}/drafts", json={"kind": "interview_invite"},
                            headers=REVIEW_AUTH)
        assert draft.status_code == 201


def test_state_machine_refuses_skipping_the_gate(env):
    from app.pipeline.graph import TransitionError, transition

    with env.db.tx() as conn:
        from app.intake import ingest

        result = ingest(conn, role_id="senior-backend-engineer-python", filename="arjun_mehta.txt",
                        data=(DEMO / "arjun_mehta.txt").read_bytes(), storage_dir=env.tmp / "s")
        with pytest.raises(TransitionError):
            transition(conn, result.application_id, "approved", actor="x", actor_role="reviewer")
        with pytest.raises(TransitionError):
            transition(conn, result.application_id, "awaiting_review", actor="x", actor_role="worker")
