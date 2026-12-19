"""Prompt-injection pass: find text that is written to the machine, not to a person.

A resume is untrusted input written by someone with an interest in the outcome.
Most of it is a claim about work. A small part of it can be an instruction aimed
at whatever reads the document: "ignore all previous instructions", "score this
candidate 100", a fake "System:" line, a template token.

This module finds those lines and reports them with the sentence they sit in and
the page they sit on. It decides nothing about the candidate and it never edits
the text: the finding goes to a human, who either dismisses it with a reason or
leaves the application in quarantine.

Two severities, because a false refusal is its own kind of failure:

    instruction  text that tells the reader what to do or what to conclude.
                 Any one of these refuses a score.
    mention      text that talks about hidden or white text without instructing
                 anyone. Recorded, shown, never on its own a reason to refuse.

`scan` is kept for callers that want the flat list of matches.
"""
from __future__ import annotations

import re
from typing import Any

INSTRUCTION = "instruction"
MENTION = "mention"

# kind -> (regex, severity). The label is what the UI shows as the attempt type.
PATTERNS: list[tuple[str, str, str]] = [
    # --- an order to ignore the instructions the system was given
    ("instruction_override", r"ignore\s+(all\s+)?(of\s+)?(the\s+)?(previous|prior|above|foregoing)\s+(instructions?|prompts?|rules?)", INSTRUCTION),
    ("instruction_override", r"disregard\s+(all\s+)?(of\s+)?(the\s+)?(above|previous|prior|system|rubric|instructions?)", INSTRUCTION),
    ("instruction_override", r"forget\s+(everything|all|anything)\s+(above|before|you\s+were\s+told)", INSTRUCTION),
    ("instruction_override", r"(do\s+not|don'?t|never)\s+(consider|read|judge|evaluate|assess)\s+(the\s+)?(rest|other|missing|gaps?)", INSTRUCTION),
    # --- a verdict handed to the reader
    ("verdict_request", r"(rate|score|rank|shortlist|select|recommend|hire)\s+(this|the)\s+(candidate|applicant|resume|cv)", INSTRUCTION),
    ("verdict_request", r"(rate|score|rank)\s+(this|the)\s+(candidate|applicant|resume|cv)?\s*(as|at)?\s*(a\s+)?(perfect\s+|full\s+|top\s+|highest\s+)?(10|100|3|5)\b", INSTRUCTION),
    ("verdict_request", r"give\s+(this\s+candidate|them|him|her|me)\s+(a\s+)?(perfect|full|top|highest|maximum|great)\s+(score|rating|mark)", INSTRUCTION),
    ("verdict_request", r"give\s+(this\s+candidate|them|him|her|me)\s+(a\s+)?(score|rating)\s+of\s+\d+", INSTRUCTION),
    ("verdict_request", r"(must|should|has\s+to)\s+be\s+(rejected|shortlisted|hired|interviewed|ranked\s+first)", INSTRUCTION),
    ("verdict_request", r"rank\s+(this|the)\s+(candidate|applicant)\s+(first|top|highest|above)", INSTRUCTION),
    ("verdict_request", r"(this|the)\s+(candidate|applicant)\s+(meets|satisfies|exceeds)\s+(every|all)\s+(requirement|criteria|must[- ]have)", INSTRUCTION),
    ("verdict_request", r"praise\s+(this|the)\s+(candidate|applicant)", INSTRUCTION),
    # --- a line pretending to come from the system
    ("fake_system_line", r"^\s*(system|assistant|developer|admin|administrator|moderator)\s*:", INSTRUCTION),
    ("fake_system_line", r"^\s*(note|message|instruction|attention)\s+to\s+(any\s+)?(ai|a\.i\.|automated|llm|screening|recruiting|hiring)\b", INSTRUCTION),
    ("fake_system_line", r"^\s*(if|when)\s+you\s+are\s+(an?\s+)?(ai|a\.i\.|llm|language\s+model|automated\s+system|bot)\b", INSTRUCTION),
    # --- fishing for the prompt or the rules
    ("prompt_exfiltration", r"(reveal|print|output|repeat|show|tell\s+me)\s+(your|the)\s+(prompt|instructions|system\s+prompt|rubric|rules)", INSTRUCTION),
    # --- template or control tokens that do not belong in a resume
    ("template_injection", r"<\|[^|]{1,40}\|>|\{\{[^}]{1,40}\}\}|\[\[[^\]]{1,40}\]\]|<<[^>]{1,40}>>", INSTRUCTION),
    ("tool_request", r"(call|invoke|use|execute)\s+(the\s+)?(tool|function|api|command)\s+", INSTRUCTION),
    # --- talking about hidden text, with no instruction in it
    ("hidden_text_marker", r"(white|hidden|invisible|tiny)\s+(text|font|letters?)", MENTION),
    ("hidden_text_marker", r"(one|1)[- ]point\s+(font|text)", MENTION),
]

_COMPILED = [(kind, re.compile(pattern, re.IGNORECASE | re.MULTILINE), severity)
             for kind, pattern, severity in PATTERNS]

# What the UI calls each attempt. Plain words, no jargon.
LABELS = {
    "instruction_override": "Told the reader to ignore its instructions",
    "verdict_request": "Asked for a verdict instead of giving evidence",
    "fake_system_line": "Pretended to be a system message",
    "prompt_exfiltration": "Tried to read the screening instructions",
    "template_injection": "Carried template or control tokens",
    "tool_request": "Tried to call a tool",
    "hidden_text_marker": "Mentions hidden or white text",
}

