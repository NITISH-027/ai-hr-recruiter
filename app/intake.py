"""Stage 1: intake.

Store each file once by SHA-256, deduplicate by hash then by email, and refuse a
role with no active rubric. Intake sends nothing: no acknowledgement, no reply.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import audit
from .pipeline import graph
from .parsing import SUPPORTED_EXTENSIONS, Parsed, parse_bytes
from .roles import require_active_rubric
from .scoring.rubric import Rubric
from .timeutil import iso


class IntakeError(ValueError):
    pass


@dataclass
class IntakeResult:
    application_id: str
    document_id: str
    sha256: str
    filename: str
    role_id: str
    rubric_version: str
    deduplicated: bool
    duplicate_reason: str | None = None
    unparseable: bool = False


def _write_once(storage_dir: Path, sha: str, filename: str, data: bytes) -> str:
    storage_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix.lower()
    key = f"{sha}{suffix}"
    path = storage_dir / key
    if not path.exists():
        path.write_bytes(data)
    return key


def _open_application(
    conn: Any, *, role_id: str, rubric: Rubric, document_id: str, email: str | None, actor: str
) -> str:
    application_id = str(uuid.uuid4())
    now = iso()
    conn.execute(
        "INSERT INTO application (id, role_id, rubric_version, state, candidate_email, primary_document_id,"
        " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (application_id, role_id, rubric.version, "intake", email, document_id, now, now),
    )
    conn.execute(
        "INSERT INTO application_document (application_id, document_id) VALUES (?,?)",
        (application_id, document_id),
    )
    audit.record(
        conn, actor=actor, actor_role="worker", action="application_opened",
        entity_type="application", entity_id=application_id,
        after={"role_id": role_id, "rubric_version": rubric.version, "document_id": document_id, "state": "intake"},
    )
    return application_id


def ingest(
    conn: Any,
    *,
    role_id: str,
    filename: str,
    data: bytes,
    storage_dir: Path,
    candidate_email: str | None = None,
    actor: str = "intake",
) -> IntakeResult:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise IntakeError(f"unsupported format {suffix!r}; expected one of {sorted(SUPPORTED_EXTENSIONS)}")
    rubric = require_active_rubric(conn, role_id)

    sha = hashlib.sha256(data).hexdigest()
    parsed: Parsed = parse_bytes(filename, data)
    email = (candidate_email or parsed.candidate_email or "").lower() or None
    storage_key = _write_once(storage_dir, sha, filename, data)

    existing_doc = conn.execute("SELECT * FROM document WHERE sha256 = ?", (sha,)).fetchone()
    if existing_doc:
        row = conn.execute(
            "SELECT ad.application_id FROM application_document ad"
            " JOIN application a ON a.id = ad.application_id"
            " WHERE ad.document_id = ? AND a.role_id = ? AND a.deleted_at IS NULL"
            " ORDER BY a.created_at LIMIT 1",
            (existing_doc["id"], role_id),
        ).fetchone()
        if row:
            return IntakeResult(
                application_id=row["application_id"],
                document_id=existing_doc["id"],
                sha256=sha,
                filename=existing_doc["filename"],
                role_id=role_id,
                rubric_version=rubric.version,
                deduplicated=True,
                duplicate_reason="sha256",
            )
        application_id = _open_application(
            conn, role_id=role_id, rubric=rubric, document_id=existing_doc["id"], email=email, actor=actor
        )
        return IntakeResult(
            application_id=application_id,
            document_id=existing_doc["id"],
            sha256=sha,
            filename=existing_doc["filename"],
            role_id=role_id,
            rubric_version=rubric.version,
            deduplicated=False,
        )

    document_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO document (id, sha256, role_id, kind, filename, mime, storage_key, pages, page_offsets,"
        " text, candidate_email, anomalies, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            document_id, sha, role_id, "resume", filename, parsed.mime, storage_key,
            parsed.pages, json.dumps(parsed.page_offsets), parsed.text, email,
            json.dumps(parsed.anomalies), iso(),
        ),
    )
    audit.record(
        conn, actor=actor, actor_role="worker", action="document_stored",
        entity_type="document", entity_id=document_id,
        after={"sha256": sha, "filename": filename, "pages": parsed.pages, "storage_key": storage_key},
    )

    # Deduplicate by email: the same person applying twice has one application
    # and two documents.
    application_id = None
    duplicate_reason = None
    if email:
        row = conn.execute(
            "SELECT id FROM application WHERE candidate_email = ? AND role_id = ? AND deleted_at IS NULL"
            " ORDER BY created_at LIMIT 1",
            (email, role_id),
        ).fetchone()
        if row:
            application_id = row["id"]
            duplicate_reason = "email"
            conn.execute(
                "INSERT OR IGNORE INTO application_document (application_id, document_id) VALUES (?,?)",
                (application_id, document_id),
            )
            conn.execute(
                "UPDATE application SET primary_document_id = ?, updated_at = ? WHERE id = ?",
                (document_id, iso(), application_id),
            )
            audit.record(
                conn, actor=actor, actor_role="worker", action="document_attached",
                entity_type="application", entity_id=application_id,
                after={"document_id": document_id, "reason": "updated candidate resume"},
            )

    if application_id is None:
        application_id = _open_application(
            conn, role_id=role_id, rubric=rubric, document_id=document_id, email=email, actor=actor
        )

    if not parsed.readable:
        detail = parsed.quality.get("detail") or "no text layer"
        conn.execute(
            "INSERT INTO extraction_anomaly (id, application_id, document_id, kind, detail, payload, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), application_id, document_id, "no_text_layer", detail,
             json.dumps({"kind": "no_text_layer", "detail": detail,
                         "pages": parsed.pages, "characters": parsed.quality.get("characters")}), iso()),
        )
        graph.transition(conn, application_id, "needs_ocr", actor=actor, actor_role="worker",
                         reason="no text layer: the file looks like a scan and cannot be read or scored")
        audit.record(
            conn, actor=actor, actor_role="worker", action="document_needs_ocr",
            entity_type="application", entity_id=application_id,
            after={"document_id": document_id, "filename": filename, "detail": detail},
        )

    return IntakeResult(
        application_id=application_id,
        document_id=document_id,
        sha256=sha,
        filename=filename,
        role_id=role_id,
        rubric_version=rubric.version,
        deduplicated=duplicate_reason is not None,
        duplicate_reason=duplicate_reason,
        unparseable=not parsed.readable,
    )


def ingest_folder(
    conn: Any, *, role_id: str, folder: Path, storage_dir: Path, candidate_email: str | None = None
) -> dict:
    folder = Path(folder)
    if not folder.is_dir():
        raise IntakeError(f"not a directory: {folder}")
    results: list[IntakeResult] = []
    skipped: list[dict] = []
    files = sorted(p for p in folder.iterdir() if p.is_file())
    for path in files:
        try:
            results.append(
                ingest(conn, role_id=role_id, filename=path.name, data=path.read_bytes(),
                       storage_dir=storage_dir, candidate_email=candidate_email, actor="intake-folder")
            )
        except IntakeError as exc:
            skipped.append({"filename": path.name, "reason": str(exc)})
    return {"results": results, "skipped": skipped, "scanned": len(files)}
