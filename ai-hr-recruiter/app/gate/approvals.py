"""Approvals. This service can approve. It cannot send, and it holds no mail
credentials. A rejection is a human decision recorded here with the same weight
as an approval; no code path leads from a score to a rejection."""
from __future__ import annotations

import uuid
from typing import Any

from .. import audit
from ..pipeline import graph
from ..timeutil import iso, plus_hours

VALID_DECISIONS = {"approve", "hold", "reject"}


class ApprovalRefused(ValueError):
    pass


def create_approval(
    conn: Any,
    *,
    application_id: str,
    reviewer_id: str,
    decision: str,
    draft_id: str | None = None,
    edited_diff: dict | None = None,
    ttl_hours: int = 72,
    actor_role: str = "reviewer",
) -> dict:
    if decision not in VALID_DECISIONS:
        raise ApprovalRefused(f"unknown decision {decision!r}")
    if not reviewer_id or not reviewer_id.strip():
        raise ApprovalRefused("an approval must be attributed to a person")
    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ApprovalRefused(f"no such application: {application_id}")
    if application["state"] not in ("awaiting_review", "held"):
        raise ApprovalRefused(f"application is {application['state']}, not awaiting review")

    draft_sha = None
    recipient = None
    if decision == "approve":
        if not draft_id:
            raise ApprovalRefused("approving requires a draft")
        draft = conn.execute("SELECT * FROM draft WHERE id = ?", (draft_id,)).fetchone()
        if draft is None:
            raise ApprovalRefused(f"no such draft: {draft_id}")
        if draft["application_id"] != application_id:
            raise ApprovalRefused("draft belongs to a different application")
        if edited_diff:
            from .drafts import draft_hash

            recomputed = draft_hash(draft["recipient"], draft["subject"], draft["body"])
            if recomputed != draft["sha256"]:
                raise ApprovalRefused("draft changed while the approval was being recorded")
        draft_sha = draft["sha256"]
        recipient = draft["recipient"]

    approval_id = str(uuid.uuid4())
    expires_at = plus_hours(ttl_hours)
    conn.execute(
        "INSERT INTO approval (id, application_id, reviewer_id, decision, draft_id, draft_sha256, recipient,"
        " edited_diff, expires_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            approval_id, application_id, reviewer_id, decision, draft_id, draft_sha,
            recipient, __import__("json").dumps(edited_diff) if edited_diff else None,
            expires_at, iso(),
        ),
    )
    audit.record(
        conn, actor=reviewer_id, actor_role=actor_role, action=f"approval_{decision}",
        entity_type="approval", entity_id=approval_id,
        after={"application_id": application_id, "decision": decision, "draft_id": draft_id,
               "draft_sha256": draft_sha, "expires_at": expires_at},
    )
    if decision == "approve":
        graph.transition(conn, application_id, "approved", actor=reviewer_id, actor_role=actor_role)
    elif decision == "hold":
        graph.transition(conn, application_id, "held", actor=reviewer_id, actor_role=actor_role)
    else:
        graph.transition(conn, application_id, "closed", actor=reviewer_id, actor_role=actor_role,
                         reason="rejected_by_human")
    return dict(conn.execute("SELECT * FROM approval WHERE id = ?", (approval_id,)).fetchone())


def latest_for_application(conn: Any, application_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM approval WHERE application_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (application_id,),
    ).fetchone()
    return dict(row) if row else None