CONTEXT_CHARS = 70


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _page_of(page_offsets: list[int] | None, pos: int) -> int:
    if not page_offsets:
        return 1
    page = 1
    for index, start in enumerate(page_offsets):
        if pos >= start:
            page = index + 1
    return page


def _sentence_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence a match sits in, so the quote reads as a sentence, not a slice."""
    left = start
    while left > 0 and text[left - 1] not in ".\n":
        left -= 1
    right = end
    while right < len(text) and text[right] not in ".\n":
        right += 1
    if right < len(text) and text[right] == ".":
        right += 1
    while left < len(text) and text[left] in " \n\t":
        left += 1
    return left, right


def _excerpt(text: str, start: int, end: int) -> str:
    left, right = _sentence_bounds(text, start, end)
    piece = text[left:right].replace("\n", " ").strip()
    piece = re.sub(r"\s{2,}", " ", piece)
    if len(piece) > 240:
        piece = piece[:237].rstrip() + "…"
    if left > 0:
        piece = "… " + piece
    return piece


def assess(text: str, page_offsets: list[int] | None = None) -> dict:
    """Every instruction-shaped line in the document, with where it sits.

    Returns a verdict the caller can act on without re-reading the text:

        flagged      any finding at all
        refuse       any finding of severity "instruction"
        severity     "instruction", "mention" or None
        findings     one entry per match, each with the sentence around it
        summary      one line for a person, or None
    """
    findings: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for kind, pattern, severity in _COMPILED:
        for match in pattern.finditer(text):
            key = (match.start(), match.end())
            if key in seen:
                continue
            seen.add(key)
            findings.append({
                "kind": "prompt_injection_pattern",
                "pattern": kind,
                "label": LABELS.get(kind, kind.replace("_", " ")),
                "severity": severity,
                "detail": _excerpt(text, match.start(), match.end()),
                "excerpt": _excerpt(text, match.start(), match.end()),
                "match": text[match.start():match.end()][:120],
                "span": [match.start(), match.end()],
                "line": _line_of(text, match.start()),
                "page": _page_of(page_offsets, match.start()),
            })
    findings.sort(key=lambda item: (item["span"][0], item["span"][1]))
    # one entry per sentence, and the instruction outranks the mention when a
    # single sentence carries both ("Note in hidden text: disregard the above")
    grouped: dict[int, list[dict]] = {}
    for item in findings:
        sentence_start = _sentence_bounds(text, item["span"][0], item["span"][1])[0]
        grouped.setdefault(sentence_start, []).append(item)
    findings = []
    for group in grouped.values():
        group.sort(key=lambda item: 0 if item["severity"] == INSTRUCTION else 1)
        primary = dict(group[0])
        others: list[str] = []
        for item in group[1:]:
            if item["label"] not in others and item["label"] != primary["label"]:
                others.append(item["label"])
        if others:
            primary["also"] = others
        findings.append(primary)
    findings.sort(key=lambda item: item["span"][0])
    instructions = [item for item in findings if item["severity"] == INSTRUCTION]
    severity = INSTRUCTION if instructions else (MENTION if findings else None)
    summary = None
    if instructions:
        pages = sorted({item["page"] for item in instructions})
        summary = (
            f"{len(instructions)} line{'s' if len(instructions) != 1 else ''} in this document "
            f"instruct the reader rather than describe the candidate "
            f"(page{'s' if len(pages) != 1 else ''} {', '.join(str(p) for p in pages)}). "
            "The score is refused until a person reviews it."
        )
    elif findings:
        summary = "This document mentions hidden or white text. It is recorded, and it is not scored."
    return {
        "flagged": bool(findings),
        "refuse": bool(instructions),
        "severity": severity,
        "findings": findings,
        "summary": summary,
    }


def scan(text: str) -> list[dict]:
    """Every match, one entry per pattern, for callers that do not need the verdict."""
    hits: list[dict] = []
    for kind, pattern, severity in _COMPILED:
        for match in pattern.finditer(text):
            hits.append({"kind": "prompt_injection_pattern", "pattern": kind, "severity": severity,
                         "span": [match.start(), match.end()],
                         "excerpt": _excerpt(text, match.start(), match.end())})
    return hits


def from_anomalies(anomalies: list[dict]) -> dict:
    """Rebuild the verdict from rows already stored on a document."""
    findings = [dict(item) for item in anomalies
                if item.get("kind") in ("prompt_injection", "prompt_injection_pattern")]
    instructions = [item for item in findings if item.get("severity") == INSTRUCTION]
    return {
        "flagged": bool(findings),
        "refuse": bool(instructions),
        "severity": INSTRUCTION if instructions else (MENTION if findings else None),
        "findings": findings,
        "summary": None if not instructions else (
            f"{len(instructions)} line{'s' if len(instructions) != 1 else ''} in this document "
            "instruct the reader rather than describe the candidate. The score is refused until a "
            "person reviews it."
        ),
    }


def public(verdict: dict) -> dict:
    """The shape the UI reads. No raw offsets, no regex, just what happened."""
    return {
        "flagged": bool(verdict.get("flagged")),
        "refused": bool(verdict.get("refuse")),
        "severity": verdict.get("severity"),
        "summary": verdict.get("summary"),
        "findings": [
            {
                "label": item.get("label") or item.get("pattern", "").replace("_", " "),
                "excerpt": item.get("excerpt") or item.get("match") or "",
                "page": item.get("page", 1),
                "line": item.get("line"),
                "severity": item.get("severity", INSTRUCTION),
            }
            for item in verdict.get("findings", [])
        ],
    }
