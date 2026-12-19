"""The scorecard: one screen where every line is a quote or an arithmetic result."""
from __future__ import annotations

import json
from typing import Any

from .. import experience
from ..extraction import injection, stuffing
from ..version import SCORER_VERSION
from .rubric import Rubric


def _latest_run(conn: Any, application_id: str, kind: str = "resume") -> dict | None:
    row = conn.execute(
        "SELECT * FROM score_run WHERE application_id = ? AND kind = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (application_id, kind),
    ).fetchone()
    return dict(row) if row else None


def build(conn: Any, application_id: str, rubric: Rubric) -> dict:
    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ValueError(f"no such application: {application_id}")
    application = dict(application)
    document = conn.execute("SELECT * FROM document WHERE id = ?",
                            (application["primary_document_id"],)).fetchone()
    document = dict(document) if document else {"text": "", "page_offsets": "[]", "anomalies": "[]"}
    try:
        page_offsets = json.loads(document.get("page_offsets") or "[]")
    except json.JSONDecodeError:
        page_offsets = []
    run = _latest_run(conn, application_id, "resume")
    if run is None:
        raise ValueError("application has no score run yet")
    interview_run = _latest_run(conn, application_id, "interview")

    scores = {
        row["criterion_id"]: dict(row)
        for row in conn.execute("SELECT * FROM criterion_score WHERE score_run_id = ?", (run["id"],)).fetchall()
    }
    interview_scores = {}
    if interview_run:
        interview_scores = {
            row["criterion_id"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM criterion_score WHERE score_run_id = ?", (interview_run["id"],)
            ).fetchall()
        }

    claims = [dict(r) for r in conn.execute(
        "SELECT * FROM claim WHERE application_id = ? AND dropped = 0 ORDER BY span_start", (application_id,)
    ).fetchall()]
    claims_by_id = {c["id"]: c for c in claims}

    walls = stuffing.walls(document["text"], rubric.criteria, page_offsets) if document["text"] else []
    stuffing_summary = (stuffing.summary(document["text"], rubric.criteria, page_offsets)
                        if document["text"] else {"walls": [], "count": 0, "terms": [], "note": None})
    gap_facts = experience.facts(document["text"]) if document["text"] else {
        "has_gap": False, "gaps": [], "periods": 0,
        "note": "No dated roles were read from this document, so there are no gaps to show.",
    }
    injection_verdict = injection.from_anomalies(
        [json.loads(r["payload"] or "{}") for r in conn.execute(
            "SELECT payload FROM extraction_anomaly WHERE application_id = ? AND kind = 'prompt_injection_pattern'",
            (application_id,)).fetchall() if r["payload"]]
    )

    rows = []
    blocked_by = []
    for criterion in rubric.criteria:
        score = scores.get(criterion.id, {})
        evidence_ids = json.loads(score.get("evidence_claim_ids") or "[]")
        primary = claims_by_id.get(evidence_ids[0]) if evidence_ids else None
        level = score.get("level", 0)
        code = score.get("reason_code") or {0: "no_evidence", 1: "listed_only", 2: "evidenced"}.get(int(level or 0), "above_bar")
        wall = stuffing.in_wall(walls, primary["quote"] if primary else None)
        row = {
            "criterion_id": criterion.id,
            "label": criterion.label,
            "level": level,
            "level_label": criterion.ladder.get(int(level), "") if criterion.ladder else "",
            "reason_code": code,
            "reason": stuffing.describe(code, primary["strength"] if primary else None, wall),
            "evidence_strength": primary["strength"] if primary else None,
            "listed_only": bool(primary and primary["strength"] == "listed"),
            "stuffed": bool(wall),
            "what_would_raise": (criterion.ladder.get(int(level) + 1) or "") if level < 3 else "",
            "weight": criterion.weight,
            "must_have": criterion.must_have,
            "source_page": primary["page"] if primary else None,
            "quote": primary["quote"] if primary else None,
            "evidence_claim_ids": evidence_ids,
            "no_evidence": bool(score.get("no_evidence")),
            "missing_evidence": score.get("missing_evidence"),
            "extraction_may_have_missed": bool(score.get("extraction_may_have_missed")),
            "note": score.get("note"),
            "interview_quote": None,
        }
        interview = interview_scores.get(criterion.id)
        if interview:
            ids = json.loads(interview.get("evidence_claim_ids") or "[]")
            transcript_claim = claims_by_id.get(ids[0]) if ids else None
            row["interview_quote"] = transcript_claim["quote"] if transcript_claim else None
        if criterion.must_have and (level or 0) < 2:
            blocked_by.append(criterion.id)
        rows.append(row)

    claimed_not_evidenced = []
    seen_quotes: set[str] = set()
    for claim in claims:
        if claim["strength"] not in ("listed", "implied"):
            continue
        if claim["quote"] in seen_quotes:
            continue
        seen_quotes.add(claim["quote"])
        claimed_not_evidenced.append({
            "id": claim["id"], "criterion_id": claim["criterion_id"], "statement": claim["statement"],
            "quote": claim["quote"], "page": claim["page"],
            "span": [claim["span_start"], claim["span_end"]],
            "strength": claim["strength"], "source": claim["source"],
        })
    dropped = [
        {"criterion_id": r["criterion_id"], "quote": r["quote"], "reason": r["drop_reason"]}
        for r in conn.execute(
            "SELECT criterion_id, quote, drop_reason FROM claim WHERE application_id = ? AND dropped = 1"
            " ORDER BY created_at", (application_id,)
        ).fetchall()
    ]
    anomalies = [
        {"kind": r["kind"], "detail": r["detail"]}
        for r in conn.execute(
            "SELECT kind, detail FROM extraction_anomaly WHERE application_id = ? ORDER BY created_at",
            (application_id,),
        ).fetchall()
    ]
    draft = conn.execute(
        "SELECT * FROM draft WHERE application_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (application_id,),
    ).fetchone()
    approval = conn.execute(
        "SELECT * FROM approval WHERE application_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (application_id,),
    ).fetchone()

    return {
        "application_id": application_id,
        "candidate_email": application["candidate_email"],
        "role_id": application["role_id"],
        "rubric_version": run["rubric_version"],
        "state": application["state"],
        "score": run["score"],
        "must_have_pass": bool(run["must_have_pass"]),
        "blocked_by": blocked_by,
        "score_run_id": run["id"],
        "document_sha256": run["document_sha256"],
        "versions": {
            "rubric_version": run["rubric_version"],
            "scorer_version": run["scorer_version"] or SCORER_VERSION,
            "extractor_version": run["extractor_version"],
            "model_id": run["model_id"],
            "prompt_version": run["prompt_version"],
        },
        "criteria": rows,
        "stuffing": stuffing_summary,
        "gap_facts": gap_facts,
        "injection": injection.public(injection_verdict),
        "claimed_not_evidenced": claimed_not_evidenced,
        "dropped_claims": dropped,
        "anomalies": anomalies,
        "draft": dict(draft) if draft else None,
        "approval": dict(approval) if approval else None,
    }
