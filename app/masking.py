"""Deterministic masking before any model call (doc §5.1).

Masked: name, email, phone, address, date of birth, nationality, gender markers.
Tokens are replaced back before display, so a quote reads in the original text.

Deliberate limitation: pronouns ("he", "she") are not masked. Masking them
destroys the grammar of every sentence that carries evidence, and they are not
attributes of the candidate.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

LABELS = {
    "name": "NAME", "full name": "NAME", "candidate name": "NAME",
    "email": "EMAIL", "e-mail": "EMAIL", "email address": "EMAIL",
    "phone": "PHONE", "mobile": "PHONE", "phone number": "PHONE", "contact": "PHONE",
    "address": "ADDRESS", "location": "ADDRESS",
    "nationality": "NATIONALITY", "gender": "GENDER", "sex": "GENDER",
    "date of birth": "DOB", "dob": "DOB", "born": "DOB", "age": "AGE",
    "marital status": "MARITAL", "linkedin": "LINK", "github": "LINK",
}

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?<![\w])(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,5}\)?[\s.-]?){2,4}\d{2,4}(?![\w])")
LABELLED_RE = re.compile(
    r"^(?P<label>[A-Za-z][A-Za-z /.-]{1,24}?)\s*[:\-]\s*(?P<value>\S.*)$", re.MULTILINE
)
DATE_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?!\d)")
NAME_RE = re.compile(r"^[A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){1,3}$")


@dataclass
class MaskSpan:
    start: int
    end: int
    label: str
    token: str
    original: str


@dataclass
class Masked:
    text: str
    spans: list[MaskSpan] = field(default_factory=list)
    tokens: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def unmask(self, value: str) -> str:
        for token in sorted(self.tokens, key=len, reverse=True):
            value = value.replace(token, self.tokens[token])
        return value


def _labelled_spans(text: str) -> list[tuple[int, int, str]]:
    """Labelled fields, one per '|'-separated segment, so 'Email: x | Phone: y'
    masks both values instead of swallowing the line."""
    spans: list[tuple[int, int, str]] = []
    line_start = 0
    pattern = re.compile(r"\s*(?P<label>[A-Za-z][A-Za-z /.-]{1,24}?)\s*[:\-]\s*(?P<value>\S.*?)\s*$")
    for line in text.split("\n"):
        seg_start = line_start
        for segment in line.split("|"):
            m = pattern.match(segment)
            if m:
                label = " ".join(m.group("label").lower().split())
                token_label = LABELS.get(label)
                value = m.group("value")
                if token_label and 0 < len(value) <= 120:
                    start = seg_start + m.start("value")
                    spans.append((start, start + len(value), token_label))
            seg_start += len(segment) + 1
        line_start += len(line) + 1
    return spans


def _collect(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []

    for m in EMAIL_RE.finditer(text):
        spans.append((m.start(), m.end(), "EMAIL"))

    for m in PHONE_RE.finditer(text):
        digits = sum(ch.isdigit() for ch in m.group(0))
        if 9 <= digits <= 15:
            spans.append((m.start(), m.end(), "PHONE"))

    for m in DATE_RE.finditer(text):
        spans.append((m.start(), m.end(), "DOB"))

    labelled_name: str | None = None
    for start, end, label in _labelled_spans(text):
        spans.append((start, end, label))
        if label == "NAME":
            labelled_name = text[start:end]

    name = labelled_name
    if not name:
        for line in text.split("\n")[:5]:
            candidate = line.strip()
            if 3 <= len(candidate) <= 60 and NAME_RE.match(candidate):
                name = candidate
                break
    if name:
        pattern = re.compile(r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])", re.IGNORECASE)
        for m in pattern.finditer(text):
            spans.append((m.start(), m.end(), "NAME"))
        first = name.split()[0]
        if len(first) >= 3:
            pattern = re.compile(r"(?<![A-Za-z])" + re.escape(first) + r"(?![A-Za-z])")
            for m in pattern.finditer(text):
                spans.append((m.start(), m.end(), "NAME"))

    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    merged: list[tuple[int, int, str]] = []
    for start, end, label in spans:
        if merged and start < merged[-1][1]:
            continue
        merged.append((start, end, label))
    return merged


def mask(text: str) -> Masked:
    raw_spans = _collect(text)
    counts: dict[str, int] = {}
    tokens: dict[str, str] = {}
    out: list[str] = []
    cursor = 0
    spans: list[MaskSpan] = []
    for start, end, label in raw_spans:
        counts[label] = counts.get(label, 0) + 1
        token = f"[[{label}_{counts[label]}]]"
        tokens[token] = text[start:end]
        out.append(text[cursor:start])
        out.append(token)
        spans.append(MaskSpan(start, end, label, token, text[start:end]))
        cursor = end
    out.append(text[cursor:])
    return Masked(text="".join(out), spans=spans, tokens=tokens, counts=counts)
