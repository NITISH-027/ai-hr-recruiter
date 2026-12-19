from __future__ import annotations

import sqlite3

import pytest

from tests.conftest import DEMO, REVIEW_AUTH, to_review


def test_audit_table_is_append_only(env):
    with env.db.tx() as conn:
        conn.execute(
            "INSERT INTO audit_event (id, ts, actor, actor_role, action, entity_type, entity_id)"
            " VALUES ('a1', '2026-12-19T00:00:00+00:00', 'x', 'reviewer', 'test', 'application', 'app')"
        )
    with env.db.tx() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE audit_event SET actor = 'someone else' WHERE id = 'a1'")
    with env.db.tx() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM audit_event WHERE id = 'a1'")
    with env.db.tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM audit_event WHERE id = 'a1'").fetchone()["n"] == 1


def test_every_state_change_is_recorded(review, env):
    application_id = to_review(review, DEMO / "arjun_mehta.txt")
    events = review.get(f"/applications/{application_id}/audit", headers=REVIEW_AUTH).json()
    actions = [event["action"] for event in events]
    assert "application_opened" in actions
    assert "document_stored" in actions
    assert "extraction_completed" in actions
    assert actions.count("state_transition") >= 3
    states = [event["after"] for event in events if event["action"] == "state_transition"]
    assert any("awaiting_review" in (state or "") for state in states)


def test_delete_is_soft_and_keeps_the_audit_trail(review, env):
    application_id = to_review(review, DEMO / "priya_raman.txt")
    response = review.delete(f"/applications/{application_id}", headers=REVIEW_AUTH)
    assert response.status_code == 200
    with env.db.tx() as conn:
        row = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        assert row is not None and row["deleted_at"]
        assert conn.execute("SELECT count(*) AS n FROM score_run WHERE application_id = ?",
                            (application_id,)).fetchone()["n"] >= 1
        assert conn.execute("SELECT count(*) AS n FROM claim WHERE application_id = ?",
                            (application_id,)).fetchone()["n"] > 0
    events = review.get(f"/applications/{application_id}/audit", headers=REVIEW_AUTH).json()
    assert any(event["action"] == "application_soft_deleted" for event in events)
