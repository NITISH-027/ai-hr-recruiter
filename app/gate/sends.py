"""The send service. It lives behind the mailer's own credential, reads approvals,
and refuses anything that is not a valid, unexpired approval of the exact draft
being sent. It cannot approve, and the graph cannot call it."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from .. import audit
from ..pipeline import graph
from ..timeutil import iso, is_past
from .transport import MailTransport


class SendRefused(ValueError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass
class SendOutcome:
    send_id: str
    approval_id: str
    draft_id: str
    message_id: str | None
    sent_at: str
    provider_response: dict
    idempotent_replay: bool = False


def send(conn: Any, *, approval_id: str, transport: MailTransport, actor: str = "mailer",
         ttl_check: bool = True) -> SendOutcome:
    existing = conn.execute("SELECT * FROM send WHERE approval_id = ?", (approval_id,)).fetchone()
    if existing:
        # Idempotent on approval_id: a retry cannot produce a second email.
        return SendOutcome(
            send_id=existing["id"], approval_id=approval_id, draft_id=existing["draft_id"],
            message_id=existing["message_id"], sent_at=existing["sent_at"],
            provider_response=json.loads(existing["provider_response"] or "{}"), idempotent_replay=True,
        )

    approval = conn.execute("SELECT * FROM approval WHERE id = ?", (approval_id,)).fetchone()
    if approval is None:
        raise SendRefused("unknown_approval", approval_id)
    if approval["decision"] != "approve":
        raise SendRefused("not_an_approval", f"decision is {approval['decision']!r}")
    if ttl_check and is_past(approval["expires_at"]):
        raise SendRefused("approval_expired", f"expired at {approval['expires_at']}")
    if not approval["draft_id"]:
        raise SendRefused("no_draft", "approval has no draft")

    draft = conn.execute("SELECT * FROM draft WHERE id = ?", (approval["draft_id"],)).fetchone()
    if draft is None:
        raise SendRefused("unknown_draft", approval["draft_id"])
    if draft["recipient"] != approval["recipient"]:
        raise SendRefused("recipient_changed", "the recipient differs from the approved recipient")
    from .drafts import draft_hash

    if draft_hash(draft["recipient"], draft["subject"], draft["body"]) != approval["draft_sha256"]:
        raise SendRefused("draft_changed", "the draft was edited after approval; approve the new text")

    suppressed = conn.execute("SELECT 1 FROM suppression WHERE email = ?", (draft["recipient"].lower(),)).fetchone()
    if suppressed:
        raise SendRefused("suppressed", "the recipient is on the suppression list")

    provider_response = transport.send(recipient=draft["recipient"], subject=draft["subject"], body=draft["body"])
    send_id = str(uuid.uuid4())
    sent_at = iso()
    conn.execute(
        "INSERT INTO send (id, approval_id, draft_id, message_id, sent_at, provider_response)"
        " VALUES (?,?,?,?,?,?)",
        (send_id, approval_id, draft["id"], provider_response.get("message_id"), sent_at,
         json.dumps(provider_response)),
    )
    audit.record(
        conn, actor=actor, actor_role="mailer", action="message_sent",
        entity_type="send", entity_id=send_id,
        after={"approval_id": approval_id, "draft_id": draft["id"], "recipient": draft["recipient"],
               "message_id": provider_response.get("message_id")},
    )
    graph.transition(conn, approval["application_id"], "sent", actor=actor, actor_role="mailer")
    return SendOutcome(
        send_id=send_id, approval_id=approval_id, draft_id=draft["id"],
        message_id=provider_response.get("message_id"), sent_at=sent_at,
        provider_response=provider_response,
    )
