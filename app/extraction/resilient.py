"""A model that cannot take the demo down.

A key in the environment is not a working key. It can be revoked, rate limited,
pointed at a model id that has been retired, or the network can simply be slow.
Every one of those used to end the same way: an exception in the middle of a
batch, a traceback on the seed script, and a judge looking at a dead page.

This wrapper sits between the pipeline and whichever extractor is configured:

    primary fails  ->  one warning naming the cause, then the deterministic
                       extractor handles that document, and an anomaly is
                       recorded so the screen can say which path produced it.

The application still scores. What it must never do is die.
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from .model import ExtractionModel, ExtractionResponse, RawClaim, StubExtractionModel

# What each status code means to a person reading a log at 1 AM.
STATUS_MEANING = {
    400: "the request was rejected (a revoked or mistyped key returns this)",
    401: "the API key was rejected",
    403: "the API key is not allowed to use this model",
    404: "the model id does not exist",
    429: "the key is rate limited or out of quota",
    500: "the provider had an internal error",
    503: "the model is overloaded",
}


def describe(exc: BaseException) -> str:
    """One line a person can act on, for any failure the provider can throw."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        meaning = STATUS_MEANING.get(code, "the provider refused the request")
        return f"HTTP {code}: {meaning}"
    if isinstance(exc, httpx.TimeoutException):
        return "the request timed out"
    if isinstance(exc, httpx.TransportError):
        return f"the network failed ({type(exc).__name__})"
    if isinstance(exc, json.JSONDecodeError):
        return "the provider returned something that is not JSON"
    if isinstance(exc, (KeyError, IndexError)):
        return f"the provider's response was missing a field ({type(exc).__name__})"
    return f"{type(exc).__name__}: {exc}"[:200]


class ResilientExtractionModel:
    """Runs the configured model; falls back to the stub on any failure.

    `model_id` reports the path that produced the last result, so a score run
    records 'stub-rules-1' when the fallback did the work. The warning is printed
    once per failure, not once per claim.
    """

    def __init__(self, primary: ExtractionModel | None, fallback: ExtractionModel | None = None):
        self.primary = primary
        self.fallback = fallback or StubExtractionModel()
        self.prompt_version = getattr(primary, "prompt_version", self.fallback.prompt_version)
        self.model_id = getattr(primary, "model_id", self.fallback.model_id) if primary else self.fallback.model_id
        self.fell_back = False
        self.fallback_reason: str | None = None

    # ---------------------------------------------------------------- internals
    def _degrade(self, exc: BaseException) -> str:
        reason = describe(exc)
        first = not self.fell_back
        self.fell_back = True
        self.fallback_reason = reason
        self.model_id = self.fallback.model_id
        if first:
            print(f"[extraction] model call failed ({reason}); falling back to {self.fallback.model_id} "
                  "for the rest of this document. The score is still produced; the run records which "
                  "path made it.")
        return reason

    def _with_fallback(self, primary_call, fallback_call, kind: str) -> Any:
        if self.primary is None:
            return fallback_call()
        try:
            return primary_call()
        except Exception as exc:  # noqa: BLE001 - any provider failure degrades, none crashes
            reason = self._degrade(exc)
            result = fallback_call()
            if isinstance(result, ExtractionResponse):
                result.anomalies.append({"kind": "model_fallback", "detail": f"{kind}: {reason}"})
            return result

    # ------------------------------------------------------------------ protocol
    def extract(self, masked_text: str, criteria: list) -> ExtractionResponse:
        return self._with_fallback(
            lambda: self.primary.extract(masked_text, criteria),
            lambda: self.fallback.extract(masked_text, criteria),
            "extract",
        )

    def classify(self, masked_text: str, claims: list[RawClaim], criteria: list) -> list[str]:
        return self._with_fallback(
            lambda: self.primary.classify(masked_text, claims, criteria),
            lambda: self.fallback.classify(masked_text, claims, criteria),
            "classify",
        )


def build_model(settings: Any) -> ExtractionModel:
    """The one place a model is chosen, so every entry point behaves the same.

    EXTRACTOR=stub wins even when a key is set: that is how the deterministic path
    is forced for a demo, and it must not depend on remembering to unset a key.
    """
    from .model import GeminiExtractionModel

    if getattr(settings, "extractor", "stub") != "gemini":
        return StubExtractionModel()
    key = getattr(settings, "gemini_api_key", None)
    if not key:
        return StubExtractionModel()
    return ResilientExtractionModel(
        GeminiExtractionModel(key, getattr(settings, "gemini_model", "gemini-2.5-flash")),
        StubExtractionModel(),
    )
