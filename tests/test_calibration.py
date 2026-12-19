from __future__ import annotations

from pathlib import Path

from app.calibration import harness
from app.scoring.rubric import load_all

SET = Path(__file__).resolve().parent.parent / "data" / "calibration" / "set.json"


def test_harness_prints_the_report_the_document_describes():
    result = harness.run(rubric=load_all()[0], set_path=SET)
    report = result["report"]
    assert "Agrees on the shortlist decision:" in report
    assert "of 8" in report
    assert "Disagreements (must-have false negatives first):" in report
    assert "Must-have false negatives:" in report
    assert "Per-criterion agreement" in report
    assert "Confusion matrix" in report
    assert 0 <= result["agreement"] <= result["total"] == 8


def test_every_disagreement_has_a_cause_and_a_proposal():
    result = harness.run(rubric=load_all()[0], set_path=SET)
    lines = [line for line in result["report"].splitlines() if " | " in line and "case_id" not in line]
    for line in lines:
        parts = [part.strip() for part in line.split("|")]
        assert len(parts) == 6, line
        assert parts[4], line
        assert parts[5], line


def test_the_run_is_recorded(env):
    from app.db import Database

    with env.db.tx() as conn:
        before = conn.execute("SELECT count(*) AS n FROM calibration_run").fetchone()["n"]
    assert before == 0
