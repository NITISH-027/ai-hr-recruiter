"""The mailer. Separate service, separate credential, send capability only.

It reads approvals written by the review API. It cannot create one, it cannot
score, and it never decides anything. The graph cannot reach it.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException

from .auth import require_token
from .config import Settings, settings as load_settings
from .db import Database
from .gate import sends
from .gate.transport import ConsoleTransport
from .models import SendOut, SendRequest

REVIEW_ROOT = Path(__file__).resolve().parent.parent


def create_app(settings: Settings | None = None, db: Database | None = None,
               transport: Any | None = None) -> FastAPI:
    settings = settings or load_settings()
    database = db or Database(settings.database_url)
    transport = transport or ConsoleTransport(settings.data_dir / "outbox" / "sent.jsonl")
    app = FastAPI(title="AI HR Recruiter — mailer", version="1.0.0",
                  description="Sends one approved message. Cannot approve.")
    app.state.settings = settings
    app.state.db = database
    mailer = require_token(settings.mailer_token, "mailer")

    @app.on_event("startup")
    def _startup() -> None:
        database.init_schema()

    def _conn():
        with database.tx() as conn:
            yield conn

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "mailer"}

    @app.post("/sends", response_model=SendOut)
    def send_message(body: SendRequest, _: str = Depends(mailer), conn: Any = Depends(_conn)) -> SendOut:
        try:
            outcome = sends.send(conn, approval_id=body.approval_id, transport=transport)
        except sends.SendRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return SendOut(
            id=outcome.send_id, approval_id=outcome.approval_id, draft_id=outcome.draft_id,
            message_id=outcome.message_id, sent_at=outcome.sent_at,
            provider_response=outcome.provider_response, idempotent_replay=outcome.idempotent_replay,
        )

    return app
