"""The review API. It can approve and it cannot send: there is no /sends route in
this application, and the mail credential is not accepted here."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from . import audit, service
from .auth import require_token
from .calibration import harness
from .config import Settings, settings as load_settings
from .db import Database
from .extraction.resilient import build_model
from .gate import approvals, drafts
from .gate.transport import ConsoleTransport
from .intake import IntakeError, ingest, ingest_folder
from .interview import merge, questions as interview_questions, transcript as interview_transcript
from .models import (
    ApprovalCreate, ApprovalOut, CalibrationOut, CalibrationRunRequest, DraftCreate, DraftOut,
    DraftUpdate, ExtractionOutcome, FolderIntakeRequest, FolderIntakeResponse, HealthOut,
    IntakeResult, InterviewCreate, InterviewOut, RetellWebhook, ScoreRunOut, ScorecardOut,
)
from .pipeline import graph
from .roles import UnknownRole
from .scoring.rubric import load_all
from .scoring.scorecard import build as build_scorecard
from .timeutil import iso
from .version import SCHEMA_VERSION

REVIEW_ROOT = Path(__file__).resolve().parent.parent


def _model(settings: Settings):
    return build_model(settings)


def create_app(settings: Settings | None = None, db: Database | None = None) -> FastAPI:
    settings = settings or load_settings()
    database = db or Database(settings.database_url)
    app = FastAPI(
        title="AI HR Recruiter — review API",
        version="1.0.0",
        description="Intake, extraction, scoring and the human gate. No send capability lives here.",
    )
    app.state.settings = settings
    app.state.db = database
    app.state.model = _model(settings)
    reviewer = require_token(settings.review_token, "reviewer")

    @app.on_event("startup")
    def _startup() -> None:
        database.init_schema()
        settings.storage_dir.mkdir(parents=True, exist_ok=True)
        with database.tx() as conn:
            from .roles import seed_roles

            seed_roles(conn)

    def _conn():
        with database.tx() as conn:
            yield conn

    # ------------------------------------------------------------- health
    @app.get("/health", response_model=HealthOut)
    def health() -> HealthOut:
        return HealthOut(
            status="ok", extractor=settings.extractor, model_id=app.state.model.model_id,
            schema_version=SCHEMA_VERSION, database=database.dialect,
        )

    @app.get("/rubrics")
    def list_rubrics(_: str = Depends(reviewer)) -> list[dict]:
        return [
            {"role": r.role, "name": r.name, "version": r.version, "criteria": len(r.criteria),
             "total_weight": r.total_weight, "effective_from": r.effective_from}
            for r in load_all()
        ]

    # ------------------------------------------------------------- intake
    @app.post("/applications", response_model=IntakeResult, status_code=201)
    def create_application(
        role_id: str = Form(...),
        file: UploadFile = File(...),
        candidate_email: str | None = Form(default=None),
        _: str = Depends(reviewer),
        conn: Any = Depends(_conn),
    ) -> IntakeResult:
        data = file.file.read()
        if not data:
            raise HTTPException(status_code=422, detail="empty file")
        try:
            result = ingest(conn, role_id=role_id, filename=file.filename or "resume", data=data,
                            storage_dir=settings.storage_dir, candidate_email=candidate_email, actor="review-api")
        except UnknownRole as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except IntakeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return IntakeResult(
            application_id=result.application_id, document_id=result.document_id, sha256=result.sha256,
            deduplicated=result.deduplicated, duplicate_reason=result.duplicate_reason,
            filename=result.filename, role_id=result.role_id, rubric_version=result.rubric_version,
        )

    @app.post("/intake/folder", response_model=FolderIntakeResponse)
    def intake_folder_endpoint(
        body: FolderIntakeRequest,
        _: str = Depends(reviewer),
        conn: Any = Depends(_conn),
    ) -> FolderIntakeResponse:
        try:
            outcome = ingest_folder(conn, role_id=body.role_id, folder=Path(body.path),
                                    storage_dir=settings.storage_dir, candidate_email=body.candidate_email)
        except (UnknownRole, IntakeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return FolderIntakeResponse(
            role_id=body.role_id,
            rubric_version=outcome["results"][0].rubric_version if outcome["results"] else "",
            scanned=outcome["scanned"],
            results=[IntakeResult(**vars(r)) for r in outcome["results"]],
            skipped=outcome["skipped"],
        )

    @app.get("/applications")
    def list_applications(_: str = Depends(reviewer), conn: Any = Depends(_conn)) -> list[dict]:
        rows = conn.execute(
            "SELECT a.*, (SELECT score FROM score_run s WHERE s.application_id = a.id AND s.kind = 'resume'"
            " ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1) AS score FROM application a"
            " WHERE a.deleted_at IS NULL ORDER BY a.created_at"
        ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/applications/{application_id}")
    def get_application(application_id: str, _: str = Depends(reviewer),
                        conn: Any = Depends(_conn)) -> dict:
        row = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no such application")
        documents = [dict(r) for r in conn.execute(
            "SELECT id, filename, sha256, kind, pages, candidate_email FROM document d"
            " JOIN application_document ad ON ad.document_id = d.id WHERE ad.application_id = ?",
            (application_id,),
        ).fetchall()]
        counts = conn.execute(
            "SELECT SUM(CASE WHEN dropped = 0 THEN 1 ELSE 0 END) AS kept,"
            " SUM(CASE WHEN dropped = 1 THEN 1 ELSE 0 END) AS dropped FROM claim WHERE application_id = ?",
            (application_id,),
        ).fetchone()
        return {"application": dict(row), "documents": documents,
                "claims": {"kept": counts["kept"] or 0, "dropped": counts["dropped"] or 0}}

    # --------------------------------------------------------- extraction
    @app.post("/applications/{application_id}/extract", response_model=ExtractionOutcome)
    def extract(application_id: str, _: str = Depends(reviewer), conn: Any = Depends(_conn)) -> ExtractionOutcome:
        application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if application is None:
            raise HTTPException(status_code=404, detail="no such application")
        try:
            rubric = service.rubric_for(conn, application)
            outcome = service.run_extraction(conn, application_id=application_id, rubric=rubric,
                                             model=app.state.model)
        except service.ServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return ExtractionOutcome(**outcome)

    # ------------------------------------------------------------ scoring
    @app.post("/applications/{application_id}/score", response_model=ScoreRunOut)
    def score(application_id: str, _: str = Depends(reviewer), conn: Any = Depends(_conn)) -> ScoreRunOut:
        application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if application is None:
            raise HTTPException(status_code=404, detail="no such application")
        try:
            rubric = service.rubric_for(conn, application)
            result = service.run_scoring(conn, application_id=application_id, rubric=rubric)
        except service.ServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        run = conn.execute("SELECT * FROM score_run WHERE id = ?", (result["score_run_id"],)).fetchone()
        return ScoreRunOut(
            score_run_id=run["id"], application_id=application_id, score=run["score"],
            must_have_pass=bool(run["must_have_pass"]), rubric_version=run["rubric_version"],
            scorer_version=run["scorer_version"], extractor_version=run["extractor_version"],
            model_id=run["model_id"], prompt_version=run["prompt_version"],
            document_sha256=run["document_sha256"],
        )

    @app.get("/applications/{application_id}/scorecard", response_model=ScorecardOut)
    def get_scorecard(application_id: str, _: str = Depends(reviewer),
                      conn: Any = Depends(_conn)) -> ScorecardOut:
        try:
            card = service.scorecard(conn, application_id)
        except service.ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        audit.record(conn, actor="reviewer", actor_role="reviewer", action="scorecard_viewed",
                     entity_type="application", entity_id=application_id,
                     after={"score_run_id": card["score_run_id"]})
        return ScorecardOut(**card)

    @app.delete("/applications/{application_id}")
    def delete_application(application_id: str, _: str = Depends(reviewer),
                           conn: Any = Depends(_conn)) -> dict:
        row = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no such application")
        now = iso()
        conn.execute("UPDATE application SET deleted_at = ?, updated_at = ? WHERE id = ?",
                     (now, now, application_id))
        conn.execute(
            "UPDATE document SET deleted_at = ? WHERE id IN"
            " (SELECT document_id FROM application_document WHERE application_id = ?)",
            (now, application_id),
        )
        audit.record(conn, actor="reviewer", actor_role="reviewer", action="application_soft_deleted",
                     entity_type="application", entity_id=application_id,
                     before={"deleted_at": None}, after={"deleted_at": now})
        return {"application_id": application_id, "deleted_at": now, "audit_retained": True}

    @app.get("/applications/{application_id}/audit")
    def get_audit(application_id: str, _: str = Depends(reviewer), conn: Any = Depends(_conn)) -> list[dict]:
        entity_ids = [application_id]
        entity_ids += [r["document_id"] for r in conn.execute(
            "SELECT document_id FROM application_document WHERE application_id = ?", (application_id,))]
        entity_ids += [r["id"] for r in conn.execute(
            "SELECT id FROM draft WHERE application_id = ?", (application_id,))]
        entity_ids += [r["id"] for r in conn.execute(
            "SELECT id FROM approval WHERE application_id = ?", (application_id,))]
        entity_ids += [r["id"] for r in conn.execute(
            "SELECT s.id FROM send s JOIN approval a ON a.id = s.approval_id WHERE a.application_id = ?",
            (application_id,))]
        entity_ids += [r["id"] for r in conn.execute(
            "SELECT id FROM interview WHERE application_id = ?", (application_id,))]
        placeholders = ",".join("?" for _ in entity_ids)
        rows = conn.execute(
            f"SELECT * FROM audit_event WHERE entity_id IN ({placeholders}) ORDER BY ts, rowid",
            entity_ids,
        ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/applications/{application_id}")
    def get_application(application_id: str, _: str = Depends(reviewer),
                        conn: Any = Depends(_conn)) -> dict:
        row = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no such application")
        documents = [dict(r) for r in conn.execute(
            "SELECT id, filename, sha256, kind, pages, candidate_email FROM document d"
            " JOIN application_document ad ON ad.document_id = d.id WHERE ad.application_id = ?",
            (application_id,),
        ).fetchall()]
        counts = conn.execute(
            "SELECT SUM(CASE WHEN dropped = 0 THEN 1 ELSE 0 END) AS kept,"
            " SUM(CASE WHEN dropped = 1 THEN 1 ELSE 0 END) AS dropped FROM claim WHERE application_id = ?",
            (application_id,),
        ).fetchone()
        return {"application": dict(row), "documents": documents,
                "claims": {"kept": counts["kept"] or 0, "dropped": counts["dropped"] or 0}}

    # --------------------------------------------------------- extraction
    @app.post("/applications/{application_id}/extract", response_model=ExtractionOutcome)
    def extract(application_id: str, _: str = Depends(reviewer), conn: Any = Depends(_conn)) -> ExtractionOutcome:
        application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if application is None:
            raise HTTPException(status_code=404, detail="no such application")
        try:
            rubric = service.rubric_for(conn, application)
            outcome = service.run_extraction(conn, application_id=application_id, rubric=rubric,
                                             model=app.state.model)
        except service.ServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return ExtractionOutcome(**outcome)

    # ------------------------------------------------------------ scoring
    @app.post("/applications/{application_id}/score", response_model=ScoreRunOut)
    def score(application_id: str, _: str = Depends(reviewer), conn: Any = Depends(_conn)) -> ScoreRunOut:
        application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if application is None:
            raise HTTPException(status_code=404, detail="no such application")
        try:
            rubric = service.rubric_for(conn, application)
            result = service.run_scoring(conn, application_id=application_id, rubric=rubric)
        except service.ServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        run = conn.execute("SELECT * FROM score_run WHERE id = ?", (result["score_run_id"],)).fetchone()
        return ScoreRunOut(
            score_run_id=run["id"], application_id=application_id, score=run["score"],
            must_have_pass=bool(run["must_have_pass"]), rubric_version=run["rubric_version"],
            scorer_version=run["scorer_version"], extractor_version=run["extractor_version"],
            model_id=run["model_id"], prompt_version=run["prompt_version"],
            document_sha256=run["document_sha256"],
        )

    @app.get("/applications/{application_id}/scorecard", response_model=ScorecardOut)
    def get_scorecard(application_id: str, _: str = Depends(reviewer),
                      conn: Any = Depends(_conn)) -> ScorecardOut:
        try:
            card = service.scorecard(conn, application_id)
        except service.ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        audit.record(conn, actor="reviewer", actor_role="reviewer", action="scorecard_viewed",
                     entity_type="application", entity_id=application_id,
                     after={"score_run_id": card["score_run_id"]})
        return ScorecardOut(**card)

    @app.delete("/applications/{application_id}")
    def delete_application(application_id: str, _: str = Depends(reviewer),
                           conn: Any = Depends(_conn)) -> dict:
        row = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no such application")
        now = iso()
        conn.execute("UPDATE application SET deleted_at = ?, updated_at = ? WHERE id = ?",
                     (now, now, application_id))
        conn.execute(
            "UPDATE document SET deleted_at = ? WHERE id IN"
            " (SELECT document_id FROM application_document WHERE application_id = ?)",
            (now, application_id),
        )
        audit.record(conn, actor="reviewer", actor_role="reviewer", action="application_soft_deleted",
                     entity_type="application", entity_id=application_id,
                     before={"deleted_at": None}, after={"deleted_at": now})
        return {"application_id": application_id, "deleted_at": now, "audit_retained": True}

    @app.get("/applications/{application_id}/audit")
    def get_audit(application_id: str, _: str = Depends(reviewer), conn: Any = Depends(_conn)) -> list[dict]:
        rows = conn.execute(
            "SELECT * FROM audit_event WHERE entity_id = ? OR (entity_type = 'application' AND entity_id = ?)"
            " OR entity_id IN (SELECT id FROM draft WHERE application_id = ?)"
            " OR entity_id IN (SELECT id FROM approval WHERE application_id = ?)"
            " OR entity_id IN (SELECT s.id FROM send s JOIN approval a ON a.id = s.approval_id"
            "                   WHERE a.application_id = ?)"
            " ORDER BY ts, rowid",
            (application_id, application_id, application_id, application_id, application_id),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------- drafts
    @app.post("/applications/{application_id}/drafts", response_model=DraftOut, status_code=201)
    def create_draft(application_id: str, body: DraftCreate, _: str = Depends(reviewer),
                     conn: Any = Depends(_conn)) -> DraftOut:
        application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if application is None:
            raise HTTPException(status_code=404, detail="no such application")
        rubric = service.rubric_for(conn, application)
        try:
            draft = drafts.create_draft(conn, application_id=application_id, kind=body.kind, rubric=rubric,
                                        recipient=body.recipient, subject=body.subject, body=body.body,
                                        actor=body.actor)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return DraftOut(**draft)

    @app.patch("/drafts/{draft_id}", response_model=DraftOut)
    def edit_draft(draft_id: str, body: DraftUpdate, _: str = Depends(reviewer),
                   conn: Any = Depends(_conn)) -> DraftOut:
        try:
            draft = drafts.update_draft(conn, draft_id=draft_id, subject=body.subject, body=body.body,
                                        actor=body.actor)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return DraftOut(**draft)

    # ---------------------------------------------------------- approvals
    @app.post("/approvals", response_model=ApprovalOut, status_code=201)
    def create_approval(body: ApprovalCreate, _: str = Depends(reviewer),
                        conn: Any = Depends(_conn)) -> ApprovalOut:
        try:
            approval = approvals.create_approval(
                conn, application_id=body.application_id, reviewer_id=body.reviewer_id,
                decision=body.decision, draft_id=body.draft_id, edited_diff=body.edited_diff,
                ttl_hours=settings.approval_ttl_hours,
            )
        except approvals.ApprovalRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except graph.TransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return ApprovalOut(**approval)

    # --------------------------------------------------------- interviews
    @app.post("/applications/{application_id}/interviews", response_model=InterviewOut, status_code=201)
    def create_interview(application_id: str, body: InterviewCreate, _: str = Depends(reviewer),
                         conn: Any = Depends(_conn)) -> InterviewOut:
        application = conn.execute("SELECT * FROM application WHERE id = ?", (application_id,)).fetchone()
        if application is None:
            raise HTTPException(status_code=404, detail="no such application")
        if application["state"] not in ("approved", "sent", "interviewing"):
            raise HTTPException(status_code=409,
                                detail="an interview needs an approved invite first")
        rubric = service.rubric_for(conn, application)
        interview_id = os.urandom(16).hex()
        conn.execute(
            "INSERT INTO interview (id, application_id, provider, provider_call_id, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (interview_id, application_id, body.provider, f"pending-{interview_id}", "scheduled", iso(), iso()),
        )
        question_rows = interview_questions.build_questions(conn, application_id, rubric)
        interview_questions.persist_questions(conn, interview_id, question_rows)
        graph.transition(conn, application_id, "interviewing", actor="review-api", actor_role="reviewer",
                         reason="invite approved, call being arranged")
        audit.record(conn, actor="review-api", actor_role="reviewer", action="interview_scheduled",
                     entity_type="interview", entity_id=interview_id,
                     after={"application_id": application_id, "questions": len(question_rows)})
        return InterviewOut(id=interview_id, application_id=application_id, provider=body.provider,
                            status="scheduled", provider_call_id=f"pending-{interview_id}",
                            questions=question_rows)

    @app.post("/webhooks/retell")
    async def retell_webhook(request: Request) -> JSONResponse:
        raw = await request.body()
        signature = request.headers.get("x-retell-signature", "")
        expected = hmac.new(settings.retell_webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(signature, expected):
            raise HTTPException(status_code=401, detail="bad signature")
        payload = RetellWebhook(**json.loads(raw or b"{}"))
        with database.tx() as conn:
            interview = conn.execute(
                "SELECT * FROM interview WHERE provider_call_id = ? OR id = ?",
                (payload.call_id, payload.call_id),
            ).fetchone()
            if interview is None:
                raise HTTPException(status_code=404, detail="unknown call")
            conn.execute(
                "UPDATE interview SET provider_call_id = ?, status = 'completed', updated_at = ? WHERE id = ?",
                (payload.call_id, iso(), interview["id"]),
            )
            application = conn.execute(
                "SELECT * FROM application WHERE id = ?", (interview["application_id"],)
            ).fetchone()
            rubric = service.rubric_for(conn, application)
            document_id = interview_transcript.store_transcript(
                conn, application_id=application["id"], interview_id=interview["id"],
                lines=[line.model_dump() for line in payload.transcript], role_id=application["role_id"],
            )
            outcome = service.run_extraction(
                conn, application_id=application["id"], rubric=rubric, model=app.state.model,
                document_id=document_id, actor="retell-webhook", for_transcript=True,
            )
            claims = [dict(r) for r in conn.execute(
                "SELECT * FROM claim WHERE application_id = ? AND dropped = 0 AND source = 'transcript'",
                (application["id"],),
            ).fetchall()]
            from .scoring.scorer import compute as compute_score, persist as persist_score

            transcript_doc = conn.execute("SELECT * FROM document WHERE id = ?", (document_id,)).fetchone()
            result = compute_score(rubric, claims, transcript_doc["text"])
            interview_run = persist_score(
                conn, application_id=application["id"], document=dict(transcript_doc), rubric=rubric,
                result=result, model_id=app.state.model.model_id, kind="interview", actor="scorer",
            )
            resume_doc = conn.execute(
                "SELECT * FROM document WHERE id = ?", (application["primary_document_id"],)
            ).fetchone()
            merged_run = merge.persist_merged(
                conn, application_id=application["id"], rubric=rubric, document=dict(resume_doc),
                model_id=app.state.model.model_id,
            )
            merged_row = conn.execute("SELECT * FROM score_run WHERE id = ?", (merged_run,)).fetchone()
            return JSONResponse({
                "interview_id": interview["id"], "application_id": application["id"],
                "transcript_document_id": document_id, "interview_score_run_id": interview_run,
                "merged_score_run_id": merged_run, "interview_score": result.score,
                "merged_score": merged_row["score"], "claims": len(claims),
                "dropped": len(outcome["dropped"]),
            })

    # --------------------------------------------------------- calibration
    @app.post("/calibration/runs", response_model=CalibrationOut)
    def calibration_run(body: CalibrationRunRequest, _: str = Depends(reviewer)) -> CalibrationOut:
        set_path = Path(body.set_path) if body.set_path else REVIEW_ROOT / "data" / "calibration" / "set.json"
        rubrics = load_all()
        rubric = next((r for r in rubrics if r.role == "senior-backend-engineer-python"), None)
        if rubric is None:
            raise HTTPException(status_code=500, detail="rubric missing")
        result = harness.run(rubric=rubric, set_path=set_path, model=app.state.model, set_id=body.set_id)
        return CalibrationOut(**result)

    return app
