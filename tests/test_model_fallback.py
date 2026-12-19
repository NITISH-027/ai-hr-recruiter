"""A bad key degrades, it never crashes.

Every one of these used to end in a traceback and no demo. The rule now: the
provider fails, one warning names why, the deterministic extractor does that
document, the application still scores, and the run records which path made it.
"""
from __future__ import annotations

import json
import pathlib

import httpx
import pytest

from app.extraction.model import StubExtractionModel
from app.extraction.resilient import ResilientExtractionModel, build_model
from app.intake import ingest
from app.service import run_extraction, run_scoring
from tests.conftest import ROLE

CASE = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases" / "almost_one_away.txt"


class BrokenModel:
    """A stand-in for a provider that refuses."""

    model_id = "gemini-2.5-flash"
    prompt_version = "test"

    def __init__(self, error: BaseException):
        self.error = error

    def extract(self, masked_text, criteria):
        raise self.error

    def classify(self, masked_text, claims, criteria):
        raise self.error


def _http_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://generativelanguage.googleapis.com/test")
    response = httpx.Response(code, request=request)
    return httpx.HTTPStatusError(f"{code}", request=request, response=response)


@pytest.mark.parametrize("error, expected", [
    (_http_error(401), "401"),
    (_http_error(403), "403"),
    (_http_error(404), "404"),
    (_http_error(429), "429"),
    (httpx.ReadTimeout("timed out"), "timed out"),
    (json.JSONDecodeError("bad", "not json", 0), "not JSON"),
])
def test_a_provider_failure_still_produces_a_score(env, error, expected):
    model = ResilientExtractionModel(BrokenModel(error), StubExtractionModel())
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=CASE.name, data=CASE.read_bytes(),
                        storage_dir=env.tmp / "s")
        outcome = run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=model)
        scored = run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        kinds = [item.get("kind") for item in outcome["anomalies"]]
        run = conn.execute("SELECT model_id FROM score_run WHERE application_id = ?",
                           (result.application_id,)).fetchone()
    assert scored["score"] > 0
    assert "model_fallback" in kinds
    assert model.fell_back is True
    assert expected in (model.fallback_reason or "")
    # the run records the path that actually produced the number
    assert run["model_id"] == "stub-rules-1"


def test_the_warning_names_the_cause_once(env, capsys):
    model = ResilientExtractionModel(BrokenModel(_http_error(401)), StubExtractionModel())
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=CASE.name, data=CASE.read_bytes(),
                        storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=model)
    printed = capsys.readouterr().out
    assert printed.count("[extraction] model call failed") == 1
    assert "401" in printed


def test_a_working_key_is_untouched():
    class Fine(BrokenModel):
        def extract(self, masked_text, criteria):
            from app.extraction.model import ExtractionResponse
            return ExtractionResponse()

        def classify(self, masked_text, claims, criteria):
            return []

    model = ResilientExtractionModel(Fine(RuntimeError("unused")), StubExtractionModel())
    model.extract("text", [])
    assert model.fell_back is False
    assert model.model_id == "gemini-2.5-flash"


def test_extractor_stub_wins_over_a_key_in_the_environment(monkeypatch):
    from app.config import reset_settings_cache, settings

    monkeypatch.setenv("EXTRACTOR", "stub")
    monkeypatch.setenv("GEMINI_API_KEY", "stale-key-from-a-year-ago")
    reset_settings_cache()
    try:
        model = build_model(settings())
        assert isinstance(model, StubExtractionModel)
        assert not isinstance(model, ResilientExtractionModel)
    finally:
        reset_settings_cache()


def test_a_gemini_config_without_a_key_uses_the_stub(monkeypatch):
    from app.config import reset_settings_cache, settings

    monkeypatch.setenv("EXTRACTOR", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    reset_settings_cache()
    try:
        assert isinstance(build_model(settings()), StubExtractionModel)
    finally:
        reset_settings_cache()
