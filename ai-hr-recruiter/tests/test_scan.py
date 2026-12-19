"""Scans and files with no text layer.

The failure this prevents is the quiet one: a scanned CV parses to an empty
string, the empty string scores zero, and the zero looks like a judgement about a
person. A file with no text layer gets its own state, its own message, and no
place in the ranking.
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.parsing import parse_path
from app.service import ServiceError, run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"
SCAN = CASES / "scanned_resume.pdf"


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def test_a_scanned_pdf_has_no_text_layer():
    parsed = parse_path(SCAN)
    assert parsed.readable is False
    assert parsed.text.strip() == ""
    assert any(item["kind"] == "no_text_layer" for item in parsed.anomalies)
    assert "scan" in parsed.quality["detail"].lower()


def test_a_text_resume_is_readable():
    assert parse_path(CASES / "gap_resume.txt").readable is True


def test_a_scan_lands_in_needs_ocr_with_no_score(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=SCAN.name, data=SCAN.read_bytes(),
                        storage_dir=env.tmp / "s")
        assert result.unparseable is True
        state = conn.execute("SELECT state FROM application WHERE id = ?",
                             (result.application_id,)).fetchone()["state"]
        assert state == "needs_ocr"
        runs = conn.execute("SELECT COUNT(*) AS n FROM score_run WHERE application_id = ?",
                            (result.application_id,)).fetchone()["n"]
        assert runs == 0


def test_a_scan_cannot_be_extracted_into_a_score(env):
    with env.db.tx() as conn:
        result = ingest(conn, role_id=ROLE, filename=SCAN.name, data=SCAN.read_bytes(),
                        storage_dir=env.tmp / "s")
        run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
        try:
            run_scoring(conn, application_id=result.application_id, rubric=env.rubric)
        except ServiceError:
            pass
        else:
            raise AssertionError("a scan must not produce a score")


def test_the_ui_says_what_is_wrong_and_keeps_it_out_of_the_ranking(env):
    with env.db.tx() as conn:
        ingest(conn, role_id=ROLE, filename=SCAN.name, data=SCAN.read_bytes(), storage_dir=env.tmp / "s")
    with _ui(env) as ui:
        queue = ui.get("/api/candidates").json()
        unreadable = ui.get("/api/unreadable").json()
    assert queue == []
    assert len(unreadable) == 1
    assert unreadable[0]["document"] == SCAN.name
    assert "scan" in unreadable[0]["reason"].lower()
    assert "ocr" in unreadable[0]["reason"].lower()


def test_a_batch_carries_on_past_a_scan(env):
    import time
    from app import batch
    from app.extraction.model import StubExtractionModel

    files = [
        (SCAN.name, SCAN.read_bytes()),
        ("gap_resume.txt", (CASES / "gap_resume.txt").read_bytes()),
    ]
    job = batch.start_batch(database=env.db, settings=env.settings, model=StubExtractionModel(),
                            role_id=ROLE, files=files)
    deadline = time.time() + 20
    while job.state != "finished" and time.time() < deadline:
        time.sleep(0.05)
    states = {item.filename: item.state for item in job.items}
    assert states[SCAN.name] == "needs_ocr"
    assert states["gap_resume.txt"] == "done"
    batch.reset_jobs()


def test_a_resume_with_no_address_still_scores_and_shows(env):
    """No email on the CV is not a failed file: it is a candidate with no draft."""
    import time
    from app import batch
    from app.extraction.model import StubExtractionModel

    text = ("NO ADDRESS CANDIDATE\\n\\nExperience\\nSenior Backend Engineer, Acme, Jan 2018 to Dec 2024\\n"
            "Owned the Python service for six years, moving 200,000 payments a day.\\n"
            "Led the migration of the ledger schema to Postgres with zero downtime.\\n")
    job = batch.start_batch(database=env.db, settings=env.settings, model=StubExtractionModel(),
                            role_id=ROLE, files=[("no-address.txt", text.encode())])
    deadline = time.time() + 20
    while job.state != "finished" and time.time() < deadline:
        time.sleep(0.05)
    item = job.items[0]
    assert item.state == "done"
    assert item.score and item.score > 0
    assert item.no_draft
    batch.reset_jobs()
