"""Stage 2: extract, do not judge.

Two passes, both cached: pass 1 pulls candidate claims with quotes, pass 2
classifies how strong each quote is. Then code validates every claim. A claim
that fails any check is stored as dropped with its reason, so the gap is visible
on the scorecard instead of silently missing.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from .. import audit
from ..masking import mask
from ..parsing import page_for_offset
from ..scoring.rubric import Rubric
from ..textmatch import find_span
from ..timeutil import iso
from ..version import EXTRACTOR_VERSION
from . import injection
from .model import ExtractionModel, RawClaim
from .prompts import PROMPT_VERSION


@dataclass
class ExtractionOutcome:
    application_id: str
    document_id: str
    claims: list[dict] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)
    anomalies: list[dict] = field(default_factory=list)
    cached: bool = False
    injection: dict = field(default_factory=dict)


def _cache_key(document: dict, rubric: Rubric, model: ExtractionModel, pass_name: str) -> str:
    material = "|".join([
        document["sha256"], EXTRACTOR_VERSION, PROMPT_VERSION, model.model_id,
        model.prompt_version, rubric.version, pass_name,
        ",".join(c.id for c in rubric.criteria),
    ])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _cache_get(conn: Any, key: str) -> dict | None:
    row = conn.execute("SELECT payload FROM extraction_cache WHERE key = ?", (key,)).fetchone()
    return json.loads(row["payload"]) if row else None


def _cache_put(conn: Any, key: str, payload: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO extraction_cache (key, payload, created_at) VALUES (?,?,?)",
        (key, json.dumps(payload, sort_keys=True), iso()),
    )


def _document_anomalies(document: dict) -> list[dict]:
    try:
        return json.loads(document["anomalies"] or "[]")
    except json.JSONDecodeError:
        return []


def extract_application(
    conn: Any,
    *,
    application_id: str,
    rubric: Rubric,
    model: ExtractionModel,
    document_id: str | None = None,
    actor: str = "worker",
) -> ExtractionOutcome:
    application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        raise ValueError(f"no such application: {application_id}")
    if document_id is None:
        document_id = application["primary_document_id"]
    document = conn.execute("SELECT * FROM document WHERE id = ?", (document_id,)).fetchone()
    if document is None:
        raise ValueError(f"no such document: {document_id}")
    document = dict(document)

    anomalies: list[dict] = _document_anomalies(document)
    page_offsets = json.loads(document["page_offsets"] or "[]")
    verdict = injection.assess(document["text"], page_offsets)
    anomalies.extend(verdict["findings"])
    masked = mask(document["text"])
    if masked.counts:
        anomalies.append({"kind": "masked_before_extraction", "counts": masked.counts})

    cached_any = True
    key1 = _cache_key(document, rubric, model, "pass1")
    payload = _cache_get(conn, key1)
    if payload is None:
        cached_any = False
        response = model.extract(masked.text, rubric.criteria)
        payload = {
            "claims": [
                {
                    "criterion_id": c.criterion_id,
                    "statement": c.statement,
                    "quote": c.quote,
                    "page": c.page,
                    "strength": c.strength,
                    "rejected_reason": c.rejected_reason,
                }
                for c in response.claims
            ],
            "anomalies": response.anomalies,
        }
        _cache_put(conn, key1, payload)
    anomalies.extend(payload.get("anomalies", []))

    raw_claims = [
        RawClaim(
            criterion_id=item.get("criterion_id", ""),
            statement=item.get("statement", ""),
            quote=item.get("quote", ""),
            page=item.get("page"),
            strength=item.get("strength"),
            rejected_reason=item.get("rejected_reason"),
        )
        for item in payload.get("claims", [])
    ]

    key2 = _cache_key(document, rubric, model, "pass2")
    cached_strengths = _cache_get(conn, key2)
    if cached_strengths is None:
        cached_any = False
        strengths = model.classify(masked.text, raw_claims, rubric.criteria)
        _cache_put(conn, key2, {"strengths": strengths})
    else:
        strengths = cached_strengths.get("strengths", [])

    conn.execute("UPDATE document SET extractor_model = ? WHERE id = ?", (model.model_id, document_id))
    outcome = ExtractionOutcome(application_id=application_id, document_id=document_id, anomalies=anomalies,
                                cached=cached_any, injection=verdict)
    for anomaly in anomalies:
        conn.execute(
            "INSERT INTO extraction_anomaly (id, application_id, document_id, kind, detail, payload, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                str(uuid.uuid4()), application_id, document_id, str(anomaly.get("kind", "anomaly")),
                str(anomaly.get("detail") or anomaly.get("pattern") or "")[:500],
                json.dumps(anomaly, default=str)[:2000], iso(),
            ),
        )
    seen: set[tuple[str, int, int]] = set()

    def store(raw: RawClaim, *, dropped: bool, reason: str | None = None, span: tuple[int, int, str] | None = None,
              strength: str | None = None) -> None:
        claim_id = str(uuid.uuid4())
        page = page_for_offset(json.loads(document["page_offsets"]), span[0]) if span else 1
        conn.execute(
            "INSERT INTO claim (id, application_id, document_id, source, criterion_id, statement, quote, page,"
            " span_start, span_end, strength, extractor_version, dropped, drop_reason, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                claim_id, application_id, document_id,
                "transcript" if document["kind"] == "transcript" else "resume",
                raw.criterion_id or "UNKNOWN", raw.statement or "(no statement)",
                span[2] if span else raw.quote[:2000], page,
                span[0] if span else None, span[1] if span else None,
                strength or raw.strength or "implied",
                EXTRACTOR_VERSION, 1 if dropped else 0, reason, iso(),
            ),
        )
        record = {
            "id": claim_id,
            "criterion_id": raw.criterion_id,
            "statement": raw.statement,
            "quote": span[2] if span else raw.quote[:2000],
            "page": page,
            "span": [span[0], span[1]] if span else None,
            "strength": strength or raw.strength,
        }
        if dropped:
            outcome.dropped.append({"criterion_id": raw.criterion_id, "quote": raw.quote[:400], "reason": reason or "dropped"})
        else:
            outcome.claims.append(record)

    for index, raw in enumerate(raw_claims):
        if raw.rejected_reason:
            store(raw, dropped=True, reason=raw.rejected_reason)
            continue
        if not raw.criterion_id or rubric.criterion(raw.criterion_id) is None:
            store(raw, dropped=True, reason=f"unknown_criterion: {raw.criterion_id!r} is not in rubric {rubric.version}")
            continue
        if not raw.quote or not raw.quote.strip():
            store(raw, dropped=True, reason="empty_quote")
            continue
        strength = strengths[index] if index < len(strengths) else raw.strength
        if strength not in ("explicit", "implied", "listed"):
            store(raw, dropped=True, reason=f"invalid_strength: {strength!r}")
            continue
        unmasked = masked.unmask(raw.quote)
        span = find_span(document["text"], unmasked)
        if span is None:
            store(raw, dropped=True, reason="quote_not_found: the quote is not a verbatim substring of the document")
            continue
        if (raw.criterion_id, span[0], span[1]) in seen:
            store(raw, dropped=True, reason="duplicate_claim: same criterion and span already claimed")
            continue
        seen.add((raw.criterion_id, span[0], span[1]))
        store(raw, dropped=False, span=span, strength=strength)

    audit.record(
        conn, actor=actor, actor_role="worker", action="extraction_completed",
        entity_type="application", entity_id=application_id,
        after={
            "document_id": document_id, "claims": len(outcome.claims), "dropped": len(outcome.dropped),
            "anomalies": len(outcome.anomalies), "extractor_version": EXTRACTOR_VERSION,
            "injection_findings": len(verdict["findings"]), "injection_refused": verdict["refuse"],
            "model_id": model.model_id, "prompt_version": model.prompt_version, "cached": cached_any,
        },
    )
    return outcome
