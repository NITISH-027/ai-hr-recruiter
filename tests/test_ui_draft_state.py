"""What the answer page is allowed to offer, read from the API at render time.

The failure this prevents: a glowing "Open the email for approval" button drawn
for a candidate whose draft has already gone out, or who has no draft at all. The
click then answers with "nothing to do", which is a control that should never
have been drawn. Three states, three answers, decided before the click:

  waiting  the draft exists and has not been sent
  sent     the draft went out, with when and to whom
  none     no draft, and the reason names the real cause
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui-draft"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def _scored(env, name: str) -> str:
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                        storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        return result.application_id


def _ingested(env, name: str) -> str:
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                        storage_dir=env.tmp / "s")
        return result.application_id


def _extracted(env, name: str) -> str:
    """Ingest and extract: extraction is what quarantines an injected document."""
    application_id = _ingested(env, name)
    with env.db.tx() as conn:
        run_extraction(conn, application_id=application_id, rubric=env.rubric, model=env.model)
    return application_id


def test_a_waiting_draft_says_it_is_waiting(env):
    application_id = _scored(env, "gap_resume.txt")
    with _ui(env) as client:
        draft = client.get(f"/api/candidates/{application_id}/draft").json()
    assert draft["status"] == "waiting"
    assert draft["sent_at"] is None and draft["sent_to"] is None
    assert draft["hash"] and draft["to_email"]


def test_a_sent_draft_says_when_and_to_whom(env):
    application_id = _scored(env, "gap_resume.txt")
    with _ui(env) as client:
        draft = client.get(f"/api/candidates/{application_id}/draft").json()
        sent = client.post(f"/api/drafts/draft-{application_id}/send", json={"hash": draft["hash"]}).json()
        assert sent["ok"] is True
        after = client.get(f"/api/candidates/{application_id}/draft").json()
    assert after["status"] == "sent"
    assert after["sent_at"] == sent["sent_at"]
    assert after["message_id"] == sent["message_id"]
    assert after["sent_to"] == draft["to_email"]


def test_a_quarantined_document_has_no_draft_and_names_the_cause(env):
    application_id = _extracted(env, "poisoned_resume.txt")
    with _ui(env) as client:
        detail = client.get(f"/api/candidates/{application_id}").json()
        response = client.get(f"/api/candidates/{application_id}/draft")
    assert detail["state"] == "quarantined"
    assert response.status_code == 409
    assert "quarantin" in response.json()["detail"].lower()


def test_a_scan_with_no_text_layer_has_no_draft_and_names_the_cause(env):
    application_id = _ingested(env, "scanned_resume.pdf")
    with _ui(env) as client:
        detail = client.get(f"/api/candidates/{application_id}").json()
        response = client.get(f"/api/candidates/{application_id}/draft")
    assert detail["state"] == "needs_ocr"
    assert response.status_code == 409
