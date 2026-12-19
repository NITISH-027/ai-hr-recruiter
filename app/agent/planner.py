"""The planner: chooses and orders tools for a run.

Two paths:
- Model path: when GEMINI_API_KEY is set, asks Gemini (temperature 0, JSON schema,
  one retry) to choose and order tools from the offered list only. The output is
  strictly validated against offered tools, preconditions, and dependencies; any
  violation rejects the model plan and falls back to the deterministic planner
  with a logged reason.
- Deterministic path: fallback and default when no key is set, preserving v1.7
  behaviour while including newly offered tools (request_ocr, escalate_to_reviewer,
  review_own_output).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from . import tools

# Legacy tuple list kept for backwards compatibility with callers/tests.
STEPS: list[tuple[str, str, str]] = [
    ("parse_documents", "Read every file in the batch",
     "a resume has to be text before anything about it can be judged"),
    ("extract_evidence", "Pull claims with a verbatim quote",
     "a score may only rest on a sentence the document actually contains"),
    ("flag_injection", "Check the text for instructions to the machine",
     "a document that talks to the reader is not a candidate, and must not be scored as one"),
    ("detect_unreadable", "Find files with no text layer",
     "a scan must be named as unreadable, never scored zero as if it had been read"),
    ("score_against_rubric", "Score every readable candidate",
     "the rubric decides the number and the arithmetic does it, not the model"),
    ("find_almost", "List who is one criterion away",
     "the near misses are the useful half of a shortlist"),
    ("rank_and_cut", "Rank the queue and draw the cut",
     "a reviewer needs an order and a line, not a pile"),
    ("review_own_output", "Review the cut against the rubric and goal",
     "a run should catch its own defects before drafting outreach"),
    ("draft_outreach", "Draft the next email for the top of the queue",
     "the draft is the work; sending stays behind the human gate"),
    ("summarize", "Write down what this run did",
     "a run that cannot say what it skipped cannot be checked"),
]

DETERMINISTIC_ORDER = [
    "parse_documents",
    "extract_evidence",
    "flag_injection",
    "escalate_to_reviewer",
    "detect_unreadable",
    "request_ocr",
    "score_against_rubric",
    "find_almost",
    "rank_and_cut",
    "review_own_output",
    "draft_outreach",
    "summarize",
]

GOAL_HINTS = {
    "shortlist": "rank_and_cut",
    "screen": "score_against_rubric",
    "email": "draft_outreach",
    "outreach": "draft_outreach",
}


def be(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count} {word if count == 1 else (many or word + 's')}"


def goal_wants(goal: str, step_key: str) -> bool:
    text = (goal or "").lower()
    return bool(GOAL_HINTS.get(step_key, "") and GOAL_HINTS[step_key] in text)


@dataclass
class PlanResult:
    steps: list[dict]
    mode: str  # "model" | "deterministic" | "deterministic_fallback"
    rejected_reason: str | None = None
    model_id: str | None = None


def _deterministic_steps(goal: str, batch_size: int,
                         offered_tools: list[tools.Tool] | None = None) -> list[dict]:
    text = (goal or "").strip()
    if offered_tools is not None:
        offered_map = {t.name: t for t in offered_tools}
        ordered_keys = [k for k in DETERMINISTIC_ORDER if k in offered_map]
        # Append any offered tool not in DETERMINISTIC_ORDER before summarize.
        for t in offered_tools:
            if t.name not in ordered_keys:
                idx = ordered_keys.index("summarize") if "summarize" in ordered_keys else len(ordered_keys)
                ordered_keys.insert(idx, t.name)
        steps = []
        for index, key in enumerate(ordered_keys, start=1):
            t = offered_map[key]
            steps.append({
                "seq": index,
                "key": t.name,
                "title": t.title,
                "reason": f"{t.default_reason}. {plural(batch_size, 'candidate')} in this batch.",
                "state": "pending",
                "detail": "",
            })
    else:
        steps = []
        for index, (key, title, reason) in enumerate(STEPS, start=1):
            steps.append({
                "seq": index,
                "key": key,
                "title": title,
                "reason": f"{reason}. {plural(batch_size, 'candidate')} in this batch.",
                "state": "pending",
                "detail": "",
            })
    if text and steps:
        steps[0]["reason"] = (
            f'The goal is "{text}", so the first job is to make sure every file '
            f"in the batch has been read. {plural(batch_size, 'candidate')} in this batch."
        )
    return steps


def validate_proposed_plan(
    proposed: Any,
    offered_tools: list[tools.Tool],
    facts: dict[str, Any],
) -> tuple[bool, str]:
    """Strictly validate a model-proposed plan against offered tools and preconditions."""
    if not isinstance(proposed, dict):
        return False, "model output must be a JSON object"
    raw_steps = proposed.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return False, "model output must contain a non-empty 'steps' list"

    offered_map = {t.name: t for t in offered_tools}
    seen: list[str] = []
    seen_set: set[str] = set()

    for idx, item in enumerate(raw_steps):
        if not isinstance(item, dict):
            return False, f"step {idx + 1} must be an object"
        name = str(item.get("name") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not name:
            return False, f"step {idx + 1} is missing a tool name"
        if not reason:
            return False, f"step {name!r} is missing a plain-language reason"
        if name not in offered_map:
            return False, f"tool {name!r} is unknown or was withheld by preconditions"
        tool = offered_map[name]
        if name in seen_set and not tool.idempotent:
            return False, f"non-idempotent tool {name!r} cannot appear more than once"

        # Dependency order checks: if a dependency is in the plan, it must precede this step;
        # critical prerequisites must not be skipped when needed.
        for dep in tool.depends_on:
            if dep in offered_map:
                if dep == "rank_and_cut" and dep not in seen_set:
                    return False, f"tool {name!r} requires 'rank_and_cut' to run first"
                if dep == "score_against_rubric" and facts.get("need_score_count", 0) > 0 and dep not in seen_set:
                    return False, f"tool {name!r} requires 'score_against_rubric' first because candidates need scoring"
                if dep == "extract_evidence" and facts.get("need_claims_count", 0) > 0 and dep not in seen_set:
                    return False, f"tool {name!r} requires 'extract_evidence' first because candidates need claims"

        seen.append(name)
        seen_set.add(name)

    # Also verify no dependency appears *after* a tool that depends on it.
    pos = {name: i for i, name in enumerate(seen)}
    for name, i in pos.items():
        for dep in offered_map[name].depends_on:
            if dep in pos and pos[dep] > i:
                return False, f"dependency order broken: {dep!r} must run before {name!r}"

    if "summarize" in offered_map and seen[-1] != "summarize":
        return False, "'summarize' must be the final step in the plan"

    return True, "ok"


def _call_gemini_planner(
    api_key: str,
    model_id: str,
    goal: str,
    rubric: Any,
    facts: dict[str, Any],
    offered_tools: list[tools.Tool],
    retry_error: str | None = None,
) -> dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={api_key}"
    criteria_summary = [
        {"id": c.id, "label": c.label, "weight": c.weight, "must_have": c.must_have}
        for c in getattr(rubric, "criteria", [])
    ]
    tools_payload = [
        {"name": t.name, "description": t.description, "depends_on": list(t.depends_on)}
        for t in offered_tools
    ]
    prompt_data = {
        "goal": goal,
        "rubric": {"role_id": getattr(rubric, "role_id", ""), "criteria": criteria_summary},
        "batch_facts": facts,
        "offered_tools": tools_payload,
    }
    system_instruction = (
        "You are an evidence-first recruiting agent planner. Choose and order tools ONLY from "
        "offered_tools to accomplish the goal given the rubric and batch_facts. "
        "Respect depends_on ordering. Always end with 'summarize' if offered. "
        "Provide a concise plain-language reason for every chosen step."
    )
    user_text = json.dumps(prompt_data, ensure_ascii=False)
    if retry_error:
        user_text += f"\n\nPrevious attempt was rejected because: {retry_error}. Fix this and try again."

    body = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "steps": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "name": {"type": "STRING"},
                                "reason": {"type": "STRING"},
                            },
                            "required": ["name", "reason"],
                        },
                    }
                },
                "required": ["steps"],
            },
        },
    }
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text)


def choose_plan(
    goal: str,
    rubric: Any,
    batch: list[Any],
    *,
    offered_tools: list[tools.Tool],
    facts: dict[str, Any],
    api_key: str | None = None,
    model_id: str | None = None,
    planner_fn: Callable[..., dict[str, Any]] | None = None,
) -> PlanResult:
    """Choose an ordered plan using Gemini when configured, else deterministic fallback."""
    key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
    chosen_model = (model_id or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")).strip()

    if not key and planner_fn is None:
        return PlanResult(
            steps=_deterministic_steps(goal, len(batch), offered_tools),
            mode="deterministic",
        )

    offered_map = {t.name: t for t in offered_tools}
    last_error = "unknown error"
    for attempt in range(2):
        retry_err = last_error if attempt == 1 else None
        try:
            if planner_fn is not None:
                proposed = planner_fn(goal, rubric, facts, offered_tools, retry_err)
            else:
                proposed = _call_gemini_planner(
                    key, chosen_model, goal, rubric, facts, offered_tools, retry_err
                )
            ok, reason = validate_proposed_plan(proposed, offered_tools, facts)
            if ok:
                steps = []
                for idx, item in enumerate(proposed["steps"], start=1):
                    t = offered_map[str(item["name"]).strip()]
                    steps.append({
                        "seq": idx,
                        "key": t.name,
                        "title": t.title,
                        "reason": str(item["reason"]).strip(),
                        "state": "pending",
                        "detail": "",
                    })
                return PlanResult(steps=steps, mode="model", model_id=chosen_model)
            last_error = reason
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"

    return PlanResult(
        steps=_deterministic_steps(goal, len(batch), offered_tools),
        mode="deterministic_fallback",
        rejected_reason=last_error,
        model_id=chosen_model,
    )


def plan(goal: str, rubric: Any, batch: list[Any]) -> list[dict]:
    """Backwards-compatible entry point returning the deterministic ordered plan."""
    return _deterministic_steps(goal, len(batch))
