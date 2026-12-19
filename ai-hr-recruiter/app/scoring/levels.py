"""The level ladder, implemented as code with a rule per criterion.

Level 0  no evidence
Level 1  claimed only: listed in a skills section, or implied with no detail
Level 2  evidenced: an explicit claim whose quote shows the work
Level 3  evidenced and above the bar: duration, scope or ownership exceeds the ask

The model never produces a level. This module is the only place a level is made.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..extraction import stuffing
from ..textmatch import contains_term
from .rubric import Criterion

WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)\s*\+?\s*(years?|yrs?|months?|mos?)\b", re.IGNORECASE)
WORD_DURATION_RE = re.compile(
    r"\b(" + "|".join(WORD_NUMBERS) + r")\s+(years?|months?)\b", re.IGNORECASE
)
METRIC_RE = re.compile(r"\d")


@dataclass
class LevelResult:
    level: int
    evidence: list[dict]
    note: str
    missing_evidence: str | None = None
    extraction_may_have_missed: bool = False
    # machine-readable reason, so the screen can say why a level is what it is
    code: str = "evidenced"


def months_in(text: str) -> int | None:
    """Longest stated duration in a quote, in months, or None."""
    best: float | None = None
    for match in DURATION_RE.finditer(text):
        value = float(match.group(1))
        unit = match.group(2).lower()
        months = value * 12 if unit.startswith(("year", "yr")) else value
        best = months if best is None else max(best, months)
    for match in WORD_DURATION_RE.finditer(text):
        value = WORD_NUMBERS[match.group(1).lower()]
        unit = match.group(2).lower()
        months = value * 12 if unit.startswith("year") else value
        best = months if best is None else max(best, months)
    return int(best) if best is not None else None


def _missing(criterion: Criterion, detail: str) -> str:
    looked = criterion.look_for or criterion.signals
    if looked:
        return f"{detail}; looked for {', '.join(looked)}"
    return detail


def evaluate(criterion: Criterion, claims: list[dict], document_text: str,
             all_claims: list[dict] | None = None) -> LevelResult:
    """The level this criterion earns, and the reason for it.

    One rule sits above the ladder: a line under a skills or requirements heading
    is a claim, not a record of work. "5+ years of production Python experience"
    pasted from the job advertisement is a list entry even though it carries a
    number and a duty, so it can reach level 1 and no further. Work described
    under Experience is judged normally. Without this, the cheapest way past a
    keyword screen is to paste the advertisement into the CV.
    """
    rule = criterion.rule

    def split(pool: list[dict]) -> tuple[list[dict], list[dict]]:
        worked: list[dict] = []
        listed: list[dict] = []
        for claim in pool:
            if claim.get("dropped"):
                continue
            if stuffing.in_list_block(document_text, claim.get("quote")):
                listed.append(claim)
            else:
                worked.append(claim)
        return worked, listed

    if rule["kind"] == "document_metric":
        pool = all_claims if all_claims is not None else claims
        worked, listed = split(pool)
        with_metric = [c for c in worked if METRIC_RE.search(c["quote"])]
        need3 = int(rule.get("level3_min_metric_claims", 2))
        need2 = int(rule.get("level2_min_metric_claims", 1))
        if len(with_metric) >= need3:
            return LevelResult(3, with_metric[:need3], f"{len(with_metric)} claims carry a number or a named system",
                               code="above_bar")
        if len(with_metric) >= need2:
            return LevelResult(2, with_metric[:need2], "some claims carry a number or a named system",
                               code="evidenced")
        if worked:
            return LevelResult(1, worked[:1], "claims with no specifics",
                               _missing(criterion, "no claim carries a number"), code="implied_only")
        if listed:
            return LevelResult(1, listed[:1], "claimed only: listed under a heading, no work described",
                               _missing(criterion, "no claim carries a number"), code="listed_only")
        return LevelResult(0, [], "no evidence", _missing(criterion, "no claim was quoted from the document"),
                           code="no_evidence")

    usable = [c for c in claims if not c.get("dropped")]
    may_missed = any(contains_term(document_text, term) for term in criterion.look_for) if criterion.look_for else False

    if not usable:
        return LevelResult(
            level=0,
            evidence=[],
            note="no evidence",
            missing_evidence=_missing(criterion, "no claim was quoted from the document"),
            extraction_may_have_missed=may_missed,
            code="no_evidence",
        )

    worked, listed = split(usable)

    if not worked:
        # everything the screen found is a list entry: a claim, not a record
        return LevelResult(
            level=1,
            evidence=listed[:1] or usable[:1],
            note="claimed only: listed under a skills or requirements heading",
            missing_evidence=_missing(criterion, "the only mention is a list of words, not work"),
            extraction_may_have_missed=may_missed,
            code="listed_only",
        )

    if rule["kind"] == "metric":
        with_metric = [c for c in worked if METRIC_RE.search(c["quote"])]
        need = int(rule.get("level3_min_metric_claims", 2))
        if len(with_metric) >= need:
            return LevelResult(3, with_metric[:need], f"{len(with_metric)} specific claims with numbers or named systems",
                               code="above_bar")
        if with_metric:
            return LevelResult(2, with_metric[:1], "one specific claim with a number or named system",
                               code="evidenced")
        return LevelResult(1, worked[:1], "claims with no specifics",
                           _missing(criterion, "no claim carries a number or a named system"),
                           code="implied_only")

    explicit = [c for c in worked if c["strength"] == "explicit"]
    if not explicit:
        return LevelResult(
            level=1,
            evidence=[worked[0]],
            note="claimed only: mentioned with no supporting detail",
            missing_evidence=_missing(criterion, "the only mention is a skills list or a passing reference"),
            extraction_may_have_missed=may_missed,
            code="implied_only",
        )

    keywords = rule.get("level3_keywords") or []
    min_months = rule.get("level3_min_months")
    ordered = sorted(explicit, key=lambda c: (-(months_in(c["quote"]) or 0), c.get("span_start") or 0))
    for claim in ordered:
        above_bar = True
        if keywords and not any(contains_term(claim["quote"], kw) for kw in keywords):
            above_bar = False
        if min_months is not None:
            months = months_in(claim["quote"])
            if months is None or months < int(min_months):
                above_bar = False
        if above_bar:
            return LevelResult(3, [claim], "evidenced and above the bar", code="above_bar")
    note = "evidenced"
    code = "evidenced"
    if min_months is not None:
        note = f"evidenced, duration below the {min_months}-month bar"
        code = "duration_below_bar"
    elif keywords:
        note = "evidenced, no scope or trade-off described"
        code = "no_scope"
    return LevelResult(2, [ordered[0]], note, code=code)
