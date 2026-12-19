"""Application-level operations shared by the API and the demo script."""
from __future__ import annotations

import json
from typing import Any

from . import audit
from .extraction import injection
from .extraction.extractor import extract_application
from .extraction.model import ExtractionModel
from .pipeline import graph
from .scoring.rubric import Rubric, load_all
from .scoring.scorecard import build as build_scorecard
from .scoring.scorer import compute, persist
from .timeutil import iso


class ServiceError(ValueError):
    pass


class InjectionBlocked(ServiceError):
    """The document instructs the reader, so there is no score to give.

    Not a warning and not a low score: the pipeline stops before arithmetic. The
    application sits in quarantine until a named reviewer dismisses the flag with
    a reason, and then it is extracted and scored like any other.
    """

    def __init__(self, message: str, verdict: dict | None = None):
        super().__init__(message)
        self.verdict = verdict or {}


def stored_injection(conn: Any, application_id: str) -> dict:
    """The injection verdict as it was recorded on this application's document."""
    rows = conn.execute(
        "SELECT payload FROM extraction_anomaly WHERE application_id = ? AND kind = 'prompt_injection_pattern'"
        " ORDER BY created_at",
        (application_id,),
    ).fetchall()
    findings: list[dict] = []
    for row in rows:
        try:
            findings.append(json.loads(row["payload"] or "{}"))
        except json.JSONDecodeError:
            continue
    verdict = injection.from_anomalies(findings)
    if verdict["findings"]:
        pages = sorted({item.get("page", 1) for item in verdict["findings"]})
        verdict["summary"] = (
            f"{len(verdict['findings'])} line{'s' if len(verdict['findings']) != 1 else ''} in this "
            f"document instruct the reader rather than describe the candidate "
            f"(page{'s' if len(pages) != 1 else ''} {', '.join(str(p) for p in pages)})."
        )
    return verdict


def injection_dismissed(conn: Any, application_id: str) -> bool:
    """True when a named reviewer has released this application's flag."""
    row = conn.execute(
        "SELECT id FROM injection_review WHERE application_id = ? LIMIT 1", (application_id,)
    ).fetchone()
    return row is not None


_RUBRIC_CACHE: dict[tuple[str, str], Rubric] = {}


def rubric_for(conn: Any, application: Any) -> Rubric:
    """The rubric this application was scored against.

    Cached by (role, version): a queue of a thousand candidates asks for the same
    rubric a thousand times, and reading YAML a thousand times is what turns a
    list page into a twenty-second wait.
    """
    key = (application["role_id"], application["rubric_version"])
    cached = _RUBRIC_CACHE.get(key)
    if cached is not None:
        return cached
    for rubric in load_all():
        if rubric.role == application["role_id"] and rubric.version == application["rubric_version"]:
            _RUBRIC_CACHE[key] = rubric
            return rubric
    raise ServiceError(f"rubric {application['role_id']}@{application['rubric_version']} is not on disk")


def clear_rubric_cache() -> None:
    _RUBRIC_CACHE.clear()


def run_extraction(conn: Any, *, application_id: str, rubric: Rubric, model: ExtractionModel,
                   document_id: str | None = None, actor: str = "worker",
                   for_transcript: bool = False) -> dict:
    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ServiceError(f"no such application: {application_id}")
    if not for_transcript and application["state"] in ("closed", "approved", "sent", "interviewing"):
        raise ServiceError(f"application is {application['state']}; extraction is closed")
    if for_transcript:
        outcome = extract_application(conn, application_id=application_id, rubric=rubric, model=model,
                                      document_id=document_id, actor=actor)
        return {
            "application_id": outcome.application_id, "document_id": outcome.document_id,
            "claims": outcome.claims, "dropped": outcome.dropped,
            "anomalies": outcome.anomalies, "cached": outcome.cached,
        }
    if application["state"] == "intake":
        graph.transition(conn, application_id, "extracting", actor=actor, actor_role="worker")
    outcome = extract_application(
        conn, application_id=application_id, rubric=rubric, model=model,
        document_id=document_id, actor=actor,
    )
    if outcome.injection.get("refuse") and not injection_dismissed(conn, application_id):
        if application["state"] in ("intake", "extracting", "scoring"):
            graph.transition(
                conn, application_id, "quarantined", actor=actor, actor_role="worker",
                reason="the document instructs the reader; the score is refused until a person reviews it",
            )
        return {
            "application_id": outcome.application_id,
            "document_id": outcome.document_id,
            "claims": outcome.claims,
            "dropped": outcome.dropped,
            "anomalies": outcome.anomalies,
            "cached": outcome.cached,
            "quarantined": True,
            "injection": injection.public(outcome.injection),
        }
    if application["state"] in ("intake", "extracting"):
        graph.transition(conn, application_id, "scoring", actor=actor, actor_role="worker")
    return {
        "application_id": outcome.application_id,
        "document_id": outcome.document_id,
        "claims": outcome.claims,
        "dropped": outcome.dropped,
        "anomalies": outcome.anomalies,
        "cached": outcome.cached,
        "quarantined": False,
        "injection": injection.public(outcome.injection),
    }


