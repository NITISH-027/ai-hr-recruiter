"""Where to post it, and why that platform and not another.

The recommendation is a rule over facts the job description already gave us:
country, seniority, contract type and the kind of skill being hired for. No
prices are quoted, because posting prices change and a wrong number in front of
a recruiter is worse than no number.

`own` means the recruiter's own careers page. It is always first: every other
platform is a place to point back at it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..jd.parser import JdFacts

TECH_CATEGORIES = {"language", "backend", "frontend", "data", "ml", "cloud"}
BUSINESS_CATEGORIES = {"business"}


@dataclass(frozen=True)
class Platform:
    key: str
    name: str
    url: str
    kind: str  # own | board | network | campus | community
    why: str
    best_for: str


def _has(facts: JdFacts, categories: set[str]) -> bool:
    return any(skill.category in categories for skill in facts.required + facts.optional)


def _skills(facts: JdFacts, limit: int = 3) -> str:
    labels = [skill.label for skill in facts.required[:limit]]
    if not labels:
        return "this role"
    if len(labels) == 1:
        return labels[0]
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def recommend(facts: JdFacts, limit: int = 5) -> list[dict]:
    """Ranked platforms. Every row carries the reason it is here."""
    rows: list[tuple[int, Platform]] = []
    india = facts.india
    tech = _has(facts, TECH_CATEGORIES)
    business = _has(facts, BUSINESS_CATEGORIES)
    senior = facts.seniority in ("senior", "lead", "manager")
    internship = facts.employment_type == "internship"
    place = re.sub(r"\s*\([^)]*\)", "", facts.location or "").strip(" ,-") or ("India" if india else "your market")

    rows.append((100, Platform(
        "careers", "Your own careers page", "https://yourcompany.com/careers", "own",
        "Every other listing points here, and it is the page you can edit after a typo. "
        "Add JobPosting structured data and Google for Jobs indexes it without a paid listing.",
        "always")))

    rows.append((90, Platform(
        "linkedin", "LinkedIn Jobs", "https://www.linkedin.com/talent/post-a-job", "network",
        f"Where {place} candidates keep a current profile and where referrals get forwarded. "
        f"The right reach for a {facts.seniority}-level {_skills(facts)} role.",
        "professional and senior roles")))

    if india:
        rows.append((95, Platform(
            "naukri", "Naukri.com", "https://www.naukri.com", "board",
            "The default search for Indian job seekers, indexed by skill and city. For a "
            f"{facts.seniority} {_skills(facts)} role in {place}, this is where the volume is.",
            "India, all levels")))
        if tech and not internship:
            rows.append((88, Platform(
                "instahyre", "Instahyre", "https://www.instahyre.com", "board",
                "Tech-only marketplace in India with matching on skills and experience. Candidates "
                "are screened before they reach you, which suits a role with clear must-haves.",
                "India engineering")))
            rows.append((80, Platform(
                "cutshort", "Cutshort", "https://cutshort.io", "board",
                "Startup-heavy Indian pool. Good when the role needs someone comfortable with "
                "ownership in a small team.",
                "Indian startups")))
        if senior:
            rows.append((82, Platform(
                "iimjobs", "iimjobs.com", "https://www.iimjobs.com", "board",
                f"Senior and manager-level hiring in India. A {facts.seniority} role with "
                f"{facts.years or 'several'} years in the bar is its core audience.",
                "India, senior")))
        if internship:
            rows.append((92, Platform(
                "internshala", "Internshala", "https://internshala.com", "campus",
                "Where Indian students look for internships. Filters by city, duration and stipend.",
                "India internships")))
            rows.append((85, Platform(
                "unstop", "Unstop", "https://unstop.com", "campus",
                "Campus hiring and challenges. A short task posted here doubles as a screening round.",
                "India campus and early career")))
        if business and not tech:
            rows.append((90, Platform(
                "apna", "Apna", "https://apna.co", "board",
                "India-first app with a large non-tech and frontline pool: sales, support, operations.",
                "India non-tech and frontline")))
            rows.append((78, Platform(
                "workindia", "WorkIndia", "https://www.workindia.in", "board",
                "Blue-collar and frontline hiring by city and pin code.",
                "India frontline")))
        rows.append((70, Platform(
            "indeed-in", "Indeed India", "https://in.indeed.com", "board",
            "Aggregates the Indian boards and gets organic traffic. Free to index, and a useful "
            "second copy of the same posting.",
            "India, broad")))

    if not india or facts.remote:
        rows.append((86, Platform(
            "wellfound", "Wellfound", "https://wellfound.com", "board",
            "Startup roles with salary and equity shown up front. Fits a remote or global search.",
            "startups, remote")))
        rows.append((72, Platform(
            "indeed", "Indeed", "https://www.indeed.com", "board",
            "The widest organic reach in most English-language markets.",
            "broad, global")))
    if tech and facts.remote:
        rows.append((74, Platform(
            "yc", "Work at a Startup (YC)", "https://www.workatastartup.com", "community",
            "One profile, many startups. Only relevant if you are a startup or hiring like one.",
            "startup engineering")))

    rows.sort(key=lambda row: (-row[0], row[1].name))
    out = []
    for score, platform in rows[:limit]:
        out.append({
            "key": platform.key,
            "name": platform.name,
            "url": platform.url,
            "kind": platform.kind,
            "why": platform.why,
            "best_for": platform.best_for,
            "fit": score,
        })
    return out


def recommend_all(facts: JdFacts) -> dict:
    primary = recommend(facts, limit=4)
    others = [row for row in recommend(facts, limit=20) if row["key"] not in {p["key"] for p in primary}]
    return {"primary": primary, "optional": others[:4]}
