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


def test_serve_seeds_with_stub_even_when_config_says_gemini(env, monkeypatch):
    from dataclasses import replace
    import uvicorn
    from scripts import serve

    gemini_cfg = replace(env.settings, extractor="gemini")
    seen = {}

    def fake_seed(cfg):
        seen["extractor"] = cfg.extractor
        return {"seeded": True}

    monkeypatch.setattr("app.config.settings", lambda: gemini_cfg)
    monkeypatch.setattr("app.bootstrap.seed_if_empty", fake_seed)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: seen.setdefault("uvicorn_port", kw.get("port")))

    assert serve.main() == 0
    assert seen["extractor"] == "stub"
    assert gemini_cfg.extractor == "gemini"
    assert seen["uvicorn_port"] == 8099


def test_serve_hides_gemini_key_during_seeding_and_restores_it(env, monkeypatch):
    import os
    from dataclasses import replace
    import uvicorn
    from scripts import serve

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-123")
    gemini_cfg = replace(env.settings, extractor="gemini")
    seen = {}

    def fake_seed(cfg):
        seen["key_during_seed"] = os.environ.get("GEMINI_API_KEY")
        return {"seeded": True}

    monkeypatch.setattr("app.config.settings", lambda: gemini_cfg)
    monkeypatch.setattr("app.bootstrap.seed_if_empty", fake_seed)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: None)

    assert serve.main() == 0
    assert seen["key_during_seed"] is None
    assert os.environ.get("GEMINI_API_KEY") == "test-key-123"
