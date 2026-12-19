"""Delete applications past the retention window.

    python3 scripts/purge.py             # delete them
    python3 scripts/purge.py --dry-run   # say what would go, delete nothing

Prints ids, counts and dates. Never a name, an address or a document's text.
The window comes from RETENTION_DAYS (default 180); --days overrides it once.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    from app.config import settings
    from app.db import Database
    from app.retention import purge

    parser = argparse.ArgumentParser(description="Delete applications past the retention window.")
    parser.add_argument("--days", type=int, default=None,
                        help="window in days; defaults to RETENTION_DAYS (180)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be deleted, change nothing")
    args = parser.parse_args(argv)

    config = settings()
    days = args.days if args.days is not None else config.retention_days
    database = Database(config.database_url)
    database.init_schema()
    with database.tx() as conn:
        report = purge(conn, config, days, dry_run=args.dry_run)
    print(json.dumps(report, indent=2))
    print(f"{'would delete' if args.dry_run else 'deleted'} {report['deleted']} of "
          f"{report['matched']} application(s) older than {days} days")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
