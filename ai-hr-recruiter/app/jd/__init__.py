"""Job description in, screening rubric out.

A rubric is the contract between the recruiter and the scorer: what counts, how
much, and what evidence lifts a candidate above the line. This package writes a
first draft of that contract from the job description, and stops there. Nothing
is scored until a human has read the criteria and saved them.
"""
from .parser import JdFacts, Skill, read_jd
from .rubric_builder import build_rubric, save_rubric, slugify, rubric_yaml

__all__ = ["JdFacts", "Skill", "read_jd", "build_rubric", "save_rubric", "slugify", "rubric_yaml"]
