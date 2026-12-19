"""Data retention and deletion.

A candidate's data leaves in two ways: someone deletes them, or the retention
window passes. Either way the same rows go: the application, its document text
and the stored file on disk, its claims, anomalies, injection reviews, score run
and criterion scores, its drafts, approvals and any send record.

No line this module prints names a person. Ids, counts and dates only.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .config import Settings
from .timeutil import iso, now, parse

# Children first: each entry is (table, WHERE clause taking the application id).
CHILD_TABLES: list[tuple[str, str]] = [
    ("transcript_segment", "interview_id IN (SELECT id FROM interview WHERE application_id = ?)"),
    ("interview_question", "interview_id IN (SELECT id FROM interview WHERE application_id = ?)"),
    ("interview", "application_id = ?"),
    ("send", "draft_id IN (SELECT id FROM draft WHERE application_id = ?)"),
    ("approval", "application_id = ?"),
    ("draft", "application_id = ?"),
    ("criterion_score", "score_run_id IN (SELECT id FROM score_run WHERE application_id = ?)"),
    ("score_run", "application_id = ?"),
    ("claim", "application_id = ?"),
    ("extraction_anomaly", "application_id = ?"),
    ("injection_review", "application_id = ?"),
    ("application_document", "application_id = ?"),
]

MID_INTAKE = ("intake", "extracting", "scoring")


class MidIntake(ValueError):
    """The pipeline is still writing to this application; deleting it would race it."""


def _document_ids(conn: Any, application_id: str) -> list[str]:
    ids: set[str] = set()
    row = conn.execute("SELECT primary_document_id FROM application WHERE id = ?",
                       (application_id,)).fetchone()
    if row is not None and row["primary_document_id"]:
        ids.add(row["primary_document_id"])
    for row in conn.execute("SELECT document_id FROM application_document WHERE application_id = ?",
                            (application_id,)).fetchall():
        ids.add(row["document_id"])
    for row in conn.execute("SELECT transcript_document_id AS d FROM interview WHERE application_id = ?"
                            " AND transcript_document_id IS NOT NULL", (application_id,)).fetchall():
        ids.add(row["d"])
    return sorted(i for i in ids if i)


def _remove_file(storage_dir: Path, key: str) -> bool:
    if not key:
        return False
    path = storage_dir / key
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def delete_application(conn: Any, settings: Settings, application_id: str) -> dict | None:
    """Delete one application and everything that belongs to it.

    Returns None when the id is unknown. Raises MidIntake while the pipeline is
    still working on it. Deleting an application that is already gone is a
    tombstone hit, not an error: the caller sees {"deleted": False}.
    """
    row = conn.execute("SELECT id, state FROM application WHERE id = ?", (application_id,)).fetchone()
    if row is None:
        return None
    if row["state"] in MID_INTAKE:
        raise MidIntake(f"application {application_id} is mid-intake ({row['state']})")

    counts: dict[str, int] = {}
    for table, where in CHILD_TABLES:
        cur = conn.execute(f"DELETE FROM {table} WHERE {where}", (application_id,))
        if cur.rowcount:
            counts[table] = cur.rowcount

    documents = _document_ids(conn, application_id)
    conn.execute("DELETE FROM application WHERE id = ?", (application_id,))
    counts["application"] = 1

    removed_files = 0
    removed_documents = 0
    for document_id in documents:
        shared = conn.execute(
            "SELECT (SELECT COUNT(*) FROM application WHERE primary_document_id = ?)"
            "     + (SELECT COUNT(*) FROM application_document WHERE document_id = ?)"
            "     + (SELECT COUNT(*) FROM interview WHERE transcript_document_id = ?) AS n",
            (document_id, document_id, document_id),
        ).fetchone()["n"]
        if shared:
            continue
        doc = conn.execute("SELECT storage_key FROM document WHERE id = ?", (document_id,)).fetchone()
        if doc is not None:
            if _remove_file(settings.storage_dir, doc["storage_key"]):
                removed_files += 1
            conn.execute("DELETE FROM document WHERE id = ?", (document_id,))
            removed_documents += 1

    counts["document"] = removed_documents
    conn.execute(
        "INSERT INTO audit_event (id, ts, actor, actor_role, action, entity_type, entity_id, before, after)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        ("audit-" + application_id, iso(), "retention", "system", "candidate_deleted",
         "application", application_id, None, f'{{"rows": {sum(counts.values())}, "files": {removed_files}}}'),
    )
    return {"id": application_id, "deleted": True, "rows": counts,
            "files_removed": removed_files, "documents_removed": removed_documents}


def already_deleted(conn: Any, application_id: str) -> bool:
    """True when this id was deleted by us before: a tombstone in the audit trail."""
    row = conn.execute(
        "SELECT 1 FROM audit_event WHERE action = 'candidate_deleted' AND entity_type = 'application'"
        " AND entity_id = ? LIMIT 1", (application_id,),
    ).fetchone()
    return row is not None


def _last_activity(conn: Any, application_id: str, updated_at: str) -> datetime:
    last = parse(updated_at) if updated_at else now()
    row = conn.execute(
        "SELECT MAX(sent_at) AS s FROM send WHERE draft_id IN"
        " (SELECT id FROM draft WHERE application_id = ?)", (application_id,),
    ).fetchone()
    if row is not None and row["s"]:
        sent = parse(row["s"])
        if sent > last:
            last = sent
    return last


def expired(conn: Any, days: int, at: datetime | None = None) -> list[str]:
    """Ids whose last activity is older than the window, newest last."""
    cutoff = (at or now()) - timedelta(days=days)
    rows = conn.execute(
        "SELECT id, updated_at FROM application WHERE deleted_at IS NULL ORDER BY created_at"
    ).fetchall()
    out = []
    for row in rows:
        if _last_activity(conn, row["id"], row["updated_at"]) < cutoff:
            out.append(row["id"])
    return out


def purge(conn: Any, settings: Settings, days: int, dry_run: bool = False) -> dict:
    """Delete everything past the window. Prints ids and counts, never a person."""
    ids = expired(conn, days)
    removed = []
    for application_id in ids:
        if dry_run:
            removed.append({"id": application_id, "deleted": False})
            continue
        try:
            result = delete_application(conn, settings, application_id)
        except MidIntake:
            continue
        if result:
            removed.append({"id": application_id, "deleted": True})
    return {"days": days, "dry_run": dry_run, "matched": len(ids), "deleted": len(removed),
            "applications": removed}