def run_scoring(conn: Any, *, application_id: str, rubric: Rubric, actor: str = "worker") -> dict:
    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ServiceError(f"no such application: {application_id}")
    if application["state"] == "needs_ocr":
        raise ServiceError(
            "this file has no text layer: there is nothing to score until it is read with OCR"
        )
    verdict = stored_injection(conn, application_id)
    if verdict["refuse"] and not injection_dismissed(conn, application_id):
        if application["state"] in ("intake", "extracting", "scoring"):
            graph.transition(
                conn, application_id, "quarantined", actor=actor, actor_role="worker",
                reason="the document instructs the reader; the score is refused until a person reviews it",
            )
        raise InjectionBlocked(
            "score refused: this document instructs the reader instead of describing the candidate. "
            "Review the flag and dismiss it with a reason before anything is scored.",
            injection.public(verdict),
        )
    document = conn.execute(
        "SELECT * FROM document WHERE id = ?", (application["primary_document_id"],)
    ).fetchone()
    claims = [dict(r) for r in conn.execute(
        "SELECT * FROM claim WHERE application_id = ? AND dropped = 0 AND source = 'resume'",
        (application_id,),
    ).fetchall()]
    if not claims:
        # A document can be read and still yield nothing quotable: every line is
        # a heading, a list of tools, or prose that names none of the criteria.
        # That is a real result (no evidence anywhere), not a missing step. The
        # guard below catches the case this one was meant to catch: extraction
        # never ran at all.
        if not document["extractor_model"]:
            raise ServiceError("no claims: run extraction first")
    result = compute(rubric, claims, document["text"])
    model_id = document["extractor_model"] or "unknown"
    run_id = persist(
        conn, application_id=application_id, document=dict(document), rubric=rubric,
        result=result, model_id=model_id, kind="resume", actor=actor,
    )
    if application["state"] == "scoring":
        graph.transition(conn, application_id, "awaiting_review", actor=actor, actor_role="worker")
    return {
        "score_run_id": run_id,
        "application_id": application_id,
        "score": result.score,
        "must_have_pass": result.must_have_pass,
        "rubric_version": rubric.version,
        "blocked_by": result.blocked_by,
    }


def scorecard(conn: Any, application_id: str) -> dict:
    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ServiceError(f"no such application: {application_id}")
    rubric = rubric_for(conn, application)
    try:
        return build_scorecard(conn, application_id, rubric)
    except ValueError as exc:
        raise ServiceError(str(exc)) from exc


def dismiss_injection(conn: Any, *, application_id: str, reviewer: str, reason: str,
                      actor: str = "reviewer") -> dict:
    """Release a quarantined application, on the record.

    The reason is required and must say something. The findings stay attached to
    the application: a dismissal clears the block, not the history.
    """
    import uuid as _uuid

    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ServiceError(f"no such application: {application_id}")
    if application["state"] != "quarantined":
        raise ServiceError(f"application is {application['state']}, not quarantined")
    reason = (reason or "").strip()
    if len(reason) < 10:
        raise ServiceError("a dismissal needs a reason: say why this text is not an instruction")
    if application["state"] == "needs_ocr":
        raise ServiceError(
            "this file has no text layer: there is nothing to score until it is read with OCR"
        )
    verdict = stored_injection(conn, application_id)
    review_id = str(_uuid.uuid4())
    conn.execute(
        "INSERT INTO injection_review (id, application_id, reviewer, reason, findings, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (review_id, application_id, reviewer, reason, json.dumps(verdict["findings"])[:4000], iso()),
    )
    graph.transition(conn, application_id, "extracting", actor=actor, actor_role="reviewer",
                     reason=f"injection flag dismissed: {reason[:120]}")
    audit.record(
        conn, actor=actor, actor_role="reviewer", action="injection_flag_dismissed",
        entity_type="application", entity_id=application_id,
        after={"review_id": review_id, "reason": reason, "findings": len(verdict["findings"])},
    )
    return {"review_id": review_id, "application_id": application_id, "state": "extracting",
            "reviewer": reviewer, "reason": reason, "findings": len(verdict["findings"])}


def claims_for(conn: Any, application_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM claim WHERE application_id = ? AND dropped = 0 ORDER BY span_start", (application_id,)
    ).fetchall()]
