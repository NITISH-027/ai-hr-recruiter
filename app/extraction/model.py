"""The model boundary.

One interface, two implementations: Gemini for real use, a deterministic offline
extractor for demos and tests. Nothing outside this file knows which one is
running. The model can only return claims with quotes; it has no field for a
score, a level or a decision, and unknown verdict-shaped fields are rejected.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from ..scoring.rubric import Criterion
from ..textmatch import canon, contains_term
from .prompts import CLASSIFY_SYSTEM, EXTRACT_SYSTEM, PROMPT_VERSION, classify_user_prompt, extract_user_prompt

VERDICT_FIELDS = {
    "score", "level", "rating", "recommendation", "decision", "verdict", "rank",
    "reject", "rejection", "rejection_reason", "shortlist", "selected", "fit",
}
ALLOWED_CLAIM_FIELDS = {"criterion_id", "statement", "quote", "page", "strength"}
STRENGTHS = ("explicit", "implied", "listed")


@dataclass
class RawClaim:
    criterion_id: str
    statement: str
    quote: str
    page: int | None = None
    strength: str | None = None
    rejected_reason: str | None = None


@dataclass
class ExtractionResponse:
    claims: list[RawClaim] = field(default_factory=list)
    anomalies: list[dict] = field(default_factory=list)


class ExtractionModel(Protocol):
    model_id: str
    prompt_version: str

    def extract(self, masked_text: str, criteria: list[Criterion]) -> ExtractionResponse: ...

    def classify(self, masked_text: str, claims: list[RawClaim], criteria: list[Criterion]) -> list[str]: ...


def _reject_verdict_fields(item: dict) -> str | None:
    for key in item:
        if key.lower() in VERDICT_FIELDS:
            return f"model returned a verdict field {key!r}; claims may not carry verdicts"
    return None


def parse_extraction_payload(payload: dict) -> ExtractionResponse:
    """Shared by every model implementation, so the schema rule holds for all."""
    response = ExtractionResponse()
    if not isinstance(payload, dict):
        response.anomalies.append({"kind": "model_output_not_object"})
        return response
    claims = payload.get("claims")
    if not isinstance(claims, list):
        response.anomalies.append({"kind": "model_output_missing_claims"})
        claims = []
    for item in claims:
        if not isinstance(item, dict):
            response.anomalies.append({"kind": "model_claim_not_object"})
            continue
        verdict = _reject_verdict_fields(item)
        if verdict:
            response.anomalies.append({"kind": "model_returned_verdict_field", "detail": verdict})
            response.claims.append(
                RawClaim(
                    criterion_id=str(item.get("criterion_id", "")),
                    statement=str(item.get("statement", ""))[:500],
                    quote=str(item.get("quote", ""))[:2000],
                    rejected_reason=verdict,
                )
            )
            continue
        extra = set(item) - ALLOWED_CLAIM_FIELDS
        if extra:
            response.anomalies.append({"kind": "model_claim_extra_fields", "detail": sorted(extra)})
        page = item.get("page")
        strength = item.get("strength")
        response.claims.append(
            RawClaim(
                criterion_id=str(item.get("criterion_id", "")).strip(),
                statement=str(item.get("statement", "")).strip()[:500],
                quote=str(item.get("quote", "")),
                page=int(page) if isinstance(page, int) or (isinstance(page, str) and page.isdigit()) else None,
                strength=str(strength).strip().lower() if strength else None,
            )
        )
    for anomaly in payload.get("anomalies") or []:
        if isinstance(anomaly, dict):
            response.anomalies.append({"kind": str(anomaly.get("kind", "model_anomaly")), "detail": anomaly.get("detail")})
        elif isinstance(anomaly, str):
            response.anomalies.append({"kind": "model_anomaly", "detail": anomaly[:300]})
    return response


class GeminiExtractionModel:
    """Gemini via the public REST API. Temperature 0, JSON schema enforced."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash", timeout: float = 60.0):
        if not api_key:
            raise ValueError("GeminiExtractionModel needs an API key")
        self._api_key = api_key
        self.model_id = model
        self.prompt_version = PROMPT_VERSION
        self._timeout = timeout

    @property
    def model_id_public(self) -> str:
        return f"google/{self.model_id}"

    def _generate(self, system: str, user: str, schema: dict) -> dict:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_id}:generateContent"
        )
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            },
        }
        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(url, params={"key": self._api_key}, json=body)
            response.raise_for_status()
            data = response.json()
        text = "".join(
            part.get("text", "")
            for candidate in data.get("candidates", [])
            for part in candidate.get("content", {}).get("parts", [])
        )
        if not text.strip():
            raise RuntimeError("Gemini returned no text")
        return json.loads(text)

    EXTRACT_SCHEMA = {
        "type": "object",
        "properties": {
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "criterion_id": {"type": "string"},
                        "statement": {"type": "string"},
                        "quote": {"type": "string"},
                        "page": {"type": "integer"},
                        "strength": {"type": "string", "enum": list(STRENGTHS)},
                    },
                    "required": ["criterion_id", "statement", "quote", "strength"],
                },
            },
            "anomalies": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"kind": {"type": "string"}, "detail": {"type": "string"}},
                    "required": ["kind"],
                },
            },
        },
        "required": ["claims"],
    }

    CLASSIFY_SCHEMA = {
        "type": "object",
        "properties": {
            "strengths": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {"type": "integer"},
                        "strength": {"type": "string", "enum": list(STRENGTHS)},
                    },
                    "required": ["index", "strength"],
                },
            }
        },
        "required": ["strengths"],
    }

    def extract(self, masked_text: str, criteria: list[Criterion]) -> ExtractionResponse:
        payload = self._generate(EXTRACT_SYSTEM, extract_user_prompt(masked_text, criteria), self.EXTRACT_SCHEMA)
        return parse_extraction_payload(payload)

    def classify(self, masked_text: str, claims: list[RawClaim], criteria: list[Criterion]) -> list[str]:
        quotes = [(c.criterion_id, c.quote) for c in claims]
        payload = self._generate(CLASSIFY_SYSTEM, classify_user_prompt(masked_text, quotes), self.CLASSIFY_SCHEMA)
        result = ["explicit"] * len(claims)
        for item in payload.get("strengths", []):
            try:
                index = int(item["index"])
                strength = str(item["strength"]).lower()
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= index < len(result) and strength in STRENGTHS:
                result[index] = strength
        return result


