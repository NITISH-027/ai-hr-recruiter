"""Put the edge-case resumes through the real pipeline, so the screens have them.

    python3 scripts/seed_edge_cases.py            # add them to the current database
    python3 scripts/seed_edge_cases.py --reset    # wipe var/ first, then seed

Five files, each written for one failure a recruiter actually meets:

    poisoned_resume.txt    a document that instructs the reader
    stuffed_resume.txt     the job advertisement pasted into the CV
    almost_one_away.txt    one must-have away, everything else evidenced
    gap_resume.txt         a two-year gap between dated roles
    scanned_resume.pdf     an image with no text layer

Nothing here is a fixture row: every number on the screen afterwards came out of
intake, extraction and scoring.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import service  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.extraction.resilient import build_model  # noqa: E402
from app.gate import drafts as draft_gate  # noqa: E402
from app.intake import ingest  # noqa: E402
from app.roles import seed_roles  # noqa: E402

ROLE = "senior-backend-engineer-python"
CASES = ROOT / "data" / "edge_cases"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--role", default=ROLE)
    args = parser.parse_args()

    config = settings()
    if args.reset and config.data_dir.exists():
        shutil.rmtree(config.data_dir)
        settings.cache_clear()
        config = settings()

    database = Database(config.database_url)
    database.init_schema()
    config.storage_dir.mkdir(parents=True, exist_ok=True)

    model = build_model(config)
    print(f"database  {config.database_url}")
    print(f"extractor {config.extractor} ({model.model_id})")

    with database.tx() as conn:
        seed_roles(conn)

    fell_back = 0
    for path in sorted(CASES.iterdir()):
        if not path.is_file() or path.stem.endswith("_twin"):
            continue  # the twin exists to prove a score does not move; it is not demo data
        try:
            fell_back += _one(path, database, config, model, args.role)
        except Exception as exc:  # one bad file, or one bad key, must not stop the seed
            print(f"  {path.name:26} skipped: {type(exc).__name__}: {exc}")
    if getattr(model, "fell_back", False):
        print(f"\n  model fell back to {model.model_id}: {model.fallback_reason}")
    print("\nstart the UI with:  python3 -m uvicorn app.ui_api:app --port 8099")
    print("then:               http://localhost:8099/?view=queue")
    return 0


def _one(path: Path, database: Database, config, model, role: str) -> int:
    """Seed one file. Returns 1 when the model fell back for it."""
    before = getattr(model, "fell_back", False)
    with database.tx() as conn:
        result = ingest(conn, role_id=role, filename=path.name, data=path.read_bytes(),
                        storage_dir=config.storage_dir, actor="seed-edge-cases")
        if result.unparseable:
            print(f"  {path.name:26} needs OCR (no text layer) - no score, no ranking")
            return 0
        application = conn.execute("SELECT * FROM application WHERE id = ?",
                                   (result.application_id,)).fetchone()
        rubric = service.rubric_for(conn, application)
        outcome = service.run_extraction(conn, application_id=result.application_id, rubric=rubric,
                                         model=model, actor="seed-edge-cases")
        if outcome.get("quarantined"):
            print(f"  {path.name:26} quarantined: score refused "
                  f"({len(outcome['injection']['findings'])} lines instruct the reader)")
            return 0
        scored = service.run_scoring(conn, application_id=result.application_id, rubric=rubric,
                                     actor="seed-edge-cases")
        card = service.scorecard(conn, result.application_id)
        kind = "interview_invite" if card["must_have_pass"] else "hold"
        try:
            draft_gate.create_draft(conn, application_id=result.application_id, kind=kind, rubric=rubric,
                                    recipient=application["candidate_email"], actor="seed-edge-cases")
        except ValueError:
            pass  # no address on the document: scored and shown, just no draft
        gap = card["gap_facts"]
        print(f"  {path.name:26} score {scored['score']:5}  blocked {scored['blocked_by'] or '-'}"
              f"  stuffed {card['stuffing']['count']}"
              f"  gap {gap.get('longest_months', 0)} months")
        return 1 if (getattr(model, "fell_back", False) and not before) else 0
    print("\nstart the UI with:  python3 -m uvicorn app.ui_api:app --port 8099")
    print("then:               http://localhost:8099/?view=queue")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
