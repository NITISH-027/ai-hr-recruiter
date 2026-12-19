"""Asking a model for criteria, and refusing anything that is not a criterion.

The model proposes; code decides. Every field is coerced and checked here, and
the result is put through the same rubric validation the scorer uses. If the
model returns something malformed, the caller falls back to the deterministic
parser rather than shipping a rubric nobody can score against.
"""
from __future__ import annotations

import json
import re

import httpx

from .parser import JdFacts

SYSTEM = """You are a hiring analyst. You turn a job description into a screening
rubric a recruiter will review before any candidate is scored.

Rules:
- Every criterion must come from this job description. Do not add requirements
  the description does not state or clearly imply.
- Six to nine criteria. Weights are integers that sum to exactly 100.
- One to three must-haves: the requirements the description says are required.
- Each criterion gets 6 to 12 signals: lowercase words or short phrases that
  would appear in a candidate's own resume when they have this. Include common
  synonyms, not the criterion's label repeated.
- look_for: 2 or 3 of those signals, the ones a recruiter would scan for.
- ladder: exactly four lines, keyed 0 to 3. 0 no evidence, 1 named only,
  2 explicit work described, 3 explicit work with scale, duration or ownership.
- question: one interview question that would settle this criterion.
- Do not write a candidate-facing description, a salary, or a company claim.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "label": {"type": "string"},
                    "weight": {"type": "integer"},
                    "must_have": {"type": "boolean"},
                    "look_for": {"type": "array", "items": {"type": "string"}},
                    "signals": {"type": "array", "items": {"type": "string"}},
                    "ladder": {
                        "type": "object",
                        "properties": {"0": {"type": "string"}, "1": {"type": "string"},
                                       "2": {"type": "string"}, "3": {"type": "string"}},
                        "required": ["0", "1", "2", "3"],
                    },
                    "rule": {
                        "type": "object",
                        "properties": {"kind": {"type": "string", "enum": ["evidence", "metric", "document_metric"]},
                                       "level3_min_months": {"type": "integer"}},
                        "required": ["kind"],
                    },
                    "question": {"type": "string"},
                },
                "required": ["label", "weight", "must_have", "signals", "ladder", "rule", "question"],
            },
        }
    },
    "required": ["criteria"],
}

VERBS = ["led", "owned", "built", "designed", "shipped", "scaled", "migrated",
         "architected", "reduced", "improved", "launched", "ran"]
BAD_ID = re.compile(r"[^A-Z0-9]+")


class RubricModelError(RuntimeError):
    pass


def _clean_list(values, limit: int) -> list[str]:
    out: list[str] = []
    for value in values or []:
        text = str(value).strip().lower()
        if text and text not in out:
            out.append(text)
    return out[:limit]


def sanitise_criteria(raw: list, facts: JdFacts) -> list[dict]:
    """Coerce a model payload into rubric criteria, or raise."""
    from .rubric_builder import normalise_weights

    rows: list[dict] = []
    used: set[str] = set()
    for index, item in enumerate(raw or []):
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()[:80]
        signals = _clean_list(item.get("signals"), 12)
        if not label or len(signals) < 2:
            continue
        cid = BAD_ID.sub("-", str(item.get("id") or label).upper()).strip("-") or f"C{index + 1}"
        base, n = cid, 1
        while cid in used:
            n += 1
            cid = f"{base}-{n}"
        used.add(cid)
        ladder = item.get("ladder") or {}
        ladder_out = {}
        for level in range(4):
            value = ladder.get(str(level), ladder.get(level))
            ladder_out[level] = str(value).strip() if value else ["no evidence", "named only",
                                                                  "work described",
                                                                  "work described with its outcome"][level]
        rule = item.get("rule") or {"kind": "evidence"}
        kind = rule.get("kind") if isinstance(rule, dict) else "evidence"
        if kind not in ("evidence", "metric", "document_metric"):
            kind = "evidence"
        clean_rule: dict = {"kind": kind}
        if kind == "evidence":
            months = rule.get("level3_min_months") if isinstance(rule, dict) else None
            if isinstance(months, int) and months > 0:
                clean_rule["level3_min_months"] = months
            else:
                clean_rule["level3_keywords"] = list(VERBS)
        elif kind == "metric":
            clean_rule["level3_min_metric_claims"] = 2
        else:
            clean_rule["level3_min_metric_claims"] = 2
            clean_rule["level2_min_metric_claims"] = 1
        try:
            weight = int(item.get("weight") or 0)
        except (TypeError, ValueError):
            weight = 0
        rows.append({
            "id": cid,
            "label": label,
            "weight": max(4, weight),
            "must_have": bool(item.get("must_have")),
            "ladder": ladder_out,
            "look_for": _clean_list(item.get("look_for"), 3) or signals[:3],
            "signals": signals,
            "rule": clean_rule,
            "question": str(item.get("question") or "").strip()
            or f"Tell me about a piece of work that shows {label.lower()}. What was your part in it?",
            "source": "jd (model)",
        })

    if len(rows) < 4:
        raise RubricModelError(f"model returned {len(rows)} usable criteria; need at least 4")
    if len(rows) > 9:
        rows = rows[:9]
    if not any(row["must_have"] for row in rows):
        top = max(rows, key=lambda row: row["weight"])
        top["must_have"] = True
    weights = normalise_weights([row["weight"] for row in rows])
    for row, weight in zip(rows, weights):
        row["weight"] = weight
    return rows


class GeminiRubricModel:
    """Gemini over the public REST API. Temperature 0, JSON schema enforced."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash", timeout: float = 60.0):
        if not api_key:
            raise ValueError("GeminiRubricModel needs an API key")
        self._api_key = api_key
        self.model_id = model
        self._timeout = timeout

    def propose(self, jd_text: str, facts: JdFacts) -> list[dict]:
        prompt = (
            f"Job description:\n\n{jd_text[:12000]}\n\n"
            f"What the parser already found (use it, do not contradict it):\n"
            f"- title: {facts.title}\n- seniority: {facts.seniority}\n"
            f"- years: {facts.years}\n- location: {facts.location}\n"
            f"- required skills: {[s.label for s in facts.required]}\n"
            f"- optional skills: {[s.label for s in facts.optional]}\n"
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_id}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                 "responseSchema": SCHEMA},
        }
        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(url, params={"key": self._api_key}, json=body)
            response.raise_for_status()
            data = response.json()
        text = "".join(part.get("text", "")
                       for candidate in data.get("candidates", [])
                       for part in candidate.get("content", {}).get("parts", []))
        if not text.strip():
            raise RubricModelError("Gemini returned no text")
        payload = json.loads(text)
        return sanitise_criteria(payload.get("criteria"), facts)
