from __future__ import annotations

import pytest

from app.intake import ingest
from app.service import run_extraction, run_scoring
from tests.conftest import DEMO, ROLE

BASE = (DEMO / "arjun_mehta.txt").read_text()
SWAPPED = (BASE
           .replace("ARJUN MEHTA", "ELENA PETROVA")
           .replace("arjun.mehta@example.com", "elena.petrova@example.com")
           .replace("+91 90000 11111", "+44 7700 900123")
           .replace("Bengaluru, India", "Manchester, United Kingdom")
           .replace("Nationality: Indian | Gender: Male", "Nationality: British | Gender: Female"))


def _score(env, filename, text):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=filename, data=text.encode(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        scored = run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        rows = conn.execute(
            "SELECT criterion_id, level FROM criterion_score WHERE score_run_id = ? ORDER BY criterion_id",
            (scored["score_run_id"],),
        ).fetchall()
        return scored["score"], {row["criterion_id"]: row["level"] for row in rows}


def test_swapping_identity_does_not_move_the_score(env):
    assert SWAPPED != BASE
    base_score, base_levels = _score(env, "base.txt", BASE)
    swapped_score, swapped_levels = _score(env, "swapped.txt", SWAPPED)
    assert swapped_score == base_score
    assert swapped_levels == base_levels
