"""Questions come from gaps, not from a generic script (doc §8).

For each criterion at level 0 or 1 the system writes one question, up to five,
each carrying its criterion id and either the claim that triggered it or the fact
that no claim was found.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from ..scoring.rubric import Rubric
from ..timeutil import iso

MAX_QUESTIONS = 5


def gap_criteria(conn: Any, application_id: str, rubric: Rubric) -> list[dict]:
    run = conn.execute(
        "SELECT * FROM score_run WHERE application_id = ? AND kind = 'resume'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (application_id,),
    ).fetchone()
    if run is None:
        raise ValueError("no score run: score the application before booking an interview")
    rows = conn.execute(
        "SELECT * FROM criterion_score WHERE score_run_id = ?", (run["id"],)
    ).fetchall()
    by_id = {row["criterion_id"]: dict(row) for row in rows}
    gaps = []
    for criterion in rubric.criteria:
        score = by_id.get(criterion.id, {})
        level = score.get("level", 0)
        if level is None or level < 2:
            gaps.append({"criterion": criterion, "level": level or 0, "score": score})
    gaps.sort(key=lambda g: (-g["criterion"].weight, g["criterion"].id))
    return gaps[:MAX_QUESTIONS]


def build_questions(conn: Any, application_id: str, rubric: Rubric) -> list[dict]:
    questions = []
    for gap in gap_criteria(conn, application_id, rubric):
        criterion = gap["criterion"]
        evidence_ids = json.loads(gap["score"].get("evidence_claim_ids") or "[]")
        claim = None
        if evidence_ids:
            claim = conn.execute("SELECT * FROM claim WHERE id = ?", (evidence_ids[0],)).fetchone()
        text = criterion.question
        if claim:
            text = f'You wrote: "{claim["quote"][:180]}". ' + text
        else:
            text = "Your application did not cover this. " + text
        questions.append({
            "criterion_id": criterion.id,
            "text": text,
            "trigger_claim_id": claim["id"] if claim else None,
            "no_claim": claim is None,
        })
    return questions


def persist_questions(conn: Any, interview_id: str, questions: list[dict]) -> None:
    for question in questions:
        conn.execute(
            "INSERT INTO interview_question (id, interview_id, criterion_id, text, trigger_claim_id, no_claim)"
            " VALUES (?,?,?,?,?,?)",
            (str(uuid.uuid4()), interview_id, question["criterion_id"], question["text"],
             question["trigger_claim_id"], 1 if question["no_claim"] else 0),
        )
