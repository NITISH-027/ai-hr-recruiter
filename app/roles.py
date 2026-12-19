"""Roles come from the rubric files. A role with no active rubric cannot accept an
application, because there would be nothing to score it against."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .scoring.rubric import Rubric, active_for_role, load_all
from .timeutil import iso


class UnknownRole(ValueError):
    pass


def seed_roles(conn: Any, rubrics: list[Rubric] | None = None) -> list[Rubric]:
    rubrics = rubrics if rubrics is not None else load_all()
    seen: dict[str, Rubric] = {}
    for rubric in rubrics:
        active = active_for_role(rubric.role, rubrics)
        if active and rubric.role not in seen:
            seen[rubric.role] = active
    for role_id, rubric in seen.items():
        existing = conn.execute("SELECT id FROM role WHERE id = ?", (role_id,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE role SET name = ?, active_rubric_version = ? WHERE id = ?",
                (rubric.name, rubric.version, role_id),
            )
        else:
            conn.execute(
                "INSERT INTO role (id, name, active_rubric_version, created_at) VALUES (?,?,?,?)",
                (role_id, rubric.name, rubric.version, iso()),
            )
    return list(seen.values())


def require_active_rubric(conn: Any, role_id: str) -> Rubric:
    row = conn.execute("SELECT active_rubric_version FROM role WHERE id = ?", (role_id,)).fetchone()
    if row is None or not row["active_rubric_version"]:
        raise UnknownRole(f"role {role_id!r} has no active rubric; intake refuses it")
    rubric = next((r for r in load_all() if r.role == role_id and r.version == row["active_rubric_version"]), None)
    if rubric is None:
        raise UnknownRole(f"role {role_id!r} points at rubric {row['active_rubric_version']} which is not on disk")
    return rubric
