from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("APP_ENV", "dev")
os.environ.setdefault("EXTRACTOR", "stub")
os.environ.setdefault("REVIEW_API_TOKEN", "test-review-token")
os.environ.setdefault("MAILER_TOKEN", "test-mailer-token")
os.environ.setdefault("RETELL_WEBHOOK_SECRET", "test-retell-secret")

from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.extraction.model import StubExtractionModel  # noqa: E402
from app.gate.transport import ConsoleTransport  # noqa: E402
from app.mailer import create_app as create_mailer_app  # noqa: E402
from app.review_api import create_app  # noqa: E402
from app.roles import seed_roles  # noqa: E402
from app.scoring.rubric import load_all  # noqa: E402

ROLE = "senior-backend-engineer-python"
REVIEW_AUTH = {"Authorization": "Bearer test-review-token"}
MAILER_AUTH = {"Authorization": "Bearer test-mailer-token"}
DEMO = ROOT / "data" / "demo_resumes"


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        data_dir=tmp_path,
        extractor="stub",
        gemini_model="gemini-2.5-flash",
        gemini_api_key=None,
        review_token="test-review-token",
        mailer_token="test-mailer-token",
        retell_webhook_secret="test-retell-secret",
        approval_ttl_hours=72,
        app_env="dev",
        dev_tokens_generated=False,
    )


@pytest.fixture
def env(tmp_path):
    settings = make_settings(tmp_path)
    database = Database(settings.database_url)
    database.init_schema()
    with database.tx() as conn:
        seed_roles(conn)
    return SimpleNamespace(settings=settings, db=database, model=StubExtractionModel(),
                           tmp=tmp_path, rubric=load_all()[0])


@pytest.fixture
def review(env):
    app = create_app(env.settings, env.db)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def mailer(env):
    transport = ConsoleTransport(env.tmp / "outbox" / "sent.jsonl")
    app = create_mailer_app(env.settings, env.db, transport)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def outbox(env):
    return env.tmp / "outbox" / "sent.jsonl"


def upload(client, path: Path, role: str = ROLE, email: str | None = None) -> dict:
    data = {"role_id": role}
    if email:
        data["candidate_email"] = email
    response = client.post(
        "/applications",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
        data=data,
        headers=REVIEW_AUTH,
    )
    assert response.status_code == 201, response.text
    return response.json()


def to_review(client, path: Path, role: str = ROLE) -> str:
    """Upload, extract and score one resume; return the application id."""
    application_id = upload(client, path, role)["application_id"]
    assert client.post(f"/applications/{application_id}/extract", headers=REVIEW_AUTH).status_code == 200
    assert client.post(f"/applications/{application_id}/score", headers=REVIEW_AUTH).status_code == 200
    return application_id
