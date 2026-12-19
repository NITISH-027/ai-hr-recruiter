"""The start command for a hosted instance.

    python3 scripts/serve.py

Seeds the demo if the database is empty (SHORTLIST_AUTOSEED=0 turns that off),
then serves the app on $PORT. On Render's free tier the filesystem is ephemeral,
so this runs again after every sleep and every deploy: it is idempotent by design
and never touches a database that already has rows.
"""
from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    from app.bootstrap import seed_if_empty
    from app.config import settings

    config = settings()
    if os.environ.get("SHORTLIST_AUTOSEED", "1").strip() != "0":
        saved_key = os.environ.pop("GEMINI_API_KEY", None)
        try:
            print("bootstrap:", seed_if_empty(replace(config, extractor="stub")))
        except Exception as exc:  # a failed seed must not stop the server starting
            print(f"bootstrap failed, serving anyway: {type(exc).__name__}: {exc}")
        finally:
            if saved_key is not None:
                os.environ["GEMINI_API_KEY"] = saved_key

    import uvicorn

    port = int(os.environ.get("PORT", "8099"))
    uvicorn.run("app.ui_api:app", host="0.0.0.0", port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
