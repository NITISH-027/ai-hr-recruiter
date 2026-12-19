"""Turning what the JD said into a rubric the scorer can use.

The rubric is the contract: criteria, weights that sum to 100, must-haves, a
four-step ladder and the words to look for. This module writes the first draft
from a parsed job description and then stops. It never scores anything. A human
edits the draft and saves it; only a saved file is loadable by the scorer.

Weights follow one rule: what the JD treats as required outweighs what it treats
as optional, and no single criterion can carry the whole decision.
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path
import yaml

from ..scoring.rubric import RubricError, parse_rubric
from .lexicon import DOMAINS, Skill
from .parser import JdFacts

RUBRICS_DIR = Path(__file__).resolve().parent.parent.parent / "rubrics"

STRONG_VERBS = [
    "led", "owned", "built", "designed", "shipped", "scaled", "migrated",
    "architected", "reduced", "improved", "launched", "ran",
]
PRACTICE_SIGNALS = [
    "test", "tests", "testing", "pytest", "coverage", "code review", "pull request",
    "ci", "pipeline", "incident", "on-call", "monitoring", "release",
]

# category -> the ladder wording a recruiter expects to see
LADDERS = {
    "technical": {
        0: "no evidence",
        1: "named in a skills list only",
        2: "an explicit claim that shows the work",
        3: "an explicit claim with scale, duration or ownership",
    },
    "practice": {
        0: "no evidence",
        1: "named only",
        2: "the practice is described",
        3: "the practice is described with its outcome or the decision behind it",
    },
    "business": {
        0: "no evidence",
        1: "named only",
        2: "a specific example is described",
        3: "a specific example with its result stated",
    },
}


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return re.sub(r"-{2,}", "-", slug) or "role"


def _ladder(kind: str) -> dict[int, str]:
    return dict(LADDERS.get(kind, LADDERS["technical"]))


def _question(label: str, skill: Skill | None = None) -> str:
    if skill and skill.category in ("language", "backend", "frontend", "data", "cloud", "ml"):
        return (f"Walk me through the last thing you built with {skill.label}. "
                f"What did it do, and what did you own?")
    if skill and skill.category == "practice":
        return (f"Tell me how {label.lower()} works on your current team. "
                f"Give me one example where it changed an outcome.")
    return (f"Tell me about a piece of work that shows {label.lower()}. "
            f"What was your part in it, and what happened?")


def _skill_criterion(skill: Skill, weight: int, must_have: bool, used_ids: set[str]) -> dict:
    base = "SK-" + re.sub(r"[^A-Z0-9]+", "-", skill.key.upper())
    cid, n = base, 1
    while cid in used_ids:
        n += 1
        cid = f"{base}-{n}"
    used_ids.add(cid)
    label = skill.label
    return {
        "id": cid,
        "label": label,
        "weight": weight,
        "must_have": must_have,
        "ladder": _ladder(skill.category),
        "look_for": list(skill.signals[:3]),
        "signals": list(skill.signals),
        "rule": {"kind": "evidence", "level3_keywords": list(STRONG_VERBS)},
        "question": _question(label, skill),
        "source": f"jd: {skill.label}",
    }


def _years_criterion(years: int, used_ids: set[str]) -> dict:
    used_ids.add("EXP-YEARS")
    return {
        "id": "EXP-YEARS",
        "label": f"{years}+ years of relevant experience",
        "weight": 12,
        "must_have": False,
        "ladder": {
            0: "no duration stated",
            1: "a duration stated below the ask",
            2: "a duration at or above the ask",
            3: "a duration above the ask with the work described",
        },
        "look_for": ["years", "experience"],
        "signals": ["years", "year", "yrs", "months", "experience"],
        "rule": {"kind": "evidence", "level3_min_months": int(years) * 12},
        "question": f"You have worked for a while. What did the last {max(2, years)} years of it add up to?",
        "source": f"jd: {years}+ years",
    }


def _ownership_criterion(used_ids: set[str]) -> dict:
    used_ids.add("OWN-LEAD")
    return {
        "id": "OWN-LEAD",
        "label": "Ownership and seniority",
        "weight": 14,
        "must_have": False,
        "ladder": {
            0: "no evidence",
            1: "ownership claimed with no detail",
            2: "ownership or leadership described with detail",
            3: "an outcome the candidate owned, with the outcome stated",
        },
        "look_for": ["led", "owned", "mentored"],
        "signals": ["led", "owned", "mentor", "managed", "architected", "drove", "decided", "lead", "hired"],
        "rule": {
            "kind": "evidence",
            "level3_keywords": ["led", "owned", "mentored", "managed", "drove", "decided", "architected", "hired"],
        },
        "question": "Tell me about a decision you made that you did not have the authority to make. How did you get it through?",
        "source": "seniority in the job description",
    }


def _communication_criterion(used_ids: set[str]) -> dict:
    used_ids.add("COMMS")
    return {
        "id": "COMMS",
        "label": "Written communication",
        "weight": 8,
        "must_have": False,
        "ladder": {
            0: "no evidence",
            1: "at least one specific claim in the document",
            2: "a specific claim carrying a number or a named system",
            3: "several specific claims carrying numbers or named systems",
        },
        "look_for": ["documented", "design doc", "wrote"],
        "signals": ["documented", "design doc", "wrote", "documentation", "rfc", "readme", "presentation"],
        "rule": {"kind": "document_metric", "level3_min_metric_claims": 2, "level2_min_metric_claims": 1},
        "question": "Talk me through the last thing you wrote for your team: who read it, and what changed because of it?",
        "source": "every role needs to communicate",
    }


def _domain_criterion(facts: JdFacts, used_ids: set[str]) -> dict | None:
    if not facts.domain:
        return None
    used_ids.add("DOMAIN-FIT")
    signals: list[str] = []
    for key, _label, terms in DOMAINS:
        if key == facts.domain:
            signals = list(terms)
            break
    return {
        "id": "DOMAIN-FIT",
        "label": f"Domain fit: {facts.domain_label}",
        "weight": 8,
        "must_have": False,
        "ladder": {
            0: "no evidence",
            1: "the domain is named only",
            2: "work in the same problem space",
            3: "work in the same problem space with scale or outcome stated",
        },
        "look_for": signals[:3],
        "signals": signals,
        "rule": {"kind": "evidence", "level3_min_months": 12},
        "question": f"What did you learn in {facts.domain_label.lower()} that a good engineer outside it would not know?",
        "source": f"jd: domain {facts.domain_label}",
    }


def _practice_criterion(facts: JdFacts, used_ids: set[str]) -> dict | None:
    """Practice is read from the whole description, not from the capped skill
    list: a JD that mentions tests in a bullet still wants testing judged."""
    from .parser import count_term

    terms = ("unit test", "testing", "test coverage", "code review", "pull request",
             "ci/cd", "cicd", "continuous integration", "on-call", "incident", "monitoring")
    if not any(count_term(facts.text, term) for term in terms):
        return None
    used_ids.add("PRACTICE")
    return {
        "id": "PRACTICE",
        "label": "Engineering practice",
        "weight": 8,
        "must_have": False,
        "ladder": {
            0: "no evidence",
            1: "named only",
            2: "a practice or a process change is described",
            3: "the practice is described with its outcome or the decision behind it",
        },
        "look_for": ["test", "review", "ci"],
        "signals": PRACTICE_SIGNALS,
        "rule": {
            "kind": "evidence",
            "level3_keywords": ["coverage", "test suite", "integration test", "incident", "on-call", "review", "pipeline"],
        },
        "question": "What does your test and review process look like, and which change to it did you argue for?",
        "source": "jd: engineering practice",
    }


def _fallback_criteria(facts: JdFacts, used_ids: set[str]) -> list[dict]:
    """No recognisable skill: still produce a rubric a human can edit, never an
    empty one. The signals are the JD's own frequent words, so the rubric is at
    least about this job."""
    words = [w for w in re.findall(r"[a-zA-Z][a-zA-Z+.#-]{3,}", facts.text.lower())
             if w not in {"with", "that", "this", "will", "your", "have", "from", "they", "them", "their"}]
    counts: dict[str, int] = {}
    for word in words:
        counts[word] = counts.get(word, 0) + 1
    top = [w for w, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:8]]
    return [
        {
            "id": "REL-EXP", "label": "Relevant experience", "weight": 30, "must_have": True,
            "ladder": _ladder("technical"), "look_for": top[:3], "signals": top[:8],
            "rule": {"kind": "evidence", "level3_keywords": STRONG_VERBS},
            "question": "Which of your past roles is closest to this one, and what did you do there?",
            "source": "fallback: no skill recognised",
        },
        {
            "id": "OWN-LEAD", "label": "Ownership", "weight": 25, "must_have": False,
            "ladder": _ladder("technical"), "look_for": ["led", "owned"],
            "signals": ["led", "owned", "built", "ran", "managed"],
            "rule": {"kind": "evidence", "level3_keywords": STRONG_VERBS},
            "question": "What is the last thing you owned end to end?", "source": "fallback",
        },
        {
            "id": "COMMS", "label": "Written communication", "weight": 20, "must_have": False,
            "ladder": _ladder("technical"), "look_for": ["documented"],
            "signals": ["documented", "wrote", "documentation"],
            "rule": {"kind": "document_metric", "level3_min_metric_claims": 2, "level2_min_metric_claims": 1},
            "question": "What have you written that someone else used?", "source": "fallback",
        },
        {
            "id": "DOMAIN-FIT", "label": "Fit with the work described", "weight": 25, "must_have": False,
            "ladder": _ladder("business"), "look_for": top[3:6] or top[:3],
            "signals": (top[3:6] or top[:3]),
            "rule": {"kind": "evidence"},
            "question": "What in your background maps onto this work?", "source": "fallback",
        },
    ]


def normalise_weights(weights: list[int], total: int = 100, floor: int = 4) -> list[int]:
    """Integer weights that sum to exactly `total`, largest remainder method."""
    if not weights:
        return []
    weights = [max(floor, int(w)) for w in weights]
    scale = total / sum(weights)
    scaled = [w * scale for w in weights]
    out = [int(x) for x in scaled]
    remainder = total - sum(out)
    order = sorted(range(len(out)), key=lambda i: -(scaled[i] - out[i]))
    for i in range(remainder):
        out[order[i % len(order)]] += 1
    return out


def build_criteria(facts: JdFacts) -> list[dict]:
    used: set[str] = set()
    rows: list[dict] = []

    # Languages first, then everything else in the order the JD mentions it: a
    # Python role reads better with Python at the top even when the JD says
    # "API" more often than it says "Python".
    priority = {"language": 0, "backend": 1, "frontend": 1, "data": 2, "ml": 2, "cloud": 3}
    required = sorted(facts.required[:4], key=lambda s: priority.get(s.category, 4))
    optional = facts.optional[:2]

    for index, skill in enumerate(required):
        rows.append(_skill_criterion(skill, 18 if index < 2 else 14, index < 2, used))

    # The criteria that are not a single skill come next, so trimming optional
    # skills never removes the human judgement rows.
    if facts.years:
        rows.append(_years_criterion(facts.years, used))
    if facts.seniority in ("senior", "lead", "manager") and facts.employment_type != "internship":
        rows.append(_ownership_criterion(used))
    practice = _practice_criterion(facts, used)
    if practice:
        rows.append(practice)
    domain = _domain_criterion(facts, used)
    if domain:
        rows.append(domain)
    rows.append(_communication_criterion(used))

    for skill in optional:
        rows.append(_skill_criterion(skill, 7, False, used))

    if not facts.required:
        rows = _fallback_criteria(facts, used)

    # Nine criteria is the most a reviewer can hold in their head at once, and
    # the optional skills are what goes first.
    if len(rows) > 9:
        rows = rows[:9]
    weights = normalise_weights([row["weight"] for row in rows])
    for row, weight in zip(rows, weights):
        row["weight"] = weight
    return rows


def build_rubric(facts: JdFacts, *, source: str = "deterministic", model_id: str | None = None,
                 name: str | None = None) -> dict:
    criteria = build_criteria(facts)
    role = slugify(name or facts.title)
    today = _dt.date.today().isoformat()
    return {
        "role": role,
        "name": (name or facts.title).strip()[:120],
        "version": "1.0.0",
        "effective_from": today,
        "retired": False,
        "domain": facts.domain or "",
        "changelog": (
            f"1.0.0  {today}  Drafted from a job description by {source}"
            + (f" ({model_id})" if model_id else "")
            + ". A recruiter must review the criteria before anything is scored.\n"
        ),
        "criteria": criteria,
        "generated_from": {
            "source": source,
            "model_id": model_id,
            "seniority": facts.seniority,
            "location": facts.location,
            "employment_type": facts.employment_type,
            "warnings": list(facts.warnings),
        },
    }


def rubric_yaml(data: dict, *, reviewer: str | None = None, jd_note: str | None = None) -> str:
    header = [
        f"# Rubric: {data.get('name')}.",
        f"# Drafted from a job description by {data.get('generated_from', {}).get('source', 'a parser')},",
    ]
    if reviewer:
        header.append(f"# reviewed and saved by {reviewer}. Editing any weight or ladder line")
        header.append("# means a version bump and a calibration re-run.")
    else:
        header.append("# not yet reviewed by a recruiter. Nothing is scored against an unsaved draft.")
    if jd_note:
        header.append(f"# Source job description: {jd_note}")
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    return "\n".join(header) + "\n" + body


def next_version(existing: list[str], base: str = "1.0.0") -> str:
    major, minor, patch = (int(p) for p in base.split("."))
    versions = []
    for value in existing:
        parts = value.split(".")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            versions.append(tuple(int(p) for p in parts))
    if not versions:
        return base
    top = max(versions)
    return f"{top[0]}.{top[1] + 1}.0"


def save_rubric(data: dict, *, reviewer: str, rubrics_dir: Path | None = None,
                jd_text: str | None = None, jd_dir: Path | None = None) -> dict:
    """Validate, version and write the rubric file. Returns what was written.

    The file is the only thing the scorer loads, so an unsaved draft can never be
    scored against: `save_rubric` is the review step.
    """
    directory = Path(rubrics_dir or RUBRICS_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    role = data["role"]
    existing = [p.stem.split("@", 1)[1] for p in directory.glob(f"{role}@*.yaml") if "@" in p.stem]
    version = next_version(existing, data.get("version", "1.0.0"))
    data = dict(data)
    data["version"] = version
    data["effective_from"] = _dt.date.today().isoformat()
    today = data["effective_from"]
    data["changelog"] = (
        f"{version}  {today}  Drafted from a job description and reviewed by {reviewer}.\n"
        + str(data.get("changelog", ""))
    )

    rubric = parse_rubric(data)  # raises RubricError naming the exact problem
    if not rubric.criteria:
        raise ValueError("rubric has no criteria")

    jd_note = None
    if jd_text and jd_dir is not None:
        jd_dir = Path(jd_dir)
        jd_dir.mkdir(parents=True, exist_ok=True)
        jd_path = jd_dir / f"{role}@{version}.txt"
        jd_path.write_text(jd_text, encoding="utf-8")
        jd_note = str(jd_path.name)

    path = directory / f"{role}@{version}.yaml"
    path.write_text(rubric_yaml(data, reviewer=reviewer, jd_note=jd_note), encoding="utf-8")

    changelog = directory / "CHANGELOG.md"
    if changelog.exists():
        with changelog.open("a", encoding="utf-8") as handle:
            handle.write(f"- {today}  {role}@{version}  drafted from a job description, saved by {reviewer}\n")
    return {"role": role, "version": version, "path": str(path), "criteria": len(rubric.criteria),
            "total_weight": rubric.total_weight, "jd_path": jd_note}
