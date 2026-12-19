"""Cold boot: seed an empty database once, and only once.

The free instance has no disk, so this runs after every sleep and every deploy.
Two properties matter: an empty database gets the demo, and a database with rows
is left alone.
"""
from __future__ import annotations

from app.bootstrap import seed_if_empty


def test_an_empty_database_is_seeded(env):
    result = seed_if_empty(env.settings)
    assert result["seeded"] is True
    assert result["scored"] >= 5
    assert result["quarantined"] == 1          # the poisoned fixture
    assert result["needs_ocr"] == 1            # the scanned fixture
    with env.db.read() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM application").fetchone()["n"] >= 7


def test_a_second_boot_changes_nothing(env):
    seed_if_empty(env.settings)
    with env.db.read() as conn:
        before = conn.execute("SELECT COUNT(*) AS n FROM application").fetchone()["n"]
    again = seed_if_empty(env.settings)
    assert again["seeded"] is False
    assert again["applications"] == before
    with env.db.read() as conn:
        after = conn.execute("SELECT COUNT(*) AS n FROM application").fetchone()["n"]
    assert after == before


def test_the_seeded_state_has_the_screens_the_demo_needs(env):
    seed_if_empty(env.settings)
    with env.db.read() as conn:
        states = {row["state"] for row in conn.execute("SELECT state FROM application").fetchall()}
    assert "awaiting_review" in states
    assert "quarantined" in states
    assert "needs_ocr" in states
