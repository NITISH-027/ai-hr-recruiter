"""Canonical text matching.

A quote counts as verbatim when it appears in the document after whitespace, case
and hyphen normalization (doc §5.3). Matching returns the *original* character
span so the stored quote is an exact substring of document.text, which is what the
database trigger checks.
"""
from __future__ import annotations

import re

DASHES = {"\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212", "\u2015"}
MIN_QUOTE_CHARS = 20


def canon(value: str) -> str:
    out: list[str] = []
    pending_space = False
    for ch in value:
        if ch.isspace():
            pending_space = True
            continue
        if pending_space and out:
            out.append(" ")
        pending_space = False
        if ch in DASHES:
            out.append("-")
            continue
        out.extend(ch.casefold())
    return "".join(out)


def canon_index(text: str) -> tuple[str, list[int]]:
    """Canonical text plus, for every canonical character, its index in `text`."""
    out: list[str] = []
    index: list[int] = []
    pending_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            pending_space = True
            continue
        if pending_space and out:
            out.append(" ")
            index.append(i)
        pending_space = False
        if ch in DASHES:
            out.append("-")
            index.append(i)
            continue
        for piece in ch.casefold():
            out.append(piece)
            index.append(i)
    return "".join(out), index


def find_span(text: str, quote: str, min_chars: int = MIN_QUOTE_CHARS) -> tuple[int, int, str] | None:
    """Locate `quote` in `text`. Returns (start, end, exact_substring) or None."""
    needle = canon(quote)
    if len(needle) < min_chars:
        return None
    haystack, index = canon_index(text)
    pos = haystack.find(needle)
    if pos < 0:
        return None
    start = index[pos]
    end = index[pos + len(needle) - 1] + 1
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    exact = text[start:end]
    if canon(exact) != needle:
        return None
    return start, end, exact


def contains_term(text: str, term: str) -> bool:
    """Word-boundary, case-insensitive containment on canonical text."""
    if not term:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(canon(term)) + r"(?![a-z0-9])", canon(text)) is not None
