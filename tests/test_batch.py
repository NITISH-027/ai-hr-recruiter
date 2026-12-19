"""Batch intake: many files, real progress, nothing sent."""
from __future__ import annotations

import time

import pytest

from app import batch
from app.batch import MAX_FILES, start_batch

from tests.conftest import DEMO

NAMES = ["arjun_mehta.txt", "meera_nair.docx", "sara_iyer.txt"]


def wait_for(job, timeout: float = 90.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if job.state == "finished":
            return job
        time.sleep(0.05)
    raise AssertionError(f"batch did not finish: {job.as_dict()}")


@pytest.fixture(autouse=True)
def clean_jobs():
    batch.reset_jobs()
    yield
    batch.reset_jobs()


def test_three_resumes_go_through_the_real_pipeline(env):
    files = [(name, (DEMO / name).read_bytes()) for name in NAMES]
    job = start_batch(database=env.db, settings=env.settings, model=env.model,
                      role_id="senior-backend-engineer-python", files=files)
    assert job.total == 3
    wait_for(job)

    assert job.done == 3
    for item in job.items:
        assert item.state in ("done", "duplicate"), item.as_dict()
        assert item.application_id
        assert item.score is not None
        assert item.claims and item.claims > 0
    # every score is in the database, not just in the job object
    with env.db.read() as conn:
        rows = conn.execute("SELECT COUNT(*) AS n FROM score_run").fetchone()["n"]
        drafts = conn.execute("SELECT COUNT(*) AS n FROM draft").fetchone()["n"]
    assert rows == 3
    assert drafts == 3
    # and nothing was sent
    assert not (env.tmp / "outbox" / "sent.jsonl").exists()


def test_a_duplicate_file_is_marked_but_still_scored(env):
    data = (DEMO / "arjun_mehta.txt").read_bytes()
    job = start_batch(database=env.db, settings=env.settings, model=env.model,
                      role_id="senior-backend-engineer-python",
                      files=[("arjun_mehta.txt", data), ("arjun_copy.txt", data)])
    wait_for(job)
    assert [item.state for item in job.items] == ["done", "duplicate"]
    assert job.items[1].score == job.items[0].score


def test_a_bad_file_fails_alone(env):
    files = [("arjun_mehta.txt", (DEMO / "arjun_mehta.txt").read_bytes()),
             ("virus.exe", b"MZ\x00\x00fake")]
    job = start_batch(database=env.db, settings=env.settings, model=env.model,
                      role_id="senior-backend-engineer-python", files=files)
    wait_for(job)
    assert job.items[0].state in ("done", "duplicate")
    assert job.items[1].state == "error"
    assert "unsupported format" in (job.items[1].error or "")


def test_a_batch_against_an_unknown_role_is_refused_before_it_starts(env):
    with pytest.raises(Exception):
        start_batch(database=env.db, settings=env.settings, model=env.model,
                    role_id="no-such-role", files=[("a.txt", b"hello")])


def test_too_many_files_is_refused(env):
    files = [(f"r{i}.txt", b"x") for i in range(MAX_FILES + 1)]
    with pytest.raises(ValueError):
        start_batch(database=env.db, settings=env.settings, model=env.model,
                    role_id="senior-backend-engineer-python", files=files)


def test_an_empty_file_is_refused(env):
    with pytest.raises(ValueError):
        start_batch(database=env.db, settings=env.settings, model=env.model,
                    role_id="senior-backend-engineer-python", files=[("empty.txt", b"")])
