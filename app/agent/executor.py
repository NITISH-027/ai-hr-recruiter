"""Run a batch: plan, execute, log every decision, summarise.

The executor runs the chosen plan using the registered tools in app/agent/tools.py.
Every step, skip, inserted step, withheld tool, rejected model plan, critic
revision, and memory carry-forward is recorded in run_decision with a reason.

Nothing here calls a model to score or reject a candidate.
"""
from __future__ import annotations

import json
import secrets
from typing import Any, Callable

from .. import service
from ..roles import require_active_rubric
from ..timeutil import iso
from . import critic, memory, planner, questions, tools
from .planner import be, plural

QUEUE_STATES = tools.QUEUE_STATES
SHORTLIST_CUT = tools.SHORTLIST_CUT


class RunError(ValueError):
    pass


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def _log(conn: Any, run_id: str, seq: int, step: str, action: str, target: str | None,
         reason: str, outcome: str | None = None) -> None:
    if not (reason or "").strip():
        raise RunError(f"a decision needs a reason (run {run_id}, step {step}, action {action})")
    conn.execute(
        "INSERT INTO run_decision (id, run_id, seq, ts, step, action, target, reason, outcome)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (_new_id("dec"), run_id, seq, iso(), step, action, target, reason.strip(), outcome),
    )


def _applications(conn: Any, role_id: str) -> list[Any]:
    return conn.execute(
        "SELECT * FROM application WHERE deleted_at IS NULL AND role_id = ? ORDER BY created_at",
        (role_id,),
    ).fetchall()


