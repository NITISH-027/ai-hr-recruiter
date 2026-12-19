"""Calibration: does the scorer agree with the recruiter?

The report is the sentence the document asks for: "agrees on N of M, and here are
the ones it missed". With a synthetic set the number measures the harness, not
the scorer; the report says so.
"""
from __future__ import annotations

import json
import tempfile
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from ..db import Database
from ..extraction.extractor import extract_application
from ..extraction.model import ExtractionModel, StubExtractionModel
from ..intake import ingest
from ..roles import seed_roles
from ..scoring.rubric import Rubric, load_all
from ..scoring.scorer import compute
from ..textmatch import contains_term
from ..timeutil import iso

SHORTLIST_THRESHOLD = 60.0
HOLD_THRESHOLD = 45.0
DECISIONS = ("shortlist", "hold", "no")


def system_decision(must_have_pass: bool, score: float) -> str:
    """Queue ordering, not rejection. Nothing here sends anything to anyone."""
    if must_have_pass and score >= SHORTLIST_THRESHOLD:
        return "shortlist"
    return "hold" if score >= HOLD_THRESHOLD else "no"


def _classify(label: int, system: float, criterion, document_text: str) -> tuple[str, str]:
    if label == system:
        return "agree", "nothing"
    term_present = any(contains_term(document_text, term) for term in criterion.look_for)
    if system <= 1 and label >= 2 and term_present:
        # The quote existed in the document and was not turned into evidence.
        return "extraction miss", "prompt edit"
    if abs(label - system) == 1:
        return "rubric ambiguity", "rubric edit"
    return "unclassified (needs a second labeler)", "human triage"


