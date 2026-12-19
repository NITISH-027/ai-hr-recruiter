"""Tests for the four agent parts: tool registry, choosing planner, critic, and run memory."""
from __future__ import annotations

import json
import os
import pathlib

import pytest
from fastapi.testclient import TestClient

from app import agent, service
from app.agent import critic, memory, planner, questions, tools
from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"
DEMO = pathlib.Path(__file__).resolve().parent.parent / "data" / "demo_resumes"


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui-agent-parts"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def _seed(env, paths: list[pathlib.Path]) -> list[str]:
    ids = []
    for path in paths:
        with env.db.tx() as conn:
            result = ingest(conn, role_id=ROLE, filename=path.name, data=path.read_bytes(),
                            storage_dir=env.settings.storage_dir)
            ids.append(result.application_id)
            if result.unparseable:
                continue
            try:
                out = service.run_extraction(conn, application_id=result.application_id,
                                             rubric=env.rubric, model=env.model)
                if out.get("quarantined"):
                    continue
            except Exception:
                continue
            service.run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
    return ids


# ------------------------------------------------------------------ Part 1
def test_tool_withheld_when_precondition_fails(env):
    _seed(env, [CASES / "gap_resume.txt"])
    with env.db.tx() as conn:
        run = agent.create_run(conn, role_id=ROLE, goal="Screen this clean batch")
    keys = [s["key"] for s in run["plan"]]
    assert "request_ocr" not in keys
    assert "escalate_to_reviewer" not in keys
    withheld = {row["target"]: row["reason"] for row in run["log"] if row["action"] == "withheld"}
    assert "request_ocr" in withheld and "unreadable" in withheld["request_ocr"].lower()
    assert "escalate_to_reviewer" in withheld and "flagged" in withheld["escalate_to_reviewer"].lower()


def test_conditional_tools_offered_when_batch_has_unusual_files(env):
    _seed(env, [CASES / "gap_resume.txt", CASES / "scanned_resume.pdf", CASES / "poisoned_resume.txt"])
    with env.db.tx() as conn:
        run = agent.create_run(conn, role_id=ROLE, goal="Screen unusual batch", api_key="")
    keys = [s["key"] for s in run["plan"]]
    assert "request_ocr" in keys
    assert "escalate_to_reviewer" in keys


# ------------------------------------------------------------------ Part 2
def test_rejected_model_plan_falls_back_to_deterministic(env):
    _seed(env, [CASES / "gap_resume.txt"])
    attempts = []

    def bad_planner(goal, rubric, facts, offered, retry_err):
        attempts.append(retry_err)
        # Propose a withheld tool ('request_ocr' is not offered on a clean batch)
        return {"steps": [{"name": "request_ocr", "reason": "try ocr anyway"},
                          {"name": "summarize", "reason": "finish"}]}

    with env.db.tx() as conn:
        run = agent.create_run(conn, role_id=ROLE, goal="Screen", planner_fn=bad_planner)
    assert len(attempts) == 2  # initial attempt + 1 retry
    assert attempts[1] is not None
    rejected_rows = [r for r in run["log"] if r["action"] == "plan_rejected"]
    assert len(rejected_rows) == 1
    assert "withheld" in rejected_rows[0]["reason"].lower()
    # Deterministic fallback still produced the full plan
    assert run["plan"][-1]["key"] == "summarize"
    assert "parse_documents" in [s["key"] for s in run["plan"]]


def test_valid_model_plan_is_accepted(env):
    _seed(env, [DEMO / "arjun_mehta.txt"])

    def good_planner(goal, rubric, facts, offered, retry_err):
        return {
            "steps": [
                {"name": "parse_documents", "reason": "check intake"},
                {"name": "extract_evidence", "reason": "ensure claims exist"},
                {"name": "score_against_rubric", "reason": "score candidates"},
                {"name": "rank_and_cut", "reason": "rank and cut"},
                {"name": "review_own_output", "reason": "critic check"},
                {"name": "summarize", "reason": "write summary"},
            ]
        }

    with env.db.tx() as conn:
        run = agent.create_run(conn, role_id=ROLE, goal="Screen", planner_fn=good_planner)
        finished = agent.execute(conn, run_id=run["id"], model=env.model)
        while finished["status"] == "waiting_for_answer":
            q = next(x for x in finished["questions"] if not x["answer"])
            questions.answer(conn, run_id=run["id"], question_id=q["id"],
                             answer_kind="evidences", text="", reviewer="tester")
            finished = agent.execute(conn, run_id=run["id"], model=env.model)
    assert finished["status"] == "done"
    assert [s["key"] for s in finished["plan"] if not s.get("inserted")] == [
        "parse_documents", "extract_evidence", "score_against_rubric",
        "rank_and_cut", "review_own_output", "summarize",
    ]
    assert "planner=model" in finished["log"][0]["outcome"]


