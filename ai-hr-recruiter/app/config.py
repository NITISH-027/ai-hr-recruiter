"""Configuration. No secret is ever written to a file or a log."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    extractor: str
    gemini_model: str
    gemini_api_key: str | None
    review_token: str
    mailer_token: str
    retell_webhook_secret: str
    approval_ttl_hours: int
    app_env: str
    dev_tokens_generated: bool
    retention_days: int = 180
    purge_on_start: bool = True

    @property
    def storage_dir(self) -> Path:
        return self.data_dir / "storage"


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number of days, got {raw!r}") from None
    if value < 1:
        raise ConfigError(f"{name} must be at least 1, got {value}")
    return value


def _build() -> Settings:
    app_env = os.environ.get("APP_ENV", "dev").strip().lower()
    data_dir = Path(os.environ.get("DATA_DIR", REPO_ROOT / "var"))
    database_url = os.environ.get("DATABASE_URL", f"sqlite:///{data_dir / 'recruiter.db'}")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip() or None
    extractor = os.environ.get("EXTRACTOR", "").strip().lower()
    if not extractor:
        extractor = "gemini" if api_key else "stub"
    if extractor not in ("stub", "gemini"):
        raise ConfigError(f"EXTRACTOR must be 'stub' or 'gemini', got {extractor!r}")
    if extractor == "gemini" and not api_key:
        # A missing key is a stale environment, not a reason to refuse to boot:
        # the demo still has to run. Say so once, loudly, and use the stub.
        print("[config] EXTRACTOR=gemini but GEMINI_API_KEY is empty; using the deterministic "
              "extractor for this run.")
        extractor = "stub"

    review = os.environ.get("REVIEW_API_TOKEN", "").strip()
    mailer = os.environ.get("MAILER_TOKEN", "").strip()
    generated = False
    if not review or not mailer:
        if app_env != "dev":
            raise ConfigError("REVIEW_API_TOKEN and MAILER_TOKEN must be set outside dev")
        # Dev only: ephemeral, per-process, never written anywhere.
        review = review or "dev-review-" + secrets.token_hex(12)
        mailer = mailer or "dev-mailer-" + secrets.token_hex(12)
        generated = True
    if review == mailer:
        raise ConfigError("REVIEW_API_TOKEN and MAILER_TOKEN must be different credentials")

    secret = os.environ.get("RETELL_WEBHOOK_SECRET", "").strip()
    if not secret:
        if app_env != "dev":
            raise ConfigError("RETELL_WEBHOOK_SECRET must be set outside dev")
        secret = "dev-retell-" + secrets.token_hex(12)

    return Settings(
        database_url=database_url,
        data_dir=data_dir,
        extractor=extractor,
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        gemini_api_key=api_key,
        review_token=review,
        mailer_token=mailer,
        retell_webhook_secret=secret,
        approval_ttl_hours=int(os.environ.get("APPROVAL_TTL_HOURS", "72")),
        app_env=app_env,
        retention_days=_int_env("RETENTION_DAYS", 180),
        purge_on_start=os.environ.get("PURGE_ON_START", "1").strip().lower() not in ("0", "false", "no"),
        dev_tokens_generated=generated,
    )


@lru_cache(maxsize=1)
def settings() -> Settings:
    return _build()


def reset_settings_cache() -> None:
    settings.cache_clear()