STRONG_VERBS = (
    "owned", "built", "led", "designed", "ran", "shipped", "implemented", "migrated",
    "developed", "created", "managed", "wrote", "reduced", "scaled", "operated",
    "maintained", "introduced", "rebuilt", "automated", "mentored", "drove",
    "deployed", "tested", "documented", "launched", "improved",
)
SKILLS_HEADING_RE = re.compile(r"^\s*(skills|technologies|tech stack|technical skills|tooling)\b", re.IGNORECASE)
SENTENCE_RE = re.compile(r"[^.!?\n]+[.!?]*")


def _matches(sentence: str, signal: str) -> bool:
    """Signal match with a plural fallback, so 'test' finds 'tests'."""
    return contains_term(sentence, signal) or contains_term(sentence, signal + "s")


class StubExtractionModel:
    """Deterministic offline extractor.

    Not a language model. It is a keyword-and-sentence scanner that produces the
    same shape of output, so the pipeline, the validation, the scorer and every
    test can run without a key and without a network. It is labelled as a stub in
    every score run it produces (model_id 'stub-rules-1').
    """

    model_id = "stub-rules-1"
    prompt_version = PROMPT_VERSION + "-stub"

    def extract(self, masked_text: str, criteria: list[Criterion]) -> ExtractionResponse:
        response = ExtractionResponse()
        sentences = self._sentences(masked_text)
        for criterion in criteria:
            scored: list[tuple[int, int, int]] = []
            for start, end, sentence in sentences:
                hits = sum(1 for signal in criterion.signals if _matches(sentence, signal))
                if hits:
                    scored.append((hits, start, end))
            scored.sort(key=lambda item: (-item[0], item[1]))
            for hits, start, end in scored[:3]:
                sentence = masked_text[start:end].strip()
                response.claims.append(
                    RawClaim(
                        criterion_id=criterion.id,
                        statement=f"{criterion.label}: {sentence[:140]}",
                        quote=sentence,
                        page=None,
                    )
                )
        return response

    def classify(self, masked_text: str, claims: list[RawClaim], criteria: list[Criterion]) -> list[str]:
        return [self._strength(masked_text, claim.quote) for claim in claims]

    def _strength(self, text: str, quote: str) -> str:
        lowered = canon(quote)
        if self._in_skills_block(text, quote):
            return "listed"
        if any(re.search(r"(?<![a-z])" + verb + r"(?![a-z])", lowered) for verb in STRONG_VERBS):
            return "explicit"
        if re.search(r"\d", quote):
            return "explicit"
        return "implied"

    @staticmethod
    def _in_skills_block(text: str, quote: str) -> bool:
        position = text.find(quote)
        if position < 0:
            return False
        before = text[:position].split("\n")[:-1]
        for line in reversed(before):
            if not line.strip():
                continue
            if SKILLS_HEADING_RE.match(line):
                return True
            break
        # A line that is only a comma list with no verb is a skills list too.
        stripped = quote.strip()
        if stripped.count(",") >= 2 and not any(
            re.search(r"(?<![a-z])" + verb + r"(?![a-z])", canon(stripped)) for verb in STRONG_VERBS
        ):
            return True
        return False

    @staticmethod
    def _sentences(text: str) -> list[tuple[int, int, str]]:
        out: list[tuple[int, int, str]] = []
        for match in SENTENCE_RE.finditer(text):
            sentence = match.group(0)
            if sentence.strip():
                out.append((match.start(), match.end(), sentence))
        return out
