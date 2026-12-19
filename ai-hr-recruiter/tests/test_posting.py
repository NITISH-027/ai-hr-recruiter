"""The posting generator: every section present, nothing invented, always a
draft, and platforms chosen for reasons that name the role."""
from __future__ import annotations

import pytest

from app.jd.parser import read_jd
from app.posting.generator import build_posting, unsupported_sentences, write_posting
from app.posting.platforms import recommend, recommend_all

from tests.conftest import ROOT

JD = (ROOT / "data" / "demo_jd" / "senior-backend-python.md").read_text()
NO_BENEFITS = JD.split("Benefits")[0]
INTERN = """Backend Intern
Location: Pune
Job Type: Internship
Experience: 0-1 years

We are a small team building tools for logistics companies.

Responsibilities
- Write Python services with our senior engineers.
- Write tests for what you build.

Requirements
- Python coursework or projects.
- SQL basics.

Nice to have
- Django.
"""


def test_posting_has_every_section_and_is_a_draft():
    posting = build_posting(read_jd(JD))
    sections = posting.sections
    assert sections["about"]
    assert sections["responsibilities"]
    assert sections["requirements"]
    assert sections["nice_to_haves"]
    assert sections["what_we_offer"]
    assert sections["how_to_apply"]
    assert posting.draft is True
    assert "DRAFT" in posting.draft_notice
    markdown = posting.markdown()
    assert markdown.startswith("> **DRAFT")
    for heading in ("About the role", "What you'll do", "What we're looking for",
                    "Nice to have", "What we offer", "How to apply"):
        assert f"## {heading}" in markdown


def test_benefits_are_never_invented_when_the_jd_has_none():
    posting = build_posting(read_jd(NO_BENEFITS))
    offer = posting.sections["what_we_offer"]
    assert len(offer) == 1
    assert offer[0].startswith("[") and offer[0].endswith("]")
    assert any("benefits" in note.lower() for note in posting.notes)


def test_the_guard_drops_a_sentence_the_jd_does_not_support():
    posting = build_posting(read_jd(JD))
    posting.sections["about"].append("We offer a company car and free lunch every day.")
    dropped = unsupported_sentences(posting.sections, JD)
    assert "We offer a company car and free lunch every day." in dropped
    assert not any("company car" in paragraph for paragraph in posting.sections["about"])


def test_the_guard_keeps_a_sentence_the_jd_supports():
    posting = build_posting(read_jd(JD))
    posting.sections["about"].append("The team runs settlement for merchants.")
    dropped = unsupported_sentences(posting.sections, JD)
    assert "The team runs settlement for merchants." not in dropped
    assert any("settlement" in paragraph for paragraph in posting.sections["about"])


def test_an_indian_senior_engineering_role_gets_indian_engineering_boards():
    rows = recommend(read_jd(JD))
    names = [row["name"] for row in rows]
    assert names[0] == "Your own careers page"
    assert "Naukri.com" in names
    assert "LinkedIn Jobs" in names
    assert "Instahyre" in names
    assert "iimjobs.com" in names          # senior in India
    assert "Internshala" not in names      # not an internship
    for row in rows:
        assert row["why"]
        assert row["url"].startswith("https://")


def test_an_internship_gets_the_campus_boards():
    facts = read_jd(INTERN)
    rows = recommend(facts)
    names = [row["name"] for row in rows]
    assert "Internshala" in names
    assert "Unstop" in names


def test_a_remote_role_gets_global_boards():
    facts = read_jd("Senior Python Engineer\nLocation: Remote (global)\nExperience: 6+ years\n\n"
                    "Build Python services. Requirements\n- Python\n- PostgreSQL\n")
    names = [row["name"] for row in recommend(facts)]
    assert "Wellfound" in names


def test_no_prices_are_quoted():
    facts = read_jd(JD)
    rows = recommend_all(facts)["primary"] + recommend_all(facts)["optional"]
    for row in rows:
        assert "$" not in row["why"] and "₹" not in row["why"]


def test_the_keyless_path_is_labelled(env):
    posting = write_posting(JD, read_jd(JD), env.settings)
    assert posting.source == "deterministic parser"
    assert posting.draft is True
