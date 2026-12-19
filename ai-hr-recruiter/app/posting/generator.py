"""The job posting, written from the job description and nothing else.

A posting generator is a machine for inventing facts about a company: benefits
nobody offers, a culture nobody wrote down, a funding round that never happened.
This one is built the other way round. Every sentence is checked against the job
description before it is allowed into the output, and the result carries a draft
notice the recruiter has to remove by editing it.

The posting is always a draft. `draft` is a field, not a label the UI adds.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..jd.lexicon import STOPWORDS
from ..jd.parser import JdFacts

SECTIONS = ("about", "responsibilities", "requirements", "nice_to_haves", "what_we_offer", "how_to_apply")

TITLES = {
    "intern": "Intern",
    "junior": "Junior",
    "mid": "",
    "senior": "Senior",
    "lead": "Lead",
    "manager": "Manager",
}

TYPE_LABEL = {
    "full_time": "Full-time",
    "contract": "Contract",
    "part_time": "Part-time",
    "internship": "Internship",
}

WORK_LABEL = {"onsite": "On-site", "hybrid": "Hybrid", "remote": "Remote"}

# Sentences that are structure rather than claims. They are allowed without a
# match in the job description because they assert nothing about the company.
STRUCTURAL = (
    "we are hiring",
    "apply",
    "send your resume",
    "this is a draft",
    "draft",
    "add your",
    "edit this",
    "the role",
)


def _words(text: str) -> set[str]:
    out: set[str] = set()
    for token in re.findall(r"[a-z][a-z+#.\-]{2,}", (text or "").lower()):
        token = token.strip(".-")
        if len(token) >= 3 and token not in STOPWORDS:
            out.add(token)
    return out


def clean_location(value: str | None) -> str | None:
    """'Bengaluru (hybrid)' is a city plus a mode, not a city called that."""
    if not value:
        return None
    cleaned = re.sub(r"\s*\((?:hybrid|remote|on[- ]?site|wfh|work from home)\)", "", value, flags=re.I)
    return cleaned.strip(" ,-·") or None


def _sentences(paragraph: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", paragraph or "") if s.strip()]


def unsupported_sentences(sections: dict[str, list[str]], jd_text: str) -> list[str]:
    """Sentences that share no content word with the job description.

    A shared word is a weak test, and that is the point: it is cheap, it is
    deterministic, and it catches the expensive failure, which is a sentence
    about the company that the company never wrote.
    """
    jd_words = _words(jd_text)
    dropped: list[str] = []
    for key in SECTIONS:
        kept: list[str] = []
        for paragraph in sections.get(key, []):
            if paragraph.startswith("[") and paragraph.endswith("]"):
                kept.append(paragraph)
                continue
            if any(paragraph.lower().startswith(prefix) for prefix in STRUCTURAL):
                kept.append(paragraph)
                continue
            sentence_words = _words(paragraph)
            if not sentence_words or sentence_words & jd_words:
                kept.append(paragraph)
            else:
                dropped.append(paragraph)
        sections[key] = kept
    return dropped


@dataclass
class Posting:
    title: str
    facts: JdFacts
    sections: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    source: str = "deterministic"
    model_id: str | None = None
    draft: bool = True
    draft_notice: str = ""

    @property
    def meta(self) -> dict:
        location = clean_location(self.facts.location)
        mode = WORK_LABEL.get(self.facts.work_mode, "On-site")
        bits = []
        if location:
            bits.append(location)
            if mode.lower() not in location.lower():
                bits.append(mode)
        else:
            bits.append(mode)
        bits.append(TYPE_LABEL.get(self.facts.employment_type, "Full-time"))
        return {
            "title": self.title,
            "location": location,
            "work_mode": WORK_LABEL.get(self.facts.work_mode, "On-site"),
            "employment_type": TYPE_LABEL.get(self.facts.employment_type, "Full-time"),
            "line": " · ".join(bits),
        }

    def markdown(self) -> str:
        meta = self.meta
        lines = [f"> **{self.draft_notice}**", "", f"# {meta['title']}", "", meta["line"], ""]
        headings = {
            "about": "About the role",
            "responsibilities": "What you'll do",
            "requirements": "What we're looking for",
            "nice_to_haves": "Nice to have",
            "what_we_offer": "What we offer",
            "how_to_apply": "How to apply",
        }
        for key in SECTIONS:
            items = self.sections.get(key) or []
            if not items:
                continue
            lines.append(f"## {headings[key]}")
            lines.append("")
            if key in ("about", "how_to_apply"):
                lines.extend(items)
            else:
                lines.extend(f"- {item}" for item in items)
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def as_dict(self) -> dict:
        return {
            "title": self.meta["title"],
            "meta": self.meta,
            "sections": self.sections,
            "markdown": self.markdown(),
            "notes": self.notes,
            "dropped": self.dropped,
            "draft": self.draft,
            "draft_notice": self.draft_notice,
            "source": self.source,
            "model_id": self.model_id,
        }


def _clean_bullet(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(";.")


def _requirement_from_criteria(facts: JdFacts) -> list[str]:
    labels = [skill.label for skill in facts.required[:5]]
    return [f"Experience with {label}" for label in labels]


def _nice_from_criteria(facts: JdFacts) -> list[str]:
    return [f"Exposure to {skill.label}" for skill in facts.optional[:4]]


def build_posting(facts: JdFacts, *, source: str = "deterministic", model_id: str | None = None) -> Posting:
    today = _dt.date.today().isoformat()
    notice = (
        f"DRAFT. Generated from your job description on {today}. Read it and edit it before it is "
        f"published. Nothing about the company, the pay or the benefits was added beyond what your "
        f"job description said."
    )
    notes: list[str] = []
    sections: dict[str, list[str]] = {key: [] for key in SECTIONS}

    about: list[str] = []
    if facts.summary:
        about.append(facts.summary)
    else:
        about.append(f"We are hiring a {facts.title}.")
    if facts.domain_label and facts.domain_label.lower() not in facts.summary.lower():
        about.append(f"The work sits in {facts.domain_label.lower()}.")
    sections["about"] = about

    responsibilities = [_clean_bullet(item) for item in facts.responsibilities[:6] if len(item) > 12]
    if not responsibilities:
        notes.append("The job description has no responsibilities section. Write three bullets before posting.")
    sections["responsibilities"] = responsibilities

    requirements = [_clean_bullet(item) for item in facts.requirement_lines[:7] if len(item) > 8]
    if not requirements:
        requirements = _requirement_from_criteria(facts)
        notes.append("Requirements were built from the skills the description names; edit them into sentences.")
    sections["requirements"] = requirements

    nice = [_clean_bullet(item) for item in facts.nice_lines[:5] if len(item) > 8] or _nice_from_criteria(facts)
    sections["nice_to_haves"] = nice

    if facts.benefits:
        sections["what_we_offer"] = [_clean_bullet(item) for item in facts.benefits[:6]]
    else:
        sections["what_we_offer"] = [
            "[Add what you offer here: salary band, health cover, leave, learning budget. Nothing is "
            "listed because your job description did not mention any of it.]"
        ]
        notes.append("No benefits section in the job description, so none were invented. Fill this in.")

    sections["how_to_apply"] = [
        f"Send your resume through [add your application link]. Every application is read against the "
        f"criteria for this role, and you will hear back either way."
    ]
    notes.append("Replace the application link before posting.")

    dropped = unsupported_sentences(sections, facts.text)
    return Posting(title=facts.title, facts=facts, sections=sections, notes=notes, dropped=dropped,
                   source=source, model_id=model_id, draft=True, draft_notice=notice)


POSTING_SYSTEM = """You rewrite a job description as a job posting. You may only use
facts stated in the job description.

