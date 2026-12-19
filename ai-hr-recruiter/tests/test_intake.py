from __future__ import annotations

import pytest

from app.db import Database
from app.intake import IntakeError, ingest
from app.roles import UnknownRole, seed_roles
from app.scoring.rubric import load_all
from tests.conftest import DEMO, REVIEW_AUTH, ROLE, upload


def test_same_file_is_stored_once(env):
    data = (DEMO / "arjun_mehta.txt").read_bytes()
    with env.db.tx() as conn:
        first = ingest(conn, role_id=ROLE, filename="arjun_mehta.txt", data=data, storage_dir=env.tmp / "s")
        second = ingest(conn, role_id=ROLE, filename="arjun_mehta.txt", data=data, storage_dir=env.tmp / "s")
        assert first.document_id == second.document_id
        assert second.deduplicated and second.duplicate_reason == "sha256"
        assert conn.execute("SELECT count(*) AS n FROM document").fetchone()["n"] == 1
        assert conn.execute("SELECT count(*) AS n FROM application").fetchone()["n"] == 1


def test_same_email_gets_one_application_two_documents(env):
    first = (DEMO / "arjun_mehta.txt").read_bytes()
    second = first.replace(b"Senior Backend Engineer, Paystream", b"Senior Backend Engineer, Paystream Ltd")
    with env.db.tx() as conn:
        a = ingest(conn, role_id=ROLE, filename="a.txt", data=first, storage_dir=env.tmp / "s")
        b = ingest(conn, role_id=ROLE, filename="b.txt", data=second, storage_dir=env.tmp / "s")
        assert a.application_id == b.application_id
        assert a.document_id != b.document_id
        assert b.duplicate_reason == "email"
        docs = conn.execute(
            "SELECT count(*) AS n FROM application_document WHERE application_id = ?", (a.application_id,)
        ).fetchone()["n"]
        assert docs == 2


def test_role_without_active_rubric_is_refused(env):
    with env.db.tx() as conn:
        with pytest.raises(UnknownRole):
            ingest(conn, role_id="chief-vibes-officer", filename="x.txt", data=b"hello world",
                   storage_dir=env.tmp / "s")


def test_unsupported_format_is_refused(env):
    with env.db.tx() as conn:
        with pytest.raises(IntakeError):
            ingest(conn, role_id=ROLE, filename="resume.exe", data=b"MZ", storage_dir=env.tmp / "s")


def test_pdf_and_docx_are_parsed(env):
    with env.db.tx() as conn:
        pdf = ingest(conn, role_id=ROLE, filename="fatima_sheikh.pdf",
                     data=(DEMO / "fatima_sheikh.pdf").read_bytes(), storage_dir=env.tmp / "s")
        docx = ingest(conn, role_id=ROLE, filename="meera_nair.docx",
                      data=(DEMO / "meera_nair.docx").read_bytes(), storage_dir=env.tmp / "s")
        for result in (pdf, docx):
            row = conn.execute("SELECT * FROM document WHERE id = ?", (result.document_id,)).fetchone()
            assert "Python" in row["text"]
            assert row["pages"] >= 1
            assert row["candidate_email"]


def test_api_refuses_unknown_role_with_422(review):
    response = review.post(
        "/applications",
        files={"file": ("x.txt", b"some resume text", "text/plain")},
        data={"role_id": "no-such-role"},
        headers=REVIEW_AUTH,
    )
    assert response.status_code == 422


def test_api_stores_application_in_intake_state(review):
    body = upload(review, DEMO / "priya_raman.txt")
    assert body["rubric_version"] == "1.0.0"
    assert body["deduplicated"] is False
    detail = review.get(f"/applications/{body['application_id']}", headers=REVIEW_AUTH).json()
    assert detail["application"]["state"] == "intake"
    assert detail["documents"][0]["sha256"] == body["sha256"]


def test_folder_intake(review):
    response = review.post("/intake/folder", json={"role_id": ROLE, "path": str(DEMO)}, headers=REVIEW_AUTH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scanned"] == len(list(DEMO.iterdir()))
    assert len(body["results"]) == 8
    assert all(r["role_id"] == ROLE for r in body["results"])
