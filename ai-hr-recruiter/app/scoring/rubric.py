"""Rubric loading and validation.

A rubric is a file, versioned in git, one per role family. Nothing here calls a
model: weights and ladders are the recruiter's, not the system's.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

RUBRIC_DIR = Path(__file__).resolve().parent.parent.parent / "rubrics"
RULE_KINDS = {"evidence", "metric", "document_metric"}
RULE_KEYS = {
    "evidence": {"kind", "level3_min_months", "level3_keywords", "level2_min_months"},
    "metric": {"kind", "level3_min_metric_claims"},
    "document_metric": {"kind", "level3_min_metric_claims", "level2_min_metric_claims"},
}


class RubricError(ValueError):
    pass


@dataclass
class Criterion:
    id: str
    label: str
    weight: int
    must_have: bool
    ladder: dict[int, str]
    rule: dict[str, Any]
    look_for: list[str] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    question: str = ""


@dataclass
class Rubric:
    role: str
    name: str
    version: str
    effective_from: str
    criteria: list[Criterion]
    domain: str = ""
    retired: bool = False
    changelog: str = ""
    path: Path | None = None

    @property
    def total_weight(self) -> int:
        return sum(c.weight for c in self.criteria)

    def criterion(self, criterion_id: str) -> Criterion | None:
        for c in self.criteria:
            if c.id == criterion_id:
                return c
        return None

    def must_haves(self) -> list[Criterion]:
        return [c for c in self.criteria if c.must_have]


def parse_rubric(data: dict, path: Path | None = None) -> Rubric:
    try:
        criteria = [
            Criterion(
                id=str(c["id"]),
                label=str(c["label"]),
                weight=int(c["weight"]),
                must_have=bool(c.get("must_have", False)),
                ladder={int(k): str(v) for k, v in c["ladder"].items()},
                rule=dict(c["rule"]),
                look_for=[str(s) for s in c.get("look_for", [])],
                signals=[str(s) for s in c.get("signals", [])],
                question=str(c.get("question", "")),
            )
            for c in data["criteria"]
        ]
    except (KeyError, TypeError, ValueError) as exc:
        raise RubricError(f"malformed rubric: {exc}") from exc

    rubric = Rubric(
        role=str(data["role"]),
        name=str(data.get("name", data["role"])),
        version=str(data["version"]),
        effective_from=str(data["effective_from"]),
        criteria=criteria,
        domain=str(data.get("domain", "")),
        retired=bool(data.get("retired", False)),
        changelog=str(data.get("changelog", "")),
        path=path,
    )
    problems = validate(rubric)
    if problems:
        raise RubricError(f"{path or rubric.role}: " + "; ".join(problems))
    return rubric


def validate(rubric: Rubric) -> list[str]:
    problems: list[str] = []
    if not rubric.criteria:
        problems.append("no criteria")
    ids = [c.id for c in rubric.criteria]
    if len(ids) != len(set(ids)):
        problems.append("duplicate criterion ids")
    if rubric.total_weight != 100:
        problems.append(f"weights sum to {rubric.total_weight}, must be 100")
    if not rubric.must_haves():
        problems.append("no must-have criterion")
    for c in rubric.criteria:
        if c.weight <= 0:
            problems.append(f"{c.id}: weight must be positive")
        if sorted(c.ladder) != [0, 1, 2, 3]:
            problems.append(f"{c.id}: ladder must define levels 0,1,2,3")
        kind = c.rule.get("kind")
        if kind not in RULE_KINDS:
            problems.append(f"{c.id}: unknown rule kind {kind!r}")
            continue
        extra = set(c.rule) - RULE_KEYS[kind]
        if extra:
            problems.append(f"{c.id}: unsupported rule keys {sorted(extra)}")
        if not c.question:
            problems.append(f"{c.id}: no interview question")
    parts = rubric.version.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        problems.append(f"version {rubric.version!r} is not semver")
    return problems


def load_rubric(path: Path) -> Rubric:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return parse_rubric(data, Path(path))


def load_all(directory: Path | None = None) -> list[Rubric]:
    directory = Path(directory or RUBRIC_DIR)
    rubrics = [load_rubric(p) for p in sorted(directory.glob("*.yaml"))]
    return rubrics


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def active_for_role(role: str, rubrics: list[Rubric] | None = None) -> Rubric | None:
    """Highest non-retired version for a role."""
    rubrics = rubrics if rubrics is not None else load_all()
    candidates = [r for r in rubrics if r.role == role and not r.retired]
    if not candidates:
        return None
    return max(candidates, key=lambda r: _version_key(r.version))


def find(role: str, version: str, rubrics: list[Rubric] | None = None) -> Rubric | None:
    rubrics = rubrics if rubrics is not None else load_all()
    for r in rubrics:
        if r.role == role and r.version == version:
            return r
    return None
