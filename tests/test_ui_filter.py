"""What the queue filter searches.

The filter runs in the browser over fields the API returns. This test holds the
API side of that contract: a row carries the criteria the candidate actually
evidenced (plus the ones blocking them), and not the ones that are gaps. Without
that, "postgres" would match a candidate whose Postgres row is empty.
"""
from __future__ import annotations

import pathlib
from uuid import uuid4

from fastapi.testclient import TestClient

from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"


def _seed(env, name: str) -> str:
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                        storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        return result.application_id


def _rows(env) -> list[dict]:
    ui_dir = env.tmp / "no-ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    with TestClient(app) as client:
        return client.get("/api/candidates").json()


def test_a_row_carries_the_criteria_the_candidate_evidenced(env):
    _seed(env, "gap_resume.txt")
    row = _rows(env)[0]
    assert "Postgres and data modelling" in row["evidence"]
    assert "Testing practice" not in row["evidence"]      # that row is a gap


def test_a_blocked_row_names_the_must_have_that_blocks_it(env):
    _seed(env, "almost_one_away.txt")
    row = _rows(env)[0]
    assert row["blocked"] is True
    assert "API and service design" in row["blocked_by"]
    assert "API and service design" in row["evidence"]    # it is what holds them back


def test_a_stuffed_row_does_not_claim_evidence_it_does_not_have(env):
    _seed(env, "stuffed_resume.txt")
    row = _rows(env)[0]
    # everything but written communication is a list entry, so only the blocked
    # must-haves and the one evidenced criterion can appear
    assert "Postgres and data modelling" not in row["evidence"]
    assert "Production Python experience" in row["evidence"]   # blocked on it
    assert "Written communication" in row["evidence"]          # evidenced


def test_the_rubric_screen_can_read_the_rubric_in_force(env):
    """A seeded database scores the queue, so the rubric screen must show that
    rubric rather than claim no description was ever read."""
    _seed(env, "gap_resume.txt")
    ui_dir = env.tmp / "no-ui-rubric"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    with TestClient(app) as client:
        role = client.get("/api/roles").json()[0]["role"]
        body = client.get(f"/api/roles/{role}/rubric").json()
        assert body["in_force"] is True
        assert body["rubric"]["role"] == role
        assert body["rubric"]["version"]
        assert len(body["rubric"]["criteria"]) == len(env.rubric.criteria)
        assert sum(c["weight"] for c in body["rubric"]["criteria"]) == 100
        assert all(c["label"] and c["ladder"] for c in body["rubric"]["criteria"])
        assert client.get("/api/roles/no-such-role/rubric").status_code == 404


def test_an_empty_database_greets_the_reviewer_by_name(env, monkeypatch):
    """The name comes from config, not from a role: a deploy whose seed never ran
    still greets the person it is for, and serves zeros rather than an error."""
    from app.db import Database

    monkeypatch.setenv("SHORTLIST_REVIEWER", "Asha")
    empty = Database(f"sqlite:///{env.tmp}/empty-{uuid4().hex}.db")
    ui_dir = env.tmp / "no-ui-empty"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, empty, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    with TestClient(app) as client:
        body = client.get("/api/today").json()
    assert body["reviewer"] == "Asha"
    assert body["waiting"] == 0 and body["blocked"] == 0 and body["drafts"] == 0
