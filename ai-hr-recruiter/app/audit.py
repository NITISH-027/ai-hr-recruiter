"""Append-only audit log. One row per state change, written in the same
transaction as the change it records."""
from __future__ import annotations

import json
import uuid
from typing import Any

from .timeutil import iso


def record(
    conn: Any,
    *,
    actor: str,
    actor_role: str,
    action: str,
    entity_type: str,
    entity_id: str,
    before: Any = None,
    after: Any = None,
) -> str:
    event_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO audit_event (id, ts, actor, actor_role, action, entity_type, entity_id, before, after)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (
            event_id,
            iso(),
            actor,
            actor_role,
            action,
            entity_type,
            entity_id,
            json.dumps(before, sort_keys=True, default=str) if before is not None else None,
            json.dumps(after, sort_keys=True, default=str) if after is not None else None,
        ),
    )
    return event_id


def trail(conn: Any, entity_type: str, entity_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM audit_event WHERE entity_type = ? AND entity_id = ? ORDER BY ts, rowid",
        (entity_type, entity_id),
    ).fetchall()
    return [dict(r) for r in rows]
