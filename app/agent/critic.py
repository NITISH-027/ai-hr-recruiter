"""Critic: reviews the run's own output before finishing.

Pure deterministic code, no model call. Compares the shortlist and questions
against the saved rubric and goal, looking for four named defects:
1. A candidate in the cut whose top criterion rests on a listed-only claim.
2. A candidate above the line who fails a must-have.
3. A question the run should have asked and did not.
4. A goal it did not satisfy (e.g., goal asked for 5 and cut has 3).

If any defect is found, the critic revises ONCE (drop, add, or raise a question)
and logs before, after, and the defect. Never loops. If nothing is found, it
records "reviewed, no defect" together with what it checked.
"""
from __future__ import annotations

import json
from typing import Any

from .. import overrides, service
from . import questions, tools

DEFECT_MUST_HAVE_FAIL = "must_have_failure_above_line"
DEFECT_LISTED_TOP = "listed_only_top_criterion"
DEFECT_UNASKED_QUESTION = "unasked_question"
DEFECT_GOAL_MISMATCH = "goal_not_satisfied"

CHECKS = (
    DEFECT_LISTED_TOP,
    DEFECT_MUST_HAVE_FAIL,
    DEFECT_UNASKED_QUESTION,
    DEFECT_GOAL_MISMATCH,
)


def _shortlist_ids(rows: list[dict]) -> list[str]:
    return [r["id"] for r in rows]


def _top_criterion_is_listed_only(conn: Any, application_id: str, rubric: Any) -> str | None:
    """Return criterion_id if the candidate's highest-weighted scored criterion (>=2) rests only on listed claims."""
    card = service.scorecard(conn, application_id)
    crit_by_id = {c["criterion_id"]: c for c in card["criteria"]}
    # Order by rubric weight descending
    ordered = sorted(rubric.criteria, key=lambda c: -c.weight)
    ovr = overrides.overrides_for(conn, application_id)
    for crit in ordered:
        entry = crit_by_id.get(crit.id)
        if not entry or float(entry.get("level") or 0) < 2:
            continue
        if crit.id in ovr:
            # Human override already resolved this criterion
            return None
        claims = conn.execute(
            "SELECT strength FROM claim WHERE application_id = ? AND criterion_id = ? AND dropped = 0",
            (application_id, crit.id),
        ).fetchall()
        strengths = {c["strength"] for c in claims}
        if strengths and strengths == {"listed"}:
            return crit.id
        # Only check the top scored criterion
        return None
    return None


