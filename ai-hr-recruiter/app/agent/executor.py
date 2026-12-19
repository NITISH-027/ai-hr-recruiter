"""Run a batch: plan, execute, log every decision, summarise.

The executor is where the agent part actually lives. It follows the plan, but it
is allowed to skip a step (and must say why) and to insert a step the plan did not
have (and must say why). Every one of those is a row in run_decision, and a row
without a reason is a bug, not a style choice.

Nothing here calls a model to decide anything. Extraction may use one; the
decisions do not.
"""
from __future__ import annotations

import json
from typing import Any

from .. import almost, service
from ..gate import drafts as draft_gate
from ..roles import require_active_rubric
from ..timeutil import iso
from . import planner, questions
from .planner import be, plural

# The two draft kinds the gate knows, kept as plain strings so this module never
# imports the web layer.
DRAFT_KIND_PASSING = "interview_invite"
DRAFT_KIND_BLOCKED = "hold"

QUEUE_STATES = ("awaiting_review", "held")
SHORTLIST_CUT = 5


class RunError(ValueError):
    pass


def _new_id(prefix: str) -> str:
    import secrets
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


def _has_claims(conn: Any, application_id: str) -> bool:
    row = conn.execute("SELECT COUNT(*) AS n FROM claim WHERE application_id = ?",
                       (application_id,)).fetchone()
    return bool(row["n"])


def _has_score(conn: Any, application_id: str) -> bool:
    row = conn.execute("SELECT COUNT(*) AS n FROM score_run WHERE application_id = ? AND kind = 'resume'",
                       (application_id,)).fetchone()
    return bool(row["n"])


def _has_draft(conn: Any, application_id: str) -> bool:
    return draft_gate.latest_for_application(conn, application_id) is not None


# ------------------------------------------------------------------ creation
def create_run(conn: Any, *, role_id: str, goal: str) -> dict:
    goal = (goal or "").strip()
    if not goal:
        raise RunError("a run needs a goal: say what this batch is being screened for")
    rubric = require_active_rubric(conn, role_id)
    batch = _applications(conn, role_id)
    steps = planner.plan(goal, rubric, batch)
    run_id = _new_id("run")
    conn.execute(
        "INSERT INTO run (id, role_id, goal, status, plan, result, created_at, finished_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (run_id, role_id, goal, "planning", json.dumps(steps), None, iso(), None),
    )
    _log(conn, run_id, 0, "plan", "planned", role_id,
         f'the goal is "{goal}", so the batch is read, judged and ranked before anything is drafted',
         f"{len(steps)} step(s) over {len(batch)} candidate(s)")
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
    }


