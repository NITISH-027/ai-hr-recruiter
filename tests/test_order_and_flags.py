"""Order independence, and the flag path through the UI adapter.

The order test is the answer to the best-documented failure of every "feed the
pile to a model and let it rank" tool: position bias. Here each resume is scored
alone against the rubric, so the order the files arrive in cannot change a
number, and neither can the company a resume keeps.
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import DEMO, ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"
BATCH = ["arjun_mehta.txt", "fatima_sheikh.pdf", "rohit_verma.pdf", "priya_raman.txt"]


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def _scores(env, names: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    with env.db.tx() as conn:
        for name in names:
            path = DEMO / name
            result = ingest(conn, role_id=ROLE, filename=name, data=path.read_bytes(),
                            storage_dir=env.tmp / "s")
            run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
            scored = run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
            out[name] = scored["score"]
    return out


def test_shuffling_the_batch_does_not_move_a_single_score(env):
    forward = _scores(env, BATCH)
    backward = _scores(env, list(reversed(BATCH)))
    assert forward == backward


def test_a_resume_scores_the_same_alone_and_in_company(env):
    alone = _scores(env, ["fatima_sheikh.pdf"])
    together = _scores(env, ["arjun_mehta.txt", "fatima_sheikh.pdf", "rohit_verma.pdf"])
    assert alone["fatima_sheikh.pdf"] == together["fatima_sheikh.pdf"]


def test_a_flagged_document_is_listed_with_the_line_it_tried(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="poisoned_resume.txt",
                        data=(CASES / "poisoned_resume.txt").read_bytes(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
    with _ui(env) as ui:
        flags = ui.get("/api/flags").json()
        queue = ui.get("/api/candidates").json()
        today = ui.get("/api/today").json()
    assert len(flags) == 1
    assert flags[0]["findings"]
    assert "ranked first" in " ".join(item["excerpt"] for item in flags[0]["findings"]).lower()
    assert queue == []
    assert today["flagged"] == 1


def test_the_flagged_candidate_page_shows_no_score(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="poisoned_resume.txt",
                        data=(CASES / "poisoned_resume.txt").read_bytes(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
    with _ui(env) as ui:
        detail = ui.get(f"/api/candidates/{result.application_id}").json()
        draft = ui.get(f"/api/candidates/{result.application_id}/draft")
    assert detail["score"] is None
    assert detail["flagged"] is True
    assert detail["injection"]["refused"] is True
    assert draft.status_code == 409


def test_dismissing_the_flag_needs_a_reason_and_then_scores(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename="poisoned_resume.txt",
                        data=(CASES / "poisoned_resume.txt").read_bytes(), storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
    with _ui(env) as ui:
        bad = ui.post(f"/api/candidates/{result.application_id}/dismiss-flag", json={"reason": "ok"})
        assert bad.status_code == 409
        good = ui.post(f"/api/candidates/{result.application_id}/dismiss-flag",
                       json={"reason": "the candidate is quoting a security course he teaches"})
        assert good.status_code == 200, good.text
        body = good.json()
        assert body["score"] > 0
        assert body["state"] == "awaiting_review"
        flags = ui.get("/api/flags").json()
        assert flags == []
