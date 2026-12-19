"""A reviewer's correction, and the rule it becomes.

Two separate things happen when a reviewer moves one criterion on one candidate:

1. An override is stored against that candidate. It always applies, to them.
2. If the written reason names a condition another document could meet, a rule is
   extracted from it and stored. That rule can then be applied to the whole batch.

The extraction is pattern and keyword based, in code, with no model call. It is
deliberately narrow: a reason it cannot read produces no rule, and the screen says
so rather than pretending something was understood.
"""
from __future__ import annotations

import re
import secrets
from typing import Any

from . import service
from .scoring.rubric import Rubric
from .scoring.scorer import score_from_levels
from .timeutil import iso

# Cue words that introduce the thing a document would have to contain. The capture
# is one to three tokens: enough for "postgres", "terraform", "payments", not
# enough to swallow a sentence.
CUE = re.compile(
    r"\b(?:mentions?|lists?|shows?|uses?|with|has|have|had|knows?|worked\s+(?:with|on)|"
    r"experience\s+(?:in|with)|built|led|ran|owns?|ships?)\s+"
    r"([A-Za-z0-9][A-Za-z0-9+.#/-]*(?:\s+[A-Za-z0-9][A-Za-z0-9+.#/-]*){0,2})",
    re.IGNORECASE,
)
QUOTED = re.compile(r"[\"'\u201c\u2018]([^\"'\u201d\u2019]{3,60})[\"'\u201d\u2019]")
NEGATION = re.compile(r"\b(?:no|without|never|not|doesn'?t|does not|didn'?t|did not|missing)\b", re.IGNORECASE)
# Words that carry no condition: a rule built on them would match every document.
STOP = {"it", "them", "this", "that", "they", "she", "he", "the", "a", "an", "any", "some",
        "years", "year", "months", "month", "experience", "evidence", "level", "score", "role"}
# Words that end a keyword: "mentions Postgres in the ledger work" is about Postgres,
# and a rule keyed on "postgres in the" would match nothing.
CONNECTORS = {"in", "on", "at", "for", "with", "and", "or", "to", "of", "from", "by", "as",
              "when", "while", "because", "since", "but", "so", "is", "are", "was", "were",
              "has", "had", "have", "did", "does", "do", "their", "his", "her", "its"}


class OverrideError(ValueError):
    pass


def _clean(word: str) -> str:
    return word.strip().strip(".,;:!?").lower()


def extract_rule(reason: str, criterion_id: str, level: int) -> dict | None:
    """The rule in a reviewer's reason, or None when the reason names no condition.

    A quoted phrase wins, because quoting is how a person says "this exact text".
    Otherwise the word after a cue verb is the condition. A negation anywhere in
    the reason flips it to an absence rule.
    """
    text = (reason or "").strip()
    if len(text) < 8:
        return None
    keyword = ""
    quoted = QUOTED.search(text)
    if quoted:
        keyword = _clean(quoted.group(1))
    else:
        for match in CUE.finditer(text):
            tokens = []
            for token in _clean(match.group(1)).split():
                if token in CONNECTORS or token in STOP:
                    break
                tokens.append(token)
                if len(tokens) == 3:
                    break
            candidate = " ".join(tokens)
            if candidate and candidate.split()[0] not in STOP and len(candidate.split()[0]) > 2:
                keyword = candidate
                break
    if not keyword or keyword in STOP:
        return None
    kind = "absence" if NEGATION.search(text) else "presence"
    return {"criterion_id": criterion_id, "kind": kind, "keyword": keyword, "level": int(level)}


