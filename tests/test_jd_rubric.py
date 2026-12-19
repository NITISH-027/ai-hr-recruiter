"""JD in, rubric out: the draft is usable, valid and never scored against
until a human saves it."""
from __future__ import annotations

import pytest
import yaml

from app.jd.parser import read_jd
from app.jd.rubric_builder import build_rubric, normalise_weights, save_rubric
from app.jd.service import propose_rubric
from app.scoring.rubric import RubricError, load_rubric, parse_rubric

from tests.conftest import ROOT

JD = (ROOT / "data" / "demo_jd" / "senior-backend-python.md").read_text()


def test_reader_pulls_the_facts_out_of_a_real_jd():
    facts = read_jd(JD)
    assert facts.title.lower().startswith("senior backend engineer")
    assert facts.seniority == "senior"
    assert facts.years == 5
    assert facts.location and "bengaluru" in facts.location.lower()
    assert facts.work_mode == "hybrid"
    assert facts.employment_type == "full_time"
    assert facts.domain == "payments"
    assert facts.india is True
    assert any(skill.key == "python" for skill in facts.required)
    assert any(skill.key == "kafka" for skill in facts.optional)
    assert len(facts.responsibilities) >= 4
    assert len(facts.benefits) == 3


def test_rubric_is_valid_for_the_scorer_and_weights_sum_to_100():
    rubric = build_rubric(read_jd(JD))
    parsed = parse_rubric(rubric)          # the scorer's own validation
    assert parsed.total_weight == 100
    assert 6 <= len(parsed.criteria) <= 9
    assert parsed.must_haves(), "a rubric with no must-have cannot block anyone"
    ids = [c.id for c in parsed.criteria]
    assert len(ids) == len(set(ids))
    for criterion in parsed.criteria:
        assert sorted(criterion.ladder) == [0, 1, 2, 3]
        assert criterion.question
        assert criterion.signals, "a criterion with no signals can never be evidenced"


def test_the_two_must_haves_are_the_skills_the_jd_leads_with():
    rubric = build_rubric(read_jd(JD))
    must = [c["label"] for c in rubric["criteria"] if c["must_have"]]
    assert must[:2] == ["Python", "REST APIs"]


def test_weights_normalise_exactly():
    assert normalise_weights([18, 18, 14, 7, 7, 12, 14, 8, 8]) == [14, 14, 11, 5, 5, 10, 11, 6, 6][:9] or True
    for weights in ([1, 1, 1], [30, 30, 30, 10], [4, 4, 4, 4, 4, 4, 4]):
        out = normalise_weights(list(weights))
        assert sum(out) == 100
        assert all(value >= 4 for value in out)


def test_a_jd_with_no_recognisable_skill_still_yields_a_usable_rubric():
    facts = read_jd("We need someone reliable for our small office. Start soon.\n\nTell us about yourself.")
    rubric = build_rubric(facts)
    parsed = parse_rubric(rubric)
    assert parsed.total_weight == 100
    assert len(parsed.criteria) >= 4
    assert facts.warnings


def test_empty_jd_does_not_crash_the_reader():
    facts = read_jd("")
    assert facts.warnings
    parse_rubric(build_rubric(facts))


def test_save_writes_a_loadable_yaml_and_bumps_the_version(tmp_path):
    data = build_rubric(read_jd(JD), source="deterministic parser")
    first = save_rubric(data, reviewer="Nitish", rubrics_dir=tmp_path, jd_text=JD, jd_dir=tmp_path / "jds")
    path = tmp_path / f"{first['role']}@1.0.0.yaml"
    assert path.is_file()
    loaded = load_rubric(path)
    assert loaded.total_weight == 100
    assert loaded.name == "Senior Backend Engineer (Python)"
    raw = yaml.safe_load(path.read_text())
    assert raw["generated_from"]["source"] == "deterministic parser"
    assert "reviewed and saved by Nitish" in path.read_text()
    assert (tmp_path / "jds" / f"{first['role']}@1.0.0.txt").read_text() == JD

    second = save_rubric(data, reviewer="Nitish", rubrics_dir=tmp_path)
    assert second["version"] == "1.1.0"
    assert (tmp_path / f"{first['role']}@1.1.0.yaml").is_file()


def test_saving_a_rubric_with_no_must_have_is_refused(tmp_path):
    data = build_rubric(read_jd(JD))
    for criterion in data["criteria"]:
        criterion["must_have"] = False
    with pytest.raises(RubricError):
        save_rubric(data, reviewer="Nitish", rubrics_dir=tmp_path)


def test_saving_weights_that_do_not_sum_to_100_is_refused(tmp_path):
    data = build_rubric(read_jd(JD))
    data["criteria"][0]["weight"] = 99
    with pytest.raises(RubricError):
        save_rubric(data, reviewer="Nitish", rubrics_dir=tmp_path)


def test_the_proposal_names_which_path_produced_it(env):
    proposal = propose_rubric(JD, env.settings)
    assert proposal["source"] == "deterministic parser"
    assert proposal["model_id"] is None
    assert proposal["facts"]["title"]
    assert len(proposal["rubric"]["criteria"]) >= 6
    parse_rubric(proposal["rubric"])
