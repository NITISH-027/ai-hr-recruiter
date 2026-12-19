"""Run memory: carry forward rules, overrides, and answered questions across runs.

Every new run reads the previous run for the same role:
- active rules for the role
- reviewer overrides on candidates in the role
- questions already answered in prior runs for the role

It opens with a log row saying what it is carrying forward, and ensures a
question that was already answered is never asked again.
"""
from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any

from .. import overrides
from ..timeutil import iso


def _id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def _short_date(ts: str | None) -> str:
    if not ts:
        return "an earlier run"
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return f"{dt.day} {dt.strftime('%b')}"
    except Exception:
        return ts[:10]


def _plural(n: int, word: str) -> str:
    return f"{n} {word if n == 1 else word + 's'}"


def load_for_role(conn: Any, role_id: str, *, exclude_run_id: str | None = None) -> dict[str, Any]:
    """Load rules, overrides, and answered questions from prior runs for this role."""
    if exclude_run_id:
        prev = conn.execute(
            "SELECT id, created_at, finished_at FROM run"
            " WHERE role_id = ? AND id != ? ORDER BY created_at DESC LIMIT 1",
            (role_id, exclude_run_id),
        ).fetchone()
    else:
        prev = conn.execute(
            "SELECT id, created_at, finished_at FROM run"
            " WHERE role_id = ? ORDER BY created_at DESC LIMIT 1",
            (role_id,),
        ).fetchone()

    rules = overrides.rules_for(conn, role_id)
    ovr_rows = conn.execute(
        "SELECT co.* FROM criterion_override co"
        " JOIN application a ON a.id = co.application_id"
        " WHERE a.role_id = ? AND a.deleted_at IS NULL"
        " ORDER BY co.created_at",
        (role_id,),
    ).fetchall()
    role_overrides = [dict(r) for r in ovr_rows]

    if exclude_run_id:
        ans_rows = conn.execute(
            "SELECT rq.application_id, rq.criterion_id, rq.answer, rq.answer_kind, rq.answered_at,"
            " d.sha256 AS document_sha256"
            " FROM run_question rq"
            " JOIN run r ON r.id = rq.run_id"
            " LEFT JOIN application a ON a.id = rq.application_id"
            " LEFT JOIN document d ON d.id = a.primary_document_id"
            " WHERE r.role_id = ? AND r.id != ? AND rq.answer IS NOT NULL",
            (role_id, exclude_run_id),
        ).fetchall()
    else:
        ans_rows = conn.execute(
            "SELECT rq.application_id, rq.criterion_id, rq.answer, rq.answer_kind, rq.answered_at,"
            " d.sha256 AS document_sha256"
            " FROM run_question rq"
            " JOIN run r ON r.id = rq.run_id"
            " LEFT JOIN application a ON a.id = rq.application_id"
            " LEFT JOIN document d ON d.id = a.primary_document_id"
            " WHERE r.role_id = ? AND rq.answer IS NOT NULL",
            (role_id,),
        ).fetchall()

    answered = [dict(r) for r in ans_rows]
    answered_keys = {(r["application_id"], r["criterion_id"]) for r in answered}
    answered_doc_keys = {
        (r["document_sha256"], r["criterion_id"])
        for r in answered if r.get("document_sha256")
    }

    source_run_id = prev["id"] if prev else None
    has_previous = prev is not None or bool(rules or role_overrides or answered)

    parts = [
        _plural(len(rules), "rule"),
        _plural(len(role_overrides), "override"),
        f"{len(answered_keys)} answered {'question' if len(answered_keys) == 1 else 'questions'}",
    ]
    if prev is not None:
        date_label = _short_date(prev["finished_at"] or prev["created_at"])
        summary = f"carrying forward {parts[0]}, {parts[1]} and {parts[2]} from the run on {date_label}"
    elif has_previous:
        summary = f"carrying forward {parts[0]}, {parts[1]} and {parts[2]} from prior review activity"
    else:
        summary = "no previous run for this role; starting with fresh memory"

    return {
        "has_previous": has_previous,
        "source_run_id": source_run_id,
        "rules": rules,
        "overrides": role_overrides,
        "answered": answered,
        "answered_keys": sorted(answered_keys),
        "answered_doc_keys": sorted(answered_doc_keys),
        "summary": summary,
    }


def save_memory(conn: Any, *, run_id: str, role_id: str, mem: dict[str, Any]) -> dict[str, Any]:
    """Persist the carry-forward snapshot for this run."""
    mem_id = _id("mem")
    rules_count = len(mem.get("rules") or [])
    overrides_count = len(mem.get("overrides") or [])
    answered_count = len(mem.get("answered_keys") or [])
    summary = mem.get("summary") or "no previous run for this role"
    conn.execute(
        "INSERT INTO run_memory (id, run_id, source_run_id, role_id, rules_count, overrides_count,"
        " answered_questions_count, summary, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (mem_id, run_id, mem.get("source_run_id"), role_id, rules_count, overrides_count,
         answered_count, summary, iso()),
    )
    return {
        "id": mem_id,
        "run_id": run_id,
        "source_run_id": mem.get("source_run_id"),
        "rules_count": rules_count,
        "overrides_count": overrides_count,
        "answered_questions_count": answered_count,
        "summary": summary,
    }


def memory_for(conn: Any, run_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM run_memory WHERE run_id = ? LIMIT 1", (run_id,)).fetchone()
    return dict(row) if row else None
