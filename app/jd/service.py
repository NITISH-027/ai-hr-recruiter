"""The JD review step, end to end.

One call: text in, a draft rubric plus what the reader understood, out. The draft
is not saved here. Saving is the reviewer's click, and it is the only way a new
rubric reaches the scorer.
"""
from __future__ import annotations

from dataclasses import asdict

from ..config import Settings
from .model import GeminiRubricModel, RubricModelError
from .parser import JdFacts, read_jd
from .rubric_builder import build_rubric


def facts_to_dict(facts: JdFacts) -> dict:
    data = asdict(facts)
    data["required"] = [{"key": s.key, "label": s.label, "category": s.category} for s in facts.required]
    data["optional"] = [{"key": s.key, "label": s.label, "category": s.category} for s in facts.optional]
    data["india"] = facts.india
    data["remote"] = facts.remote
    return data


def propose_rubric(jd_text: str, settings: Settings) -> dict:
    """Draft a rubric from a job description. Never writes a file."""
    facts = read_jd(jd_text)
    warnings = list(facts.warnings)
    source = "deterministic parser"
    model_id = None
    criteria = None

    if settings.extractor == "gemini" and settings.gemini_api_key:
        try:
            model = GeminiRubricModel(settings.gemini_api_key, settings.gemini_model)
            criteria = model.propose(jd_text, facts)
            source, model_id = "gemini", model.model_id
        except (RubricModelError, ValueError, KeyError, TypeError) as exc:
            warnings.append(
                f"the model proposal was rejected ({type(exc).__name__}); this rubric came from the "
                f"deterministic parser instead"
            )
        except Exception as exc:  # network, quota, bad JSON
            warnings.append(
                f"the model call failed ({type(exc).__name__}); this rubric came from the "
                f"deterministic parser instead"
            )

    data = build_rubric(facts, source=source, model_id=model_id)
    if criteria:
        data["criteria"] = criteria
        data["generated_from"]["source"] = source
        data["generated_from"]["model_id"] = model_id
    data["generated_from"]["warnings"] = warnings
    return {
        "rubric": data,
        "facts": facts_to_dict(facts),
        "source": source,
        "model_id": model_id,
        "warnings": warnings,
    }
