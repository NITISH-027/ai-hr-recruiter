"""A reviewer's correction, the rule it becomes, and what reapply does with it.

The failure this prevents: a reviewer fixes one candidate's level, the next ten
candidates repeat the same mistake, and the screen says nothing about whether the
correction was understood or merely recorded.
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app import overrides
from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"
DEMO = pathlib.Path(__file__).resolve().parent.parent / "data" / "demo_resumes"
CRITERION = "BE-PY-POSTGRES"      # the Postgres criterion in the shipped rubric


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui-override"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def _scored(env, path: pathlib.Path) -> str:
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=path.name, data=path.read_bytes(),
                        storage_dir=env.settings.storage_dir)
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        return result.application_id


def _criterion_id(env) -> str:
    postgres = [c for c in env.rubric.criteria if "postgres" in c.label.lower()]
    return postgres[0].id if postgres else env.rubric.criteria[0].id


def test_an_override_applies_and_a_reason_becomes_a_rule(env):
    application_id = _scored(env, DEMO / "anil_kumar.txt")
    criterion = _criterion_id(env)
    with _ui(env) as client:
        before = client.get(f"/api/candidates/{application_id}").json()
        response = client.post(f"/api/candidates/{application_id}/override",
                               json={"criterion": criterion, "level": 3,
                                     "reason": "They mention Postgres in the ledger work, so this is a 3"})
        assert response.status_code == 200
        body = response.json()
        after = client.get(f"/api/candidates/{application_id}").json()
    assert body["rule_extracted"] is True
    assert body["rule"]["keyword"] == "postgres" and body["rule"]["kind"] == "presence"
    assert body["rule"]["level"] == 3
    row = next(item for item in after["criteria"] if item["key"] == criterion)
    assert row["level"] == 3 and row["overridden"] is True
    assert row["override_reason"].startswith("They mention")
    assert after["score"] >= before["score"]
    assert after["stored_score"] == before["score"]


def test_a_reason_with_no_condition_learns_nothing_and_says_so(env):
    application_id = _scored(env, DEMO / "anil_kumar.txt")
    criterion = _criterion_id(env)
    with _ui(env) as client:
        body = client.post(f"/api/candidates/{application_id}/override",
                           json={"criterion": criterion, "level": 2,
                                 "reason": "I disagree with this one"}).json()
        assert body["rule_extracted"] is False
        assert "stays on this candidate only" in body["rule_note"]
        # the override itself still applies
        detail = client.get(f"/api/candidates/{application_id}").json()
        row = next(item for item in detail["criteria"] if item["key"] == criterion)
        assert row["level"] == 2
        runs = client.get("/api/runs").json()
        if runs:
            summary = client.post(f"/api/runs/{runs[0]['id']}/reapply").json()
            assert summary["moved"] == []


def test_reapply_moves_the_other_candidates_the_rule_fits(env):
    """The rule reads "they only mention it in a list", so the candidate who had it
    at 3 comes down to 1. A candidate whose level the rule does not change is
    touched but not moved, and the summary keeps those apart."""
    source = _scored(env, DEMO / "anil_kumar.txt")
    other = _scored(env, DEMO / "arjun_mehta.txt")
    criterion = _criterion_id(env)
    with _ui(env) as client:
        client.post(f"/api/candidates/{source}/override",
                    json={"criterion": criterion, "level": 1,
                          "reason": "They only mention Postgres in a list, so this is a 1"})
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen the batch"}).json()
        summary = client.post(f"/api/runs/{run['id']}/reapply").json()
        after = client.get(f"/api/candidates/{other}").json()
        run_after = client.get(f"/api/runs/{run['id']}").json()
    assert summary["rules"] == 1
    moved_ids = [entry["id"] for entry in summary["moved"]]
    assert other in moved_ids
    entry = next(e for e in summary["moved"] if e["id"] == other)
    assert entry["before"] != entry["after"]
    assert entry["changes"][0]["rule_id"]
    row = next(item for item in after["criteria"] if item["key"] == criterion)
    assert row["overridden"] is True and row["level"] == 1
    # the run that reapplied carries a decision row for the move, with a reason
    logged = [r for r in run_after["log"] if r["action"] == "reapplied"]
    assert logged and logged[0]["target"] == other and logged[0]["reason"].strip()


def test_a_rule_does_not_overwrite_a_reviewers_own_decision(env):
    source = _scored(env, DEMO / "anil_kumar.txt")
    other = _scored(env, DEMO / "arjun_mehta.txt")
    criterion = _criterion_id(env)
    with _ui(env) as client:
        # the reviewer sets the other candidate to 1 by hand
        client.post(f"/api/candidates/{other}/override",
                    json={"criterion": criterion, "level": 1, "reason": "I disagree with this one"})
        client.post(f"/api/candidates/{source}/override",
                    json={"criterion": criterion, "level": 3,
                          "reason": "They mention Postgres in the ledger work, so this is a 3"})
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen"}).json()
        client.post(f"/api/runs/{run['id']}/reapply")
        detail = client.get(f"/api/candidates/{other}").json()
    row = next(item for item in detail["criteria"] if item["key"] == criterion)
    assert row["level"] == 1, "a manual override outranks a rule read from someone else's reason"