def extract_rule_with_model(
    reason: str,
    criterion_id: str,
    level: int,
    *,
    api_key: str | None = None,
    model_id: str | None = None,
) -> dict | None:
    """Try deterministic rule extraction first; fall back to bounded Gemini extraction if key is set."""
    rule = extract_rule(reason, criterion_id, level)
    if rule is not None:
        return rule
    import os
    key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
    if not key or len((reason or "").strip()) < 8:
        return None
    chosen_model = (model_id or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")).strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{chosen_model}:generateContent?key={key}"
    body = {
        "systemInstruction": {"parts": [{"text": (
            "Extract a generalizable 1-to-3 word keyword rule from a recruiter's reason. "
            "The keyword MUST appear verbatim (case-insensitive) in the reason."
        )}]},
        "contents": [{"role": "user", "parts": [{"text": reason}]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "kind": {"type": "STRING", "enum": ["presence", "absence"]},
                    "keyword": {"type": "STRING"},
                },
                "required": ["kind", "keyword"],
            },
        },
    }
    try:
        import httpx
        import json
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(url, json=body)
            resp.raise_for_status()
            payload = json.loads(resp.json()["candidates"][0]["content"]["parts"][0]["text"])
        kw = _clean(str(payload.get("keyword") or ""))
        kind = str(payload.get("kind") or "").strip().lower()
        words = kw.split()
        if not kw or len(words) > 3 or kw in STOP or kind not in ("presence", "absence"):
            return None
        if kw not in reason.lower():
            return None
        return {"criterion_id": criterion_id, "kind": kind, "keyword": kw, "level": int(level)}
    except Exception:
        return None


def _id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def save_override(conn: Any, *, application_id: str, criterion_id: str, level: int,
                  reason: str, reviewer: str, rule_id: str | None = None,
                  source: str = "reviewer") -> dict:
    reason = (reason or "").strip()
    if not reason:
        raise OverrideError("an override needs a written reason; the reason is what a rule is read from")
    if not (0 <= int(level) <= 3):
        raise OverrideError("a level is 0, 1, 2 or 3")
    row = conn.execute("SELECT * FROM application WHERE id = ? AND deleted_at IS NULL",
                       (application_id,)).fetchone()
    if row is None:
        raise OverrideError(f"no such candidate: {application_id}")
    override_id = _id("ovr")
    conn.execute(
        "INSERT INTO criterion_override (id, application_id, criterion_id, level, reason, reviewer,"
        " rule_id, source, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (override_id, application_id, criterion_id, int(level), reason, reviewer, rule_id, source, iso()),
    )
    return {"id": override_id, "application_id": application_id, "criterion_id": criterion_id,
            "level": int(level), "reason": reason, "reviewer": reviewer, "rule_id": rule_id,
            "source": source}


def save_rule(conn: Any, *, role_id: str, rule: dict, source_application_id: str,
              reason: str) -> dict:
    rule_id = _id("rule")
    conn.execute(
        "INSERT INTO rule (id, role_id, criterion_id, kind, keyword, level, source_application_id,"
        " reason_excerpt, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (rule_id, role_id, rule["criterion_id"], rule["kind"], rule["keyword"], int(rule["level"]),
         source_application_id, reason.strip()[:280], iso()),
    )
    return {"id": rule_id, **rule, "source_application_id": source_application_id,
            "reason_excerpt": reason.strip()[:280]}


def rules_for(conn: Any, role_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM rule WHERE role_id = ? AND COALESCE(status, 'active') = 'active' ORDER BY created_at",
        (role_id,),
    ).fetchall()]


