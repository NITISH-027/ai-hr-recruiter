"""Transcript storage and scoring on the same rubric as the resume.

The transcript is stored as a document row of kind 'transcript', so the same
quote-or-drop validation, the same database trigger and the same scorer apply
without a second code path.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from .. import audit
from ..parsing import normalize
from ..timeutil import iso

SPEAKER_LABELS = {"agent": "Interviewer", "assistant": "Interviewer", "candidate": "Candidate", "user": "Candidate"}


def store_transcript(
    conn: Any, *, application_id: str, interview_id: str, lines: list[dict], role_id: str
) -> str:
    existing = conn.execute(
        "SELECT transcript_document_id FROM interview WHERE id = ?", (interview_id,)
    ).fetchone()
    if existing and existing["transcript_document_id"]:
        return existing["transcript_document_id"]

    # Only the candidate's turns become evidence. Interviewer speech is never
    # evidence about the candidate, and a question that quotes the resume must not
    # score as if the candidate had said it again.
    rendered: list[str] = []
    for line in lines:
        speaker = SPEAKER_LABELS.get(str(line.get("role", "")).lower(), "Candidate")
        if speaker == "Candidate" and str(line.get("content", "")).strip():
            rendered.append(f"Candidate: {str(line.get('content', '')).strip()}")
    raw = "\n".join(rendered)
    text, anomalies = normalize(raw)
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    document_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO document (id, sha256, role_id, kind, filename, mime, storage_key, pages, page_offsets,"
        " text, candidate_email, anomalies, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (document_id, sha, role_id, "transcript", f"transcript-{interview_id}-candidate.txt", "text/plain",
         f"transcript-{sha}.txt", 1, json.dumps([0]), text, None, json.dumps(anomalies), iso()),
    )
    conn.execute(
        "UPDATE interview SET transcript_document_id = ?, updated_at = ? WHERE id = ?",
        (document_id, iso(), interview_id),
    )
    for line in lines:
        speaker = "agent" if str(line.get("role", "")).lower() in ("agent", "assistant") else "candidate"
        conn.execute(
            "INSERT INTO transcript_segment (id, interview_id, speaker, text, start_ms, end_ms)"
            " VALUES (?,?,?,?,?,?)",
            (str(uuid.uuid4()), interview_id, speaker, str(line.get("content", "")),
             int(line.get("start_ms") or 0), int(line.get("end_ms") or 0)),
        )
    audit.record(
        conn, actor="retell-webhook", actor_role="provider", action="transcript_stored",
        entity_type="interview", entity_id=interview_id,
        after={"document_id": document_id, "segments": len(lines), "sha256": sha},
    )
    return document_id
