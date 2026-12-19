"""Entry point: `uvicorn app.main:app`."""
from __future__ import annotations

from .review_api import create_app

app = create_app()
