"""Batch intake: many resumes at once, with progress you can watch.

The pipeline is unchanged: each file goes through the same intake, extraction
and scoring as a single upload. The only new thing is that it runs on a worker
thread and reports per-file state, because a browser that has to wait for forty
PDFs with no feedback is a browser the recruiter closes.

Nothing here scores anything itself, and nothing here sends anything.
"""
from __future__ import annotations

import threading
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import service
from .config import Settings
from .db import Database
from .gate import drafts as draft_gate
from .intake import IntakeError, ingest
from .roles import UnknownRole, require_active_rubric
from .timeutil import iso

MAX_FILES = 40
MAX_BYTES = 15 * 1024 * 1024

STATES = ("queued", "reading", "extracting", "scoring", "drafting", "done", "duplicate", "needs_ocr", "flagged", "error")
DONE_STATES = ("done", "duplicate", "needs_ocr", "flagged", "error")


@dataclass
class BatchItem:
    filename: str
    size: int
    state: str = "queued"
    application_id: str | None = None
    score: float | None = None
    blocked_by: list[str] = field(default_factory=list)
    must_have_pass: bool | None = None
    claims: int | None = None
    error: str | None = None
    duplicate: bool = False

    def as_dict(self) -> dict:
        return {
            "filename": self.filename,
            "size": self.size,
            "state": self.state,
            "application_id": self.application_id,
            "score": self.score,
            "blocked_by": self.blocked_by,
            "must_have_pass": self.must_have_pass,
            "claims": self.claims,
            "error": self.error,
            "duplicate": self.duplicate,
        }


@dataclass
class BatchJob:
    id: str
    role_id: str
    role_name: str
    rubric_version: str
    items: list[BatchItem]
    started_at: str
    finished_at: str | None = None
    state: str = "running"
    error: str | None = None

    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def done(self) -> int:
        return sum(1 for item in self.items if item.state in DONE_STATES)

    def as_dict(self) -> dict:
        return {
            "job_id": self.id,
            "role_id": self.role_id,
            "role_name": self.role_name,
            "rubric_version": self.rubric_version,
            "state": self.state,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "total": len(self.items),
            "done": self.done,
            "items": [item.as_dict() for item in self.items],
            "error": self.error,
        }


_JOBS: dict[str, BatchJob] = {}
_LOCK = threading.Lock()


def get_job(job_id: str, database: Database | None = None) -> BatchJob | dict | None:
    with _LOCK:
        job = _JOBS.get(job_id)
    if job is not None or database is None:
        return job
    try:
        import json as _json
        with database.read() as conn:
            row = conn.execute("SELECT payload FROM batch_job WHERE id = ?", (job_id,)).fetchone()
        if row:
            return _json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
    except Exception:
        pass
    return None


def _set(item: BatchItem, state: str, **fields: Any) -> None:
    with _LOCK:
        item.state = state
        for key, value in fields.items():
            setattr(item, key, value)