def run(
    *,
    rubric: Rubric,
    set_path: Path,
    model: ExtractionModel | None = None,
    set_id: str | None = None,
) -> dict:
    payload = json.loads(Path(set_path).read_text(encoding="utf-8"))
    set_id = set_id or payload.get("set_id", "calibration-v1")
    cases = payload["cases"]
    model = model or StubExtractionModel()
    storage = Path(tempfile.mkdtemp(prefix="calibration-"))
    db = Database(f"sqlite:///{storage / 'calibration.db'}")
    db.init_schema()

    per_criterion: dict[str, list[tuple[int, float]]] = defaultdict(list)
    disagreements: list[dict] = []
    decision_pairs: list[tuple[str, str, str]] = []
    decision_disagreements: list[dict] = []
    must_have_totals = 0
    must_have_found = 0

    with db.tx() as conn:
        seed_roles(conn, load_all())
        for case in cases:
            path = (Path(set_path).parent / case["file"]).resolve()
            result = ingest(conn, role_id=rubric.role, filename=path.name, data=path.read_bytes(),
                            storage_dir=storage / "files", actor="calibration")
            outcome = extract_application(conn, application_id=result.application_id, rubric=rubric, model=model)
            document = conn.execute("SELECT * FROM document WHERE id = ?", (result.document_id,)).fetchone()
            scored = compute(rubric, outcome.claims, document["text"])
            levels = {c.criterion_id: c.level for c in scored.criteria}
            decision = system_decision(scored.must_have_pass, scored.score)
            decision_pairs.append((case["case_id"], case["decision"], decision))
            if case["decision"] != decision:
                decision_disagreements.append({
                    "case_id": case["case_id"], "criterion_id": "(decision)",
                    "label": case["decision"], "system": decision,
                    "cause": "score threshold" if all(
                        int(case["labels"].get(c.id, 0)) == float(levels.get(c.id, 0)) for c in rubric.criteria
                    ) else "criterion disagreement",
                    "proposed": "rubric edit or threshold review", "must_have": False,
                })

            for criterion in rubric.criteria:
                label = int(case["labels"].get(criterion.id, 0))
                got = float(levels.get(criterion.id, 0))
                per_criterion[criterion.id].append((label, got))
                if label != got:
                    cause, proposed = _classify(label, got, criterion, document["text"])
                    disagreements.append({
                        "case_id": case["case_id"], "criterion_id": criterion.id,
                        "label": label, "system": got, "cause": cause, "proposed": proposed,
                        "must_have": criterion.must_have,
                    })
                if criterion.must_have:
                    must_have_totals += 1
                    if label >= 2 and got >= 2:
                        must_have_found += 1

    agreement = sum(1 for _, label, system in decision_pairs if label == system)
    total = len(decision_pairs)
    matrix: dict[str, Counter] = defaultdict(Counter)
    for _, label, system in decision_pairs:
        matrix[label][system] += 1

    criterion_lines = []
    for criterion in rubric.criteria:
        pairs = per_criterion.get(criterion.id, [])
        exact = sum(1 for label, got in pairs if label == got)
        within = sum(1 for label, got in pairs if abs(label - got) <= 1)
        criterion_lines.append({
            "criterion_id": criterion.id, "label": criterion.label, "cases": len(pairs),
            "exact": exact, "within_one": within,
        })

    must_have_false_negatives = [
        d for d in disagreements if d["must_have"] and d["label"] >= 2 and d["system"] < 2
    ]
    unexplained = [d for d in disagreements if d["cause"].startswith("unclassified")]

    lines: list[str] = []
    lines.append(f"Calibration run — rubric {rubric.role}@{rubric.version}")
    lines.append(f"Frozen set: {set_id} ({total} cases)")
    if payload.get("synthetic", True):
        lines.append("NOTE: this set is synthetic and hand-labelled. The number measures the harness,")
        lines.append("not the scorer. The 43/50 bar needs 50 real applications labelled blind.")
    lines.append("")
    lines.append(f"Agrees on the shortlist decision: {agreement} of {total} ({agreement / total:.1%})")
    lines.append(f"Bar: 43 of 50 (86.0%) — {'met' if total >= 50 and agreement / total >= 0.86 else 'not measurable on this set' if total < 50 else 'not met'}")
    lines.append("")
    lines.append("Confusion matrix (label -> system):")
    header = "  label\\system".ljust(16) + "".join(d.rjust(12) for d in DECISIONS)
    lines.append(header)
    for label in DECISIONS:
        row = "  " + label.ljust(14) + "".join(str(matrix[label][d]).rjust(12) for d in DECISIONS)
        lines.append(row)
    lines.append("")
    lines.append("Per-criterion agreement (exact / within one level):")
    for item in criterion_lines:
        lines.append(
            f"  {item['criterion_id']:<14} {item['exact']}/{item['cases']} exact, "
            f"{item['within_one']}/{item['cases']} within one"
        )
    lines.append("")
    lines.append(f"Must-have evidence recall: {must_have_found} of {must_have_totals} must-have labels found")
    lines.append(f"Must-have false negatives: {len(must_have_false_negatives)} (reported first below)")
    lines.append("")
    lines.append("Disagreements (must-have false negatives first):")
    lines.append("  case_id | criterion | label | system | cause | proposed")
    ordered = (must_have_false_negatives
               + decision_disagreements
               + [d for d in disagreements if d not in must_have_false_negatives])
    if not ordered:
        lines.append("  none")
    for item in ordered:
        system_value = item["system"]
        system_text = f"{system_value:g}" if isinstance(system_value, (int, float)) else str(system_value)
        lines.append(
            f"  {item['case_id']} | {item['criterion_id']} | {item['label']} | {system_text} | "
            f"{item['cause']} | {item['proposed']}"
        )
    lines.append("")
    lines.append(f"Unexplained disagreement cases: {len(unexplained)}")

    report = "\n".join(lines)
    run_id = str(uuid.uuid4())
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO calibration_run (id, set_id, rubric_version, agreement, total, report, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (run_id, set_id, rubric.version, agreement, total, report, iso()),
        )
    return {
        "run_id": run_id,
        "set_id": set_id,
        "rubric_version": rubric.version,
        "agreement": agreement,
        "total": total,
        "report": report,
    }