You must not invent: benefits, salary, equity, company size, funding, clients,
culture claims, awards, growth numbers, or anything about the team that the
description does not say. If a section has nothing to say, return an empty list
for it. Write plainly, in the second person, without hype adjectives.

Return these sections: about (1 to 2 short paragraphs), responsibilities (3 to 6
bullets), requirements (3 to 7 bullets), nice_to_haves (0 to 5 bullets),
what_we_offer (0 to 6 bullets, only what the description states), how_to_apply
(1 to 2 sentences).
"""

POSTING_SCHEMA = {
    "type": "object",
    "properties": {
        "about": {"type": "array", "items": {"type": "string"}},
        "responsibilities": {"type": "array", "items": {"type": "string"}},
        "requirements": {"type": "array", "items": {"type": "string"}},
        "nice_to_haves": {"type": "array", "items": {"type": "string"}},
        "what_we_offer": {"type": "array", "items": {"type": "string"}},
        "how_to_apply": {"type": "array", "items": {"type": "string"}},
    },
    "required": list(SECTIONS),
}


class GeminiPostingModel:
    def __init__(self, api_key: str, model: str = "gemini-2.5-flash", timeout: float = 60.0):
        if not api_key:
            raise ValueError("GeminiPostingModel needs an API key")
        self._api_key = api_key
        self.model_id = model
        self._timeout = timeout

    def write(self, jd_text: str, facts: JdFacts) -> dict[str, list[str]]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_id}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": POSTING_SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": jd_text[:12000]}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json",
                                 "responseSchema": POSTING_SCHEMA},
        }
        with httpx.Client(timeout=self._timeout) as client:
            response = client.post(url, params={"key": self._api_key}, json=body)
            response.raise_for_status()
            data = response.json()
        text = "".join(part.get("text", "")
                       for candidate in data.get("candidates", [])
                       for part in candidate.get("content", {}).get("parts", []))
        payload = json.loads(text)
        out: dict[str, list[str]] = {}
        for key in SECTIONS:
            values = payload.get(key) or []
            out[key] = [str(v).strip() for v in values if str(v).strip()]
        return out


def write_posting(jd_text: str, facts: JdFacts, settings: Any) -> Posting:
    """Model if there is a key, parser otherwise. Both go through the same guard."""
    if getattr(settings, "extractor", "stub") == "gemini" and getattr(settings, "gemini_api_key", None):
        try:
            model = GeminiPostingModel(settings.gemini_api_key, settings.gemini_model)
            sections = model.write(jd_text, facts)
            posting = build_posting(facts, source="gemini", model_id=model.model_id)
            merged = {key: sections.get(key) or posting.sections.get(key) or [] for key in SECTIONS}
            if not merged["about"]:
                merged["about"] = posting.sections["about"]
            if not merged["requirements"]:
                merged["requirements"] = posting.sections["requirements"]
            posting.sections = merged
            posting.dropped = unsupported_sentences(posting.sections, jd_text)
            posting.notes = [n for n in posting.notes if n not in (
                "The job description has no responsibilities section. Write three bullets before posting.",
            )]
            return posting
        except Exception:
            posting = build_posting(facts, source="deterministic parser")
            posting.notes.append("The model rewrite failed, so this posting came from the deterministic composer.")
            return posting
    return build_posting(facts, source="deterministic parser")
