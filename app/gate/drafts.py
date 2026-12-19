"""Draft messages. A draft has no send capability: it is text, a recipient and a
hash. Nothing in this module can deliver anything."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from .. import audit
from ..scoring.rubric import Rubric
from ..timeutil import iso

TEMPLATES: dict[str, dict[str, str]] = {
    "interview_invite": {
        "subject": "Next step for the {role} role",
        "body": (
            "Hello,\n\n"
            "Thank you for applying for the {role} role. We would like to talk to you.\n\n"
            "Could you send two or three windows over the next week that suit you? "
            "The first conversation takes about 30 minutes and is a video call.\n\n"
            "If you need an adjustment to take part, tell us and we will arrange it.\n\n"
            "Best regards,\n{reviewer}\n"
        ),
    },
    "hold": {
        "subject": "Your application for the {role} role",
        "body": (
            "Hello,\n\n"
            "Thank you for applying for the {role} role. We are not moving forward this week, "
            "but we would like to keep your details on file for the next opening.\n\n"
            "If you would rather we delete them, reply and we will.\n\n"
            "Best regards,\n{reviewer}\n"
        ),
    },
    "rejection": {
        "subject": "Your application for the {role} role",
        "body": (
            "Hello,\n\n"
            "Thank you for the time you spent on your application for the {role} role. "
            "We are not taking it further.\n\n"
            "We wish you well with your search.\n\n"
            "Best regards,\n{reviewer}\n"
        ),
    },
    "acknowledgement": {
        "subject": "We received your application for the {role} role",
        "body": (
            "Hello,\n\n"
            "Thank you for applying for the {role} role. Your application is with us and "
            "we will be in touch.\n\n"
            "Best regards,\n{reviewer}\n"
        ),
    },
}


def draft_hash(recipient: str, subject: str, body: str) -> str:
    material = json.dumps({"recipient": recipient, "subject": subject, "body": body}, sort_keys=True)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def render(kind: str, rubric: Rubric, reviewer: str = "Hiring team") -> tuple[str, str]:
    if kind not in TEMPLATES:
        raise ValueError(f"unknown draft kind {kind!r}")
    template = TEMPLATES[kind]
    values = {"role": rubric.name, "reviewer": reviewer}
    return template["subject"].format(**values), template["body"].format(**values)


def create_draft(
    conn: Any,
    *,
    application_id: str,
    kind: str,
    rubric: Rubric,
    recipient: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    actor: str = "worker",
) -> dict:
    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ValueError(f"no such application: {application_id}")
    recipient = (recipient or application["candidate_email"] or "").strip()
    if not recipient:
        raise ValueError("no recipient: the document had no email address and none was supplied")
    default_subject, default_body = render(kind, rubric)
    subject = (subject or default_subject).strip()
    body = (body or default_body).strip()
    draft_id = str(uuid.uuid4())
    now = iso()
    conn.execute(
        "INSERT INTO draft (id, application_id, kind, recipient, subject, body, sha256, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (draft_id, application_id, kind, recipient, subject, body, draft_hash(recipient, subject, body), now, now),
    )
    audit.record(
        conn, actor=actor, actor_role="worker", action="draft_created",
        entity_type="draft", entity_id=draft_id,
        after={"application_id": application_id, "kind": kind, "recipient": recipient,
               "sha256": draft_hash(recipient, subject, body)},
    )
    return dict(conn.execute("SELECT * FROM draft WHERE id = ?", (draft_id,)).fetchone())


def update_draft(conn: Any, *, draft_id: str, subject: str | None = None, body: str | None = None,
                 actor: str = "reviewer") -> dict:
    draft = conn.execute("SELECT * FROM draft WHERE id = ?", (draft_id,)).fetchone()
    if draft is None:
        raise ValueError(f"no such draft: {draft_id}")
    before = {"subject": draft["subject"], "body": draft["body"], "sha256": draft["sha256"]}
    new_subject = subject if subject is not None else draft["subject"]
    new_body = body if body is not None else draft["body"]
    new_hash = draft_hash(draft["recipient"], new_subject, new_body)
    conn.execute(
        "UPDATE draft SET subject = ?, body = ?, sha256 = ?, updated_at = ? WHERE id = ?",
        (new_subject, new_body, new_hash, iso(), draft_id),
    )
    audit.record(
        conn, actor=actor, actor_role="reviewer", action="draft_edited",
        entity_type="draft", entity_id=draft_id,
        before=before, after={"subject": new_subject, "body": new_body, "sha256": new_hash},
    )
    return dict(conn.execute("SELECT * FROM draft WHERE id = ?", (draft_id,)).fetchone())


def latest_for_application(conn: Any, application_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM draft WHERE application_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (application_id,),
    ).fetchone()
    return dict(row) if row else None
