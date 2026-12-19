"""Deleting a candidate, and the retention window that does it for you.

The failure this prevents: a resume file and its extracted text sitting on disk
and in the database after the person asked for it to go, and a queue that keeps
counting someone who is no longer there.
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app import retention
from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui-delete"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def _scored(env, name: str) -> tuple[str, pathlib.Path]:
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                        storage_dir=env.settings.storage_dir)
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        row = conn.execute("SELECT d.storage_key FROM document d JOIN application a"
                           " ON a.primary_document_id = d.id WHERE a.id = ?",
                           (result.application_id,)).fetchone()
    return result.application_id, env.settings.storage_dir / row["storage_key"]


def test_deleting_removes_the_rows_and_the_stored_file(env):
    application_id, stored = _scored(env, "gap_resume.txt")
    assert stored.exists()
    with _ui(env) as client:
        assert client.get(f"/api/candidates/{application_id}").status_code == 200
        response = client.delete(f"/api/candidates/{application_id}")
        assert response.status_code == 200
        assert response.json()["deleted"] is True
        assert response.json()["files_removed"] == 1
        assert client.get(f"/api/candidates/{application_id}").status_code == 404
        assert client.get("/api/candidates").json() == []
        # the second delete is not an error
        again = client.delete(f"/api/candidates/{application_id}")
        assert again.status_code == 200 and again.json()["already_deleted"] is True
        assert client.delete("/api/candidates/does-not-exist").status_code == 404
    assert not stored.exists()
    with env.db.tx() as conn:
        for table, column in [("application", "id"), ("draft", "application_id"),
                              ("score_run", "application_id"), ("claim", "application_id")]:
            n = conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {column} = ?",
                             (application_id,)).fetchone()["n"]
            assert n == 0, table


def test_the_window_governs_what_purge_removes_and_dry_run_changes_nothing(env):
    old_id, old_file = _scored(env, "gap_resume.txt")
    new_id, new_file = _scored(env, "stuffed_resume.txt")
    with env.db.tx() as conn:
        conn.execute("UPDATE application SET updated_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
                     (old_id,))

    with env.db.tx() as conn:
        dry = retention.purge(conn, env.settings, 180, dry_run=True)
    assert dry["matched"] == 1 and dry["deleted"] == 1 and dry["applications"][0]["deleted"] is False
    with env.db.tx() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM application WHERE id = ?",
                            (old_id,)).fetchone()["n"] == 1
    assert old_file.exists()

    with env.db.tx() as conn:
        real = retention.purge(conn, env.settings, 180)
    assert real["matched"] == 1 and real["deleted"] == 1
    with env.db.tx() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM application WHERE id = ?",
                            (old_id,)).fetchone()["n"] == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM application WHERE id = ?",
                            (new_id,)).fetchone()["n"] == 1
    assert not old_file.exists() and new_file.exists()


def test_deleting_a_sent_candidate_leaves_every_count_consistent(env):
    """A sent candidate has already left the queue. Deleting their data must not
    move a count, and must leave the candidate who is still waiting exactly where
    they were."""
    sent_id, _ = _scored(env, "gap_resume.txt")
    kept_id, _ = _scored(env, "stuffed_resume.txt")
    with _ui(env) as client:
        draft = client.get(f"/api/candidates/{sent_id}/draft").json()
        client.post(f"/api/drafts/draft-{sent_id}/send", json={"hash": draft["hash"]})
        before = client.get("/api/today").json()
        queue_before = [row["id"] for row in client.get("/api/candidates").json()]
        assert client.delete(f"/api/candidates/{sent_id}").status_code == 200
        after = client.get("/api/today").json()
        queue_after = [row["id"] for row in client.get("/api/candidates").json()]
        assert client.get(f"/api/candidates/{sent_id}").status_code == 404
    assert queue_before == [kept_id]
    assert queue_after == [kept_id]
    for key in ("waiting", "blocked", "drafts", "flagged", "unreadable"):
        assert after[key] == before[key], key
    assert after["waiting"] == 1
