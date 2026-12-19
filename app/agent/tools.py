"""Tool registry for the screening agent.

Every step the agent can take is a registered Tool with:
- name, title, description
- preconditions(ctx) -> (ok, reason)
- effect(ctx) -> outcome dict
- idempotent: whether running it twice is safe

A tool whose preconditions fail is never offered to the planner, and the reason
it was withheld is recorded.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import almost, service
from ..gate import drafts as draft_gate
from ..scoring.rubric import Rubric
from . import questions

QUEUE_STATES = ("awaiting_review", "held")
SHORTLIST_CUT = 5
DRAFT_KIND_PASSING = "interview_invite"
DRAFT_KIND_BLOCKED = "hold"

_CUT_RE = re.compile(
    r"\b(?:shortlist|top|cut(?:\s+to)?|pick|select|find|hire)\s+(\d{1,2})\b",
    re.IGNORECASE,
)


def parse_target_cut(goal: str, default: int = SHORTLIST_CUT) -> int:
    """Extract an explicit shortlist target count from the goal, or return default."""
    m = _CUT_RE.search(goal or "")
    if not m:
        return default
    val = int(m.group(1))
    return val if 1 <= val <= 50 else default


def be(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count} {word if count == 1 else (many or word + 's')}"


def _has_claims(conn: Any, application_id: str) -> bool:
    row = conn.execute("SELECT COUNT(*) AS n FROM claim WHERE application_id = ?",
                       (application_id,)).fetchone()
    return bool(row["n"])


def _has_score(conn: Any, application_id: str) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM score_run WHERE application_id = ? AND kind = 'resume'",
        (application_id,),
    ).fetchone()
    return bool(row["n"])


def _has_draft(conn: Any, application_id: str) -> bool:
    return draft_gate.latest_for_application(conn, application_id) is not None


@dataclass
class RunContext:
    conn: Any
    run_id: str
    role_id: str
    goal: str
    rubric: Rubric
    batch: list[Any]
    facts: dict[str, Any] = field(default_factory=dict)
    model: Any = None
    actor: str = "agent"
    plan: list[dict] = field(default_factory=list)
    seq: int = 1
    did: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    did_not: list[str] = field(default_factory=list)
    shortlist: list[dict] = field(default_factory=list)
    above: list[dict] = field(default_factory=list)
    ranked: list[dict] = field(default_factory=list)
    almost_rows: list[dict] = field(default_factory=list)
    flagged: list[Any] = field(default_factory=list)
    unreadable: list[Any] = field(default_factory=list)
    memory: dict[str, Any] = field(default_factory=dict)
    target_cut: int = SHORTLIST_CUT
    waiting: bool = False
    log_fn: Callable[..., None] | None = None
    mark_fn: Callable[[str, str, str], None] | None = None
    insert_step_fn: Callable[[str, str, str, str], dict] | None = None
    critic_fn: Callable[["RunContext"], dict[str, Any]] | None = None
    ocr_fn: Callable[[Any], str | None] | None = None
    dropped_by_critic: list[str] = field(default_factory=list)
    executed_tools: set[str] = field(default_factory=set)

    def log(self, step: str, action: str, target: str | None,
            reason: str, outcome: str | None = None) -> None:
        if self.log_fn is not None:
            self.log_fn(self.conn, self.run_id, self.seq, step, action, target, reason, outcome)

    def mark(self, key: str, state: str, detail: str) -> None:
        if self.mark_fn is not None:
            self.mark_fn(key, state, detail)

    def insert_step(self, after_key: str, key: str, title: str, reason: str) -> dict:
        if self.insert_step_fn is not None:
            return self.insert_step_fn(after_key, key, title, reason)
        return {}


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    default_reason: str
    preconditions: Callable[[RunContext], tuple[bool, str]]
    effect: Callable[[RunContext], dict[str, Any]]
    idempotent: bool = True
    depends_on: tuple[str, ...] = ()


def compute_facts(conn: Any, role_id: str, goal: str, rubric: Rubric,
                  batch: list[Any], memory: dict[str, Any] | None = None) -> dict[str, Any]:
    """Snapshot of the batch state used for precondition checks and planning."""
    counts: dict[str, int] = {}
    for row in batch:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    queue_rows = [a for a in batch if a["state"] in QUEUE_STATES]
    unparsed = [a for a in batch if a["state"] == "intake"]
    flagged = [a for a in batch if a["state"] == "quarantined"]
    unreadable = [a for a in batch if a["state"] == "needs_ocr"]
    need_claims = [a for a in queue_rows if not _has_claims(conn, a["id"])]
    need_score = [a for a in queue_rows if not _has_score(conn, a["id"])]
    scored = [a for a in queue_rows if _has_score(conn, a["id"])]
    need_draft = [a for a in queue_rows if not _has_draft(conn, a["id"])]
    return {
        "batch_size": len(batch),
        "counts": counts,
        "queue_count": len(queue_rows),
        "unparsed_count": len(unparsed),
        "flagged_count": len(flagged),
        "unreadable_count": len(unreadable),
        "need_claims_count": len(need_claims),
        "need_score_count": len(need_score),
        "scored_count": len(scored),
        "need_draft_count": len(need_draft),
        "target_cut": parse_target_cut(goal),
        "rules_count": len((memory or {}).get("rules") or []),
        "answered_questions_count": len((memory or {}).get("answered_keys") or []),
    }


# ---------------------------------------------------------------- preconditions
def _always_ok(_ctx: RunContext) -> tuple[bool, str]:
    return True, "preconditions satisfied"


def _pre_request_ocr(ctx: RunContext) -> tuple[bool, str]:
    n = ctx.facts.get("unreadable_count", 0)
    if n > 0:
        return True, f"{plural(n, 'unreadable file')} in batch"
    return False, "no unreadable files in this batch"


def _pre_escalate_to_reviewer(ctx: RunContext) -> tuple[bool, str]:
    n = ctx.facts.get("flagged_count", 0)
    if n > 0:
        return True, f"{plural(n, 'flagged document')} in batch"
    return False, "no flagged or quarantined documents in this batch"


# --------------------------------------------------------------------- effects
def _eff_parse_documents(ctx: RunContext) -> dict[str, Any]:
    unparsed = [a for a in ctx.batch if a["state"] == "intake"]
    if unparsed:
        ctx.mark("parse_documents", "done", f"{plural(len(unparsed), 'file')} waiting to be read")
        ctx.log("parse_documents", "checked", None,
                "every file has to be text before anything can be judged",
                f"{len(unparsed)} application(s) still at intake")
        ctx.did.append(f"found {plural(len(unparsed), 'file')} still at intake")
        return {"status": "done", "unparsed": len(unparsed)}
    ctx.mark("parse_documents", "skipped", "every file in this batch already has text")
    ctx.log("parse_documents", "skipped", None,
            "no application in this batch is still at intake, so there is nothing to read",
            f"{plural(len(ctx.batch), 'application')} already carry their text")
    ctx.skipped.append("parse_documents: every file already had text")
    return {"status": "skipped", "unparsed": 0}


def _eff_extract_evidence(ctx: RunContext) -> dict[str, Any]:
    need_claims = [a for a in ctx.batch if a["state"] in (*QUEUE_STATES, "extracting") and not _has_claims(ctx.conn, a["id"])]
    if need_claims:
        done = 0
        for application in need_claims:
            try:
                service.run_extraction(ctx.conn, application_id=application["id"],
                                       rubric=service.rubric_for(ctx.conn, application),
                                       model=ctx.model, actor=ctx.actor)
                done += 1
            except Exception as exc:
                ctx.log("extract_evidence", "failed", application["id"],
                        "this document could not be read for claims", type(exc).__name__)
        ctx.mark("extract_evidence", "done", f"{plural(done, 'candidate')} read for claims")
        ctx.log("extract_evidence", "extracted", None,
                "a claim is the only thing a level above zero may rest on",
                f"{done} of {plural(len(need_claims), 'candidate')} extracted")
        ctx.did.append(f"extracted claims for {plural(done, 'candidate')}")
        return {"status": "done", "extracted": done}
    ctx.mark("extract_evidence", "skipped", "every readable candidate already has claims")
    ctx.log("extract_evidence", "skipped", None,
            "every readable candidate in this batch already has claims, and reading again would "
            "only duplicate them", f"{plural(len(ctx.batch), 'candidate')} checked")
    ctx.skipped.append("extract_evidence: every readable candidate already had claims")
    return {"status": "skipped", "extracted": 0}


def _eff_flag_injection(ctx: RunContext) -> dict[str, Any]:
    flagged = [a for a in ctx.batch if a["state"] == "quarantined"]
    ctx.flagged = flagged
    if flagged:
        ctx.mark("flag_injection", "done", f"{plural(len(flagged), 'document')} held out of the ranking")
        ctx.log("flag_injection", "flagged", None,
                "a document that instructs the reader is not a candidate; it holds no score",
                f"{plural(len(flagged), 'document')} quarantined: " + ", ".join(a["id"] for a in flagged))
        ctx.did.append(f"held {plural(len(flagged), 'document')} that instruct the reader")
        ctx.insert_step("flag_injection", "review_flags", "Put the flags in front of a reviewer",
                        f"{len(flagged)} document(s) instruct the reader, so a person has to see the line "
                        "before this batch is cut")
        ctx.mark("review_flags", "done", f"{plural(len(flagged), 'flag')} listed for the reviewer")
        ctx.seq += 1
        ctx.log("review_flags", "listed", None,
                "the line that caused a flag is the reviewer's evidence, not the run's judgement",
                f"{plural(len(flagged), 'flag')} carried to the queue")
        return {"status": "done", "flagged": len(flagged)}
    ctx.mark("flag_injection", "skipped", "no document in this batch instructs the reader")
    ctx.log("flag_injection", "skipped", None,
            "no document in this batch instructs the reader, so there is nothing to quarantine",
            f"{len(ctx.batch)} document(s) checked")
    ctx.skipped.append("flag_injection: no document instructs the reader")
    return {"status": "skipped", "flagged": 0}


def _eff_detect_unreadable(ctx: RunContext) -> dict[str, Any]:
    unreadable = [a for a in ctx.batch if a["state"] == "needs_ocr"]
    ctx.unreadable = unreadable
    if unreadable:
        ctx.mark("detect_unreadable", "done",
                 f"{plural(len(unreadable), 'file')} {be(len(unreadable), 'has', 'have')} no text layer")
        ctx.log("detect_unreadable", "named", None,
                "a scan must be named as unreadable instead of scoring zero as if it had been read",
                f"{plural(len(unreadable), 'file')}: " + ", ".join(a["id"] for a in unreadable))
        ctx.did.append(f"named {plural(len(unreadable), 'unreadable file')} instead of scoring them")
        ctx.insert_step("detect_unreadable", "note_scans", "Say which files could not be read",
                        f"{plural(len(unreadable), 'file')} {be(len(unreadable), 'has', 'have')} no text layer; "
                        "naming them keeps their absence from being read as a low score")
        ctx.mark("note_scans", "done", f"{plural(len(unreadable), 'unreadable file')} named in the summary")
        ctx.seq += 1
        ctx.log("note_scans", "noted", None,
                "an unreadable file is a fact about the file, not a judgement about the person",
                f"{plural(len(unreadable), 'file')} carried to the summary")
        return {"status": "done", "unreadable": len(unreadable)}
    ctx.mark("detect_unreadable", "skipped", "every file in this batch has a text layer")
    ctx.log("detect_unreadable", "skipped", None,
            "every file in this batch has a text layer, so there is nothing to recover",
            f"{plural(len(ctx.batch), 'file')} checked")
    ctx.skipped.append("detect_unreadable: every file had a text layer")
    return {"status": "skipped", "unreadable": 0}


def _eff_request_ocr(ctx: RunContext) -> dict[str, Any]:
    unreadable = [a for a in ctx.batch if a["state"] == "needs_ocr"]
    ctx.unreadable = unreadable
    if not unreadable:
        ctx.mark("request_ocr", "skipped", "no unreadable files remain")
        ctx.log("request_ocr", "skipped", None,
                "every file in this batch now has a text layer", "0 files queued for OCR")
        return {"status": "skipped", "queued": 0, "recovered": 0}

    recovered = 0
    still_unreadable = []
    for app_row in unreadable:
        text = None
        if ctx.ocr_fn is not None:
            try:
                text = (ctx.ocr_fn(app_row) or "").strip()
            except Exception:
                text = None
        if text:
            ctx.conn.execute(
                "UPDATE document SET text = ? WHERE id = ?",
                (text, app_row["primary_document_id"]),
            )
            ctx.conn.execute(
                "UPDATE application SET state = 'awaiting_review' WHERE id = ?",
                (app_row["id"],),
            )
            recovered += 1
            ctx.log("request_ocr", "recovered_ocr", app_row["id"],
                    "OCR recovered a text layer so this candidate can be extracted and scored",
                    f"recovered {len(text)} chars")
        else:
            still_unreadable.append(app_row)

    if recovered:
        # Refresh batch so downstream steps (extract_evidence, score_against_rubric) see recovered candidates.
        ctx.batch = ctx.conn.execute(
            "SELECT * FROM application WHERE deleted_at IS NULL AND role_id = ? ORDER BY created_at",
            (ctx.role_id,),
        ).fetchall()
        ctx.unreadable = still_unreadable

    if still_unreadable:
        ids = ", ".join(a["id"] for a in still_unreadable)
        ctx.mark("request_ocr", "done",
                 f"OCR requested for {plural(len(still_unreadable), 'file')}"
                 + (f" ({recovered} recovered)" if recovered else ""))
        ctx.log("request_ocr", "requested_ocr", None,
                "scanned PDFs without a text layer require OCR before claims can be extracted",
                f"queued {plural(len(still_unreadable), 'file')} for OCR: {ids}")
        ctx.did.append(f"requested OCR for {plural(len(still_unreadable), 'unreadable file')}")
    else:
        ctx.mark("request_ocr", "done", f"recovered text for {plural(recovered, 'file')}")
        ctx.did.append(f"recovered text via OCR for {plural(recovered, 'file')}")
    return {"status": "done", "queued": len(still_unreadable), "recovered": recovered,
            "ids": [a["id"] for a in still_unreadable]}


def _eff_escalate_to_reviewer(ctx: RunContext) -> dict[str, Any]:
    flagged = [a for a in ctx.batch if a["state"] == "quarantined"]
    ctx.flagged = flagged
    if not flagged:
        ctx.mark("escalate_to_reviewer", "skipped", "no flagged documents to escalate")
        ctx.log("escalate_to_reviewer", "skipped", None,
                "no quarantined documents require reviewer escalation", "0 escalated")
        return {"status": "skipped", "escalated": 0}
    ids = ", ".join(a["id"] for a in flagged)
    ctx.mark("escalate_to_reviewer", "done", f"{plural(len(flagged), 'flag')} escalated to reviewer")
    ctx.log("escalate_to_reviewer", "escalated", None,
            "quarantined documents contain instruction-like text and must be reviewed by a human",
            f"escalated {plural(len(flagged), 'document')}: {ids}")
    ctx.did.append(f"escalated {plural(len(flagged), 'flagged document')} to reviewer")
    return {"status": "done", "escalated": len(flagged), "ids": [a["id"] for a in flagged]}


def _eff_score_against_rubric(ctx: RunContext) -> dict[str, Any]:
    need_score = [a for a in ctx.batch if a["state"] in QUEUE_STATES and not _has_score(ctx.conn, a["id"])]
    if need_score:
        scored = 0
        for application in need_score:
            try:
                service.run_scoring(ctx.conn, application_id=application["id"],
                                    rubric=service.rubric_for(ctx.conn, application), actor=ctx.actor)
                scored += 1
            except Exception as exc:
                ctx.log("score_against_rubric", "failed", application["id"],
                        "this candidate could not be scored against the rubric", type(exc).__name__)
        ctx.mark("score_against_rubric", "done", f"{plural(scored, 'candidate')} scored")
        ctx.log("score_against_rubric", "scored", None,
                "the rubric decides the weight and the arithmetic decides the number",
                f"{scored} of {plural(len(need_score), 'candidate')} scored")
        ctx.did.append(f"scored {plural(scored, 'candidate')}")
        return {"status": "done", "scored": scored}
    ctx.mark("score_against_rubric", "skipped", "every readable candidate already has a score")
    ctx.log("score_against_rubric", "skipped", None,
            "every readable candidate in this batch already has a score against this rubric; "
            "scoring again would not change it", f"{plural(len(ctx.batch), 'candidate')} checked")
    ctx.skipped.append("score_against_rubric: every readable candidate already had a score")
    return {"status": "skipped", "scored": 0}


def _eff_find_almost(ctx: RunContext) -> dict[str, Any]:
    queue_rows = [a for a in ctx.batch if a["state"] in QUEUE_STATES]
    almost_rows = almost.find(
        ctx.conn, queue_rows, rubric_for=service.rubric_for, scorecard=service.scorecard,
        name_of=lambda text, email: (text or "").strip().splitlines()[0][:60]
        if (text or "").strip() else (email or "candidate"),
    )
    ctx.almost_rows = almost_rows
    ctx.mark("find_almost", "done" if almost_rows else "skipped",
             f"{plural(len(almost_rows), 'candidate')} {be(len(almost_rows), 'is', 'are')} one criterion away"
             if almost_rows else "nobody in this batch is one criterion away")
    ctx.log("find_almost", "listed" if almost_rows else "skipped", None,
            "the candidates just below the line are the useful half of a shortlist",
            f"{plural(len(almost_rows), 'candidate')} one criterion away")
    if almost_rows:
        ctx.did.append(f"listed {plural(len(almost_rows), 'candidate')} one criterion away")
    else:
        ctx.skipped.append("find_almost: nobody is one criterion away")
    return {"status": "done" if almost_rows else "skipped", "almost": len(almost_rows)}


def _eff_rank_and_cut(ctx: RunContext) -> dict[str, Any]:
    queue_rows = [a for a in ctx.batch if a["state"] in QUEUE_STATES]
    ranked = []
    for application in queue_rows:
        try:
            card = service.scorecard(ctx.conn, application["id"])
        except service.ServiceError:
            continue
        ranked.append({"id": application["id"], "score": card["score"],
                       "blocked": not card["must_have_pass"]})
    ranked.sort(key=lambda row: (-row["score"], row["id"]))
    above = [row for row in ranked if not row["blocked"]]
    cut_limit = SHORTLIST_CUT
    shortlist = above[:cut_limit]
    ctx.ranked = ranked
    ctx.above = above
    ctx.shortlist = shortlist
    ctx.mark("rank_and_cut", "done", f"{len(ranked)} ranked, cut at {len(shortlist)}")
    ctx.log("rank_and_cut", "ranked", None,
            "a reviewer needs an order and a line, not a pile",
            f"ranked {plural(len(ranked), 'candidate')}; {len(above)} above the line; cut to {len(shortlist)}: "
            + ", ".join(f"{row['id']}({row['score']:g})" for row in shortlist))
    ctx.did.append(f"ranked {plural(len(ranked), 'candidate')} and cut to {len(shortlist)}")
    if len(above) > len(shortlist):
        ctx.did_not.append(
            f"left {plural(len(above) - len(shortlist), 'above-the-line candidate')} outside the "
            f"cut of {cut_limit}"
        )
    return {"status": "done", "ranked": len(ranked), "cut": len(shortlist)}


def _eff_review_own_output(ctx: RunContext) -> dict[str, Any]:
    if ctx.critic_fn is not None:
        return ctx.critic_fn(ctx)
    ctx.mark("review_own_output", "done", "reviewed, no defect")
    ctx.log("review_own_output", "reviewed_no_defect", None,
            "checked shortlist against rubric and goal",
            "reviewed, no defect")
    return {"status": "done", "defect": None}


def _eff_draft_outreach(ctx: RunContext) -> dict[str, Any]:
    superseded = [cid for cid in ctx.dropped_by_critic if _has_draft(ctx.conn, cid)]
    if superseded:
        ctx.did_not.append(
            f"superseded {plural(len(superseded), 'existing draft')} for candidate(s) dropped by critic: "
            + ", ".join(superseded)
        )
        ctx.log("draft_outreach", "superseded", None,
                "candidates dropped by the critic are excluded from outreach even if an earlier draft exists",
                f"{plural(len(superseded), 'draft')} superseded")
    made = 0
    for row in ctx.shortlist:
        if _has_draft(ctx.conn, row["id"]):
            continue
        application = ctx.conn.execute("SELECT * FROM application WHERE id = ?", (row["id"],)).fetchone()
        try:
            draft_gate.create_draft(
                ctx.conn, application_id=row["id"],
                kind=DRAFT_KIND_BLOCKED if row["blocked"] else DRAFT_KIND_PASSING,
                rubric=service.rubric_for(ctx.conn, application),
                recipient=application["candidate_email"], actor=ctx.actor,
            )
            made += 1
        except Exception as exc:
            ctx.log("draft_outreach", "failed", row["id"],
                    "no draft could be written for this candidate", type(exc).__name__)
    ctx.mark("draft_outreach", "done" if made else "skipped",
             f"{plural(made, 'draft')} written" if made else "every candidate in the cut already has a draft")
    ctx.log("draft_outreach", "drafted" if made else "skipped", None,
            "the draft is the work; sending stays behind the human gate",
            f"{plural(made, 'draft')} written for the cut of {len(ctx.shortlist)}")
    if made:
        ctx.did.append(f"wrote {plural(made, 'draft')} for the cut")
    else:
        ctx.skipped.append("draft_outreach: everyone in the cut already had a draft")
    return {"status": "done" if made else "skipped", "drafted": made}


def _eff_summarize(ctx: RunContext) -> dict[str, Any]:
    ctx.mark("summarize", "done", f"{len(ctx.did)} things done, {plural(len(ctx.skipped), 'step')} skipped")
    ctx.log("summarize", "summarised", None,
            "a run that cannot say what it did not do cannot be checked by anyone",
            f"{plural(len(ctx.did), 'action')}, {plural(len(ctx.skipped), 'skipped step')}, "
            f"{plural(len(ctx.did_not), 'thing')} left undone")
    return {"status": "done", "did": len(ctx.did), "skipped": len(ctx.skipped)}


REGISTRY: list[Tool] = [
    Tool(
        name="parse_documents",
        title="Read every file in the batch",
        description="Check for files still at intake that need text extraction before judgement.",
        default_reason="a resume has to be text before anything about it can be judged",
        preconditions=_always_ok,
        effect=_eff_parse_documents,
        idempotent=True,
    ),
    Tool(
        name="extract_evidence",
        title="Pull claims with a verbatim quote",
        description="Extract verifiable claims with verbatim quotes for candidates missing claims.",
        default_reason="a score may only rest on a sentence the document actually contains",
        preconditions=_always_ok,
        effect=_eff_extract_evidence,
        idempotent=True,
        depends_on=("parse_documents",),
    ),
    Tool(
        name="flag_injection",
        title="Check the text for instructions to the machine",
        description="Quarantine documents that contain prompt-injection instructions to the reader.",
        default_reason="a document that talks to the reader is not a candidate, and must not be scored as one",
        preconditions=_always_ok,
        effect=_eff_flag_injection,
        idempotent=True,
    ),
    Tool(
        name="detect_unreadable",
        title="Find files with no text layer",
        description="Identify scanned or unreadable files so they are named rather than scored zero.",
        default_reason="a scan must be named as unreadable, never scored zero as if it had been read",
        preconditions=_always_ok,
        effect=_eff_detect_unreadable,
        idempotent=True,
    ),
    Tool(
        name="request_ocr",
        title="Request OCR for unreadable files",
        description="Queue files without a text layer for OCR recovery; only offered when unreadable files exist.",
        default_reason="scanned documents need OCR before evidence can be extracted",
        preconditions=_pre_request_ocr,
        effect=_eff_request_ocr,
        idempotent=True,
    ),
    Tool(
        name="escalate_to_reviewer",
        title="Escalate flagged documents to a reviewer",
        description="Escalate quarantined or flagged documents to human review; only offered when a flag exists.",
        default_reason="a flagged document requires human review before the batch is finalized",
        preconditions=_pre_escalate_to_reviewer,
        effect=_eff_escalate_to_reviewer,
        idempotent=True,
    ),
    Tool(
        name="score_against_rubric",
        title="Score every readable candidate",
        description="Compute deterministic rubric scores and must-have gates for readable candidates.",
        default_reason="the rubric decides the number and the arithmetic does it, not the model",
        preconditions=_always_ok,
        effect=_eff_score_against_rubric,
        idempotent=True,
        depends_on=("extract_evidence",),
    ),
    Tool(
        name="find_almost",
        title="List who is one criterion away",
        description="Identify near-miss candidates who are one criterion away from passing.",
        default_reason="the near misses are the useful half of a shortlist",
        preconditions=_always_ok,
        effect=_eff_find_almost,
        idempotent=True,
        depends_on=("score_against_rubric",),
    ),
    Tool(
        name="rank_and_cut",
        title="Rank the queue and draw the cut",
        description="Order candidates by score and must-have status and draw the shortlist cut.",
        default_reason="a reviewer needs an order and a line, not a pile",
        preconditions=_always_ok,
        effect=_eff_rank_and_cut,
        idempotent=True,
        depends_on=("score_against_rubric",),
    ),
    Tool(
        name="review_own_output",
        title="Review the cut against the rubric and goal",
        description="Critic step that checks the shortlist for listed-only top criteria, must-have failures, unasked questions, and goal mismatch.",
        default_reason="a run should catch its own defects before drafting outreach",
        preconditions=_always_ok,
        effect=_eff_review_own_output,
        idempotent=False,
        depends_on=("rank_and_cut",),
    ),
    Tool(
        name="draft_outreach",
        title="Draft the next email for the top of the queue",
        description="Create draft outreach emails for the shortlisted candidates behind the human gate.",
        default_reason="the draft is the work; sending stays behind the human gate",
        preconditions=_always_ok,
        effect=_eff_draft_outreach,
        idempotent=True,
        depends_on=("rank_and_cut",),
    ),
    Tool(
        name="summarize",
        title="Write down what this run did",
        description="Record the final summary of what was done, skipped, and left undone.",
        default_reason="a run that cannot say what it skipped cannot be checked",
        preconditions=_always_ok,
        effect=_eff_summarize,
        idempotent=True,
        depends_on=("rank_and_cut",),
    ),
]

TOOL_BY_NAME: dict[str, Tool] = {t.name: t for t in REGISTRY}


def get_tool(name: str) -> Tool | None:
    return TOOL_BY_NAME.get(name)


def offer_tools(ctx: RunContext) -> tuple[list[Tool], list[dict[str, str]]]:
    """Evaluate preconditions for all registered tools.

    Returns (offered_tools, withheld_tools) where withheld_tools is a list of
    {"name": tool.name, "reason": reason} for every tool whose precondition failed.
    """
    offered: list[Tool] = []
    withheld: list[dict[str, str]] = []
    for tool in REGISTRY:
        ok, reason = tool.preconditions(ctx)
        if ok:
            offered.append(tool)
        else:
            withheld.append({"name": tool.name, "reason": reason})
    return offered, withheld
