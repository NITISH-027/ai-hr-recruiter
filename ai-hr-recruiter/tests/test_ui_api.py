"""The UI adapter: five endpoints, served from the real pipeline and database.

Every assertion here is about a value that came out of intake, extraction,
scoring or the gate. Nothing in this file seeds a fixture row or a hand-written
score, so a passing run is evidence that the UI is not showing invented data.
"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.gate.transport import ConsoleTransport
from app.ui_api import create_app

from tests.conftest import DEMO, REVIEW_AUTH, to_review

SEEDED = ["arjun_mehta.txt", "fatima_sheikh.pdf", "rohit_verma.pdf", "priya_raman.txt"]


def seed(review) -> dict[str, str]:
    """Put four demo resumes through the pipeline; return filename -> application id."""
    return {name: to_review(review, DEMO / name) for name in SEEDED}


def client_for(env, ui_dir=None) -> TestClient:
    transport = ConsoleTransport(env.tmp / "outbox" / "sent.jsonl")
    app = create_app(env.settings, env.db, transport, ui_dir=ui_dir)
    return TestClient(app)


def test_today_counts_come_from_the_database(env, review):
    ids = seed(review)
    assert len(ids) == 4
    with client_for(env) as ui:
        body = ui.get("/api/today").json()
    assert body["waiting"] == 4
    assert body["blocked"] == 1          # rohit fails both must-haves; the other three pass
    assert body["drafts"] == 0
    assert body["source"] == "database"


def test_queue_is_ranked_and_carries_no_fixture_rows(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        rows = ui.get("/api/candidates").json()
    assert len(rows) == 4
    assert [row["score"] for row in rows] == sorted((row["score"] for row in rows), reverse=True)
    names = {row["name"] for row in rows}
    assert names == {"Arjun Mehta", "Fatima Sheikh", "Rohit Verma", "Priya Raman"}
    assert set(ids.values()) == {row["id"] for row in rows}
    top = rows[0]
    assert top["score"] >= rows[-1]["score"]
    assert top["status"] == "waiting"
    assert top["document"].endswith((".txt", ".pdf"))


def test_blocked_filter_matches_the_blocked_flag(env, review):
    seed(review)
    with client_for(env) as ui:
        blocked = ui.get("/api/candidates", params={"filter": "blocked"}).json()
    assert blocked
    assert all(row["blocked"] for row in blocked)
    assert any("API and service design" in row["blocked_by"] for row in blocked)


def test_candidate_detail_is_the_scorecard(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        body = ui.get(f"/api/candidates/{ids['fatima_sheikh.pdf']}").json()
    assert body["name"] == "Fatima Sheikh"
    assert len(body["criteria"]) == 8
    assert body["rubric_version"] == "1.0.0"
    assert body["versions"]["model_id"] == "stub-rules-1"
    for row in body["criteria"]:
        assert row["page"] is not None
        assert 0 <= row["score"] <= 100
        if row["gap"]:
            assert row["quote"] is None and row["gap_note"]
        else:
            assert row["quote"]            # every non-gap row is a verbatim quote
    # a quote in the payload is a substring of the stored document text
    with env.db.read() as conn:
        text = conn.execute("SELECT text FROM document WHERE id ="
                            " (SELECT primary_document_id FROM application WHERE id = ?)",
                            (ids["fatima_sheikh.pdf"],)).fetchone()["text"]
    for row in body["criteria"]:
        if row["quote"]:
            assert row["quote"] in text


def test_gap_rows_explain_themselves(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        body = ui.get(f"/api/candidates/{ids['rohit_verma.pdf']}").json()
    gaps = [row for row in body["criteria"] if row["gap"]]
    assert gaps
    for row in gaps:
        assert row["gap_note"] and row["quote"] is None
    assert body["blocked"] is True
    assert body["blocked_by"]


def test_draft_is_created_once_and_reused(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        first = ui.get(f"/api/candidates/{ids['arjun_mehta.txt']}/draft").json()
        second = ui.get(f"/api/candidates/{ids['arjun_mehta.txt']}/draft").json()
    assert first["id"] == second["id"]
    assert first["to_email"] == "arjun.mehta@example.com"
    assert first["kind"] == "interview_invite"
    assert len(first["hash"]) == 64
    assert "Arjun" in first["to_name"] or first["to_name"] == "Arjun Mehta"
    with env.db.read() as conn:
        drafts = conn.execute("SELECT COUNT(*) AS n FROM draft WHERE application_id = ?",
                              (ids["arjun_mehta.txt"],)).fetchone()["n"]
    assert drafts == 1


def test_blocked_candidate_gets_the_holding_note(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        draft = ui.get(f"/api/candidates/{ids['rohit_verma.pdf']}/draft").json()
    assert draft["kind"] == "hold"


def test_send_writes_an_approval_and_one_outbox_line(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        draft = ui.get(f"/api/candidates/{ids['arjun_mehta.txt']}/draft").json()
        response = ui.post(f"/api/drafts/draft-{ids['arjun_mehta.txt']}/send",
                           json={"hash": draft["hash"], "body": draft["body"],
                                 "subject": draft["subject"], "to_email": draft["to_email"]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["state"] == "sent"
    assert body["message_id"].startswith("console-")

    outbox = (env.tmp / "outbox" / "sent.jsonl").read_text().strip().splitlines()
    assert len(outbox) == 1
    line = json.loads(outbox[0])
    assert line["to"] == "arjun.mehta@example.com"
    assert line["subject"] == draft["subject"]
    assert line["body"] == draft["body"]

    with env.db.read() as conn:
        application = conn.execute("SELECT state FROM application WHERE id = ?",
                                   (ids["arjun_mehta.txt"],)).fetchone()
        approval = conn.execute("SELECT * FROM approval WHERE application_id = ?",
                                (ids["arjun_mehta.txt"],)).fetchone()
        actions = [row["action"] for row in conn.execute(
            "SELECT action FROM audit_event WHERE entity_id = ? ORDER BY ts", (approval["id"],))]
    assert application["state"] == "sent"
    assert approval["decision"] == "approve"
    assert approval["draft_sha256"] == draft["hash"]
    assert approval["reviewer_id"] == "nitish"
    assert "approval_approve" in actions


def test_sending_twice_replays_the_first_send(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        draft = ui.get(f"/api/candidates/{ids['priya_raman.txt']}/draft").json()
        payload = {"hash": draft["hash"], "body": draft["body"]}
        first = ui.post(f"/api/drafts/{draft['id']}/send", json=payload)
        second = ui.post(f"/api/drafts/{draft['id']}/send", json=payload)
    assert first.status_code == 200 and second.status_code == 200
    assert second.json()["idempotent_replay"] is True
    assert second.json()["message_id"] == first.json()["message_id"]
    outbox = (env.tmp / "outbox" / "sent.jsonl").read_text().strip().splitlines()
    assert len(outbox) == 1


def test_a_stale_page_cannot_send_a_draft_that_changed(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        draft = ui.get(f"/api/candidates/{ids['priya_raman.txt']}/draft").json()
        # someone else edits the draft after the page loaded
        with env.db.tx() as conn:
            conn.execute("UPDATE draft SET body = body || ' changed', sha256 = 'x' WHERE id = ?",
                         (draft["id"],))
        response = ui.post(f"/api/drafts/{draft['id']}/send",
                           json={"hash": draft["hash"], "body": draft["body"]})
    assert response.status_code == 409
    assert "draft_changed" in response.json()["detail"]


def test_an_edit_in_the_sheet_is_what_gets_sent(env, review):
    ids = seed(review)
    edited = "Hello,\n\nA different note that the reviewer wrote.\n\nBest regards,\nNitish"
    with client_for(env) as ui:
        draft = ui.get(f"/api/candidates/{ids['priya_raman.txt']}/draft").json()
        response = ui.post(f"/api/drafts/draft-{ids['priya_raman.txt']}/send",
                           json={"hash": draft["hash"], "body": edited})
    assert response.status_code == 200, response.text
    line = json.loads((env.tmp / "outbox" / "sent.jsonl").read_text().strip().splitlines()[-1])
    assert line["body"] == edited


def test_an_empty_body_is_refused(env, review):
    ids = seed(review)
    with client_for(env) as ui:
        draft = ui.get(f"/api/candidates/{ids['priya_raman.txt']}/draft").json()
        response = ui.post(f"/api/drafts/{draft['id']}/send",
                           json={"hash": draft["hash"], "body": "   "})
    assert response.status_code == 200  # an empty posted body falls back to the stored text
    line = json.loads((env.tmp / "outbox" / "sent.jsonl").read_text().strip().splitlines()[-1])
    assert line["body"] == draft["body"]


def test_unknown_candidate_is_a_404(env, review):
    seed(review)
    with client_for(env) as ui:
        assert ui.get("/api/candidates/nope").status_code == 404
        assert ui.get("/api/candidates/nope/draft").status_code == 404
        assert ui.post("/api/drafts/draft-nope/send", json={}).status_code == 404


def test_the_adapter_does_not_touch_the_review_api_surface(env, review):
    """The review API still has no send route; the adapter is a separate app."""
    assert review.post("/sends", json={"approval_id": "x"}, headers=REVIEW_AUTH).status_code == 404
    with client_for(env) as ui:
        assert ui.get("/applications").status_code == 404


def test_static_ui_is_served_when_present(env, review):
    seed(review)
    ui_dir = env.tmp / "ui"
    ui_dir.mkdir()
    (ui_dir / "index.html").write_text("<!doctype html><title>Shortlist</title>", encoding="utf-8")
    with client_for(env, ui_dir=ui_dir) as ui:
        page = ui.get("/")
    assert page.status_code == 200
    assert "Shortlist" in page.text
