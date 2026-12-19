"""Seed the demo on an empty database, once.

Called by scripts/serve.py on boot. Three rules:

1. It only runs when there are no applications. A restart never duplicates a row
   and never touches a reviewer's work mid-session.
2. It goes through the same intake, extraction and scoring as any upload, so what
   the judge sees on a cold start is the product doing its job, not fixture rows.
3. It seeds what ships in the repo: the five edge-case fixtures and the demo
   resumes. The Kaggle batch is seeded only when its folder is present, because
   118 MB of PDFs does not belong in a git repository.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import service
from .config import Settings
from .db import Database
from .extraction.resilient import build_model
from .gate import drafts as draft_gate
from .intake import ingest
from .roles import seed_roles

ROOT = Path(__file__).resolve().parent.parent
ROLE = "senior-backend-engineer-python"


def _model(settings: Settings) -> Any:
    return build_model(settings)


def _files(settings: Settings) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    for folder in (ROOT / "data" / "edge_cases", ROOT / "data" / "demo_resumes"):
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.is_file() and not path.stem.endswith("_twin"):
                    out.append((path.name, path.read_bytes()))
    corpus = os.environ.get("SHORTLIST_CORPUS_DIR", "").strip()
    limit = int(os.environ.get("SHORTLIST_CORPUS_LIMIT", "120"))
    if corpus and Path(corpus).is_dir():
        pdfs = sorted(p for p in Path(corpus).rglob("*.pdf") if p.is_file())[:limit]
        for path in pdfs:
            out.append((f"{path.parent.name}-{path.name}", path.read_bytes()))
    return out


def seed_if_empty(settings: Settings) -> dict:
    database = Database(settings.database_url)
    database.init_schema()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    with database.tx() as conn:
        seed_roles(conn)
        existing = conn.execute("SELECT COUNT(*) AS n FROM application").fetchone()["n"]
    if existing:
        return {"seeded": False, "applications": existing, "reason": "the database already has rows"}

    model = _model(settings)
    files = _files(settings)
    counts = {"seeded": True, "files": len(files), "scored": 0, "quarantined": 0,
              "needs_ocr": 0, "no_draft": 0, "failed": 0}
    for filename, data in files:
        try:
            with database.tx() as conn:
                result = ingest(conn, role_id=ROLE, filename=filename, data=data,
                                storage_dir=settings.storage_dir, actor="bootstrap")
                if result.unparseable:
                    counts["needs_ocr"] += 1
                    continue
                application = conn.execute("SELECT * FROM application WHERE id = ?",
                                           (result.application_id,)).fetchone()
                rubric = service.rubric_for(conn, application)
                outcome = service.run_extraction(conn, application_id=result.application_id,
                                                 rubric=rubric, model=model, actor="bootstrap")
                if outcome.get("quarantined"):
                    counts["quarantined"] += 1
                    continue
                service.run_scoring(conn, application_id=result.application_id, rubric=rubric,
                                    actor="bootstrap")
                counts["scored"] += 1
                card = service.scorecard(conn, result.application_id)
                kind = "interview_invite" if card["must_have_pass"] else "hold"
                try:
                    draft_gate.create_draft(conn, application_id=result.application_id, kind=kind,
                                            rubric=rubric, recipient=application["candidate_email"],
                                            actor="bootstrap")
                except ValueError:
                    counts["no_draft"] += 1
        except Exception as exc:  # one bad file must not stop a cold boot
            counts["failed"] += 1
            print(f"bootstrap: {filename}: {type(exc).__name__}: {exc}")

    # Seed a prior run (answered) + a current run over the unusual batch so the
    # bare URL shows: a non-default plan (request_ocr + escalate_to_reviewer),
    # the carry-forward memory line, and a critic revision in the log.
    from . import agent
    try:
        with database.tx() as conn:
            prior = agent.create_run(
                conn, role_id=ROLE,
                goal="Initial screening pass for this role",
            )
            prior_exec = agent.execute(conn, run_id=prior["id"], model=model, actor="bootstrap")
            first_q = True
            while prior_exec["status"] == "waiting_for_answer":
                q = next(x for x in prior_exec["questions"] if not x["answer"])
                reason = ("Candidate mentions Postgres in production; keep level"
                          if first_q else "")
                first_q = False
                agent.questions.answer(
                    conn, run_id=prior["id"], question_id=q["id"],
                    answer_kind="evidences", text=reason, reviewer="bootstrap",
                )
                prior_exec = agent.execute(conn, run_id=prior["id"], model=model, actor="bootstrap")

            run = agent.create_run(
                conn, role_id=ROLE,
                goal="shortlist 3 for this role",
            )
            finished = agent.execute(conn, run_id=run["id"], model=model, actor="bootstrap")
            while finished["status"] == "waiting_for_answer":
                q = next(x for x in finished["questions"] if not x["answer"])
                agent.questions.answer(
                    conn, run_id=run["id"], question_id=q["id"],
                    answer_kind="evidences", text="", reviewer="bootstrap",
                )
                finished = agent.execute(conn, run_id=run["id"], model=model, actor="bootstrap")
        counts["run"] = finished["status"]
    except Exception as exc:
        counts["run"] = f"failed: {type(exc).__name__}"
        print(f"the seeded run did not finish: {type(exc).__name__}: {exc}")
    return counts


def main() -> int:
    from .config import settings

    print(json.dumps(seed_if_empty(settings()), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