def review(ctx: tools.RunContext) -> dict[str, Any]:
    """Review the cut against the rubric and goal; revise at most once."""
    before_ids = _shortlist_ids(ctx.shortlist)

    # 1. Must-have failure above the line / in the cut
    for row in list(ctx.shortlist):
        try:
            card = service.scorecard(ctx.conn, row["id"])
        except service.ServiceError:
            continue
        if not card["must_have_pass"]:
            new_cut = [r for r in ctx.shortlist if r["id"] != row["id"]]
            for cand in ctx.above:
                if cand["id"] != row["id"] and not any(x["id"] == cand["id"] for x in new_cut):
                    try:
                        c2 = service.scorecard(ctx.conn, cand["id"])
                        if c2["must_have_pass"]:
                            new_cut.append(cand)
                            break
                    except service.ServiceError:
                        continue
            ctx.shortlist[:] = new_cut[: ctx.target_cut]
            after_ids = _shortlist_ids(ctx.shortlist)
            ctx.dropped_by_critic.extend(cid for cid in before_ids if cid not in after_ids)
            outcome = json.dumps({"defect": DEFECT_MUST_HAVE_FAIL, "before": before_ids, "after": after_ids})
            ctx.mark("review_own_output", "done", f"revised: dropped {row['id']} (must-have failure)")
            ctx.log("review_own_output", "revised", row["id"],
                    f"defect {DEFECT_MUST_HAVE_FAIL}: candidate {row['id']} in the cut fails a must-have gate; dropped from cut",
                    outcome)
            ctx.did.append(f"critic revised cut ({DEFECT_MUST_HAVE_FAIL})")
            return {"status": "revised", "defect": DEFECT_MUST_HAVE_FAIL, "before": before_ids, "after": after_ids}

    # 2. Candidate in the cut whose top criterion rests on a listed-only claim
    for row in list(ctx.shortlist):
        bad_crit = _top_criterion_is_listed_only(ctx.conn, row["id"], ctx.rubric)
        if bad_crit:
            new_cut = [r for r in ctx.shortlist if r["id"] != row["id"]]
            for cand in ctx.above:
                if cand["id"] != row["id"] and not any(x["id"] == cand["id"] for x in new_cut):
                    if not _top_criterion_is_listed_only(ctx.conn, cand["id"], ctx.rubric):
                        new_cut.append(cand)
                        break
            ctx.shortlist[:] = new_cut[: ctx.target_cut]
            after_ids = _shortlist_ids(ctx.shortlist)
            ctx.dropped_by_critic.extend(cid for cid in before_ids if cid not in after_ids)
            outcome = json.dumps({
                "defect": DEFECT_LISTED_TOP,
                "criterion_id": bad_crit,
                "before": before_ids,
                "after": after_ids,
            })
            ctx.mark("review_own_output", "done", f"revised: dropped {row['id']} (listed-only {bad_crit})")
            ctx.log("review_own_output", "revised", row["id"],
                    f"defect {DEFECT_LISTED_TOP}: candidate {row['id']}'s top criterion {bad_crit} rests only on a listed claim; dropped from cut",
                    outcome)
            ctx.did.append(f"critic revised cut ({DEFECT_LISTED_TOP})")
            return {"status": "revised", "defect": DEFECT_LISTED_TOP, "before": before_ids, "after": after_ids}

    # 3. Question the run should have asked and did not
    queue_rows = [a for a in ctx.batch if a["state"] in tools.QUEUE_STATES]
    asked = questions.questions_for(ctx.conn, ctx.run_id)
    asked_keys = {(q["application_id"], q["criterion_id"]) for q in asked}
    memory_keys = set(ctx.memory.get("answered_keys") or [])
    pairs = questions.candidates_for_questions(ctx.conn, queue_rows, ctx.rubric)
    unasked = [
        p for p in pairs
        if (p["application_id"], p["criterion_id"]) not in asked_keys
        and (p["application_id"], p["criterion_id"]) not in memory_keys
    ]
    if unasked and len(asked) < questions.MAX_QUESTIONS:
        before_q = len(asked)
        # Raise one missed question
        created = questions.build_questions(
            ctx.conn, ctx.run_id,
            [a for a in queue_rows if a["id"] == unasked[0]["application_id"]],
            ctx.rubric,
            limit=before_q + 1,
        )
        after_q = before_q + len(created)
        if created:
            outcome = json.dumps({
                "defect": DEFECT_UNASKED_QUESTION,
                "before": {"questions_asked": before_q},
                "after": {"questions_asked": after_q, "question_id": created[0]["id"]},
            })
            ctx.mark("review_own_output", "done", f"revised: raised missed question {created[0]['id']}")
            ctx.log("review_own_output", "revised", unasked[0]["application_id"],
                    f"defect {DEFECT_UNASKED_QUESTION}: {unasked[0]['criterion_id']} on {unasked[0]['application_id']} rested on thin evidence without a question; raised 1 question",
                    outcome)
            ctx.did.append(f"critic raised missed question ({DEFECT_UNASKED_QUESTION})")
            return {"status": "revised", "defect": DEFECT_UNASKED_QUESTION, "before": before_q, "after": after_q}

    # 4. Goal not satisfied (e.g. goal asked for N and cut has fewer when eligible candidates exist, or more)
    target = ctx.target_cut
    if len(ctx.shortlist) < target and len(ctx.above) > len(ctx.shortlist):
        existing = {r["id"] for r in ctx.shortlist}
        added = []
        for cand in ctx.above:
            if cand["id"] not in existing:
                ctx.shortlist.append(cand)
                existing.add(cand["id"])
                added.append(cand["id"])
                if len(ctx.shortlist) >= target:
                    break
        if added:
            after_ids = _shortlist_ids(ctx.shortlist)
            outcome = json.dumps({"defect": DEFECT_GOAL_MISMATCH, "before": before_ids, "after": after_ids})
            ctx.mark("review_own_output", "done", f"revised: added {len(added)} candidate(s) to meet goal of {target}")
            ctx.log("review_own_output", "revised", None,
                    f"defect {DEFECT_GOAL_MISMATCH}: goal asked for {target} but cut had {len(before_ids)}; added {len(added)} eligible candidate(s)",
                    outcome)
            ctx.did.append(f"critic revised cut ({DEFECT_GOAL_MISMATCH})")
            return {"status": "revised", "defect": DEFECT_GOAL_MISMATCH, "before": before_ids, "after": after_ids}

    if len(ctx.shortlist) > target:
        ctx.shortlist[:] = ctx.shortlist[:target]
        after_ids = _shortlist_ids(ctx.shortlist)
        ctx.dropped_by_critic.extend(cid for cid in before_ids if cid not in after_ids)
        outcome = json.dumps({"defect": DEFECT_GOAL_MISMATCH, "before": before_ids, "after": after_ids})
        ctx.mark("review_own_output", "done", f"revised: trimmed cut to goal of {target}")
        ctx.log("review_own_output", "revised", None,
                f"defect {DEFECT_GOAL_MISMATCH}: goal asked for {target} but cut had {len(before_ids)}; trimmed to {target}",
                outcome)
        ctx.did.append(f"critic revised cut ({DEFECT_GOAL_MISMATCH})")
        return {"status": "revised", "defect": DEFECT_GOAL_MISMATCH, "before": before_ids, "after": after_ids}

    # No defect found
    checked = ", ".join(CHECKS)
    ctx.mark("review_own_output", "done", "reviewed, no defect")
    ctx.log("review_own_output", "reviewed_no_defect", None,
            f"checked shortlist and questions against rubric and goal ({checked})",
            f"reviewed, no defect (checked: {checked})")
    return {"status": "ok", "defect": None, "checked": list(CHECKS)}