@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"), reason="GEMINI_API_KEY not set")
def test_live_gemini_planner_produces_valid_plan(env):
    _seed(env, [CASES / "gap_resume.txt", CASES / "scanned_resume.pdf"])
    with env.db.tx() as conn:
        run = agent.create_run(
            conn, role_id=ROLE, goal="Screen this batch, handle unreadable files, and summarize",
            api_key=os.environ["GEMINI_API_KEY"], model_id="gemini-3.5-flash-lite",
        )
    assert "planner=model" in run["log"][0]["outcome"]
    assert run["plan"][-1]["key"] == "summarize"


# ------------------------------------------------------------------ Part 3
def _make_ctx(conn, env, *, goal="Screen", batch=None, shortlist=None, above=None):
    batch = batch if batch is not None else conn.execute(
        "SELECT * FROM application WHERE deleted_at IS NULL AND role_id = ?", (ROLE,)
    ).fetchall()
    run_id = "run-critic-test"
    conn.execute(
        "INSERT OR IGNORE INTO run (id, role_id, goal, status, plan, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (run_id, ROLE, goal, "running", "[]", "2026-12-19T10:00:00Z"),
    )
    logs = []
    marks = []

    def log_fn(c, rid, seq, step, action, target, reason, outcome=None):
        logs.append({"step": step, "action": action, "target": target, "reason": reason, "outcome": outcome})

    def mark_fn(k, st, d):
        marks.append((k, st, d))

    return tools.RunContext(
        conn=conn, run_id=run_id, role_id=ROLE, goal=goal, rubric=env.rubric,
        batch=batch, target_cut=tools.parse_target_cut(goal),
        shortlist=shortlist or [], above=above or [],
        log_fn=log_fn, mark_fn=mark_fn,
    ), logs


def test_critic_catches_must_have_failure_and_revises_once(env):
    ids = _seed(env, [DEMO / "arjun_mehta.txt", DEMO / "anil_kumar.txt"])
    arjun_id, anil_id = ids[0], ids[1]  # anil fails BE-API must-have
    with env.db.tx() as conn:
        ctx, logs = _make_ctx(
            conn, env,
            shortlist=[{"id": anil_id, "score": 50.3, "blocked": False}],
            above=[{"id": arjun_id, "score": 100.0, "blocked": False}],
        )
        res = critic.review(ctx)
    assert res["status"] == "revised"
    assert res["defect"] == critic.DEFECT_MUST_HAVE_FAIL
    assert [r["id"] for r in ctx.shortlist] == [arjun_id]
    assert logs[-1]["action"] == "revised"
    outcome = json.loads(logs[-1]["outcome"])
    assert outcome["before"] == [anil_id] and outcome["after"] == [arjun_id]


def test_critic_catches_listed_only_top_criterion(env):
    ids = _seed(env, [DEMO / "arjun_mehta.txt"])
    arjun_id = ids[0]
    with env.db.tx() as conn:
        # Force arjun's top criterion (BE-PY-PROD) claims to 'listed' only
        conn.execute(
            "UPDATE claim SET strength = 'listed' WHERE application_id = ? AND criterion_id = 'BE-PY-PROD'",
            (arjun_id,),
        )
        ctx, logs = _make_ctx(
            conn, env,
            shortlist=[{"id": arjun_id, "score": 100.0, "blocked": False}],
            above=[{"id": arjun_id, "score": 100.0, "blocked": False}],
        )
        res = critic.review(ctx)
    assert res["status"] == "revised"
    assert res["defect"] == critic.DEFECT_LISTED_TOP
    assert ctx.shortlist == []
    assert logs[-1]["action"] == "revised"


def test_critic_catches_unasked_question(env):
    ids = _seed(env, [DEMO / "arjun_mehta.txt", DEMO / "anil_kumar.txt"])
    arjun_id = ids[0]
    with env.db.tx() as conn:
        ctx, logs = _make_ctx(
            conn, env,
            shortlist=[{"id": arjun_id, "score": 100.0, "blocked": False}],
            above=[{"id": arjun_id, "score": 100.0, "blocked": False}],
        )
        res = critic.review(ctx)
        q_count = len(questions.questions_for(conn, ctx.run_id))
    assert res["status"] == "revised"
    assert res["defect"] == critic.DEFECT_UNASKED_QUESTION
    assert q_count == 1
    assert logs[-1]["action"] == "revised"


