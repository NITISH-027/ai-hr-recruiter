"""The new flow, over HTTP: propose a rubric, review and save it, drop a batch
of resumes, read the shortlist, then the posting.

These tests run the same endpoints the browser calls, so a passing run means the
flow in the UI is wired to real work.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import batch
from app.gate.transport import ConsoleTransport
from app.ui_api import create_app

from tests.conftest import DEMO, ROOT

JD = (ROOT / "data" / "demo_jd" / "senior-backend-python.md").read_text()


@pytest.fixture(autouse=True)
def clean_jobs(tmp_path, monkeypatch):
    batch.reset_jobs()
    monkeypatch.setenv("SHORTLIST_RUBRICS_DIR", str(tmp_path / "rubrics"))
    yield
    batch.reset_jobs()


def client_for(env) -> TestClient:
    transport = ConsoleTransport(env.tmp / "outbox" / "sent.jsonl")
    app = create_app(env.settings, env.db, transport, ui_dir=None)
    return TestClient(app)


def wait_job(ui: TestClient, job_id: str, timeout: float = 90.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = ui.get(f"/api/intake/batch/{job_id}").json()
        if body["state"] == "finished":
            return body
        time.sleep(0.05)
    raise AssertionError(f"batch {job_id} did not finish")


def test_propose_reads_the_jd_and_saves_nothing(env):
    with client_for(env) as ui:
        before = ui.get("/api/roles").json()
        response = ui.post("/api/roles/propose", json={"jd_text": JD})
        assert response.status_code == 200, response.text
        body = response.json()
        after = ui.get("/api/roles").json()
    assert body["source"] == "deterministic parser"
    assert body["facts"]["seniority"] == "senior"
    assert len(body["rubric"]["criteria"]) >= 6
    assert sum(c["weight"] for c in body["rubric"]["criteria"]) == 100
    assert before == after, "proposing must not save a rubric"


def test_a_short_jd_is_refused(env):
    with client_for(env) as ui:
        assert ui.post("/api/roles/propose", json={"jd_text": "hiring dev"}).status_code == 400


def test_saved_rubric_appears_in_the_list_and_can_score(env, tmp_path):
    with client_for(env) as ui:
        proposal = ui.post("/api/roles/propose", json={"jd_text": JD}).json()
        rubric = proposal["rubric"]
        rubric["name"] = "Backend Engineer (payments)"
        rubric["role"] = "backend-engineer-payments"
        saved = ui.post("/api/roles", json={"jd_text": JD, "rubric": rubric})
        assert saved.status_code == 201, saved.text
        saved_body = saved.json()
        assert saved_body["version"] == "1.0.0"
        assert (tmp_path / "rubrics" / "backend-engineer-payments@1.0.0.yaml").is_file()

        roles = ui.get("/api/roles").json()
        match = [row for row in roles if row["role"] == "backend-engineer-payments"]
        assert match and match[0]["total_weight"] == 100

        # the JD was stored, so the posting can be regenerated after a reload
        stored = ui.get("/api/roles/backend-engineer-payments/jd")
        assert stored.status_code == 200 and stored.json()["jd_text"].strip() == JD.strip()


def test_an_invalid_rubric_is_refused_with_the_reason(env):
    with client_for(env) as ui:
        proposal = ui.post("/api/roles/propose", json={"jd_text": JD}).json()
        rubric = proposal["rubric"]
        for criterion in rubric["criteria"]:
            criterion["must_have"] = False
        response = ui.post("/api/roles", json={"jd_text": JD, "rubric": rubric})
    assert response.status_code == 422
    assert "must-have" in response.json()["detail"]


def test_posting_comes_back_with_platforms_and_a_draft_notice(env):
    with client_for(env) as ui:
        response = ui.post("/api/roles/senior-backend-engineer-python/posting", json={"jd_text": JD})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["draft"] is True
    assert "DRAFT" in body["draft_notice"]
    assert body["sections"]["responsibilities"]
    names = [row["name"] for row in body["platforms"]["primary"]]
    assert "Naukri.com" in names
    assert "## What you'll do" in body["markdown"]


def test_the_batch_endpoint_scores_uploads_and_the_queue_finds_them(env):
    files = [("files", (name, (DEMO / name).read_bytes(), "application/octet-stream"))
             for name in ("arjun_mehta.txt", "meera_nair.docx")]
    with client_for(env) as ui:
        response = ui.post("/api/intake/batch", data={"role_id": "senior-backend-engineer-python"},
                           files=files)
        assert response.status_code == 202, response.text
        job = wait_job(ui, response.json()["job_id"])
        assert job["done"] == 2
        assert all(item["state"] in ("done", "duplicate") for item in job["items"])
        queue = ui.get("/api/candidates", params={"role": "senior-backend-engineer-python"}).json()
    assert len(queue) == 2
    assert all(row["score"] > 0 for row in queue)
    assert {row["role_id"] for row in queue} == {"senior-backend-engineer-python"}


def test_a_batch_against_an_unknown_role_is_refused(env):
    files = [("files", ("a.txt", b"hello", "text/plain"))]
    with client_for(env) as ui:
        response = ui.post("/api/intake/batch", data={"role_id": "no-such-role"}, files=files)
    assert response.status_code == 400
    assert "rubric" in response.json()["detail"]


def test_unknown_batch_is_a_404(env):
    with client_for(env) as ui:
        assert ui.get("/api/intake/batch/nope").status_code == 404
