"""One evidence shape from resume to interview.

Default weighting: 50/50 when the resume already had evidence for a criterion,
100% interview when it had none. The number is still arithmetic; the reviewer
still decides.
"""
from __future__ import annotations

import json
from typing import Any

from ..scoring.rubric import Rubric
from ..scoring.scorer import ScoreResult, persist, score_from_levels


def merged_result(conn: Any, application_id: str, rubric: Rubric) -> tuple[ScoreResult, dict[str, float]]:
    resume_run = conn.execute(
        "SELECT * FROM score_run WHERE application_id = ? AND kind = 'resume'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1", (application_id,)
    ).fetchone()
    if resume_run is None:
        raise ValueError("no resume score run")
    interview_run = conn.execute(
        "SELECT * FROM score_run WHERE application_id = ? AND kind = 'interview'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1", (application_id,)
    ).fetchone()
    if interview_run is None:
        raise ValueError("no interview score run")

    def levels_for(run_id: str) -> dict[str, dict]:
        return {
            row["criterion_id"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM criterion_score WHERE score_run_id = ?", (run_id,)
            ).fetchall()
        }

    resume_levels = levels_for(resume_run["id"])
    interview_levels = levels_for(interview_run["id"])
    combined: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    notes: dict[str, str] = {}
    for criterion in rubric.criteria:
        r = float(resume_levels.get(criterion.id, {}).get("level") or 0)
        i = float(interview_levels.get(criterion.id, {}).get("level") or 0)
        combined[criterion.id] = round(0.5 * r + 0.5 * i, 2) if r >= 1 else i
        ids = json.loads(resume_levels.get(criterion.id, {}).get("evidence_claim_ids") or "[]")
        ids += json.loads(interview_levels.get(criterion.id, {}).get("evidence_claim_ids") or "[]")
        evidence[criterion.id] = ids
        notes[criterion.id] = (
            f"resume {r:g} / interview {i:g}" + (" (50/50)" if r >= 1 else " (interview only)")
        )
    result = score_from_levels(rubric, combined, evidence, notes)
    return result, combined


def persist_merged(conn: Any, *, application_id: str, rubric: Rubric, document: dict, model_id: str) -> str:
    result, _ = merged_result(conn, application_id, rubric)
    return persist(
        conn, application_id=application_id, document=document, rubric=rubric,
        result=result, model_id=model_id, kind="merged", actor="scorer",
    )
