"""A run: the plan, the decisions, and the summary that says what it skipped.

The failure this prevents: an "agent" that reports success without saying what it
did, what it skipped and why. Every step here has to justify itself in the log,
and the summary has to name what it deliberately did not do.
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app import agent
from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui-run"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def _drive(client, run: dict, answer: str = "evidences", text: str = "") -> dict:
    """Answer the run's questions until it finishes, and return the finished run."""
    for _ in range(12):
        if run["status"] != "waiting_for_answer":
            return run
        question = next(q for q in run["questions"] if not q["answer"])
        out = client.post(f"/api/runs/{run['id']}/answer",
                          json={"question_id": question["id"], "answer": answer, "text": text}).json()
        run = out["run"]
    return run


def _seed(env, names: list[str]) -> None:
    for name in names:
        with env.db.tx() as conn:
            result = ingest(conn, role_id=ROLE, filename=name, data=(CASES / name).read_bytes(),
                            storage_dir=env.settings.storage_dir)
            if result.unparseable:
                continue
            run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
            run_scoring(conn, application_id=result.application_id, rubric=env.rubric)


def test_a_run_plans_every_step_with_a_reason_and_ends_with_a_summary(env, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    _seed(env, ["gap_resume.txt", "stuffed_resume.txt"])
    with _ui(env) as client:
        created = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen this batch"})
        assert created.status_code == 201
        run = _drive(client, created.json())
    keys = [step["key"] for step in run["plan"]]
    assert keys[:4] == ["parse_documents", "extract_evidence", "flag_injection", "detect_unreadable"]
    assert keys[-1] == "summarize"
    assert all(step["reason"].strip() for step in run["plan"])
    assert run["status"] == "done" and run["finished_at"]
    assert run["result"]["batch"] == 2
    assert run["result"]["did"] and run["result"]["skipped"]
    assert any("parse_documents" in item for item in run["result"]["skipped"])
    # the log is ordered, complete, and every row carries a reason
    seqs = [row["seq"] for row in run["log"]]
    assert seqs == sorted(seqs)
    assert all(row["reason"].strip() for row in run["log"])
    assert run["log"][0]["action"] == "planned"
    assert run["log"][-1]["action"] == "summarised"


def test_a_step_with_nothing_to_do_is_skipped_with_a_reason(env):
    _seed(env, ["gap_resume.txt"])
    with _ui(env) as client:
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen the batch"}).json()
    skipped = {step["key"]: step["detail"] for step in run["plan"] if step["state"] == "skipped"}
    assert "parse_documents" in skipped and skipped["parse_documents"]
    rows = {row["step"]: row for row in run["log"] if row["action"] == "skipped"}
    assert rows["parse_documents"]["reason"].strip()
    assert rows["parse_documents"]["outcome"].strip()


def test_a_flag_inserts_a_step_the_plan_did_not_have(env, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    _seed(env, ["gap_resume.txt"])
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="poisoned_resume.txt",
                        data=(CASES / "poisoned_resume.txt").read_bytes(),
                        storage_dir=env.settings.storage_dir)
        try:                              # extraction is what quarantines an injected document
            run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        except Exception:
            pass
        run = agent.create_run(conn, role_id=ROLE, goal="Screen the batch and hold anything odd")
        executed = agent.execute(conn, run_id=run["id"], model=env.model)
    keys = [step["key"] for step in executed["plan"]]
    assert "review_flags" in keys
    inserted = next(step for step in executed["plan"] if step["key"] == "review_flags")
    assert inserted.get("inserted") is True and inserted["reason"].strip()
    row = next(r for r in executed["log"] if r["action"] == "inserted_step")
    assert row["step"] == "review_flags" and row["reason"].strip()


def test_a_run_without_a_goal_is_refused(env):
    _seed(env, ["gap_resume.txt"])
    with _ui(env) as client:
        response = client.post("/api/runs", json={"role_id": ROLE, "goal": "  "})
    assert response.status_code == 400
    assert "goal" in response.json()["detail"].lower()


def test_the_log_cannot_be_edited_or_deleted(env):
    _seed(env, ["gap_resume.txt"])
    with _ui(env) as client:
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen"}).json()
        fetched = client.get(f"/api/runs/{run['id']}").json()
        assert client.get("/api/runs/does-not-exist").status_code == 404
    assert fetched["id"] == run["id"] and len(fetched["log"]) == len(run["log"])
    import sqlite3

    with env.db.tx() as conn:
        row = conn.execute("SELECT id FROM run_decision LIMIT 1").fetchone()
        try:
            conn.execute("UPDATE run_decision SET reason = 'something else' WHERE id = ?", (row["id"],))
            raised = False
        except sqlite3.IntegrityError:
            raised = True
    assert raised, "run_decision must be append-only"


def test_one_of_a_thing_reads_as_one_thing(env, monkeypatch):
    """The verb agrees with the count: "1 file has", not "1 file have"."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from app.agent import planner

    assert planner.plural(1, "file") == "1 file"
    assert planner.plural(2, "file") == "2 files"
    assert planner.be(1, "has", "have") == "has"
    assert planner.be(2, "has", "have") == "are" or planner.be(2, "has", "have") == "have"

    # one unreadable file in the batch
    with env.db.tx() as conn:
        ingest(conn, role_id=ROLE, filename="scanned_resume.pdf",
               data=(CASES / "scanned_resume.pdf").read_bytes(),
               storage_dir=env.settings.storage_dir)
        run = agent.create_run(conn, role_id=ROLE, goal="Screen the batch")
        executed = agent.execute(conn, run_id=run["id"], model=env.model)
    detail = next(step["detail"] for step in executed["plan"] if step["key"] == "detect_unreadable")
    assert detail == "1 file has no text layer", detail
    outcome = next(row["outcome"] for row in executed["log"] if row["step"] == "detect_unreadable")
    assert "1 file" in outcome

    # exactly one candidate one criterion away
    _seed(env, ["almost_one_away.txt"])
    with _ui(env) as client:
        second = _drive(client, client.post("/api/runs",
                                            json={"role_id": ROLE, "goal": "Screen the batch again"}).json())
    almost_detail = next(step["detail"] for step in second["plan"] if step["key"] == "find_almost")
    assert almost_detail == "1 candidate is one criterion away", almost_detail