def _process(database: Database, settings: Settings, model: Any, job: BatchJob,
             payloads: list[tuple[str, bytes]]) -> None:
    for item, (filename, data) in zip(job.items, payloads):
        try:
            _set(item, "reading")
            with database.tx() as conn:
                result = ingest(conn, role_id=job.role_id, filename=filename, data=data,
                                storage_dir=settings.storage_dir, actor="batch-upload")
                application = conn.execute("SELECT * FROM application WHERE id = ?",
                                           (result.application_id,)).fetchone()
                rubric = service.rubric_for(conn, application)
            if getattr(result, "unparseable", False):
                _set(item, "needs_ocr", application_id=result.application_id,
                     error="Looks like a scan: no text layer. Needs OCR before it can be scored.")
                continue
            _set(item, "extracting", application_id=result.application_id,
                 duplicate=bool(result.deduplicated))

            with database.tx() as conn:
                outcome = service.run_extraction(conn, application_id=result.application_id,
                                                 rubric=rubric, model=model, actor="batch-upload")
            if outcome.get("quarantined"):
                _set(item, "flagged", application_id=result.application_id,
                     error="Document flagged: contains instruction-like text.")
                continue
            _set(item, "scoring", claims=len(outcome.get("claims") or []))

            with database.tx() as conn:
                scored = service.run_scoring(conn, application_id=result.application_id,
                                             rubric=rubric, actor="batch-upload")
                card = service.scorecard(conn, result.application_id)
                kind = "interview_invite" if card["must_have_pass"] else "hold"
                # A resume with no address on it still gets scored and still shows
                # in the queue. It just has no draft, because there is nowhere to
                # send one. Failing the whole file for that would hide a real
                # candidate behind an error about email.
                try:
                    draft_gate.create_draft(conn, application_id=result.application_id, kind=kind,
                                            rubric=rubric, recipient=application["candidate_email"],
                                            actor="batch-upload")
                except ValueError as exc:
                    _set(item, item.state, no_draft=str(exc)[:200])
            _set(item, "done", score=scored["score"], blocked_by=scored["blocked_by"],
                 must_have_pass=scored["must_have_pass"])
            if result.deduplicated:
                _set(item, "duplicate", score=scored["score"], blocked_by=scored["blocked_by"],
                     must_have_pass=scored["must_have_pass"])
        except service.InjectionBlocked as exc:
            _set(item, "flagged", application_id=item.application_id, error=str(exc)[:400])
        except (IntakeError, UnknownRole, service.ServiceError) as exc:
            _set(item, "error", error=str(exc)[:400])
        except Exception as exc:  # a bad PDF should not stop the batch
            _set(item, "error", error=f"{type(exc).__name__}: {exc}"[:400])
            traceback.print_exc()
    with _LOCK:
        job.state = "finished"
        job.finished_at = iso()
        # Keep in-memory map bounded by pruning old finished jobs beyond 50 entries
        if len(_JOBS) > 50:
            finished_ids = [jid for jid, j in _JOBS.items() if j.state == "finished" and jid != job.id]
            for jid in finished_ids[:-50]:
                _JOBS.pop(jid, None)
    try:
        import json as _json
        with database.tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO batch_job (id, role_id, role_name, rubric_version, state, payload, started_at, finished_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (job.id, job.role_id, job.role_name, job.rubric_version, job.state,
                 _json.dumps(job.as_dict()), job.started_at, job.finished_at),
            )
    except Exception:
        pass


def start_batch(*, database: Database, settings: Settings, model: Any, role_id: str,
                files: list[tuple[str, bytes]], role_name: str | None = None,
                rubric_version: str | None = None) -> BatchJob:
    if not files:
        raise ValueError("no files")
    if len(files) > MAX_FILES:
        raise ValueError(f"{len(files)} files; the limit for one batch is {MAX_FILES}")
    for filename, data in files:
        if len(data) > MAX_BYTES:
            raise ValueError(f"{filename} is larger than {MAX_BYTES // (1024 * 1024)} MB")
        if not data:
            raise ValueError(f"{filename} is empty")

    with database.read() as conn:
        rubric = require_active_rubric(conn, role_id)

    job = BatchJob(
        id=str(uuid.uuid4()),
        role_id=role_id,
        role_name=role_name or rubric.name,
        rubric_version=rubric_version or rubric.version,
        items=[BatchItem(filename=name, size=len(data)) for name, data in files],
        started_at=iso(),
    )
    with _LOCK:
        _JOBS[job.id] = job

    thread = threading.Thread(
        target=_process, args=(database, settings, model, job, files),
        name=f"batch-{job.id[:8]}", daemon=True,
    )
    thread.start()
    return job


def reset_jobs() -> None:
    """Tests only: drop finished jobs so ids do not leak between cases."""
    with _LOCK:
        _JOBS.clear()
