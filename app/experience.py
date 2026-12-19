"""Employment dates: read them, and say what they show.

Two rules, and the second one is the whole point of this module:

1. A date range in a resume is a fact about time, not a judgement about a person.
2. Nothing here is scored. `gap_facts` is a list a recruiter can look at and ask
   about; no criterion reads it, and the arithmetic never sees it. The test that
   proves it lives in tests/test_gaps.py: the same resume with a two-year gap and
   without one scores identically.

Career breaks are common (caring responsibilities, illness, study, layoffs) and
the research is unambiguous that people are penalised for them. The honest move
for a screening tool is to show the gap plainly, refuse to score it, and give the
recruiter the sentence to ask about.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_END = rf"(?:present|current|now|today|ongoing)"

# one date token, in the shapes resumes actually use
_DATE = rf"(?:{_MONTH}\s*,?\s*\d{{4}}|\d{{1,2}}/\d{{4}}|\d{{4}}/\d{{1,2}}|\d{{4}})"
_SEP = r"(?:\s*(?:-|–|—|to|until|through)\s*)"
RANGE_RE = re.compile(rf"({_DATE})\s*{_SEP}\s*({_DATE}|{_END})", re.IGNORECASE)
SINCE_RE = re.compile(rf"(?:since|from)\s+({_DATE})", re.IGNORECASE)


@dataclass
class Period:
    start: tuple[int, int]
    end: tuple[int, int]
    text: str
    open_ended: bool = False


def _parse_date(token: str, *, end: bool = False) -> tuple[int, int] | None:
    """A date token as (year, month). A bare year spans Jan..Dec."""
    token = token.strip().lower().rstrip(".")
    if re.fullmatch(_END, token):
        return None
    match = re.fullmatch(r"([a-z]+)\.?\s*,?\s*(\d{4})", token)
    if match and match.group(1)[:3] in MONTHS:
        return int(match.group(2)), MONTHS[match.group(1)[:3]]
    match = re.fullmatch(r"(\d{1,2})/(\d{4})", token)
    if match:
        month = int(match.group(1))
        if 1 <= month <= 12:
            return int(match.group(2)), month
    match = re.fullmatch(r"(\d{4})/(\d{1,2})", token)
    if match:
        month = int(match.group(2))
        if 1 <= month <= 12:
            return int(match.group(1)), month
    match = re.fullmatch(r"(\d{4})", token)
    if match:
        return int(match.group(1)), (12 if end else 1)
    return None


def periods(text: str, *, as_of: date | None = None) -> list[Period]:
    """Every date range in the document, in order, overlaps merged."""
    as_of = as_of or date.today()
    found: list[Period] = []
    for match in RANGE_RE.finditer(text):
        raw_start, raw_end = match.group(1), match.group(2)
        start = _parse_date(raw_start)
        if start is None:
            continue
        if re.fullmatch(_END, raw_end.strip(), re.IGNORECASE):
            end = (as_of.year, as_of.month)
            open_ended = True
        else:
            end = _parse_date(raw_end, end=True)
            open_ended = False
        if end is None:
            continue
        # a bare year used as an end date means the end of that year
        if re.fullmatch(r"\d{4}", raw_end.strip()):
            end = (end[0], 12)
        if (end[0], end[1]) < (start[0], start[1]):
            start, end = end, start
        found.append(Period(start=start, end=end, text=match.group(0), open_ended=open_ended))
    for match in SINCE_RE.finditer(text):
        start = _parse_date(match.group(1))
        if start is None:
            continue
        found.append(Period(start=start, end=(as_of.year, as_of.month),
                            text=match.group(0), open_ended=True))
    found.sort(key=lambda p: (p.start, p.end))
    merged: list[Period] = []
    for period in found:
        if merged and period.start <= merged[-1].end:
            last = merged[-1]
            merged[-1] = Period(start=last.start, end=max(last.end, period.end),
                                text=last.text, open_ended=last.open_ended or period.open_ended)
        else:
            merged.append(period)
    return merged


def _months_between(start: tuple[int, int], end: tuple[int, int]) -> int:
    return (end[0] - start[0]) * 12 + (end[1] - start[1])


def _label(point: tuple[int, int]) -> str:
    year, month = point
    name = {v: k for k, v in MONTHS.items() if len(k) == 3}.get(month, str(month))
    return f"{name.capitalize()} {year}"


def gaps(text: str, *, as_of: date | None = None, min_months: int = 6) -> list[dict]:
    """Periods of six months or more with no dated role in them."""
    spans = periods(text, as_of=as_of)
    out: list[dict] = []
    for earlier, later in zip(spans, spans[1:]):
        months = _months_between(earlier.end, later.start)
        if months < min_months:
            continue
        out.append({
            "from": _label(earlier.end),
            "to": _label(later.start),
            "months": months,
            "after": earlier.text.strip(),
            "before": later.text.strip(),
        })
    return out


def facts(text: str, *, as_of: date | None = None) -> dict:
    """The neutral flag: what the dates show, and the sentence not to score it."""
    spans = periods(text, as_of=as_of)
    found = gaps(text, as_of=as_of)
    if not found:
        return {
            "has_gap": False,
            "gaps": [],
            "periods": len(spans),
            "note": ("Employment dates are read as facts and are not scored. No gap of six months "
                     "or more appears between the dated roles in this document."),
        }
    longest = max(item["months"] for item in found)
    return {
        "has_gap": True,
        "gaps": found,
        "periods": len(spans),
        "longest_months": longest,
        "note": (
            f"{len(found)} gap{'s' if len(found) != 1 else ''} of six months or more between dated roles "
            f"(longest {longest} months). Shown as a fact, not scored: no criterion reads these dates, "
            "and this does not move the number. Ask about it if it matters for the role."
        ),
    }
