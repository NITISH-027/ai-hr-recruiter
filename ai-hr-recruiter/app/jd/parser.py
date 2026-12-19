"""Reading a job description without a model.

The keyless path has to produce a usable rubric, so this is a parser, not a
prompt. It finds the title, the seniority the text asks for, the location, the
contract type, the skills the description treats as required and as optional,
the responsibilities, and the benefits section if there is one.

Everything downstream (rubric, posting, platform list) reads this one structure,
so the three cannot disagree about what the job description said.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .lexicon import CITIES, DOMAINS, INDIA_CITIES, SKILLS, SKILL_BY_KEY, Skill

HEADINGS: dict[str, tuple[str, ...]] = {
    "must": (
        "requirements", "requirement", "required", "must have", "must-have", "must haves",
        "what you bring", "what you'll bring", "what we're looking for", "what we are looking for",
        "qualifications", "who you are", "skills required", "essential", "what you need",
        "desired skills", "key skills", "the must haves",
    ),
    "nice": (
        "nice to have", "nice-to-have", "good to have", "preferred", "bonus", "plus", "plus points",
        "desirable", "added advantage", "good to have skills", "bonus points",
    ),
    "resp": (
        "responsibilities", "what you'll do", "what you will do", "about the role", "the role",
        "your role", "key responsibilities", "duties", "day to day", "what the job involves",
        "what you'll be doing", "the work", "role overview",
    ),
    "benefits": (
        "benefits", "what we offer", "perks", "why join", "why join us", "we offer",
        "compensation", "what's in it for you", "perks and benefits",
    ),
    "about": ("about us", "about the company", "who we are", "company", "about"),
}

FIELD_RE = {
    "title": re.compile(r"^(?:job\s*title|role|position|designation|title)\s*[:\-]\s*(.+)$", re.I),
    "location": re.compile(r"^(?:location|based in|work location|city|job location)\s*[:\-]\s*(.+)$", re.I),
    "type": re.compile(r"^(?:job\s*type|employment\s*type|type)\s*[:\-]\s*(.+)$", re.I),
    "experience": re.compile(r"^(?:experience|years of experience|exp)\s*[:\-]\s*(.+)$", re.I),
    "company": re.compile(r"^(?:company|organisation|organization|employer)\s*[:\-]\s*(.+)$", re.I),
}

BULLET_RE = re.compile(r"^\s*(?:[-*\u2022\u00b7\u2013\u2014]|\d{1,2}[.)])\s+(.*)$")
YEARS_RE = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|to|\u2013)?\s*(\d{1,2})?\s*\+?\s*(?:years?|yrs?)", re.I)

SENIORITY_WORDS = (
    ("intern", ("intern", "internship", "trainee", "fresher", "graduate engineer")),
    ("junior", ("junior", "jr", "associate engineer", "entry level", "entry-level")),
    ("senior", ("senior", "sr.", "sr ", "specialist")),
    ("lead", ("lead", "staff", "principal", "architect", "tech lead", "team lead")),
    ("manager", ("manager", "head of", "director", "vp ", "vice president")),
)


def _term_re(term: str) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9])" + re.escape(term.strip()) + r"(?![a-z0-9])", re.I)


def count_term(text: str, term: str) -> int:
    return len(_term_re(term).findall(text))


def _clean(line: str) -> str:
    return re.sub(r"\s+", " ", line.replace("**", "").replace("__", "")).strip()


def _heading_key(line: str) -> str | None:
    candidate = _clean(line).strip("#").strip()
    if not candidate or len(candidate) > 64 or candidate.count(" ") > 6:
        return None
    if ":" in candidate and len(candidate.split(":", 1)[1].strip()) > 3:
        return None
    normalised = candidate.lower().rstrip(":").strip()
    for key, phrases in HEADINGS.items():
        if normalised in phrases:
            return key
    return None


def _bullet(line: str) -> str | None:
    match = BULLET_RE.match(line)
    return _clean(match.group(1)) if match else None


def _field(lines: list[str], name: str) -> str | None:
    for line in lines:
        match = FIELD_RE[name].match(_clean(line))
        if match:
            value = match.group(1).strip(" :-\t")
            if value:
                return value
    return None


def _sentence(text: str) -> str:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    return " ".join(parts[:3])[:600]


@dataclass
class JdFacts:
    text: str
    title: str = "Untitled role"
    seniority: str = "mid"
    years: int | None = None
    location: str | None = None
    work_mode: str = "onsite"
    employment_type: str = "full_time"
    domain: str | None = None
    domain_label: str | None = None
    required: list[Skill] = field(default_factory=list)
    optional: list[Skill] = field(default_factory=list)
    responsibilities: list[str] = field(default_factory=list)
    requirement_lines: list[str] = field(default_factory=list)
    nice_lines: list[str] = field(default_factory=list)
    benefits: list[str] = field(default_factory=list)
    summary: str = ""
    company: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def india(self) -> bool:
        if self.location:
            low = self.location.lower()
            if any(city in low for city in INDIA_CITIES):
                return True
            if any(word in low for word in ("india", "bharat", "ncr")):
                return True
            if "remote" in low and not any(c in low for c in ("us", "uk", "europe")):
                return True
        # no location stated: the JD is written in Indian hiring language
        return any(count_term(self.text, term) for term in ("lakh", "lpa", "naukri", "ctc", "notice period"))

    @property
    def remote(self) -> bool:
        return self.work_mode == "remote"

    @property
    def skills_for_rubric(self) -> list[Skill]:
        return list(self.required) + list(self.optional)


def _sections(text: str) -> tuple[dict[str, list[str]], list[str]]:
    """Split the JD into heading buckets. Lines before any heading are kept as
    'preamble' so the summary and field lines can be read from them."""
    buckets: dict[str, list[str]] = {"preamble": []}
    current = "preamble"
    for raw in text.splitlines():
        key = _heading_key(raw)
        if key:
            current = key
            buckets.setdefault(current, [])
            continue
        buckets.setdefault(current, []).append(raw)
    return buckets, buckets.get("preamble", [])


def _skills_in(lines: list[str], text: str) -> list[tuple[Skill, int]]:
    """Skills named in these lines, scored by mentions there then overall."""
    joined = "\n".join(lines).lower()
    found: list[tuple[Skill, int]] = []
    for skill in SKILLS:
        local = sum(count_term(joined, signal) for signal in skill.signals)
        if local:
            overall = sum(count_term(text, signal) for signal in skill.signals)
            found.append((skill, local * 10 + overall))
    found.sort(key=lambda item: -item[1])
    return found


def _dedupe_skills(rows: list[tuple[Skill, int]]) -> list[Skill]:
    seen: set[str] = set()
    out: list[Skill] = []
    for skill, _score in rows:
        if skill.key in seen:
            continue
        seen.add(skill.key)
        out.append(skill)
    return out


def read_jd(text: str) -> JdFacts:
    text = (text or "").replace("\r\n", "\n").strip()
    facts = JdFacts(text=text)
    if not text:
        facts.warnings.append("empty job description")
        return facts

    buckets, preamble = _sections(text)
    lines = [line for line in text.splitlines() if line.strip()]

    # ---- title
    title = _field(lines, "title")
    if not title:
        for line in lines[:6]:
            candidate = _clean(line).strip("#").strip()
            if not candidate or _heading_key(line):
                continue
            if len(candidate) <= 80 and not candidate.endswith(".") and not _bullet(line):
                title = candidate
                break
    facts.title = title or "Untitled role"
    facts.company = _field(lines, "company")

    # ---- seniority, years, type, location
    lowered = text.lower()
    for name, words in SENIORITY_WORDS:
        if any(word in lowered for word in words):
            facts.seniority = name
            break
    years_field = _field(lines, "experience")
    year_match = YEARS_RE.search(years_field or "") or YEARS_RE.search(text)
    if year_match:
        low = int(year_match.group(1))
        high = int(year_match.group(2)) if year_match.group(2) else low
        facts.years = max(low, high)
    if facts.years and facts.years >= 5 and facts.seniority in ("intern", "junior", "mid"):
        facts.seniority = "senior"

    if any(word in lowered for word in ("internship", "intern ", "intern.", "trainee")):
        facts.employment_type = "internship"
    elif any(word in lowered for word in ("contract", "freelance", "consultant")):
        facts.employment_type = "contract"
    elif "part-time" in lowered or "part time" in lowered:
        facts.employment_type = "part_time"

    location = _field(lines, "location")
    if not location:
        for city in CITIES:
            if count_term(text, city):
                location = city.title()
                break
    if location:
        facts.location = _clean(location)[:80]
    if any(word in lowered for word in ("remote", "work from home", "wfh", "anywhere")):
        facts.work_mode = "remote"
    elif "hybrid" in lowered:
        facts.work_mode = "hybrid"
    if facts.work_mode == "remote" and not facts.location:
        facts.location = "Remote"

    # ---- domain
    best: tuple[int, str, str] | None = None
    for key, label, signals in DOMAINS:
        hits = sum(count_term(text, signal) for signal in signals)
        if hits and (best is None or hits > best[0]):
            best = (hits, key, label)
    if best:
        facts.domain, facts.domain_label = best[1], best[2]

    # ---- responsibilities
    resp_lines = buckets.get("resp", [])
    for line in resp_lines:
        item = _bullet(line)
        if item and len(item) > 12:
            facts.responsibilities.append(item)
    if not facts.responsibilities:
        for line in lines:
            item = _bullet(line)
            if item and len(item) > 30:
                facts.responsibilities.append(item)
    facts.responsibilities = facts.responsibilities[:8]

    # ---- requirements and nice-to-haves
    for line in buckets.get("must", []):
        item = _bullet(line)
        if item and len(item) > 8:
            facts.requirement_lines.append(item)
    for line in buckets.get("nice", []):
        item = _bullet(line)
        if item and len(item) > 8:
            facts.nice_lines.append(item)
    if not facts.requirement_lines:
        facts.requirement_lines = [item for item in facts.responsibilities if "experience" in item.lower()][:5]
    facts.requirement_lines = facts.requirement_lines[:10]
    facts.nice_lines = facts.nice_lines[:8]

    # ---- benefits: only what the JD states
    for line in buckets.get("benefits", []):
        item = _bullet(line)
        if item and len(item) > 6:
            facts.benefits.append(item)
    facts.benefits = facts.benefits[:8]

    # ---- skills: the must section decides, the whole text breaks ties
    must_ranked = _skills_in(facts.requirement_lines, text) if facts.requirement_lines else []
    facts.required = _dedupe_skills(must_ranked)[:6]
    if not facts.required:
        facts.required = _dedupe_skills(_skills_in(lines, text))[:4]
    taken = {skill.key for skill in facts.required}
    nice_ranked = _skills_in(facts.nice_lines, text) if facts.nice_lines else []
    facts.optional = [s for s in _dedupe_skills(nice_ranked) if s.key not in taken][:4]
    if not facts.optional:
        facts.optional = [s for s in _dedupe_skills(_skills_in(lines, text))
                          if s.key not in taken][:3]

    # ---- summary: the first prose paragraph that is not a field line
    for line in preamble:
        cleaned = _clean(line)
        if not cleaned or _bullet(line) or _heading_key(line):
            continue
        if any(FIELD_RE[name].match(cleaned) for name in FIELD_RE):
            continue
        if len(cleaned) > 60:
            facts.summary = _sentence(cleaned)
            break
    if not facts.summary and facts.responsibilities:
        facts.summary = facts.responsibilities[0][:400]

    if not facts.required:
        facts.warnings.append("no recognisable skill in the job description; the rubric falls back to generic criteria")
    if not facts.responsibilities:
        facts.warnings.append("no responsibilities section found")
    return facts


def skill_for(key: str) -> Skill | None:
    return SKILL_BY_KEY.get(key)
