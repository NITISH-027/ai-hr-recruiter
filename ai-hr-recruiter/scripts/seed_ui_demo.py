"""Put the demo corpus through the real pipeline, so the UI has real rows to show.

    python3 scripts/seed_ui_demo.py            # seed var/recruiter.db if it is empty
    python3 scripts/seed_ui_demo.py --reset    # wipe var/ first, then seed

This runs intake, extraction and scoring for every file in data/demo_resumes. It
uses the configured extractor: the offline one when GEMINI_API_KEY is unset, the
Gemini one when it is set. No fixture data and no hand-written scores: every
number in the UI afterwards came from this run and is stored in the database.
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
from app.gate import drafts as draft_gate  # noqa: E402
from app.db import Database  # noqa: E402
from app.extraction.resilient import build_model  # noqa: E402
from app.intake import ingest_folder  # noqa: E402
from app.roles import seed_roles  # noqa: E402
from app.scoring.rubric import load_all  # noqa: E402

ROLE = "senior-backend-engineer-python"
DEMO_DATA = ROOT / "data" / "demo_resumes"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset", action="store_true", help="delete the data directory first")
    parser.add_argument("--role", default=ROLE)
    args = parser.parse_args()

    config = settings()
    if args.reset:
        if config.data_dir.exists():
            shutil.rmtree(config.data_dir)
            print(f"removed {config.data_dir}")
        settings.cache_clear()
        config = settings()

    database = Database(config.database_url)
    database.init_schema()
    config.storage_dir.mkdir(parents=True, exist_ok=True)

    model = build_model(config)
    print(f"database {config.database_url}")
    print(f"extractor {config.extractor} ({model.model_id})")

    with database.tx() as conn:
        seed_roles(conn)
        existing = conn.execute("SELECT COUNT(*) AS n FROM application").fetchone()["n"]
        if existing and not args.reset:
            print(f"{existing} applications already in the database; nothing to do (use --reset to rebuild)")
            return 0

        outcome = ingest_folder(conn, role_id=args.role, folder=DEMO_DATA,
                                storage_dir=config.storage_dir)
        print(f"intake scanned {outcome['scanned']}, applications {len(outcome['results'])}, "
              f"skipped {len(outcome['skipped'])}")

        print(f"{'candidate':<20}{'score':>7}  {'must-haves':<34}{'claims':>7}{'dropped':>8}  state")
        print("-" * 96)
        for item in outcome["results"]:
            application = conn.execute("SELECT * FROM application WHERE id = ?",
                                       (item.application_id,)).fetchone()
            rubric = service.rubric_for(conn, application)
            service.run_extraction(conn, application_id=item.application_id, rubric=rubric, model=model)
            service.run_scoring(conn, application_id=item.application_id, rubric=rubric)
            card = service.scorecard(conn, item.application_id)
            kept = conn.execute("SELECT COUNT(*) AS n FROM claim WHERE application_id = ? AND dropped = 0",
                                (item.application_id,)).fetchone()["n"]
            dropped = conn.execute("SELECT COUNT(*) AS n FROM claim WHERE application_id = ? AND dropped = 1",
                                   (item.application_id,)).fetchone()["n"]
            verdict = "pass" if card["must_have_pass"] else "BLOCKED: " + ",".join(card["blocked_by"])
            kind = "interview_invite" if card["must_have_pass"] else "hold"
            draft_gate.create_draft(conn, application_id=item.application_id, kind=kind, rubric=rubric,
                                    recipient=application["candidate_email"], actor="seed-demo")
            print(f"{item.filename.split('.')[0]:<20}{card['score']:>7.1f}  {verdict:<34}"
                  f"{kept:>7}{dropped:>8}  {card['state']}  draft: {kind}")

    print()
    print("start the UI with:  python3 -m uvicorn app.ui_api:app --port 8099")
    print("then open:          http://localhost:8099/?view=today")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
