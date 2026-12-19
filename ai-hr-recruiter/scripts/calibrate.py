"""Print the calibration report.

    python3 scripts/calibrate.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.calibration import harness  # noqa: E402
from app.scoring.rubric import load_all  # noqa: E402

SET = ROOT / "data" / "calibration" / "set.json"


def main() -> None:
    rubric = next(r for r in load_all() if r.role == "senior-backend-engineer-python")
    result = harness.run(rubric=rubric, set_path=SET)
    print(result["report"])
    print()
    print(f"run id: {result['run_id']}")


if __name__ == "__main__":
    main()
