from __future__ import annotations

from datetime import datetime, timedelta, timezone


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat(timespec="seconds")


def parse(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def plus_hours(hours: int, base: datetime | None = None) -> str:
    return iso((base or now()) + timedelta(hours=hours))


def is_past(value: str, at: datetime | None = None) -> bool:
    return parse(value) <= (at or now())