def test_critic_catches_goal_mismatch_and_adds_candidate(env):
    ids = _seed(env, [DEMO / "arjun_mehta.txt", DEMO / "fatima_sheikh.pdf"])
    arjun_id, fatima_id = ids[0], ids[1]
    with env.db.tx() as conn:
        # Exclude any unasked questions via memory so defect #4 is isolated
        ctx, logs = _make_ctx(
            conn, env,
            goal="Shortlist 2 candidates",
            shortlist=[{"id": arjun_id, "score": 100.0, "blocked": False}],
            above=[{"id": arjun_id, "score": 100.0, "blocked": False},
                   {"id": fatima_id, "score": 100.0, "blocked": False}],
        )
        ctx.memory = {"answered_keys": [(arjun_id, "BE-PY-PROD"), (fatima_id, "BE-PY-PROD")]}
        # Also mark any other thin claims as answered for this test
        pairs = questions.candidates_for_questions(conn, ctx.batch, env.rubric)
        ctx.memory["answered_keys"] = [(p["application_id"], p["criterion_id"]) for p in pairs]
        res = critic.review(ctx)
    assert res["status"] == "revised"
    assert res["defect"] == critic.DEFECT_GOAL_MISMATCH
    assert [r["id"] for r in ctx.shortlist] == [arjun_id, fatima_id]


def test_critic_logs_reviewed_no_defect_when_clean(env):
    ids = _seed(env, [DEMO / "arjun_mehta.txt"])
    arjun_id = ids[0]
    with env.db.tx() as conn:
        ctx, logs = _make_ctx(
            conn, env,
            goal="Shortlist 1 candidate",
            shortlist=[{"id": arjun_id, "score": 100.0, "blocked": False}],
            above=[{"id": arjun_id, "score": 100.0, "blocked": False}],
        )
        pairs = questions.candidates_for_questions(conn, ctx.batch, env.rubric)
        ctx.memory = {"answered_keys": [(p["application_id"], p["criterion_id"]) for p in pairs]}
        res = critic.review(ctx)
    assert res["status"] == "ok"
    assert res["defect"] is None
    assert logs[-1]["action"] == "reviewed_no_defect"
    assert "reviewed, no defect" in logs[-1]["outcome"]


# ------------------------------------------------------------------ Part 4
def test_run_memory_carries_forward_and_never_reasks_answered_question(env):
    _seed(env, [DEMO / "anil_kumar.txt", DEMO / "arjun_mehta.txt"])
    with _ui(env) as client:
        run1 = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen batch 1"}).json()
        assert run1["status"] == "waiting_for_answer"
        q1 = next(q for q in run1["questions"] if not q["answer"])
        answered_key = (q1["application_id"], q1["criterion_id"])
        res1 = client.post(
            f"/api/runs/{run1['id']}/answer",
            json={
                "question_id": q1["id"],
                "answer": "evidences",
                "text": "Candidate mentions Postgres in production, keep level",
            },
        ).json()
        # Finish any remaining questions on run1
        run1_done = res1["run"]
        while run1_done["status"] == "waiting_for_answer":
            q = next(x for x in run1_done["questions"] if not x["answer"])
            run1_done = client.post(
                f"/api/runs/{run1['id']}/answer",
                json={"question_id": q["id"], "answer": "evidences"},
            ).json()["run"]
        assert run1_done["status"] == "done"

        # Start Run 2 for the same role
        run2 = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen batch 2"}).json()
    carried = [r for r in run2["log"] if r["action"] == "carried_forward"]
    assert len(carried) == 1
    assert "carrying forward" in carried[0]["reason"]
    assert "answered question" in carried[0]["reason"]
    # Never re-asks any question answered in run 1
    run2_q_keys = {(q["application_id"], q["criterion_id"]) for q in run2["questions"]}
    assert answered_key not in run2_q_keys


# ------------------------------------------------------------------ 5 Agent Upgrades
def test_mid_run_replan_inserts_escalate_when_extraction_quarantines_document(env):
    with env.db.tx() as conn:
        res = ingest(conn, role_id=ROLE, filename="poisoned_resume.txt",
                     data=(CASES / "poisoned_resume.txt").read_bytes(),
                     storage_dir=env.settings.storage_dir)
        conn.execute("UPDATE application SET state = 'extracting' WHERE id = ?", (res.application_id,))
        # At plan time, poisoned_resume is extracting (not yet quarantined)
        run = agent.create_run(conn, role_id=ROLE, goal="Screen batch", api_key="")
        assert "escalate_to_reviewer" not in [s["key"] for s in run["plan"]]
        finished = agent.execute(conn, run_id=run["id"], model=env.model)
    assert "escalate_to_reviewer" in [s["key"] for s in finished["plan"]]
    assert any(r["action"] == "escalated" for r in finished["log"])


