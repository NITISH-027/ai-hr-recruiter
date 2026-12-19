"""Ask instead of guess.

A number that rests on a list is a guess about what the list means. When the
scoring lands there — a criterion at level 2 or above whose strongest claim is
only "listed" — the run stops and asks one question with two answers, each backed
by the sentence it would be answered on.

Three questions at most per run. After that the run proceeds and carries the rest
to its summary as unresolved, with the reason. A question the reviewer answers is
an override on that candidate; if they write a reason with a condition in it, it
also becomes a rule, by the same pattern extraction the override path uses.
"""
from __future__ import annotations

import json
import secrets
from typing import Any

from .. import overrides
from ..scoring.rubric import Rubric
from ..timeutil import iso

MAX_QUESTIONS = 3


def refine_question_text(
    template_text: str,
    pair: dict,
    *,
    api_key: str | None = None,
    model_id: str | None = None,
) -> str:
    """Optionally refine a clarification question using Gemini when configured."""
    import os
    key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
    if not key:
        return template_text
    chosen_model = (model_id or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")).strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{chosen_model}:generateContent?key={key}"
    body = {
        "systemInstruction": {"parts": [{"text": (
            "Rewrite the recruiter clarification question to be crisp and direct, "
            "preserving the criterion name and the quoted evidence. Max 260 characters. "
            "Never mention a score or recommendation."
        )}]},
        "contents": [{"role": "user", "parts": [{"text": template_text}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {"question": {"type": "STRING"}},
                "required": ["question"],
            },
        },
    }
    try:
        import httpx
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(url, json=body)
            resp.raise_for_status()
            refined = str(json.loads(resp.json()["candidates"][0]["content"]["parts"][0]["text"]).get("question") or "").strip()
        if not refined or len(refined) > 280:
            return template_text
        return refined
    except Exception:
        return template_text


def _id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def _thin_claims(conn: Any, application_id: str, criterion_id: str) -> list[dict]:
    """Claims behind this criterion that are only a list entry or an implication."""
    rows = conn.execute(
        "SELECT id, quote, page, strength, span_start, span_end FROM claim"
        " WHERE application_id = ? AND criterion_id = ? AND dropped = 0"
        " ORDER BY CASE strength WHEN 'explicit' THEN 0 WHEN 'implied' THEN 1 ELSE 2 END",
        (application_id, criterion_id),
    ).fetchall()
    return [dict(row) for row in rows]


def candidates_for_questions(conn: Any, applications: list[Any], rubric: Rubric,
                             exclude_keys: set[tuple[str, str]] | None = None,
                             exclude_doc_keys: set[tuple[str, str]] | None = None) -> list[dict]:
    """The (candidate, criterion) pairs whose number rests on a list.

    Deterministic: highest weight first, then the candidate's own order. The
    condition is checkable — level at least 2, strongest claim 'listed' — and it is
    stated in the question's own text so the reviewer can disagree with it.
    """
    out: list[dict] = []
    ordered = sorted(rubric.criteria, key=lambda c: -c.weight)
    excluded = exclude_keys or set()
    excluded_docs = exclude_doc_keys or set()
    doc_sha_by_app: dict[str, str] = {}
    if excluded_docs and applications:
        for app_row in applications:
            doc = conn.execute("SELECT sha256 FROM document WHERE id = ?",
                               (app_row["primary_document_id"],)).fetchone()
            if doc:
                doc_sha_by_app[app_row["id"]] = doc["sha256"]
    for criterion in ordered:
        for application in applications:
            if (application["id"], criterion.id) in excluded:
                continue
            sha = doc_sha_by_app.get(application["id"])
            if sha and (sha, criterion.id) in excluded_docs:
                continue
            run = conn.execute(
                "SELECT id FROM score_run WHERE application_id = ? AND kind = 'resume'"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1", (application["id"],)).fetchone()
            if run is None:
                continue
            row = conn.execute(
                "SELECT level, evidence_claim_ids FROM criterion_score"
                " WHERE score_run_id = ? AND criterion_id = ?", (run["id"], criterion.id)).fetchone()
            if row is None or float(row["level"] or 0) < 2:
                continue
            claims = _thin_claims(conn, application["id"], criterion.id)
            if not claims:
                continue
            level = float(row["level"])
            # contradictory: a list entry sits among the evidence for a high level.
            # thin: level 2 that rests on an implication and nothing explicit.
            listed = [c for c in claims if c["strength"] == "listed"]
            implied = [c for c in claims if c["strength"] == "implied"]
            explicit = [c for c in claims if c["strength"] == "explicit"]
            if listed:
                kind, chosen = "contradictory", listed[0]
            elif implied and not explicit and level == 2:
                kind, chosen = "thin", implied[0]
            else:
                continue
            quote = chosen["quote"]
            strength = chosen["strength"]
            out.append({
                "application_id": application["id"],
                "criterion_id": criterion.id,
                "criterion_label": criterion.label,
                "level": level,
                "quote": quote,
                "page": chosen["page"],
                "strength": strength,
                "kind": kind,
                "weight": criterion.weight,
            })
    return out


def build_questions(conn: Any, run_id: str, applications: list[Any], rubric: Rubric,
                    limit: int = MAX_QUESTIONS,
                    exclude_keys: set[tuple[str, str]] | None = None,
                    exclude_doc_keys: set[tuple[str, str]] | None = None) -> list[dict]:
    """Store up to `limit` questions for this run and return the ones stored."""
    existing = conn.execute("SELECT COUNT(*) AS n FROM run_question WHERE run_id = ?",
                            (run_id,)).fetchone()["n"]
    room = max(0, limit - int(existing))
    if room == 0:
        return []
    pairs = candidates_for_questions(
        conn, applications, rubric,
        exclude_keys=exclude_keys, exclude_doc_keys=exclude_doc_keys,
    )[:room]
    stored = []
    for index, pair in enumerate(pairs, start=1):
        question_id = _id("q")
        if pair.get("kind") == "thin":
            text = (f"{pair['criterion_label']} is at level {pair['level']:g} on an implication and nothing "
                    f"explicit: \u201c{pair['quote'].strip()[:140]}\u201d. Is that enough for level 2?")
        else:
            text = (f"{pair['criterion_label']} is at level {pair['level']:g}, and one of the lines behind it "
                    f"only lists the word: \u201c{pair['quote'].strip()[:140]}\u201d. Does the list entry "
                    f"count as evidence?")
        text = refine_question_text(text, pair)
        options = [
            {"key": "evidences", "label": "Yes, it evidences the work",
             "level": min(3, int(pair["level"])), "means": "keep the level"},
            {"key": "listed", "label": "No, it is a list entry",
             "level": 1, "means": "drop it to level 1"},
        ]
        evidence = [{"kind": "quote", "text": pair["quote"], "page": pair["page"],
                     "strength": pair["strength"]}]
        conn.execute(
            "INSERT INTO run_question (id, run_id, seq, application_id, criterion_id, text, options,"
            " evidence, answer, answer_kind, created_at, answered_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (question_id, run_id, index + int(existing), pair["application_id"], pair["criterion_id"],
             text, json.dumps(options), json.dumps(evidence), None, None, iso(), None),
        )
        stored.append({"id": question_id, "seq": index + int(existing), **pair, "text": text,
                       "options": options, "evidence": evidence})
    return stored


def questions_for(conn: Any, run_id: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM run_question WHERE run_id = ? ORDER BY seq", (run_id,)).fetchall()
    out = []
    for row in rows:
        out.append({
            "id": row["id"], "seq": row["seq"], "application_id": row["application_id"],
            "criterion_id": row["criterion_id"], "text": row["text"],
            "options": json.loads(row["options"] or "[]"),
            "evidence": json.loads(row["evidence"] or "[]"),
            "answer": row["answer"], "answer_kind": row["answer_kind"],
            "answered_at": row["answered_at"],
        })
    return out


def pending(conn: Any, run_id: str) -> list[dict]:
    return [q for q in questions_for(conn, run_id) if not q["answer"]]


def answer(conn: Any, *, run_id: str, question_id: str, answer_kind: str, text: str,
           reviewer: str) -> dict:
    """Record the answer, apply it to the candidate, and learn a rule if it generalises."""
    row = conn.execute("SELECT * FROM run_question WHERE id = ? AND run_id = ?",
                       (question_id, run_id)).fetchone()
    if row is None:
        raise overrides.OverrideError(f"no such question on this run: {question_id}")
    if row["answer"]:
        raise overrides.OverrideError("that question has already been answered")
    options = {option["key"]: option for option in json.loads(row["options"] or "[]")}
    if answer_kind not in options:
        raise overrides.OverrideError(f"answer must be one of: {', '.join(options)}")
    option = options[answer_kind]
    application = conn.execute("SELECT * FROM application WHERE id = ?",
                               (row["application_id"],)).fetchone()
    if application is None:
        raise overrides.OverrideError("the candidate this question was about is gone")
    reason = text.strip() or f"answered the run's question: {option['label']}"
    override = overrides.save_override(
        conn, application_id=row["application_id"], criterion_id=row["criterion_id"],
        level=int(option["level"]), reason=reason, reviewer=reviewer)
    rule = None
    if text.strip():
        extracted = overrides.extract_rule_with_model(text, row["criterion_id"], int(option["level"]))
        if extracted:
            rule = overrides.save_rule(conn, role_id=application["role_id"], rule=extracted,
                                       source_application_id=row["application_id"], reason=reason)
    conn.execute("UPDATE run_question SET answer = ?, answer_kind = ?, answered_at = ? WHERE id = ?",
                 (reason, answer_kind, iso(), question_id))
    return {"question_id": question_id, "answer": answer_kind, "override": override,
            "rule": rule, "rule_extracted": bool(rule),
            "note": ("A rule was read from your reason and can be applied to the batch."
                     if rule else
                     "No rule was read, so this answer applies to this candidate only.")}
