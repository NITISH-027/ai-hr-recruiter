"""The Almost list: who was one criterion away, and what would have changed it.

A ranked queue answers "who is best". It does not answer the recruiter's own
complaint, which is that the person who would have thrived is somewhere below the
line and nobody looks. This module builds that second list from what the pipeline
already stored:

    the candidate fails exactly one must-have
    every other criterion is evidenced (level 2 or better)
    so one missing piece of evidence is the whole difference

For each one it returns the criterion that held them back, the level they landed
at and why, the arithmetic of what the score becomes if that one criterion is
evidenced, and the question to ask. Nothing here changes a score: `would_score`
is the same formula run with one level lifted, and it is labelled as arithmetic,
not as a prediction.
"""
from __future__ import annotations

from typing import Any, Callable

from .scoring.scorer import score_from_levels


def _evidence_needed(criterion: Any, row: dict) -> str:
    ladder = criterion.ladder or {}
    target = ladder.get(2) or "evidence of the work"
    looked = [term for term in (criterion.look_for or [])][:3]
    sentence = f"One line showing {target}."
    if looked:
        sentence += f" The document would need to name {', '.join(looked)} in the work itself, not in a list."
    if row.get("missing_evidence"):
        sentence += f" What the screen looked for: {row['missing_evidence']}."
    return sentence


def find(conn: Any, applications: list[Any], *, rubric_for: Callable, scorecard: Callable,
         name_of: Callable, limit: int = 12) -> list[dict]:
    rows: list[dict] = []
    for application in applications:
        rubric = rubric_for(conn, application)
        # the cheap test first: one query over the stored levels, no quotes, no text
        run = conn.execute(
            "SELECT id FROM score_run WHERE application_id = ? AND kind = 'resume'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (application["id"],),
        ).fetchone()
        if run is None:
            continue
        levels = {row["criterion_id"]: float(row["level"] or 0) for row in conn.execute(
            "SELECT criterion_id, level FROM criterion_score WHERE score_run_id = ?", (run["id"],)
        ).fetchall()}
        blocked = [cid for cid, level in levels.items()
                   if rubric.criterion(cid) is not None and rubric.criterion(cid).must_have and level < 2]
        if len(blocked) != 1:
            continue
        others = [cid for cid in levels if cid not in blocked]
        if not others or min(levels[cid] for cid in others) < 2:
            continue
        try:
            card = scorecard(conn, application["id"])
        except Exception:
            continue
        criterion = rubric.criterion(blocked[0])
        row = next((item for item in card["criteria"] if item["criterion_id"] == blocked[0]), None)
        if criterion is None or row is None:
            continue
        lifted_levels = dict(levels)
        lifted_levels[blocked[0]] = 2.0
        lifted = score_from_levels(rubric, lifted_levels)
        document = conn.execute("SELECT filename, text FROM document WHERE id = ?",
                                (application["primary_document_id"],)).fetchone()
        rows.append({
            "id": application["id"],
            "name": name_of(document["text"] if document else "", application["candidate_email"]),
            "document": document["filename"] if document else "",
            "role_id": application["role_id"],
            "role_name": rubric.name,
            "score": card["score"],
            "would_score": lifted.score,
            "would_gain": round(lifted.score - card["score"], 1),
            "held_back": {
                "criterion_id": criterion.id,
                "label": criterion.label,
                "weight": criterion.weight,
                "level": row["level"],
                "level_label": row.get("level_label") or (criterion.ladder or {}).get(int(row["level"]), ""),
                "reason": row.get("reason") or row.get("note"),
                "quote": row.get("quote"),
                "page": row.get("source_page"),
            },
            "evidence_needed": _evidence_needed(criterion, row),
            "question": criterion.question,
            "state": application["state"],
        })
    rows.sort(key=lambda item: (-item["score"], item["name"]))
    return rows[:limit]
