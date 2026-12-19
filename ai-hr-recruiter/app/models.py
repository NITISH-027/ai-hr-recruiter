"""Pydantic models for the API surface and internal records."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Strength = Literal["explicit", "implied", "listed"]
Decision = Literal["approve", "hold", "reject"]


class ApplicationCreate(BaseModel):
    role_id: str
    candidate_email: str | None = None
    filename: str
    mime: str | None = None
    content_b64: str | None = Field(default=None, description="base64 file content for JSON clients")


class FolderIntakeRequest(BaseModel):
    role_id: str
    path: str = Field(description="Server-side folder to scan for resumes")
    candidate_email: str | None = None


class IntakeResult(BaseModel):
    application_id: str | None = None
    document_id: str
    sha256: str
    deduplicated: bool
    duplicate_reason: str | None = None
    filename: str
    role_id: str
    rubric_version: str


class FolderIntakeResponse(BaseModel):
    role_id: str
    rubric_version: str
    scanned: int
    results: list[IntakeResult]
    skipped: list[dict]


class ClaimOut(BaseModel):
    id: str
    criterion_id: str
    statement: str
    quote: str
    page: int
    span: tuple[int, int]
    strength: Strength
    source: Literal["resume", "transcript"] = "resume"


class DroppedClaimOut(BaseModel):
    criterion_id: str
    quote: str
    reason: str


class ExtractionOutcome(BaseModel):
    application_id: str
    document_id: str
    claims: list[ClaimOut]
    dropped: list[DroppedClaimOut]
    anomalies: list[dict]
    cached: bool


class CriterionScoreOut(BaseModel):
    criterion_id: str
    label: str
    level: float
    weight: int
    must_have: bool
    source_page: int | None = None
    quote: str | None = None
    evidence_claim_ids: list[str] = []
    no_evidence: bool = False
    missing_evidence: str | None = None
    extraction_may_have_missed: bool = False
    note: str | None = None
    interview_quote: str | None = None


class ScorecardOut(BaseModel):
    application_id: str
    candidate_email: str | None
    role_id: str
    rubric_version: str
    state: str
    score: float
    must_have_pass: bool
    blocked_by: list[str]
    score_run_id: str
    document_sha256: str
    versions: dict[str, str]
    criteria: list[CriterionScoreOut]
    claimed_not_evidenced: list[ClaimOut]
    dropped_claims: list[DroppedClaimOut]
    anomalies: list[dict]
    draft: dict | None = None
    approval: dict | None = None


class ScoreRunOut(BaseModel):
    score_run_id: str
    application_id: str
    score: float
    must_have_pass: bool
    rubric_version: str
    scorer_version: str
    extractor_version: str
    model_id: str
    prompt_version: str
    document_sha256: str


class DraftCreate(BaseModel):
    kind: Literal["interview_invite", "hold", "rejection", "acknowledgement"]
    recipient: str | None = None
    subject: str | None = None
    body: str | None = None
    actor: str = "worker"


class DraftUpdate(BaseModel):
    subject: str | None = None
    body: str | None = None
    actor: str = "reviewer"


class DraftOut(BaseModel):
    id: str
    application_id: str
    kind: str
    recipient: str
    subject: str
    body: str
    sha256: str
    created_at: str
    updated_at: str


class ApprovalCreate(BaseModel):
    application_id: str
    reviewer_id: str
    decision: Decision
    draft_id: str | None = None
    edited_diff: dict | None = None
    note: str | None = None


class ApprovalOut(BaseModel):
    id: str
    application_id: str
    reviewer_id: str
    decision: Decision
    draft_id: str | None
    draft_sha256: str | None
    recipient: str | None
    expires_at: str
    created_at: str


class SendRequest(BaseModel):
    approval_id: str


class SendOut(BaseModel):
    id: str
    approval_id: str
    draft_id: str
    message_id: str | None
    sent_at: str
    provider_response: Any = None
    idempotent_replay: bool = False


class InterviewCreate(BaseModel):
    application_id: str | None = None   # taken from the path; kept for JSON clients
    provider: str = "retell"
    scheduled_for: str | None = None


class InterviewQuestionOut(BaseModel):
    criterion_id: str
    text: str
    trigger_claim_id: str | None
    no_claim: bool


class InterviewOut(BaseModel):
    id: str
    application_id: str
    provider: str
    status: str
    provider_call_id: str | None
    questions: list[InterviewQuestionOut]


class TranscriptLine(BaseModel):
    role: Literal["agent", "candidate", "assistant", "user"]
    content: str
    start_ms: int = 0
    end_ms: int = 0


class RetellWebhook(BaseModel):
    event: str = "call_analyzed"
    call_id: str
    transcript: list[TranscriptLine] = []
    recording_url: str | None = None


class CalibrationRunRequest(BaseModel):
    set_id: str = "calibration-v1"
    set_path: str | None = None


class CalibrationOut(BaseModel):
    run_id: str
    set_id: str
    rubric_version: str
    agreement: int
    total: int
    report: str


class HealthOut(BaseModel):
    status: str
    extractor: str
    model_id: str
    schema_version: str
    database: str
