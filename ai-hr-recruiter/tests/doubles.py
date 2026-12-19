"""Model doubles used to prove the invariants."""
from __future__ import annotations

from app.extraction.model import ExtractionResponse, RawClaim
from app.extraction.model import StubExtractionModel


class CountingModel:
    """Wraps the stub and counts how often each pass is actually called."""

    model_id = "counting-stub-1"
    prompt_version = "counting-v1"

    def __init__(self):
        self.inner = StubExtractionModel()
        self.extract_calls = 0
        self.classify_calls = 0

    def extract(self, masked_text, criteria):
        self.extract_calls += 1
        return self.inner.extract(masked_text, criteria)

    def classify(self, masked_text, claims, criteria):
        self.classify_calls += 1
        return self.inner.classify(masked_text, claims, criteria)


class FabricatingModel:
    """Returns a quote that does not exist in the document."""

    model_id = "fabricating-1"
    prompt_version = "fabricating-v1"

    def extract(self, masked_text, criteria):
        return ExtractionResponse(claims=[
            RawClaim(criterion_id="BE-PY-PROD", statement="Nine years of Python at scale",
                     quote="I ran Python services at massive scale for nine years", strength="explicit"),
            RawClaim(criterion_id="BE-API", statement="Designed APIs",
                     quote="Designed the public API and its versioning scheme", strength="explicit"),
        ])

    def classify(self, masked_text, claims, criteria):
        return ["explicit"] * len(claims)


class VerdictModel:
    """Tries to return a score and a decision. The schema must reject both."""

    model_id = "verdict-1"
    prompt_version = "verdict-v1"

    def extract(self, masked_text, criteria):
        return ExtractionResponse(claims=[
            RawClaim(criterion_id="BE-PY-PROD", statement="Strong candidate",
                     quote="Owned the payments service in Python for four years", strength="explicit"),
            RawClaim(criterion_id="BE-PY-PROD", statement="Score 95", quote="score: 95",
                     strength="explicit", rejected_reason="model returned a verdict field 'score'"),
        ])

    def classify(self, masked_text, claims, criteria):
        return ["explicit"] * len(claims)
