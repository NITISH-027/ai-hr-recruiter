"""Deterministic scoring.

score = 100 * sum(w_i * level_i / 3) / sum(w_i)

No model, no randomness, no clock. The same extraction and rubric always produce
the same number; `tests/test_scoring.py` runs it twice and asserts that.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from ..timeutil import iso
from ..version import EXTRACTOR_VERSION, PROMPT_VERSION, SCORER_VERSION
from .levels import evaluate
from .rubric import Rubric


@dataclass
class CriterionResult:
    criterion_id: str
    level: float
    weight: int
    evidence_claim_ids: list[str] = field(default_factory=list)
    no_evidence: bool = False
    missing_evidence: str | None = None
    extraction_may_have_missed: bool = False
    note: str | None = None
    code: str | None = None


@dataclass
class ScoreResult:
    score: float
    must_have_pass: bool
    blocked_by: list[str]
    criteria: list[CriterionResult]


def _quantize(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def compute(rubric: Rubric, claims: list[dict], document_text: str) -> ScoreResult:
    """Pure function. Claims are dicts with id, criterion_id, quote, strength, dropped, span_start."""
    by_criterion: dict[str, list[dict]] = {}
    for claim in claims:
        by_criterion.setdefault(claim["criterion_id"], []).append(claim)

    results: list[CriterionResult] = []
    weighted = Decimal(0)
    total_weight = Decimal(0)
    blocked: list[str] = []

    for criterion in rubric.criteria:
        outcome = evaluate(criterion, by_criterion.get(criterion.id, []), document_text, claims)
        results.append(
            CriterionResult(
                criterion_id=criterion.id,
                level=outcome.level,
                weight=criterion.weight,
                evidence_claim_ids=[c["id"] for c in outcome.evidence],
                no_evidence=outcome.level == 0,
                missing_evidence=outcome.missing_evidence,
                extraction_may_have_missed=outcome.extraction_may_have_missed,
                note=outcome.note,
                code=outcome.code,
            )
        )
        weighted += Decimal(criterion.weight) * Decimal(str(outcome.level))
        total_weight += Decimal(criterion.weight)
        if criterion.must_have and outcome.level < 2:
            blocked.append(criterion.id)

    if total_weight == 0:
        raise ValueError("rubric has zero total weight")
    score = _quantize(Decimal(100) * weighted / (Decimal(3) * total_weight))
    return ScoreResult(score=score, must_have_pass=not blocked, blocked_by=blocked, criteria=results)


def score_from_levels(rubric: Rubric, levels: dict[str, float], evidence: dict[str, list[str]] | None = None,
                      notes: dict[str, str] | None = None) -> ScoreResult:
    """The arithmetic, given levels that were produced elsewhere (used by the
    resume+interview merge). Same formula, same rounding, same must-have rule."""
    evidence = evidence or {}
    notes = notes or {}
    results: list[CriterionResult] = []
    weighted = Decimal(0)
    total_weight = Decimal(0)
    blocked: list[str] = []
    for criterion in rubric.criteria:
        level = float(levels.get(criterion.id, 0))
        ids = evidence.get(criterion.id, [])
        results.append(
            CriterionResult(
                criterion_id=criterion.id, level=level, weight=criterion.weight,
                evidence_claim_ids=ids, no_evidence=level == 0,
                note=notes.get(criterion.id),
            )
        )
        weighted += Decimal(criterion.weight) * Decimal(str(level))
        total_weight += Decimal(criterion.weight)
        if criterion.must_have and level < 2:
            blocked.append(criterion.id)
    score = _quantize(Decimal(100) * weighted / (Decimal(3) * total_weight))
    return ScoreResult(score=score, must_have_pass=not blocked, blocked_by=blocked, criteria=results)


def persist(
    conn: Any,
    *,
    application_id: str,
    document: dict,
    rubric: Rubric,
    result: ScoreResult,
    model_id: str,
    kind: str = "resume",
    actor: str = "worker",
) -> str:
    run_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO score_run (id, application_id, document_id, kind, document_sha256, rubric_version,"
        " scorer_version, extractor_version, model_id, prompt_version, score, must_have_pass, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            run_id,
            application_id,
            document["id"],
            kind,
            document["sha256"],
            rubric.version,
            SCORER_VERSION,
            EXTRACTOR_VERSION,
            model_id,
            PROMPT_VERSION,
            result.score,
            1 if result.must_have_pass else 0,
            iso(),
        ),
    )
    for criterion in result.criteria:
        conn.execute(
            "INSERT INTO criterion_score (score_run_id, criterion_id, level, weight, evidence_claim_ids,"
            " no_evidence, missing_evidence, extraction_may_have_missed, note, reason_code)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                criterion.criterion_id,
                criterion.level,
                criterion.weight,
                json.dumps(criterion.evidence_claim_ids),
                1 if criterion.no_evidence else 0,
                criterion.missing_evidence,
                1 if criterion.extraction_may_have_missed else 0,
                criterion.note,
                criterion.code,
            ),
        )
    return run_id