def test_ocr_recovery_updates_document_and_triggers_replan(env):
    with env.db.tx() as conn:
        res = ingest(conn, role_id=ROLE, filename="scanned_resume.pdf",
                     data=(CASES / "scanned_resume.pdf").read_bytes(),
                     storage_dir=env.settings.storage_dir)
        assert res.unparseable
        run = agent.create_run(conn, role_id=ROLE, goal="Screen batch", api_key="")
        recovered_text = (DEMO / "arjun_mehta.txt").read_text(encoding="utf-8")
        finished = agent.execute(conn, run_id=run["id"], model=env.model,
                                 ocr_fn=lambda _app: recovered_text)
        while finished["status"] == "waiting_for_answer":
            q = next(x for x in finished["questions"] if not x["answer"])
            questions.answer(conn, run_id=run["id"], question_id=q["id"],
                             answer_kind="evidences", text="", reviewer="tester")
            finished = agent.execute(conn, run_id=run["id"], model=env.model)
    assert any(r["action"] == "recovered_ocr" for r in finished["log"])
    assert any(r["action"] == "replanned" for r in finished["log"])
    assert finished["result"]["shortlist"]


def test_critic_drop_supersedes_existing_draft_in_did_not(env):
    from app.gate import drafts as draft_gate
    ids = _seed(env, [DEMO / "arjun_mehta.txt", DEMO / "fatima_sheikh.pdf",
                      DEMO / "meera_nair.docx", DEMO / "priya_raman.txt",
                      DEMO / "anil_kumar.txt"])
    with env.db.tx() as conn:
        # Give everyone a draft and pass must-haves via override on anil so 5 are above the line
        from app import overrides
        overrides.save_override(conn, application_id=ids[4], criterion_id="BE-API",
                                level=2, reason="Confirmed API work", reviewer="tester")
        for cid in ids:
            app_row = conn.execute("SELECT * FROM application WHERE id = ?", (cid,)).fetchone()
            draft_gate.create_draft(conn, application_id=cid, kind="interview_invite",
                                    rubric=env.rubric, recipient=app_row["candidate_email"], actor="tester")
        run = agent.create_run(conn, role_id=ROLE, goal="shortlist 3 for this role", api_key="")
        finished = agent.execute(conn, run_id=run["id"], model=env.model)
        while finished["status"] == "waiting_for_answer":
            q = next(x for x in finished["questions"] if not x["answer"])
            questions.answer(conn, run_id=run["id"], question_id=q["id"],
                             answer_kind="evidences", text="", reviewer="tester")
            finished = agent.execute(conn, run_id=run["id"], model=env.model)
    assert len(finished["result"]["shortlist"]) == 3
    assert any("superseded" in item for item in finished["result"]["did_not"])


def test_semantic_memory_excludes_reuploaded_document_by_sha256(env):
    ids = _seed(env, [DEMO / "anil_kumar.txt"])
    with _ui(env) as client:
        run1 = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen"}).json()
        q1 = next(q for q in run1["questions"] if not q["answer"])
        run1_done = client.post(
            f"/api/runs/{run1['id']}/answer",
            json={"question_id": q1["id"], "answer": "evidences"},
        ).json()["run"]
        while run1_done["status"] == "waiting_for_answer":
            q = next(x for x in run1_done["questions"] if not x["answer"])
            run1_done = client.post(
                f"/api/runs/{run1['id']}/answer",
                json={"question_id": q["id"], "answer": "evidences"},
            ).json()["run"]
    with env.db.tx() as conn:
        mem = memory.load_for_role(conn, ROLE)
        assert mem["answered_doc_keys"]
        app_rows = conn.execute("SELECT * FROM application WHERE id = ?", (ids[0],)).fetchall()
        pairs = questions.candidates_for_questions(
            conn, app_rows, env.rubric,
            exclude_doc_keys={tuple(k) for k in mem["answered_doc_keys"]},
        )
        assert all((p["criterion_id"] != q1["criterion_id"]) for p in pairs)


def test_extract_rule_with_model_falls_back_cleanly(env):
    from app import overrides
    r = overrides.extract_rule_with_model("Candidate mentions Postgres in production", "BE-DB", 2, api_key="")
    assert r is not None and r["keyword"] == "postgres"
    r2 = overrides.extract_rule_with_model("looks fine", "BE-DB", 2, api_key="")
    assert r2 is None
