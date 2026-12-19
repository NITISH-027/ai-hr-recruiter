"""Keyword stuffing: tell a list of words from a record of work.

The ladder already refuses to reward a bare mention (level 1), but a reader
looking at a scorecard cannot see *why* one resume's SQL line is worth 1 and
another's is worth 3. This module names the two things that make the difference
visible on screen:

    a wall        a line that is a pile of this role's words with no verb in it:
                  "Skills: Python, SQL, Postgres, Kubernetes, Terraform, Kafka"
    a paste       a line that repeats one of the role's words three or more times,
                  which is what pasting the job advertisement into a CV looks like

Nothing here scores anything. It marks lines so the scorer's level can be read
back as a sentence: "level 1, listed only: this is a skills line, and there is no
work behind it".
"""
from __future__ import annotations

import re
from typing import Any

from ..scoring.rubric import Criterion
from ..textmatch import contains_term

STRONG_VERBS = (
    "owned", "built", "led", "designed", "ran", "shipped", "implemented", "migrated",
    "developed", "created", "managed", "wrote", "reduced", "scaled", "operated",
    "maintained", "introduced", "rebuilt", "automated", "mentored", "drove",
    "deployed", "tested", "documented", "launched", "improved", "reviewed",
)
VERB_RE = re.compile(r"(?<![a-z])(" + "|".join(STRONG_VERBS) + r")(?![a-z])", re.IGNORECASE)
LINE_RE = re.compile(r"[^\n]+")

# A heading that turns the lines under it into claims rather than a record of
# work. Text under one of these is a list of what the person says they can do;
# it is not a description of something they did.
SKILLS_HEADING = re.compile(
    r"^\s*(skills?|technologies|tech stack|technical skills|tooling|competenc\w*|expertise)\b",
    re.IGNORECASE,
)
REQUIREMENTS_HEADING = re.compile(
    r"^\s*(requirements?|qualifications?|must[- ]haves?|what you.{0,3}ll need|what we.{0,3}re looking for|"
    r"nice[- ]to[- ]haves?|good[- ]to[- ]haves?|preferred|desired|key skills|core skills)\b",
    re.IGNORECASE,
)
ANY_HEADING = re.compile(
    r"^\s*[A-Z][A-Za-z &/,'-]{2,40}$", re.MULTILINE
)


def block_kind(text: str, quote: str | None, *, lookback: int = 14) -> str | None:
    """Which list block a quote sits under: 'skills', 'requirements', or None."""
    if not quote:
        return None
    needle = quote.strip()[:80]
    position = text.find(needle)
    if position < 0:
        return None
    # the line the quote starts on may itself be the heading ("Skills: Python, ...")
    own_line = text[text.rfind("\n", 0, position) + 1: text.find("\n", position) if text.find("\n", position) >= 0 else len(text)]
    if SKILLS_HEADING.match(own_line.strip()):
        return "skills"
    if REQUIREMENTS_HEADING.match(own_line.strip()):
        return "requirements"
    before = text[:position].split("\n")[:-1]
    for line in reversed(before[-lookback:]):
        stripped = line.strip()
        if not stripped:
            continue
        if SKILLS_HEADING.match(stripped):
            return "skills"
        if REQUIREMENTS_HEADING.match(stripped):
            return "requirements"
        # the nearest heading above decides. A different heading means the quote
        # belongs to that section, not to the one above it.
        if ANY_HEADING.match(stripped) and len(stripped.split()) <= 6:
            return None
    return None


def in_list_block(text: str, quote: str | None) -> bool:
    """True when the quote is a claim under a skills or requirements heading."""
    return block_kind(text, quote) is not None


def _role_terms(criteria: list[Criterion]) -> list[str]:
    terms: list[str] = []
    for criterion in criteria:
        for term in list(criterion.signals) + list(criterion.look_for):
            lowered = str(term).strip().lower()
            if lowered and lowered not in terms:
                terms.append(lowered)
    return terms


def _hits(line: str, terms: list[str]) -> list[str]:
    return [term for term in terms if contains_term(line, term)]


def _page_of(page_offsets: list[int], pos: int) -> int:
    if not page_offsets:
        return 1
    page = 1
    for index, start in enumerate(page_offsets):
        if pos >= start:
            page = index + 1
    return page


def walls(text: str, criteria: list[Criterion], page_offsets: list[int] | None = None,
          min_terms: int = 4) -> list[dict]:
    """Lines that name four or more of this role's words and describe no work."""
    terms = _role_terms(criteria)
    found: list[dict] = []
    for match in LINE_RE.finditer(text):
        line = match.group(0).strip()
        if len(line) < 12:
            continue
        hits = _hits(line, terms)
        if len(hits) < min_terms:
            continue
        commas = line.count(",")
        # a long comma list is a wall even when it borrows a verb from the
        # job advertisement ("led, owned, mentored"); a sentence with a verb and
        # no list is a sentence
        if VERB_RE.search(line) and commas < 3:
            continue
        repeated = any(line.lower().count(term.lower()) >= 3 for term in hits)
        found.append({
            "kind": "keyword_wall",
            "quote": line[:300],
            "terms": sorted(set(hits)),
            "term_count": len(set(hits)),
            "repeat": repeated,
            "page": _page_of(page_offsets or [], match.start()),
            "span": [match.start(), match.end()],
        })
    return found


def summary(text: str, criteria: list[Criterion], page_offsets: list[int] | None = None) -> dict:
    """What the document does with this role's vocabulary, in one object."""
    lines = walls(text, criteria, page_offsets)
    pasted = [item for item in lines if item["repeat"]]
    terms: list[str] = []
    for item in lines:
        for term in item["terms"]:
            if term not in terms:
                terms.append(term)
    if not lines:
        return {"walls": [], "count": 0, "terms": [], "note": None}
    note = (
        f"{len(lines)} line{'s' if len(lines) != 1 else ''} in this document list this role's words "
        f"with no work behind them ({', '.join(terms[:6])}). A list is not evidence: each criterion "
        "these words touch can only reach level 1 until something describes the work."
    )
    if pasted:
        note += " One line repeats the same words three or more times, which is what pasting the job advertisement looks like."
    return {"walls": lines, "count": len(lines), "terms": terms, "pasted": len(pasted), "note": note}


def in_wall(walls_found: list[dict], quote: str | None) -> dict | None:
    """The wall a quote sits in, if any."""
    if not quote:
        return None
    needle = quote.strip()[:60].lower()
    if not needle:
        return None
    for item in walls_found:
        if needle in item["quote"].lower():
            return item
    return None


def describe(code: str | None, strength: str | None, wall: dict | None) -> str:
    """One sentence a recruiter can read without knowing the ladder."""
    if code == "no_evidence":
        return "No evidence: nothing in the document was quoted for this."
    if code == "listed_only":
        if wall:
            return ("Level 1, listed only: this word sits in a line that lists the role's keywords "
                    "with no work behind it. A list is not evidence.")
        return "Level 1, listed only: the word is in a skills list, and no work behind it is described."
    if code == "implied_only":
        return "Level 1: mentioned in passing, with no detail about the work."
    if code == "evidenced":
        if strength == "explicit":
            return "Level 2, evidenced: the quote describes work, not a wish."
        return "Level 2, evidenced."
    if code == "above_bar":
        return "Level 3, above the bar: the quote carries the duration, scope or decision the criterion asks for."
    if code == "duration_below_bar":
        return "Level 2: the work is described, and the duration is under the bar this criterion sets."
    if code == "no_scope":
        return "Level 2: the work is described, with no scope or trade-off named."
    return "Level: the ladder's own reading."