def _state_counts(rows: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return counts


# ------------------------------------------------------------------ creation
def create_run(
    conn: Any,
    *,
    role_id: str,
    goal: str,
    api_key: str | None = None,
    model_id: str | None = None,
    planner_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict:
    goal = (goal or "").strip()
    if not goal:
        raise RunError("a run needs a goal: say what this batch is being screened for")
    rubric = require_active_rubric(conn, role_id)
    batch = _applications(conn, role_id)
    run_id = _new_id("run")
    mem = memory.load_for_role(conn, role_id, exclude_run_id=run_id)

    facts = tools.compute_facts(conn, role_id, goal, rubric, batch, memory=mem)
    ctx = tools.RunContext(
        conn=conn,
        run_id=run_id,
        role_id=role_id,
        goal=goal,
        rubric=rubric,
        batch=batch,
        facts=facts,
        memory=mem,
        target_cut=facts["target_cut"],
    )
    offered, withheld = tools.offer_tools(ctx)
    plan_result = planner.choose_plan(
        goal,
        rubric,
        batch,
        offered_tools=offered,
        facts=facts,
        api_key=api_key,
        model_id=model_id,
        planner_fn=planner_fn,
    )
    steps = plan_result.steps

    conn.execute(
        "INSERT INTO run (id, role_id, goal, status, plan, result, created_at, finished_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (run_id, role_id, goal, "planning", json.dumps(steps), None, iso(), None),
    )

    mode_note = f"planner={plan_result.mode}"
    if plan_result.model_id:
        mode_note += f" ({plan_result.model_id})"
    _log(
        conn, run_id, 0, "plan", "planned", role_id,
        f'the goal is "{goal}", so the batch is read, judged and ranked before anything is drafted',
        f"{len(steps)} step(s) over {len(batch)} candidate(s); {mode_note}",
    )

    memory.save_memory(conn, run_id=run_id, role_id=role_id, mem=mem)
    if mem["has_previous"]:
        _log(
            conn, run_id, 0, "memory", "carried_forward", mem["source_run_id"],
            mem["summary"],
            mem["summary"],
        )

    for w in withheld:
        _log(
            conn, run_id, 0, "plan", "withheld", w["name"],
            f"tool {w['name']} was withheld from the planner: {w['reason']}",
            "not offered",
        )

    if plan_result.rejected_reason:
        _log(
            conn, run_id, 0, "plan", "plan_rejected", plan_result.model_id or "model",
            f"model plan was rejected ({plan_result.rejected_reason}); using deterministic plan instead",
            "deterministic_fallback",
        )

    return get_run(conn, run_id)


def get_run(conn: Any, run_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM run WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    decisions = conn.execute(
        "SELECT seq, ts, step, action, target, reason, outcome FROM run_decision"
        " WHERE run_id = ? ORDER BY seq, ts", (run_id,),
    ).fetchall()
    return {
        "id": row["id"],
        "role_id": row["role_id"],
        "goal": row["goal"],
        "status": row["status"],
        "plan": json.loads(row["plan"] or "[]"),
        "result": json.loads(row["result"]) if row["result"] else None,
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "log": [dict(d) for d in decisions],
        "questions": questions.questions_for(conn, run_id),
        "memory": memory.memory_for(conn, run_id),
    }


# ----------------------------------------------------------------- execution
def execute(
    conn: Any,
    *,
    run_id: str,
    model: Any,
    actor: str = "agent",
    ocr_fn: Callable[[Any], str | None] | None = None,
) -> dict:
    run = get_run(conn, run_id)
    if run is None:
        raise RunError(f"no such run: {run_id}")
    if run["status"] in ("done", "failed"):
        return run
    role_id = run["role_id"]
    plan: list[dict] = run["plan"]
    max_seq = max((int(d["seq"]) for d in run["log"]), default=0)
    seq = max(1, max_seq + 1 if run["status"] == "waiting_for_answer" else 1)

    conn.execute("UPDATE run SET status = 'running' WHERE id = ?", (run_id,))

    def mark(key: str, state: str, detail: str) -> None:
        for step in plan:
            if step["key"] == key:
                step["state"] = state
                step["detail"] = detail
                return

    def save_plan() -> None:
        conn.execute("UPDATE run SET plan = ? WHERE id = ?", (json.dumps(plan), run_id))

    def insert_step(after_key: str, key: str, title: str, reason: str) -> dict:
        index = next((i for i, s in enumerate(plan) if s["key"] == after_key), len(plan) - 1)
        step = {"seq": None, "key": key, "title": title, "reason": reason,
                "state": "pending", "detail": "", "inserted": True}
        plan.insert(index + 1, step)
        _log(conn, run_id, ctx.seq, key, "inserted_step", None, reason,
             "the plan did not have this step; the batch made it necessary")
        return step

    batch = _applications(conn, role_id)
    counts = _state_counts(batch)
    rubric = require_active_rubric(conn, role_id)
    mem = memory.load_for_role(conn, role_id, exclude_run_id=run_id)
    facts = tools.compute_facts(conn, role_id, run["goal"], rubric, batch, memory=mem)

    ctx = tools.RunContext(
        conn=conn,
        run_id=run_id,
        role_id=role_id,
        goal=run["goal"],
        rubric=rubric,
        batch=batch,
        facts=facts,
        memory=mem,
        model=model,
        actor=actor,
        plan=plan,
        seq=seq,
        target_cut=facts["target_cut"],
        log_fn=_log,
        mark_fn=mark,
        insert_step_fn=insert_step,
        critic_fn=critic.review,
        ocr_fn=ocr_fn,
    )

    # Restore summary lists if resuming from waiting_for_answer
    for step in plan:
        if step["state"] == "done" and step.get("detail"):
            ctx.did.append(step["detail"])
        elif step["state"] == "skipped":
            ctx.skipped.append(f"{step['key']}: {step.get('detail', '')}")

    # Execute steps in planned order (skipping already completed steps on resume)
    idx = 0
    while idx < len(plan):
        step = plan[idx]
        key = step["key"]
        idx += 1

        # Handle the 'ask' step if resuming from waiting_for_answer
        if key == "ask":
            waiting = questions.pending(conn, run_id)
            if waiting:
                mark("ask", "waiting", f"{plural(len(waiting), 'question')} waiting for you")
                save_plan()
                conn.execute("UPDATE run SET status = 'waiting_for_answer', plan = ? WHERE id = ?",
                             (json.dumps(plan), run_id))
                return get_run(conn, run_id)
            mark("ask", "done", "all questions answered")
            continue

        if step.get("inserted"):
            continue

        if step["state"] in ("done", "skipped"):
            continue

        tool = tools.get_tool(key)
        if tool is None:
            mark(key, "skipped", f"unknown tool {key}")
            ctx.log(key, "skipped", None, f"tool {key!r} is not in the registry", "skipped")
            ctx.seq += 1
            continue

        if key == "summarize":
            # Summarize runs at the end after building the result dict.
            break

        eff_out = tool.effect(ctx) or {}
        ctx.executed_tools.add(key)
        ctx.seq += 1

        # Mid-run replanning: if extract_evidence or request_ocr changed BatchFacts,
        # re-evaluate tool preconditions and insert newly applicable tools or re-queue
        # extraction/scoring for OCR-recovered candidates.
        if key in ("extract_evidence", "request_ocr"):
            if key == "extract_evidence":
                ctx.batch = _applications(conn, role_id)
            ctx.facts = tools.compute_facts(conn, role_id, run["goal"], rubric, ctx.batch, memory=mem)
            newly_offered, _ = tools.offer_tools(ctx)
            plan_keys = {s["key"] for s in plan}
            for t in newly_offered:
                if t.name in ("escalate_to_reviewer", "request_ocr") and t.name not in plan_keys:
                    insert_step(key, t.name, t.title,
                                f"mid-run replan: {t.name} became applicable after {key}")
                    plan_keys.add(t.name)
                    ctx.seq += 1
                    t.effect(ctx)
                    ctx.executed_tools.add(t.name)
                    ctx.seq += 1
            if key == "request_ocr" and eff_out.get("recovered", 0) > 0:
                ctx.log("replan", "replanned", None,
                        f"mid-run replan: OCR recovered {eff_out['recovered']} file(s), re-running extraction and scoring",
                        f"{eff_out['recovered']} candidate(s) recovered")
                ctx.seq += 1
                for follow_key in ("extract_evidence", "score_against_rubric"):
                    ftool = tools.get_tool(follow_key)
                    if ftool is not None:
                        ftool.effect(ctx)
                        ctx.seq += 1

        # Ask instead of guess right after scoring, before ranking/cutting.
        if key == "score_against_rubric":
            queue_rows = [a for a in ctx.batch if a["state"] in QUEUE_STATES]
            waiting = questions.pending(conn, run_id)
            answered_mem = {tuple(k) for k in mem.get("answered_keys") or []}
            answered_doc_mem = {tuple(k) for k in mem.get("answered_doc_keys") or []}
            if not waiting:
                created = questions.build_questions(
                    conn, run_id, queue_rows, rubric,
                    exclude_keys=answered_mem, exclude_doc_keys=answered_doc_mem,
                )
                if created:
                    ctx.log("ask", "asked", None,
                            "a number that rests on a list is a guess about what the list means, so the run asks",
                            f"{plural(len(created), 'question')} waiting for an answer")
                    insert_step("score_against_rubric", "ask",
                                "Ask about the numbers that rest on a list",
                                f"{plural(len(created), 'criterion', 'criteria')} scored at level 2 or above on a line that only "
                                "lists the word; one question each, with both answers")
                    ctx.seq += 1
                    waiting = created
            if waiting:
                mark("ask", "waiting", f"{plural(len(waiting), 'question')} waiting for you")
                save_plan()
                conn.execute("UPDATE run SET status = 'waiting_for_answer', plan = ? WHERE id = ?",
                             (json.dumps(plan), run_id))
                return get_run(conn, run_id)

    # Finalize summarize step
    queue_rows = [a for a in ctx.batch if a["state"] in QUEUE_STATES]
    answered_mem = {tuple(k) for k in mem.get("answered_keys") or []}
    answered_doc_mem = {tuple(k) for k in mem.get("answered_doc_keys") or []}
    all_pairs = questions.candidates_for_questions(
        conn, queue_rows, rubric, exclude_keys=answered_mem, exclude_doc_keys=answered_doc_mem
    )
    asked = questions.questions_for(conn, run_id)
    asked_keys = {(q["application_id"], q["criterion_id"]) for q in asked}
    unresolved = [
        {"criterion_id": pair["criterion_id"], "criterion_label": pair["criterion_label"],
         "application_id": pair["application_id"],
         "reason": f"thin evidence: level {pair['level']:g} rests on a line that only lists the word"}
        for pair in all_pairs if (pair["application_id"], pair["criterion_id"]) not in asked_keys
    ]
    flagged = ctx.flagged or [a for a in batch if a["state"] == "quarantined"]
    unreadable = ctx.unreadable or [a for a in batch if a["state"] == "needs_ocr"]

    result = {
        "goal": run["goal"],
        "asked": [{"id": q["id"], "criterion_id": q["criterion_id"],
                   "application_id": q["application_id"], "answer": q["answer"]} for q in asked],
        "unresolved": unresolved,
        "unresolved_reason": ("more than three questions is an interview, not a screening; the rest are "
                              "listed here rather than guessed"),
        "batch": len(batch),
        "did": ctx.did,
        "did_not": ctx.did_not,
        "skipped": ctx.skipped,
        "shortlist": [{"id": row["id"], "score": row["score"]} for row in ctx.shortlist],
        "flagged": [a["id"] for a in flagged],
        "unreadable": [a["id"] for a in unreadable],
        "almost": [row.get("id") or row.get("application_id") for row in ctx.almost_rows],
        "counts": counts,
        "cut": ctx.target_cut,
    }
    summarize_tool = tools.get_tool("summarize")
    if summarize_tool is not None:
        summarize_tool.effect(ctx)
    save_plan()
    conn.execute("UPDATE run SET status = 'done', result = ?, finished_at = ?, plan = ? WHERE id = ?",
                 (json.dumps(result), iso(), json.dumps(plan), run_id))
    return get_run(conn, run_id)
