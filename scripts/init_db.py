"""Create an empty database: schema plus the roles that already have a rubric.

    python3 scripts/init_db.py            # create var/recruiter.db if missing
    python3 scripts/init_db.py --reset    # delete var/ first

Use this when you want to walk the flow from a blank slate: paste a JD, review
the rubric, drop resumes. `scripts/seed_ui_demo.py` is the other one: it fills
the database with the eight demo resumes so the shortlist has something in it.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.roles import seed_roles  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset", action="store_true", help="delete the data directory first")
    args = parser.parse_args()

    config = settings()
    if args.reset and config.data_dir.exists():
        shutil.rmtree(config.data_dir)
        print(f"removed {config.data_dir}")
        settings.cache_clear()
        config = settings()

    database = Database(config.database_url)
    database.init_schema()
    config.storage_dir.mkdir(parents=True, exist_ok=True)
    with database.tx() as conn:
        roles = seed_roles(conn)
    print(f"database {config.database_url}")
    print(f"roles    {', '.join(f'{r.role}@{r.version}' for r in roles) or 'none'}")
    print("start the UI with:  python3 -m uvicorn app.ui_api:app --port 8099")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
