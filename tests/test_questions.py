"""Ask instead of guess.

The failure this prevents: a level that rests on a list entry, decided silently.
The run stops, asks one question with the two answers and the sentence behind
each, and carries on when the reviewer answers. Three at most, then the rest are
listed as unresolved rather than guessed.
"""
from __future__ import annotations

import pathlib

from fastapi.testclient import TestClient

from app.gate.transport import ConsoleTransport
from app.intake import ingest
from app.service import run_extraction, run_scoring
from app.ui_api import create_app
from tests.conftest import ROLE

CASES = pathlib.Path(__file__).resolve().parent.parent / "data" / "edge_cases"
DEMO = pathlib.Path(__file__).resolve().parent.parent / "data" / "demo_resumes"


def _ui(env) -> TestClient:
    ui_dir = env.tmp / "no-ui-questions"
    ui_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(env.settings, env.db, ConsoleTransport(env.tmp / "outbox" / "sent.jsonl"), ui_dir=ui_dir)
    return TestClient(app)


def _seed(env, paths: list[pathlib.Path]) -> None:
    for path in paths:
        with env.db.tx() as conn:
            result = ingest(conn, role_id=ROLE, filename=path.name, data=path.read_bytes(),
                            storage_dir=env.settings.storage_dir)
            run_extraction(conn, application_id=result.application_id, rubric=env.rubric, model=env.model)
            run_scoring(conn, application_id=result.application_id, rubric=env.rubric)


def test_a_run_stops_and_asks_with_both_answers_and_the_evidence(env):
    _seed(env, [CASES / "almost_one_away.txt", CASES / "gap_resume.txt"])
    with _ui(env) as client:
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen the batch"}).json()
    assert run["status"] == "waiting_for_answer"
    assert 1 <= len(run["questions"]) <= 3
    question = run["questions"][0]
    assert question["text"].endswith("?") and question["text"].count("?") == 1
    keys = [option["key"] for option in question["options"]]
    assert keys == ["evidences", "listed"]
    assert all(option["label"] and option["level"] is not None for option in question["options"])
    assert question["evidence"] and question["evidence"][0]["text"]
    assert question["evidence"][0]["page"] is not None
    assert any(step["key"] == "ask" and step["state"] == "waiting" for step in run["plan"])


def test_answering_applies_the_answer_and_resumes_the_run(env):
    _seed(env, [CASES / "almost_one_away.txt"])
    with _ui(env) as client:
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen"}).json()
        question = run["questions"][0]
        out = client.post(f"/api/runs/{run['id']}/answer",
                          json={"question_id": question["id"], "answer": "listed"}).json()
        detail = client.get(f"/api/candidates/{question['application_id']}").json()
    assert out["applied"]["override"]["level"] == 1
    assert out["applied"]["rule_extracted"] is False
    assert "this candidate only" in out["applied"]["note"]
    assert out["run"]["status"] in ("done", "waiting_for_answer")
    row = next(item for item in detail["criteria"] if item["key"] == question["criterion_id"])
    assert row["level"] == 1 and row["overridden"] is True


def test_three_questions_at_most_and_the_rest_are_listed_as_unresolved(env):
    _seed(env, [DEMO / "anil_kumar.txt", DEMO / "arjun_mehta.txt", DEMO / "sara_iyer.txt",
                CASES / "almost_one_away.txt", CASES / "gap_resume.txt"])
    with _ui(env) as client:
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen"}).json()
        assert len(run["questions"]) == 3
        for _ in range(6):
            if run["status"] != "waiting_for_answer":
                break
            question = next(q for q in run["questions"] if not q["answer"])
            run = client.post(f"/api/runs/{run['id']}/answer",
                              json={"question_id": question["id"], "answer": "evidences"}).json()["run"]
    assert run["status"] == "done"
    assert len([q for q in run["questions"] if q["answer"]]) == 3
    assert run["result"]["unresolved"], "the rest have to be listed, not guessed"
    assert all(item["reason"] for item in run["result"]["unresolved"])
    assert "three" in run["result"]["unresolved_reason"]


def test_a_written_answer_can_become_a_rule(env):
    _seed(env, [DEMO / "anil_kumar.txt", DEMO / "arjun_mehta.txt"])
    with _ui(env) as client:
        run = client.post("/api/runs", json={"role_id": ROLE, "goal": "Screen"}).json()
        question = run["questions"][0]
        out = client.post(f"/api/runs/{run['id']}/answer",
                          json={"question_id": question["id"], "answer": "listed",
                                "text": "They only list Kubernetes there, so this is a 1"}).json()
    assert out["applied"]["rule_extracted"] is True
    assert out["applied"]["rule"]["keyword"]