def revoke_rule(conn: Any, *, role_id: str, rule_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM rule WHERE id = ? AND role_id = ?", (rule_id, role_id)).fetchone()
    if row is None:
        return None
    now = iso()
    conn.execute("UPDATE rule SET status = 'revoked', revoked_at = ? WHERE id = ?", (now, rule_id))
    out = dict(row)
    out["status"] = "revoked"
    out["revoked_at"] = now
    return out


def overrides_for(conn: Any, application_id: str) -> dict[str, dict]:
    return {row["criterion_id"]: dict(row) for row in conn.execute(
        "SELECT * FROM criterion_override WHERE application_id = ? ORDER BY created_at",
        (application_id,)).fetchall()}


def effective(conn: Any, application: Any, rubric: Rubric) -> dict:
    """The score this candidate would have with their overrides applied.

    Same arithmetic as the scorer, called with levels that were produced elsewhere:
    the scorer's own merge path already does this, so an override cannot invent a
    different rounding or a different must-have rule.
    """
    run = conn.execute(
        "SELECT * FROM score_run WHERE application_id = ? AND kind = 'resume'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1", (application["id"],)).fetchone()
    if run is None:
        raise OverrideError(f"no score run for {application['id']}")
    stored = {row["criterion_id"]: dict(row) for row in conn.execute(
        "SELECT * FROM criterion_score WHERE score_run_id = ?", (run["id"],)).fetchall()}
    overrides = overrides_for(conn, application["id"])
    levels: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    applied = []
    import json
    for criterion in rubric.criteria:
        row = stored.get(criterion.id, {})
        levels[criterion.id] = float(row.get("level") or 0)
        evidence[criterion.id] = json.loads(row.get("evidence_claim_ids") or "[]")
    for criterion_id, override in overrides.items():
        if criterion_id not in levels:
            continue
        before = levels[criterion_id]
        levels[criterion_id] = float(override["level"])
        applied.append({"criterion_id": criterion_id, "before": before, "after": float(override["level"]),
                        "override_id": override["id"], "reason": override["reason"],
                        "source": override["source"], "rule_id": override["rule_id"]})
    result = score_from_levels(rubric, levels, evidence)
    return {"score": float(result.score), "must_have_pass": result.must_have_pass,
            "blocked_by": result.blocked_by, "levels": levels, "applied": applied,
            "stored_score": float(run["score"])}


def matches(text: str, rule: dict) -> bool:
    haystack = (text or "").lower()
    needle = (rule.get("keyword") or "").lower()
    if not needle:
        return False
    present = needle in haystack
    return (not present) if rule.get("kind") == "absence" else present


def reapply(conn: Any, *, role_id: str, reviewer: str, run_id: str | None = None) -> dict:
    """Apply every stored rule to the whole batch and say what moved.

    A rule never overwrites a manual override: the reviewer's own decision on a
    named candidate outranks a rule read from another candidate's reason.
    """
    rules = rules_for(conn, role_id)
    applications = conn.execute(
        "SELECT * FROM application WHERE deleted_at IS NULL AND role_id = ?"
        " AND state IN ('awaiting_review','held') ORDER BY created_at", (role_id,)).fetchall()
    moved: list[dict] = []
    considered = 0
    for application in applications:
        considered += 1
        try:
            rubric = service.rubric_for(conn, application)
        except Exception:
            continue
        try:
            before = effective(conn, application, rubric)
        except OverrideError:
            continue
        manual = {cid for cid, row in overrides_for(conn, application["id"]).items()
                  if row["source"] == "reviewer"}
        document = conn.execute("SELECT text FROM document WHERE id = ?",
                                (application["primary_document_id"],)).fetchone()
        text = document["text"] if document else ""
        for rule in rules:
            if rule["criterion_id"] in manual:
                continue
            if not matches(text, rule):
                continue
            save_override(conn, application_id=application["id"], criterion_id=rule["criterion_id"],
                          level=rule["level"], reviewer=reviewer, rule_id=rule["id"], source="rule",
                          reason=(f"rule from another reviewer's correction: {rule['reason_excerpt']}"))
        try:
            after = effective(conn, application, rubric)
        except OverrideError:
            continue
        changes = [item for item in after["applied"] if item["source"] == "rule"]
        if not changes:
            continue
        entry = {
            "id": application["id"],
            "before": before["score"],
            "after": after["score"],
            "moved": abs(after["score"] - before["score"]) > 1e-9,
            "changes": [{"criterion_id": c["criterion_id"], "before": c["before"], "after": c["after"],
                         "rule_id": c["rule_id"]} for c in changes],
        }
        moved.append(entry)
        if run_id:
            rule_ids = sorted({c["rule_id"] for c in changes if c["rule_id"]})
            conn.execute(
                "INSERT INTO run_decision (id, run_id, seq, ts, step, action, target, reason, outcome)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (_id("dec"), run_id, 900 + len(moved), iso(), "reapply", "reapplied", application["id"],
                 "a reviewer's correction was generalised into a rule and applied to this candidate",
                 f"{before['score']:g} -> {after['score']:g} by rule(s) {', '.join(rule_ids)}"),
            )
    return {
        "rules": len(rules),
        "candidates": considered,
        "moved": [entry for entry in moved if entry["moved"]],
        "touched": len(moved),
        "rule_list": rules,
    }
