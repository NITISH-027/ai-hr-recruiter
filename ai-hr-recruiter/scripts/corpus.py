"""Run a folder of real resumes through the pipeline: seed a demo, or benchmark.

    # seed one category into the configured database (the demo)
    python3 scripts/corpus.py --dir /path/to/data/data/INFORMATION-TECHNOLOGY --seed

    # benchmark the whole corpus in a throwaway database
    python3 scripts/corpus.py --dir /path/to/data/data

Three numbers come out of a benchmark run and nothing else: wall clock, how many
parsed, how many had no text layer. Nothing is dressed up.

The corpus is real people's CVs, so the UI must be run with
SHORTLIST_MASK_IDENTITY=1 when these rows are on screen: the name becomes a label
derived from the file hash and the email is reduced to its domain.
"""
from __future__ import annotations

import argparse
import pathlib
import shutil
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import service  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.extraction.resilient import build_model  # noqa: E402
from app.gate import drafts as draft_gate  # noqa: E402
from app.intake import ingest  # noqa: E402
from app.roles import seed_roles  # noqa: E402

ROLE = "senior-backend-engineer-python"


def files_under(path: pathlib.Path, limit: int | None) -> list[pathlib.Path]:
    if path.is_file():
        found = [path]
    else:
        found = sorted(p for p in path.rglob("*.pdf") if p.is_file())
    return found[:limit] if limit else found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--seed", action="store_true", help="write into the configured database")
    parser.add_argument("--role", default=ROLE)
    args = parser.parse_args()

    paths = files_under(pathlib.Path(args.dir), args.limit)
    if not paths:
        print("no PDFs found")
        return 1

    config = settings()
    if args.seed:
        database = Database(config.database_url)
        storage = config.storage_dir
    else:
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="corpus-"))
        database = Database(f"sqlite:///{tmp / 'bench.db'}")
        storage = tmp / "storage"
    database.init_schema()
    storage.mkdir(parents=True, exist_ok=True)

    model = build_model(config)
    with database.tx() as conn:
        seed_roles(conn)

    parsed = 0
    no_text = 0
    failed = 0
    no_address = 0
    scores: list[float] = []
    started = time.perf_counter()
    for index, path in enumerate(paths, 1):
        try:
            with database.tx() as conn:
                result = ingest(conn, role_id=args.role, filename=f"{path.parent.name}-{path.name}",
                                data=path.read_bytes(), storage_dir=storage, actor="corpus")
                if result.unparseable:
                    no_text += 1
                    continue
                parsed += 1
                application = conn.execute("SELECT * FROM application WHERE id = ?",
                                           (result.application_id,)).fetchone()
                rubric = service.rubric_for(conn, application)
                outcome = service.run_extraction(conn, application_id=result.application_id,
                                                 rubric=rubric, model=model, actor="corpus")
                if outcome.get("quarantined"):
                    continue
                scored = service.run_scoring(conn, application_id=result.application_id,
                                             rubric=rubric, actor="corpus")
                scores.append(scored["score"])
                if args.seed:
                    card = service.scorecard(conn, result.application_id)
                    kind = "interview_invite" if card["must_have_pass"] else "hold"
                    try:
                        draft_gate.create_draft(conn, application_id=result.application_id, kind=kind,
                                                rubric=rubric, recipient=application["candidate_email"],
                                                actor="corpus")
                    except ValueError:
                        no_address += 1
        except Exception as exc:  # one bad file must not stop the run
            failed += 1
            print(f"  failed {path.name}: {type(exc).__name__}: {exc}")
        if index % 200 == 0:
            print(f"  {index}/{len(paths)} … {time.perf_counter() - started:.1f}s")

    elapsed = time.perf_counter() - started
    print()
    print(f"files            {len(paths)}")
    print(f"wall clock       {elapsed:.1f}s  ({elapsed / len(paths) * 1000:.0f} ms per file)")
    print(f"parsed           {parsed}")
    print(f"no text layer    {no_text}")
    print(f"failed           {failed}")
    if args.seed:
        print(f"no email on file {no_address}  (scored and shown, no draft)")
    if scores:
        scores.sort()
        print(f"scored           {len(scores)}  median {scores[len(scores) // 2]:.1f}  "
              f"min {scores[0]:.1f}  max {scores[-1]:.1f}")
    if not args.seed:
        shutil.rmtree(pathlib.Path(database.path).parent, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