# ----------------------------------------------------------------- execution
def execute(conn: Any, *, run_id: str, model: Any, actor: str = "agent") -> dict:
    run = get_run(conn, run_id)
    if run is None:
        raise RunError(f"no such run: {run_id}")
    if run["status"] in ("done", "failed"):
        return run
    role_id = run["role_id"]
    plan: list[dict] = run["plan"]
    seq = 1
    did: list[str] = []
    skipped: list[str] = []
    did_not: list[str] = []
    shortlist: list[dict] = []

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
        _log(conn, run_id, seq, key, "inserted_step", None, reason,
             "the plan did not have this step; the batch made it necessary")
        return step

    batch = _applications(conn, role_id)
    counts = _state_counts(batch)

    # 1. parse_documents
    unparsed = [a for a in batch if a["state"] == "intake"]
    if unparsed:
        mark("parse_documents", "done", f"{plural(len(unparsed), 'file')} waiting to be read")
        _log(conn, run_id, seq, "parse_documents", "checked", None,
             "every file has to be text before anything can be judged",
             f"{len(unparsed)} application(s) still at intake")
        did.append(f"found {plural(len(unparsed), 'file')} still at intake")
    else:
        mark("parse_documents", "skipped", "every file in this batch already has text")
        _log(conn, run_id, seq, "parse_documents", "skipped", None,
             "no application in this batch is still at intake, so there is nothing to read",
             f"{plural(len(batch), 'application')} already carry their text")
        skipped.append("parse_documents: every file already had text")
    seq += 1

    # 2. extract_evidence
    need_claims = [a for a in batch if a["state"] in QUEUE_STATES and not _has_claims(conn, a["id"])]
    if need_claims:
        done = 0
        for application in need_claims:
            try:
                service.run_extraction(conn, application_id=application["id"],
                                       rubric=service.rubric_for(conn, application),
                                       model=model, actor=actor)
                done += 1
            except Exception as exc:  # one bad document must not end the run
                _log(conn, run_id, seq, "extract_evidence", "failed", application["id"],
                     "this document could not be read for claims", type(exc).__name__)
        mark("extract_evidence", "done", f"{plural(done, 'candidate')} read for claims")
        _log(conn, run_id, seq, "extract_evidence", "extracted", None,
             "a claim is the only thing a level above zero may rest on",
             f"{done} of {plural(len(need_claims), 'candidate')} extracted")
        did.append(f"extracted claims for {plural(done, 'candidate')}")
    else:
        mark("extract_evidence", "skipped", "every readable candidate already has claims")
        _log(conn, run_id, seq, "extract_evidence", "skipped", None,
             "every readable candidate in this batch already has claims, and reading again would "
             "only duplicate them", f"{plural(len(batch), 'candidate')} checked")
        skipped.append("extract_evidence: every readable candidate already had claims")
    seq += 1

    # 3. flag_injection
    flagged = [a for a in batch if a["state"] == "quarantined"]
    if flagged:
        mark("flag_injection", "done", f"{plural(len(flagged), 'document')} held out of the ranking")
        _log(conn, run_id, seq, "flag_injection", "flagged", None,
             "a document that instructs the reader is not a candidate; it holds no score",
             f"{plural(len(flagged), 'document')} quarantined: " + ", ".join(a["id"] for a in flagged))
        did.append(f"held {plural(len(flagged), 'document')} that instruct the reader")
        insert_step("flag_injection", "review_flags", "Put the flags in front of a reviewer",
                    f"{len(flagged)} document(s) instruct the reader, so a person has to see the line "
                    "before this batch is cut")
        mark("review_flags", "done", f"{plural(len(flagged), 'flag')} listed for the reviewer")
        _log(conn, run_id, seq + 1, "review_flags", "listed", None,
             "the line that caused a flag is the reviewer's evidence, not the run's judgement",
             f"{plural(len(flagged), 'flag')} carried to the queue")
        seq += 1
    else:
        mark("flag_injection", "skipped", "no document in this batch instructs the reader")
        _log(conn, run_id, seq, "flag_injection", "skipped", None,
             "no document in this batch instructs the reader, so there is nothing to quarantine",
             f"{len(batch)} document(s) checked")
        skipped.append("flag_injection: no document instructs the reader")
    seq += 1

    # 4. detect_unreadable
    unreadable = [a for a in batch if a["state"] == "needs_ocr"]
    if unreadable:
        mark("detect_unreadable", "done", f"{plural(len(unreadable), 'file')} {be(len(unreadable), 'has', 'have')} no text layer")
        _log(conn, run_id, seq, "detect_unreadable", "named", None,
             "a scan must be named as unreadable instead of scoring zero as if it had been read",
             f"{plural(len(unreadable), 'file')}: " + ", ".join(a["id"] for a in unreadable))
        did.append(f"named {plural(len(unreadable), 'unreadable file')} instead of scoring them")
        insert_step("detect_unreadable", "note_scans", "Say which files could not be read",
                    f"{len(unreadable)} file(s) have no text layer; naming them keeps their absence "
                    "from being read as a low score")
        mark("note_scans", "done", f"{plural(len(unreadable), 'unreadable file')} named in the summary")
        _log(conn, run_id, seq + 1, "note_scans", "noted", None,
             "an unreadable file is a fact about the file, not a judgement about the person",
             f"{plural(len(unreadable), 'file')} carried to the summary")
        seq += 1
    else:
        mark("detect_unreadable", "skipped", "every file in this batch has a text layer")
        _log(conn, run_id, seq, "detect_unreadable", "skipped", None,
             "every file in this batch has a text layer, so there is nothing to recover",
             f"{plural(len(batch), 'file')} checked")
        skipped.append("detect_unreadable: every file had a text layer")
    seq += 1

    # 5. score_against_rubric
    need_score = [a for a in batch if a["state"] in QUEUE_STATES and not _has_score(conn, a["id"])]
    if need_score:
        scored = 0
        for application in need_score:
            try:
                service.run_scoring(conn, application_id=application["id"],
                                    rubric=service.rubric_for(conn, application), actor=actor)
                scored += 1
            except Exception as exc:
                _log(conn, run_id, seq, "score_against_rubric", "failed", application["id"],
                     "this candidate could not be scored against the rubric", type(exc).__name__)
        mark("score_against_rubric", "done", f"{plural(scored, 'candidate')} scored")
        _log(conn, run_id, seq, "score_against_rubric", "scored", None,
             "the rubric decides the weight and the arithmetic decides the number",
             f"{scored} of {plural(len(need_score), 'candidate')} scored")
        did.append(f"scored {plural(scored, 'candidate')}")
    else:
        mark("score_against_rubric", "skipped", "every readable candidate already has a score")
        _log(conn, run_id, seq, "score_against_rubric", "skipped", None,
             "every readable candidate in this batch already has a score against this rubric; "
             "scoring again would not change it", f"{plural(len(batch), 'candidate')} checked")
        skipped.append("score_against_rubric: every readable candidate already had a score")
    seq += 1

    # 5b. ask instead of guess, before the cut is drawn
    queue_rows = [a for a in batch if a["state"] in QUEUE_STATES]
    rubric = require_active_rubric(conn, role_id)
    waiting = questions.pending(conn, run_id)
    if not waiting:
        created = questions.build_questions(conn, run_id, queue_rows, rubric)
        if created:
            _log(conn, run_id, seq, "ask", "asked", None,
                 "a number that rests on a list is a guess about what the list means, so the run asks",
                 f"{plural(len(created), 'question')} waiting for an answer")
            insert_step("score_against_rubric", "ask",
                        "Ask about the numbers that rest on a list",
                        f"{plural(len(created), 'criterion')} scored at level 2 or above on a line that only "
                        "lists the word; one question each, with both answers")
            waiting = created
    if waiting:
        mark("ask", "waiting", f"{plural(len(waiting), 'question')} waiting for you")
        save_plan()
        conn.execute("UPDATE run SET status = 'waiting_for_answer', plan = ? WHERE id = ?",
                     (json.dumps(plan), run_id))
        return get_run(conn, run_id)

    # 6. find_almost
    almost_rows = almost.find(conn, queue_rows, rubric_for=service.rubric_for,
                              scorecard=service.scorecard,
                              name_of=lambda text, email: (text or "").strip().splitlines()[0][:60]
                              if (text or "").strip() else (email or "candidate"))
    mark("find_almost", "done" if almost_rows else "skipped",
         f"{plural(len(almost_rows), 'candidate')} {be(len(almost_rows), 'is', 'are')} one criterion away" if almost_rows
         else "nobody in this batch is one criterion away")
    _log(conn, run_id, seq, "find_almost", "listed" if almost_rows else "skipped", None,
         "the candidates just below the line are the useful half of a shortlist",
         f"{plural(len(almost_rows), 'candidate')} one criterion away")
    if almost_rows:
        did.append(f"listed {plural(len(almost_rows), 'candidate')} one criterion away")
    else:
        skipped.append("find_almost: nobody is one criterion away")
    seq += 1

    # 7. rank_and_cut
    ranked = []
    for application in queue_rows:
        try:
            card = service.scorecard(conn, application["id"])
        except service.ServiceError:
            continue
        ranked.append({"id": application["id"], "score": card["score"],
                       "blocked": not card["must_have_pass"]})
    ranked.sort(key=lambda row: (-row["score"], row["id"]))
    above = [row for row in ranked if not row["blocked"]]
    shortlist = above[:SHORTLIST_CUT]
    mark("rank_and_cut", "done",
         f"{len(ranked)} ranked, cut at {len(shortlist)}")
    _log(conn, run_id, seq, "rank_and_cut", "ranked", None,
         "a reviewer needs an order and a line, not a pile",
         f"ranked {plural(len(ranked), 'candidate')}; {len(above)} above the line; cut to {len(shortlist)}: "
         + ", ".join(f"{row['id']}({row['score']:g})" for row in shortlist))
    did.append(f"ranked {plural(len(ranked), 'candidate')} and cut to {len(shortlist)}")
    if len(above) > len(shortlist):
        did_not.append(f"left {plural(len(above) - len(shortlist), 'above-the-line candidate')} outside the "
                       f"cut of {SHORTLIST_CUT}")
    seq += 1

    # 8. draft_outreach
    made = 0
    for row in shortlist:
        if _has_draft(conn, row["id"]):
            continue
        application = conn.execute("SELECT * FROM application WHERE id = ?", (row["id"],)).fetchone()
        try:
            draft_gate.create_draft(
                conn, application_id=row["id"],
                kind=DRAFT_KIND_BLOCKED if row["blocked"] else DRAFT_KIND_PASSING,
                rubric=service.rubric_for(conn, application),
                recipient=application["candidate_email"], actor=actor,
            )
            made += 1
        except Exception as exc:
            _log(conn, run_id, seq, "draft_outreach", "failed", row["id"],
                 "no draft could be written for this candidate", type(exc).__name__)
    mark("draft_outreach", "done" if made else "skipped",
         f"{plural(made, 'draft')} written" if made else "every candidate in the cut already has a draft")
    _log(conn, run_id, seq, "draft_outreach", "drafted" if made else "skipped", None,
         "the draft is the work; sending stays behind the human gate",
         f"{plural(made, 'draft')} written for the cut of {len(shortlist)}")
    if made:
        did.append(f"wrote {plural(made, 'draft')} for the cut")
    else:
        skipped.append("draft_outreach: everyone in the cut already had a draft")
    seq += 1

    # 9. summarize
    all_pairs = questions.candidates_for_questions(conn, queue_rows, rubric)
    asked = questions.questions_for(conn, run_id)
    asked_keys = {(q["application_id"], q["criterion_id"]) for q in asked}
    unresolved = [
        {"criterion_id": pair["criterion_id"], "criterion_label": pair["criterion_label"],
         "application_id": pair["application_id"],
         "reason": f"thin evidence: level {pair['level']:g} rests on a line that only lists the word"}
        for pair in all_pairs if (pair["application_id"], pair["criterion_id"]) not in asked_keys
    ]
    result = {
        "goal": run["goal"],
        "asked": [{"id": q["id"], "criterion_id": q["criterion_id"],
                   "application_id": q["application_id"], "answer": q["answer"]} for q in asked],
        "unresolved": unresolved,
        "unresolved_reason": ("more than three questions is an interview, not a screening; the rest are "
                              "listed here rather than guessed"),
        "batch": len(batch),
        "did": did,
        "did_not": did_not,
        "skipped": skipped,
        "shortlist": [{"id": row["id"], "score": row["score"]} for row in shortlist],
        "flagged": [a["id"] for a in flagged],
        "unreadable": [a["id"] for a in unreadable],
        "almost": [row.get("id") or row.get("application_id") for row in almost_rows],
        "counts": counts,
        "cut": SHORTLIST_CUT,
    }
    mark("summarize", "done", f"{len(did)} things done, {plural(len(skipped), 'step')} skipped")
    _log(conn, run_id, seq, "summarize", "summarised", None,
         "a run that cannot say what it did not do cannot be checked by anyone",
         f"{plural(len(did), 'action')}, {plural(len(skipped), 'skipped step')}, {plural(len(did_not), 'thing')} left undone")
    save_plan()
    conn.execute("UPDATE run SET status = 'done', result = ?, finished_at = ?, plan = ? WHERE id = ?",
                 (json.dumps(result), iso(), json.dumps(plan), run_id))
    return get_run(conn, run_id)
