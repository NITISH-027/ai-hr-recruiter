"""The plan a run follows.

Deterministic, in code, no model call. Given the goal, the rubric and the batch,
this returns the ordered steps with the plain-language reason each one is there.
A step's reason is written for the person reading the run afterwards, not for a
machine: why this step, in this order.
"""
from __future__ import annotations

from typing import Any

# key, title, reason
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
    ("draft_outreach", "Draft the next email for the top of the queue",
     "the draft is the work; sending stays behind the human gate"),
    ("summarize", "Write down what this run did",
     "a run that cannot say what it skipped cannot be checked"),
]

def be(count: int, one: str, many: str) -> str:
    """The verb that agrees with the count: "1 file has", "2 files have"."""
    return one if count == 1 else many


def plural(count: int, word: str, many: str | None = None) -> str:
    """1 document, 2 documents. A person reads this copy; make it read like it."""
    return f"{count} {word if count == 1 else (many or word + 's')}"


GOAL_HINTS = {
    "shortlist": "rank_and_cut",
    "screen": "score_against_rubric",
    "email": "draft_outreach",
    "outreach": "draft_outreach",
}


def plan(goal: str, rubric: Any, batch: list[Any]) -> list[dict]:
    """The ordered plan for this goal and this batch.

    The steps are always the same shape; what changes is the reason on each one,
    which quotes the goal and the batch size so the plan reads as being about
    this batch and not a template.
    """
    text = (goal or "").strip()
    size = len(batch)
    steps = []
    for index, (key, title, reason) in enumerate(STEPS, start=1):
        steps.append({
            "seq": index,
            "key": key,
            "title": title,
            "reason": f"{reason}. {plural(size, 'candidate')} in this batch.",
            "state": "pending",
            "detail": "",
        })
    if text:
        steps[0]["reason"] = (f'The goal is "{text}", so the first job is to make sure every file '
                              f"in the batch has been read. {plural(size, 'candidate')} in this batch.")
    return steps


def goal_wants(goal: str, step_key: str) -> bool:
    """Whether the goal names this step, so the planner can say it was asked for."""
    text = (goal or "").lower()
    return GOAL_HINTS.get(step_key, "") and GOAL_HINTS[step_key] in text
