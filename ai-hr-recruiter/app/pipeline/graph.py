"""The application state machine and the tool registry.

This is the graph. It has no send capability: the registry below is an allowlist
of read, compute and draft tools, and `assert_no_send_capability` fails the build
if anything with a network-write capability is ever added. State lives in the
database, so a pause at the gate survives a restart.
"""
from __future__ import annotations

import uuid
from typing import Any

from .. import audit
from ..timeutil import iso

STATES = (
    "intake", "extracting", "scoring", "awaiting_review",
    "held", "approved", "sent", "interviewing", "closed",
    # two states that exist because the document could not be judged as it stands
    "quarantined",   # the document instructs the reader; a person must review it
    "needs_ocr",     # no text layer: there is nothing to judge until it is read
)

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "intake": {"extracting", "closed", "quarantined", "needs_ocr"},
    "extracting": {"scoring", "closed", "quarantined"},
    "scoring": {"awaiting_review", "closed", "quarantined"},
    # a dismissal by a named reviewer releases quarantine; the application is
    # extracted and scored again from the same document, with the flag on record
    "quarantined": {"extracting", "closed"},
    "needs_ocr": {"extracting", "closed"},
    "awaiting_review": {"approved", "held", "closed"},
    "held": {"awaiting_review", "closed"},
    "approved": {"sent", "interviewing", "closed"},
    "sent": {"interviewing", "closed"},
    "interviewing": {"closed"},
    "closed": set(),
}

# name -> capability. Capabilities: read, compute, draft. No network_write exists.
TOOL_REGISTRY: dict[str, str] = {
    "read_document": "read",
    "read_rubric": "read",
    "read_freebusy": "read",
    "extract_claims": "compute",
    "score_rubric": "compute",
    "compose_draft": "draft",
}

FORBIDDEN_CAPABILITIES = {"send_email", "send_sms", "calendar_write", "upload", "network_write"}


class TransitionError(ValueError):
    pass


def assert_no_send_capability() -> None:
    bad = set(TOOL_REGISTRY.values()) & FORBIDDEN_CAPABILITIES
    if bad:
        raise AssertionError(f"the graph's tool registry contains a forbidden capability: {sorted(bad)}")
    for name in TOOL_REGISTRY:
        lowered = name.lower()
        if any(word in lowered for word in ("send", "mail", "smtp", "webhook", "post")):
            raise AssertionError(f"tool {name!r} looks like an outbound capability")


def capabilities() -> set[str]:
    return set(TOOL_REGISTRY.values())


def state_of(conn: Any, application_id: str) -> str:
    row = conn.execute("SELECT state FROM application WHERE id = ?", (application_id,)).fetchone()
    if row is None:
        raise TransitionError(f"no such application: {application_id}")
    return row["state"]


def _guard(conn: Any, application_id: str, to_state: str) -> None:
    if to_state == "quarantined":
        row = conn.execute(
            "SELECT id FROM extraction_anomaly WHERE application_id = ? AND kind = 'prompt_injection_pattern' LIMIT 1",
            (application_id,),
        ).fetchone()
        if row is None:
            raise TransitionError("cannot quarantine an application with no recorded injection finding")
    if to_state == "needs_ocr":
        row = conn.execute(
            "SELECT id FROM extraction_anomaly WHERE application_id = ? AND kind = 'no_text_layer' LIMIT 1",
            (application_id,),
        ).fetchone()
        if row is None:
            raise TransitionError("cannot mark needs_ocr without a recorded no_text_layer finding")
    if to_state == "awaiting_review":
        row = conn.execute(
            "SELECT id FROM score_run WHERE application_id = ? ORDER BY created_at DESC LIMIT 1",
            (application_id,),
        ).fetchone()
        if row is None:
            raise TransitionError("cannot reach awaiting_review without a score run")
    if to_state == "approved":
        row = conn.execute(
            "SELECT id FROM approval WHERE application_id = ? AND decision = 'approve'"
            " ORDER BY created_at DESC LIMIT 1",
            (application_id,),
        ).fetchone()
        if row is None:
            raise TransitionError("cannot reach approved without an approval record")
    if to_state == "sent":
        row = conn.execute(
            "SELECT s.id FROM send s JOIN approval a ON a.id = s.approval_id"
            " WHERE a.application_id = ? LIMIT 1",
            (application_id,),
        ).fetchone()
        if row is None:
            raise TransitionError("cannot reach sent without a send record")


def transition(
    conn: Any,
    application_id: str,
    to_state: str,
    *,
    actor: str,
    actor_role: str,
    reason: str | None = None,
) -> str:
    if to_state not in STATES:
        raise TransitionError(f"unknown state {to_state!r}")
    current = state_of(conn, application_id)
    if to_state == current:
        return current
    if to_state not in ALLOWED_TRANSITIONS[current]:
        raise TransitionError(f"{current} -> {to_state} is not an allowed transition")
    _guard(conn, application_id, to_state)
    conn.execute(
        "UPDATE application SET state = ?, updated_at = ?, close_reason = COALESCE(?, close_reason) WHERE id = ?",
        (to_state, iso(), reason, application_id),
    )
    audit.record(
        conn,
        actor=actor,
        actor_role=actor_role,
        action="state_transition",
        entity_type="application",
        entity_id=application_id,
        before={"state": current},
        after={"state": to_state, "reason": reason},
    )
    return to_state
