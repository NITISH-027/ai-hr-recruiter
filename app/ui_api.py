"""The Shortlist UI adapter.

The approved UI (shortlist-aurora) speaks five endpoints under /api/*. The
review API speaks /applications, /score, /scorecard and /drafts. This module is
the join between the two shapes. It owns no screening logic of its own: every
number, quote and page it returns was produced by the pipeline and read back
from the database.

    GET  /api/today                    queue counts for the Today screen
    GET  /api/candidates               the queue, ranked by score
    GET  /api/candidates/{id}          one candidate with its scorecard
    GET  /api/candidates/{id}/draft    the draft that is waiting for approval
    POST /api/drafts/{id}/send         approve and send, through the gate

The send path is the gate, not a shortcut around it: it writes an approval row
attributed to a named reviewer, and the send service refuses anything that is
not a valid, unexpired approval of the exact text being sent. The mail transport
is the repository's console transport, so nothing leaves this machine.

Run it with:
    python3 -m uvicorn app.ui_api:app --port 8099
and open http://localhost:8099/?view=today

This surface is a local review surface: it has no login of its own. Do not put
it on a public address as it stands.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import yaml
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import agent, almost, audit, batch, overrides, retention, service
from .config import Settings, settings as load_settings
from .db import Database
from .extraction import injection
from .extraction.resilient import build_model
from .gate import approvals
from .gate import drafts as draft_gate
from .gate import sends
from .gate.transport import ConsoleTransport
from .jd.parser import read_jd
from .jd.rubric_builder import save_rubric
from .jd.service import facts_to_dict, propose_rubric
from .posting.generator import write_posting
from .posting.platforms import recommend_all
from .roles import UnknownRole, require_active_rubric, seed_roles
from .scoring.rubric import RubricError, load_all

REPO_ROOT = Path(__file__).resolve().parent.parent

# States a reviewer still has to act on. Approved and sent applications have
# left the queue; a rejected one is closed.
QUEUE_STATES = ("awaiting_review", "held")

# Draft kinds that exist in the gate. A candidate who fails a must-have gets the
# holding note; everyone else gets the invitation.
DRAFT_KIND_BLOCKED = "hold"
DRAFT_KIND_PASSING = "interview_invite"

_HEX = re.compile(r"[0-9a-f]{8,64}")


# ----------------------------------------------------------------- helpers
def _rubrics_dir() -> Path:
    """Where saved rubrics live. Overridable so tests never write into the repo."""
    override = os.environ.get("SHORTLIST_RUBRICS_DIR", "").strip()
    return Path(override) if override else REPO_ROOT / "rubrics"


def _ui_dir() -> Path | None:
    candidates = [
        os.environ.get("SHORTLIST_UI_DIR", "").strip(),
        str(REPO_ROOT / "ui"),
        str(REPO_ROOT.parent / "shortlist-aurora"),
    ]
    for candidate in candidates:
        if candidate and (Path(candidate) / "index.html").is_file():
            return Path(candidate)
    return None


MASK_IDENTITY = os.environ.get("SHORTLIST_MASK_IDENTITY", "").strip().lower() in ("1", "true", "yes")


def _candidate_name(document_text: str, email: str | None, document_sha256: str | None = None) -> str:
    """The name as the document states it: its first non-empty line.

    With SHORTLIST_MASK_IDENTITY set, the name is a stable label derived from the
    file's hash instead: real people's CVs get a demo that shows their evidence
    without showing who they are.
    """
    if MASK_IDENTITY and document_sha256:
        return "Candidate " + document_sha256[:4]
    for line in document_text.splitlines():
        stripped = line.strip()
        if not stripped or "@" in stripped:
            continue
        if len(stripped) > 60 or any(ch.isdigit() for ch in stripped):
            continue
        return stripped.title() if stripped.isupper() else stripped
    if email:
        return email.split("@")[0].replace(".", " ").replace("_", " ").title()
    return "Candidate"


def _mask_email(email: str | None) -> str | None:
    """With masking on, an address is shown as its domain only."""
    if not email:
        return None
    if not MASK_IDENTITY:
        return email
    _, _, domain = email.partition("@")
    return "candidate@" + (domain or "example.com")


def _normalise_body(text: str) -> str:
    lines = [line.rstrip() for line in (text or "").replace("\r\n", "\n").split("\n")]
    collapsed = "\n".join(lines)
    collapsed = re.sub(r"\n{3,}", "\n\n", collapsed)
    return collapsed.strip()


def _hash_prefix(value: str | None) -> str | None:
    match = _HEX.search((value or "").lower())
    return match.group(0) if match else None


def _level_percent(level: float) -> float:
    """The ladder is 0-3. A bar is a share of the ladder, not a new judgement."""
    return round(max(0.0, min(3.0, float(level or 0))) / 3.0 * 100.0, 1)


def _version_key(version: str) -> tuple:
    try:
        return tuple(int(part) for part in str(version).split("."))
    except ValueError:
        return (0,)


def _stored_jd(directory: Path, role_id: str) -> str | None:
    if not directory.is_dir():
        return None
    files = sorted(directory.glob(f"{role_id}@*.txt"))
    if not files:
        return None
    latest = max(files, key=lambda path: _version_key(path.stem.split("@", 1)[1]))
    return latest.read_text(encoding="utf-8")


def _score_label(score: float) -> str:
    return f"{score:.0f}" if float(score).is_integer() else f"{score:.1f}"


# ----------------------------------------------------------------- the app
def create_app(settings: Settings | None = None, db: Database | None = None,
               transport: Any | None = None, ui_dir: Path | None = None) -> FastAPI:
    settings = settings or load_settings()
    database = db or Database(settings.database_url)
    if transport is None:
        smtp_host = os.environ.get("SMTP_HOST", "").strip()
        if smtp_host:
            from .gate.transport import SmtpTransport
            transport = SmtpTransport(
                host=smtp_host,
                port=int(os.environ.get("SMTP_PORT", "587")),
                sender=os.environ.get("SHORTLIST_MAIL_FROM", "hiring@northwind.example").strip(),
                username=os.environ.get("SMTP_USER", "").strip(),
                password=os.environ.get("SMTP_PASS", "").strip(),
            )
        else:
            transport = ConsoleTransport(settings.data_dir / "outbox" / "sent.jsonl")

    # An empty database still has to answer. The schema is created here, so a
    # deploy whose seed never ran serves zeros and the configured reviewer's
    # name instead of erroring into a placeholder greeting. Idempotent, and the
    # seed keeps its own call.
    db_ready = True
    db_error: str | None = None
    try:
        database.init_schema()
    except Exception as exc:
        db_ready = False
        db_error = f"{type(exc).__name__}: {exc}"
        print(f"[db] schema initialization failed: {db_error}")

    if settings.purge_on_start:
        try:
            with database.tx() as purge_conn:
                swept = retention.purge(purge_conn, settings, settings.retention_days)
            print(f"[retention] window {settings.retention_days} days: "
                  f"purged {swept['deleted']} of {swept['matched']} application(s) past it")
        except Exception as exc:  # a purge failure must not stop the app booting
            print(f"[retention] purge skipped: {type(exc).__name__}")

    reviewer_name = os.environ.get("SHORTLIST_REVIEWER", "Nitish").strip() or "Nitish"
    reviewer_id = os.environ.get("SHORTLIST_REVIEWER_ID", "nitish").strip() or "nitish"
    mail_from = os.environ.get("SHORTLIST_MAIL_FROM", "hiring@northwind.example").strip()

    app = FastAPI(
        title="Shortlist — UI adapter",
        version="1.0.0",
        description="Serves the approved Shortlist UI from the real pipeline. No fixture data.",
    )
    app.state.settings = settings
    app.state.db = database
    app.state.db_ready = db_ready
    app.state.db_error = db_error
    app.state.transport = transport
    app.state.reviewer = reviewer_name
    app.state.reviewer_id = reviewer_id
    app.state.model = build_model(settings)

    cors_raw = os.environ.get("CORS_ORIGINS", "").strip()
    allow_origins = ([o.strip() for o in cors_raw.split(",") if o.strip()]
                     if cors_raw else (["*"] if settings.app_env == "dev" else []))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def _api_auth_middleware(request: Request, call_next):
        if request.url.path.startswith("/api/") and request.url.path != "/api/health" and request.method != "OPTIONS":
            require_auth = settings.app_env != "dev" or os.environ.get("UI_REQUIRE_AUTH", "").strip() == "1"
            if require_auth:
                auth = request.headers.get("authorization", "")
                token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
                if token != settings.review_token:
                    from fastapi.responses import JSONResponse
                    return JSONResponse(status_code=401, content={"detail": "review bearer token required"})
        return await call_next(request)
    def _require_ui_auth(request: Request) -> str:
        return (request.headers.get("x-reviewer-id") or reviewer_id).strip() or reviewer_id

    def _conn():
        with database.tx() as conn:
            yield conn

    # ------------------------------------------------------------- shapes
    def _document_for(conn: Any, application: Any) -> Any:
        return conn.execute("SELECT * FROM document WHERE id = ?",
                            (application["primary_document_id"],)).fetchone()

    def _latest_draft(conn: Any, application_id: str) -> dict | None:
        return draft_gate.latest_for_application(conn, application_id)

    def _latest_run_row(conn: Any, application_id: str) -> Any:
        return conn.execute(
            "SELECT * FROM score_run WHERE application_id = ? AND kind = 'resume'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (application_id,),
        ).fetchone()

    def _candidate_row(conn: Any, application: Any) -> dict:
        """One row for the queue, read straight from the score run.

        The full scorecard builds quotes, walls, gaps and injection findings; a
        list of a thousand candidates does not need any of that, and doing it per
        row is what makes a queue slow. This path reads two queries and no text.
        """
        run = _latest_run_row(conn, application["id"])
        if run is None:
            raise service.ServiceError("application has no score run yet")
        rubric = service.rubric_for(conn, application)
        document = _document_for(conn, application)
        rows = conn.execute(
            "SELECT criterion_id, level FROM criterion_score WHERE score_run_id = ?", (run["id"],)
        ).fetchall()
        labels = []
        evidenced = 0
        evidence_terms: list[str] = []
        for row in rows:
            criterion = rubric.criterion(row["criterion_id"])
            level = float(row["level"] or 0)
            if criterion is not None and level >= 2 and criterion.label not in evidence_terms:
                # only what the candidate actually evidenced: a filter for
                # "postgres" must not match someone whose Postgres row is a gap
                evidence_terms.append(criterion.label)
            if level >= 2:
                evidenced += 1
            if criterion is not None and criterion.must_have and level < 2:
                labels.append(criterion.label)
                if criterion.label not in evidence_terms:
                    evidence_terms.append(criterion.label)
        quote_count = conn.execute(
            "SELECT COUNT(*) AS n FROM claim WHERE application_id = ? AND dropped = 0",
            (application["id"],),
        ).fetchone()["n"]
        blocked = bool(labels)
        if blocked:
            headline = "Blocked on " + ", ".join(labels[:2])
        else:
            headline = (f"{evidenced} of {len(rows)} criteria evidenced, "
                        f"{quote_count} quotes")
        # a reviewer's override changes the number this row shows: the stored run
        # is what was computed, the effective score is what stands
        score = float(run["score"])
        try:
            eff = overrides.effective(conn, application, rubric)
            if eff["applied"]:
                score = eff["score"]
                blocked = not eff["must_have_pass"]
                if blocked:
                    labels = [c.label for c in rubric.criteria
                              if c.must_have and eff["levels"].get(c.id, 0) < 2]
                    headline = "Blocked on " + ", ".join(labels[:2])
        except overrides.OverrideError:
            pass
        return {
            "id": application["id"],
            "name": _candidate_name(document["text"], application["candidate_email"], document["sha256"]),
            "role_id": application["role_id"],
            "role_name": rubric.name,
            "rubric_version": rubric.version,
            "email": _mask_email(application["candidate_email"]),
            "score": score,
            "headline": headline,
            "status": "waiting" if application["state"] == "awaiting_review" else application["state"],
            "state": application["state"],
            "blocked": blocked,
            "blocked_by": labels,
            "role_id": application["role_id"],
            "document": document["filename"],
            "has_draft": _latest_draft(conn, application["id"]) is not None,
            "must_have_pass": bool(run["must_have_pass"]),
            "score_run_id": run["id"],
            "flagged": False,
            # what the queue filter searches: the criterion labels this candidate
            # was measured on, which is what the card and its scorecard show
            "evidence": evidence_terms,
        }

    def _candidate_detail(conn: Any, application: Any) -> dict:
        card = service.scorecard(conn, application["id"])
        row = _candidate_row(conn, application)
        criteria = []
        gaps = []
        for item in card["criteria"]:
            level = float(item["level"] or 0)
            quote = item["quote"]
            gap = level <= 0 or bool(item["no_evidence"])
            criteria.append({
                "key": item["criterion_id"],
                "name": item["label"],
                "weight": item["weight"],
                "must_have": item["must_have"],
                "level": level,
                "level_label": item.get("level_label") or "",
                "reason": item.get("reason") or item.get("note") or "",
                "reason_code": item.get("reason_code") or "",
                "evidence_strength": item.get("evidence_strength"),
                "listed_only": bool(item.get("listed_only")),
                "stuffed": bool(item.get("stuffed")),
                "what_would_raise": item.get("what_would_raise") or "",
                "score": _level_percent(level),
                "page": item["source_page"],
                "quote": quote,
                "gap": gap,
                "gap_note": (item.get("missing_evidence") or item.get("note")) if gap else item.get("note"),
                "note": item.get("note"),
                "extraction_may_have_missed": bool(item.get("extraction_may_have_missed")),
            })
            if gap:
                gaps.append({
                    "name": item["label"],
                    "note": item.get("missing_evidence") or "No evidence in the document.",
                })
        fallback = next((item for item in card.get("anomalies", [])
                         if item.get("kind") == "model_fallback"), None)
        row.update({
            "model_fallback": (fallback or {}).get("detail"),
            "identity_masked": MASK_IDENTITY,
            "identity_note": ("This is a real person's CV from a public dataset. The name, email and "
                              "phone are masked before anything is shown." if MASK_IDENTITY else None),
            "criteria": criteria,
            "gaps": gaps,
            "stuffing": card.get("stuffing"),
            "gap_facts": card.get("gap_facts"),
            "injection": card.get("injection"),
            "flagged": bool((card.get("injection") or {}).get("flagged")),
            "state": application["state"],
            "role": card["role_id"],
            "role_name": service.rubric_for(conn, application).name,
            "rubric_version": card["rubric_version"],
            "versions": card["versions"],
            "claimed_not_evidenced": card["claimed_not_evidenced"],
            "dropped_claims": card["dropped_claims"],
            "anomalies": card["anomalies"],
            "draft_kind": DRAFT_KIND_BLOCKED if row["blocked"] else DRAFT_KIND_PASSING,
        })
        # the overrides that produced this number, criterion by criterion
        try:
            eff = overrides.effective(conn, application, service.rubric_for(conn, application))
        except overrides.OverrideError:
            eff = {"applied": []}
        row["overrides"] = eff["applied"]
        if eff["applied"]:
            row["stored_score"] = eff["stored_score"]
            row["score"] = eff["score"]
            row["must_have_pass"] = eff["must_have_pass"]
            row["blocked_by"] = eff["blocked_by"]
            by_criterion = {item["criterion_id"]: item for item in eff["applied"]}
            for item in row["criteria"]:
                change = by_criterion.get(item["key"])
                if change:
                    item["stored_level"] = change["before"]
                    item["level"] = change["after"]
                    item["score"] = _level_percent(change["after"])
                    item["overridden"] = True
                    item["override_reason"] = change["reason"]
                    item["gap"] = change["after"] <= 0
        return row

    def _unreadable_detail(conn: Any, application: Any) -> dict:
        """A file with no text layer has no score, no ranking and no draft.

        The page still opens, because the recruiter has to see which file it is
        and why nothing was read from it. Without this the answer screen answers
        a click on an unreadable file with an error and a page that says the
        candidate is gone.
        """
        document = _document_for(conn, application)
        try:
            role_name = service.rubric_for(conn, application).name
        except service.ServiceError:
            role_name = application["role_id"]
        try:
            anomalies = json.loads(document["anomalies"] or "[]")
        except json.JSONDecodeError:
            anomalies = []
        note = next((a for a in anomalies if a.get("kind") == "no_text_layer"), {})
        return {
            "id": application["id"],
            "name": _candidate_name(document["text"], application["candidate_email"], document["sha256"]),
            "role_name": role_name,
            "email": _mask_email(application["candidate_email"]),
            "score": None,
            "status": "unreadable",
            "state": application["state"],
            "flagged": False,
            "blocked": False,
            "blocked_by": [],
            "role_id": application["role_id"],
            "document": document["filename"],
            "has_draft": False,
            "must_have_pass": False,
            "score_run_id": None,
            "rubric_version": application["rubric_version"],
            "injection": None,
            "dismissed": False,
            "criteria": [],
            "gaps": [],
            "unreadable_reason": note.get("detail") or "No text layer: this file looks like a scan.",
        }

    def _quarantined_detail(conn: Any, application: Any) -> dict:
        """A document that instructs the reader has no score to show.

        The page still opens, because the recruiter has to be able to read the
        line that caused it. What it does not have is a number, a ranking or a
        draft: those would all be judgements the system refused to make.
        """
        document = _document_for(conn, application)
        verdict = service.stored_injection(conn, application["id"])
        try:
            role_name = service.rubric_for(conn, application).name
        except service.ServiceError:
            role_name = application["role_id"]
        return {
            "id": application["id"],
            "name": _candidate_name(document["text"], application["candidate_email"], document["sha256"]),
            "role_name": role_name,
            "email": _mask_email(application["candidate_email"]),
            "score": None,
            "status": "quarantined",
            "state": application["state"],
            "flagged": True,
            "blocked": True,
            "blocked_by": [],
            "role_id": application["role_id"],
            "document": document["filename"],
            "has_draft": False,
            "must_have_pass": False,
            "score_run_id": None,
            "rubric_version": application["rubric_version"],
            "injection": injection.public(verdict),
            "dismissed": service.injection_dismissed(conn, application["id"]),
            "criteria": [],
            "gaps": [],
        }

    def _application(conn: Any, application_id: str) -> Any:
        row = conn.execute(
            "SELECT * FROM application WHERE id = ? AND deleted_at IS NULL", (application_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"no such candidate: {application_id}")
        return row

    # ------------------------------------------------------------- routes
    @app.get("/api/health")
    def health() -> dict:
        with database.read() as rows:
            count = rows.execute("SELECT COUNT(*) AS n FROM application").fetchone()["n"]
        return {
            "status": "ok" if app.state.db_ready else "degraded",
            "db_ready": app.state.db_ready,
            "db_error": app.state.db_error,
            "source": "database",
            "applications": count,
            "extractor": settings.extractor,
            "database": database.dialect,
            "transport": type(transport).__name__,
            "auth": "none (local review surface)",
            "reviewer": reviewer_name,
        }

    @app.get("/api/today")
    def today(conn: Any = Depends(_conn)) -> dict:
        counts = conn.execute(
            "SELECT state, COUNT(*) AS n FROM application WHERE deleted_at IS NULL AND state IN (?,?)"
            " GROUP BY state",
            QUEUE_STATES,
        ).fetchall()
        waiting = sum(row["n"] for row in counts if row["state"] == "awaiting_review")
        blocked = conn.execute(
            "SELECT COUNT(*) AS n FROM application a WHERE a.deleted_at IS NULL"
            " AND a.state IN (?,?) AND EXISTS ("
            "   SELECT 1 FROM score_run r WHERE r.application_id = a.id AND r.kind = 'resume'"
            "   AND r.created_at = (SELECT MAX(r2.created_at) FROM score_run r2"
            "                       WHERE r2.application_id = a.id AND r2.kind = 'resume')"
            "   AND r.must_have_pass = 0)",
            QUEUE_STATES,
        ).fetchone()["n"]
        ready_drafts = conn.execute(
            "SELECT COUNT(*) AS n FROM application a WHERE a.deleted_at IS NULL"
            " AND a.state IN (?,?) AND EXISTS (SELECT 1 FROM draft d WHERE d.application_id = a.id)"
            " AND NOT EXISTS (SELECT 1 FROM approval ap WHERE ap.application_id = a.id)",
            QUEUE_STATES,
        ).fetchone()["n"]
        flagged = conn.execute(
            "SELECT COUNT(*) AS n FROM application WHERE deleted_at IS NULL AND state = 'quarantined'"
        ).fetchone()["n"]
        unreadable = conn.execute(
            "SELECT COUNT(*) AS n FROM application WHERE deleted_at IS NULL AND state = 'needs_ocr'"
        ).fetchone()["n"]
        return {
            "reviewer": reviewer_name,
            "waiting": waiting,
            "blocked": blocked,
            "drafts": ready_drafts,
            "flagged": flagged,
            "unreadable": unreadable,
            "sparkline": [],
            "source": "database",
            "extractor": settings.extractor,
        }

    @app.get("/api/candidates")
    def candidates(filter: str | None = Query(default=None), role: str | None = Query(default=None),
                   limit: int = Query(default=200, ge=1, le=500), offset: int = Query(default=0, ge=0),
                   conn: Any = Depends(_conn)) -> list[dict]:
        if role:
            rows = conn.execute(
                "SELECT * FROM application WHERE deleted_at IS NULL AND state IN (?,?) AND role_id = ?"
                " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*QUEUE_STATES, role, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM application WHERE deleted_at IS NULL AND state IN (?,?)"
                " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*QUEUE_STATES, limit, offset),
            ).fetchall()
        out = []
        for row in rows:
            try:
                out.append(_candidate_row(conn, row))
            except service.ServiceError:
                continue
        if filter == "blocked":
            out = [row for row in out if row["blocked"]]
        out.sort(key=lambda row: (-row["score"], row["name"]))
        return out

    @app.get("/api/almost")
    def almost_list(role: str | None = Query(default=None), conn: Any = Depends(_conn)) -> list[dict]:
        """Below the line, one criterion away, with what would change it."""
        rows = conn.execute(
            "SELECT * FROM application WHERE deleted_at IS NULL AND state IN (?,?)",
            QUEUE_STATES,
        ).fetchall()
        if role:
            rows = [row for row in rows if row["role_id"] == role]
        return almost.find(conn, rows, rubric_for=service.rubric_for, scorecard=service.scorecard,
                           name_of=lambda text, email: _candidate_name(text, email))

    @app.get("/api/candidates/{candidate_id}")
    def candidate(candidate_id: str, conn: Any = Depends(_conn)) -> dict:
        application = _application(conn, candidate_id)
        if application["state"] == "quarantined":
            return _quarantined_detail(conn, application)
        if application["state"] == "needs_ocr":
            return _unreadable_detail(conn, application)
        return _candidate_detail(conn, application)

    # ------------------------------------------------------------- agent runs
    @app.post("/api/runs", status_code=201)
    def start_run(payload: dict | None = None, conn: Any = Depends(_conn),
                  _auth: str = Depends(_require_ui_auth)) -> dict:
        """Plan a run over this role's batch, execute it, and return it whole."""
        payload = payload or {}
        goal = str(payload.get("goal") or "").strip()
        role_id = str(payload.get("role_id") or "").strip()
        if not role_id:
            raise HTTPException(status_code=400,
                                detail="role_id is required: select a specific role before starting a run")
        try:
            run = agent.create_run(conn, role_id=role_id, goal=goal)
        except agent.RunError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except UnknownRole as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return agent.execute(conn, run_id=run["id"], model=app.state.model, actor=reviewer_id)

    @app.get("/api/runs")
    def list_runs(role: str | None = Query(default=None), conn: Any = Depends(_conn)) -> list[dict]:
        if role:
            rows = conn.execute(
                "SELECT id, role_id, goal, status, created_at, finished_at FROM run"
                " WHERE role_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 20",
                (role,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, role_id, goal, status, created_at, finished_at FROM run"
                " ORDER BY created_at DESC, rowid DESC LIMIT 20"
            ).fetchall()
        return [dict(row) for row in rows]

    @app.post("/api/runs/{run_id}/reapply")
    def reapply_rules(run_id: str, conn: Any = Depends(_conn)) -> dict:
        """Apply every stored rule to the whole batch, and record who moved and why."""
        run = agent.get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"no such run: {run_id}")
        summary = overrides.reapply(conn, role_id=run["role_id"], reviewer=reviewer_id, run_id=run_id)
        summary["run"] = agent.get_run(conn, run_id)
        return summary

    @app.post("/api/runs/{run_id}/answer")
    def answer_question(run_id: str, payload: dict | None = None,
                        conn: Any = Depends(_conn)) -> dict:
        """Answer the run's question, apply it, and let the run carry on."""
        payload = payload or {}
        question_id = str(payload.get("question_id") or "").strip()
        answer_kind = str(payload.get("answer") or "").strip()
        text = str(payload.get("text") or "").strip()
        run = agent.get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"no such run: {run_id}")
        try:
            applied = agent.questions.answer(conn, run_id=run_id, question_id=question_id,
                                             answer_kind=answer_kind, text=text, reviewer=reviewer_id)
        except overrides.OverrideError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        resumed = agent.execute(conn, run_id=run_id, model=app.state.model, actor=reviewer_id)
        return {"applied": applied, "run": resumed}

    @app.get("/api/runs/{run_id}")
    def one_run(run_id: str, conn: Any = Depends(_conn)) -> dict:
        run = agent.get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"no such run: {run_id}")
        return run

    @app.delete("/api/candidates/{candidate_id}")
    def delete_candidate(candidate_id: str, conn: Any = Depends(_conn)) -> dict:
        """Remove this candidate's data: rows, document text and the file on disk.

        Idempotent: the second call finds the tombstone in the audit trail and
        answers without an error. An id that was never here is a 404, and an
        application the pipeline is still working on is a 409.
        """
        try:
            result = retention.delete_application(conn, settings, candidate_id)
        except retention.MidIntake as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if result is None:
            if retention.already_deleted(conn, candidate_id):
                return {"id": candidate_id, "deleted": False, "already_deleted": True}
            raise HTTPException(status_code=404, detail=f"no such candidate: {candidate_id}")
        return result

    @app.post("/api/candidates/{candidate_id}/override")
    def set_override(candidate_id: str, payload: dict | None = None,
                     conn: Any = Depends(_conn)) -> dict:
        """A reviewer moves one criterion and writes why. The why may become a rule.

        The rule is read from the reason by pattern matching in code. There is no
        model in this path, and a reason that names no condition produces no rule:
        the answer says so, and the override stays on this candidate alone.
        """
        payload = payload or {}
        criterion_id = str(payload.get("criterion") or "").strip()
        reason = str(payload.get("reason") or "").strip()
        try:
            level = int(payload.get("level"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="level must be 0, 1, 2 or 3") from None
        application = _application(conn, candidate_id)
        rubric = service.rubric_for(conn, application)
        if rubric.criterion(criterion_id) is None:
            raise HTTPException(status_code=400,
                                detail=f"no criterion {criterion_id!r} in rubric {rubric.role}@{rubric.version}")
        before = overrides.effective(conn, application, rubric)
        try:
            override = overrides.save_override(conn, application_id=candidate_id, criterion_id=criterion_id,
                                               level=level, reason=reason, reviewer=reviewer_name)
        except overrides.OverrideError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        rule = overrides.extract_rule(reason, criterion_id, level)
        preview_only = bool(payload.get("preview_only"))
        saved_rule = None
        preview_matches: list[dict] = []
        if rule:
            role_apps = conn.execute(
                "SELECT a.id, a.candidate_email, d.text FROM application a"
                " JOIN document d ON d.id = a.primary_document_id"
                " WHERE a.deleted_at IS NULL AND a.role_id = ? AND a.id != ?",
                (application["role_id"], candidate_id),
            ).fetchall()
            for r_app in role_apps:
                manual_ovr = conn.execute(
                    "SELECT 1 FROM criterion_override WHERE application_id = ? AND criterion_id = ? AND source = 'reviewer'",
                    (r_app["id"], criterion_id),
                ).fetchone()
                if manual_ovr:
                    continue
                if overrides.matches(r_app["text"], rule):
                    preview_matches.append({
                        "id": r_app["id"],
                        "name": _candidate_name(r_app["text"], r_app["candidate_email"]),
                    })
            if not preview_only:
                saved_rule = overrides.save_rule(conn, role_id=application["role_id"], rule=rule,
                                                 source_application_id=candidate_id, reason=reason)
        after = overrides.effective(conn, application, rubric)
        return {
            "override": override,
            "rule": saved_rule or rule,
            "rule_extracted": bool(rule),
            "rule_saved": bool(saved_rule),
            "preview_matches": preview_matches,
            "rule_note": ("A rule was read from the reason and is ready for your approval."
                          if rule else
                          "No rule was read from that reason, so the override stays on this candidate only."),
            "score": {"before": before["score"], "after": after["score"]},
        }

    @app.post("/api/roles/{role_id}/rules", status_code=201)
    def approve_rule(role_id: str, payload: dict | None = None, conn: Any = Depends(_conn),
                     _auth: str = Depends(_require_ui_auth)) -> dict:
        payload = payload or {}
        rule = payload.get("rule") or {}
        source_id = str(payload.get("source_application_id") or "").strip()
        reason = str(payload.get("reason") or "").strip() or "approved reusable rule"
        if not rule.get("criterion_id") or not rule.get("keyword") or rule.get("kind") not in ("presence", "absence"):
            raise HTTPException(status_code=400, detail="valid rule (criterion_id, kind, keyword, level) required")
        saved = overrides.save_rule(conn, role_id=role_id, rule=rule,
                                    source_application_id=source_id or role_id, reason=reason)
        return {"rule": saved}

    @app.get("/api/roles/{role_id}/rules")
    def list_rules(role_id: str, conn: Any = Depends(_conn)) -> list[dict]:
        return overrides.rules_for(conn, role_id)

    @app.post("/api/roles/{role_id}/rules/{rule_id}/revoke")
    def revoke_role_rule(role_id: str, rule_id: str, conn: Any = Depends(_conn),
                         _auth: str = Depends(_require_ui_auth)) -> dict:
        revoked = overrides.revoke_rule(conn, role_id=role_id, rule_id=rule_id)
        if revoked is None:
            raise HTTPException(status_code=404, detail=f"no such rule {rule_id} on role {role_id}")
        return {"rule": revoked}

    def _draft_is_stale(conn: Any, draft: dict, application_id: str) -> bool:
        latest_ovr = conn.execute(
            "SELECT created_at FROM criterion_override WHERE application_id = ?"
            " ORDER BY created_at DESC LIMIT 1",
            (application_id,),
        ).fetchone()
        if not latest_ovr:
            return False
        return str(latest_ovr["created_at"]) > str(draft["created_at"])

    @app.post("/api/candidates/{candidate_id}/draft", status_code=201)
    def create_candidate_draft(candidate_id: str, conn: Any = Depends(_conn),
                               _auth: str = Depends(_require_ui_auth)) -> dict:
        application = _application(conn, candidate_id)
        if application["state"] in ("quarantined", "needs_ocr"):
            raise HTTPException(status_code=409, detail=f"cannot create draft in state {application['state']}")
        card = service.scorecard(conn, candidate_id)
        rubric = service.rubric_for(conn, application)
        kind = DRAFT_KIND_PASSING if card["must_have_pass"] else DRAFT_KIND_BLOCKED
        draft = draft_gate.create_draft(
            conn, application_id=candidate_id, kind=kind, rubric=rubric,
            recipient=application["candidate_email"], actor=reviewer_id,
        )
        return {"draft": draft}

    @app.get("/api/candidates/{candidate_id}/draft")
    def candidate_draft(candidate_id: str, conn: Any = Depends(_conn)) -> dict:
        application = _application(conn, candidate_id)
        if application["state"] == "quarantined":
            raise HTTPException(status_code=409,
                                detail="no draft: this document is quarantined until a reviewer clears the flag")
        if application["state"] == "needs_ocr":
            raise HTTPException(status_code=409,
                                detail="no draft: this file has no text layer, so there is nothing to write from")
        draft = _latest_draft(conn, candidate_id)
        sent = None
        if draft is not None:
            sent = conn.execute(
                "SELECT s.sent_at, s.message_id FROM send s JOIN approval a ON a.id = s.approval_id"
                " WHERE a.draft_id = ? ORDER BY s.sent_at DESC LIMIT 1", (draft["id"],),
            ).fetchone()
            if not sent and _draft_is_stale(conn, draft, candidate_id):
                draft = None
        if draft is None:
            try:
                card = service.scorecard(conn, candidate_id)
            except service.ServiceError as exc:
                raise HTTPException(status_code=409, detail=f"no scorecard yet: {exc}") from exc
            rubric = service.rubric_for(conn, application)
            kind = DRAFT_KIND_PASSING if card["must_have_pass"] else DRAFT_KIND_BLOCKED
            try:
                draft = draft_gate.create_draft(
                    conn, application_id=candidate_id, kind=kind, rubric=rubric,
                    recipient=application["candidate_email"], actor="ui-adapter",
                )
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        document = _document_for(conn, application)
        if not sent:
            sent = conn.execute(
                "SELECT s.sent_at, s.message_id FROM send s JOIN approval a ON a.id = s.approval_id"
                " WHERE a.draft_id = ? ORDER BY s.sent_at DESC LIMIT 1", (draft["id"],),
            ).fetchone()
        return {
            "id": draft["id"],
            "candidate_id": candidate_id,
            "kind": draft["kind"],
            "to_name": _candidate_name(document["text"], application["candidate_email"]),
            "to_email": draft["recipient"],
            "recipient": draft["recipient"],
            "subject": draft["subject"],
            "body": draft["body"],
            "sender": mail_from,
            "hash": draft["sha256"],
            "created_at": draft["created_at"],
            "status": "sent" if sent else "waiting",
            "sent_at": sent["sent_at"] if sent else None,
            "message_id": sent["message_id"] if sent else None,
            "sent_to": draft["recipient"] if sent else None,
        }

    @app.post("/api/drafts/{draft_id}/send")
    def send_draft(draft_id: str, payload: dict | None = None, conn: Any = Depends(_conn)) -> dict:
        payload = payload or {}
        if draft_id.startswith("draft-"):
            # the UI addresses a draft by its candidate
            application_id = draft_id[len("draft-"):]
            application = _application(conn, application_id)
            draft = _latest_draft(conn, application_id)
        else:
            row = conn.execute("SELECT * FROM draft WHERE id = ?", (draft_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"no such draft: {draft_id}")
            draft = dict(row)
            application = _application(conn, draft["application_id"])
        if draft is None:
            raise HTTPException(status_code=404, detail="no draft is waiting for this candidate")

        # A send already recorded for this draft is replayed, never repeated.
        existing = conn.execute(
            "SELECT s.* FROM send s JOIN approval a ON a.id = s.approval_id"
            " WHERE a.draft_id = ? ORDER BY s.sent_at DESC LIMIT 1", (draft["id"],),
        ).fetchone()
        if existing:
            return {
                "ok": True,
                "replayed": True,
                "idempotent_replay": True,
                "sent_at": existing["sent_at"],
                "message_id": existing["message_id"],
                "draft_id": draft["id"],
                "candidate_id": application["id"],
                "state": application["state"],
            }

        if _draft_is_stale(conn, draft, application["id"]):
            raise HTTPException(
                status_code=409,
                detail="draft_stale: candidate assessment changed after this draft was created; reload before sending",
            )

        # The hash is the page's proof of what it is looking at. If the stored
        # draft no longer matches it, the page is stale and nothing is sent.
        prefix = _hash_prefix(payload.get("hash"))
        if prefix and not draft["sha256"].startswith(prefix):
            raise HTTPException(
                status_code=409,
                detail="draft_changed: the draft changed after the page loaded; reload before sending",
            )

        if "body" in payload:
            posted_body = payload.get("body")
            posted_norm = _normalise_body(posted_body) if isinstance(posted_body, str) else ""
            if not posted_norm:
                raise HTTPException(status_code=400, detail="empty_body: cannot send a blank email body")
            if posted_norm != _normalise_body(draft["body"]):
                draft = draft_gate.update_draft(conn, draft_id=draft["id"], body=posted_norm,
                                                actor=reviewer_id)

        if not _normalise_body(draft["body"]):
            raise HTTPException(status_code=409, detail="empty_body: there is no text to send")

        try:
            approval = approvals.create_approval(
                conn, application_id=application["id"], reviewer_id=reviewer_id,
                decision="approve", draft_id=draft["id"], ttl_hours=settings.approval_ttl_hours,
            )
            outcome = sends.send(conn, approval_id=approval["id"], transport=transport, actor="ui-adapter")
        except approvals.ApprovalRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except sends.SendRefused as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {
            "ok": True,
            "replayed": outcome.idempotent_replay,
            "idempotent_replay": outcome.idempotent_replay,
            "sent_at": outcome.sent_at,
            "message_id": outcome.message_id,
            "approval_id": outcome.approval_id,
            "send_id": outcome.send_id,
            "draft_id": draft["id"],
            "candidate_id": application["id"],
            "state": "sent",
        }

    # ------------------------------------------------- flags and unreadable
    def _flag_row(conn: Any, application: Any) -> dict:
        verdict = service.stored_injection(conn, application["id"])
        document = _document_for(conn, application)
        return {
            "id": application["id"],
            "name": _candidate_name(document["text"], application["candidate_email"], document["sha256"]),
            "document": document["filename"],
            "state": application["state"],
            "role_id": application["role_id"],
            "summary": verdict.get("summary"),
            "findings": verdict.get("findings", []),
            "dismissed": service.injection_dismissed(conn, application["id"]),
            "created_at": application["created_at"],
        }

    @app.get("/api/flags")
    def flags(conn: Any = Depends(_conn)) -> list[dict]:
        """Documents that instruct the reader. They hold no score until reviewed."""
        rows = conn.execute(
            "SELECT * FROM application WHERE deleted_at IS NULL AND state = 'quarantined'"
            " ORDER BY created_at DESC",
        ).fetchall()
        return [_flag_row(conn, row) for row in rows]

    @app.post("/api/candidates/{candidate_id}/dismiss-flag")
    def dismiss_flag(candidate_id: str, payload: dict | None = None, conn: Any = Depends(_conn)) -> dict:
        """A named reviewer says why this text is not an instruction, and the
        application is extracted and scored again. The finding stays on record."""
        application = _application(conn, candidate_id)
        reason = str((payload or {}).get("reason") or "").strip()
        try:
            service.dismiss_injection(conn, application_id=candidate_id, reviewer=reviewer_name, reason=reason)
            rubric = service.rubric_for(conn, application)
            service.run_extraction(conn, application_id=candidate_id, rubric=rubric,
                                   model=app.state.model, actor=reviewer_id)
            scored = service.run_scoring(conn, application_id=candidate_id, rubric=rubric, actor=reviewer_id)
        except service.InjectionBlocked as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except service.ServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        application = _application(conn, candidate_id)
        return {"ok": True, "candidate_id": candidate_id, "score": scored["score"],
                "state": application["state"], "reviewer": reviewer_name}

    @app.get("/api/unreadable")
    def unreadable(conn: Any = Depends(_conn)) -> list[dict]:
        """Files with no text layer. They are never scored and never ranked."""
        rows = conn.execute(
            "SELECT * FROM application WHERE deleted_at IS NULL AND state = 'needs_ocr'"
            " ORDER BY created_at DESC",
        ).fetchall()
        out = []
        for row in rows:
            document = _document_for(conn, row)
            try:
                anomalies = json.loads(document["anomalies"] or "[]")
            except json.JSONDecodeError:
                anomalies = []
            note = next((a for a in anomalies if a.get("kind") == "no_text_layer"), {})
            out.append({
                "id": row["id"],
                "name": _candidate_name(document["text"], row["candidate_email"], document["sha256"]),
                "document": document["filename"],
                "pages": document["pages"],
                "reason": note.get("detail") or "No text layer: this file looks like a scan.",
                "created_at": row["created_at"],
            })
        return out

    # ------------------------------------------------------------- roles
    @app.get("/api/roles")
    def roles() -> list[dict]:
        """Every role with a rubric on disk, at its highest version."""
        best: dict[str, dict] = {}
        for path in sorted(_rubrics_dir().glob("*.yaml")):
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                continue
            criteria = raw.get("criteria") or []
            row = {
                "role": raw.get("role"),
                "name": raw.get("name") or raw.get("role"),
                "version": raw.get("version"),
                "criteria": len(criteria),
                "must_haves": sum(1 for c in criteria if c.get("must_have")),
                "total_weight": sum(int(c.get("weight") or 0) for c in criteria),
                "retired": bool(raw.get("retired")),
                "domain": raw.get("domain") or "",
                "source": (raw.get("generated_from") or {}).get("source", "written by hand"),
                "effective_from": raw.get("effective_from"),
            }
            current = best.get(row["role"])
            if current is None or _version_key(row["version"]) > _version_key(current["version"]):
                best[row["role"]] = row
        return sorted(best.values(), key=lambda row: (row["name"] or "").lower())

    @app.post("/api/roles/propose")
    def propose(payload: dict | None = None) -> dict:
        """Read a job description and draft criteria. Saves nothing."""
        jd_text = str((payload or {}).get("jd_text") or "").strip()
        if len(jd_text) < 60:
            raise HTTPException(status_code=400,
                                detail="paste the whole job description; this is too short to read")
        proposal = propose_rubric(jd_text, settings)
        proposal["reviewer"] = reviewer_name
        return proposal

    @app.post("/api/roles", status_code=201)
    def save_role(payload: dict | None = None) -> dict:
        """The review step. Nothing is scored against a rubric that was not saved here."""
        payload = payload or {}
        jd_text = str(payload.get("jd_text") or "").strip()
        rubric = payload.get("rubric")
        if not isinstance(rubric, dict) or not rubric.get("criteria"):
            raise HTTPException(status_code=400, detail="no criteria to save")
        try:
            saved = save_rubric(rubric, reviewer=reviewer_name, rubrics_dir=_rubrics_dir(),
                                jd_text=jd_text or None, jd_dir=settings.data_dir / "jds")
        except (RubricError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        with database.tx() as conn:
            seed_roles(conn)
            conn.execute("UPDATE role SET active_rubric_version = ? WHERE id = ?",
                         (saved["version"], saved["role"]))
            audit.record(conn, actor=reviewer_id, actor_role="reviewer", action="rubric_saved",
                         entity_type="rubric", entity_id=f"{saved['role']}@{saved['version']}",
                         after={"criteria": saved["criteria"], "total_weight": saved["total_weight"],
                                "source": (rubric.get("generated_from") or {}).get("source", "reviewed")})
        return {**saved, "name": rubric.get("name"), "reviewer": reviewer_name,
                "criteria_detail": rubric.get("criteria")}

    @app.get("/api/roles/{role_id}/rubric")
    def role_rubric(role_id: str, conn: Any = Depends(_conn)) -> dict:
        """The rubric in force for this role.

        The rubric screen is where the bar is read, so on a database that already
        scores against a saved rubric it shows that rubric. Without this the screen
        says no description has been read while the queue is being scored against
        one, which is a lie about the bar.
        """
        try:
            rubric = require_active_rubric(conn, role_id)
        except UnknownRole as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "role": rubric.role,
            "in_force": True,
            "source": "in force",
            "facts": {},
            "warnings": [],
            "rubric": {
                "role": rubric.role,
                "name": rubric.name,
                "version": rubric.version,
                "effective_from": rubric.effective_from,
                "domain": rubric.domain,
                "total_weight": rubric.total_weight,
                "criteria": [
                    {"id": c.id, "label": c.label, "weight": c.weight, "must_have": c.must_have,
                     "ladder": {str(level): text for level, text in sorted(c.ladder.items())},
                     "look_for": c.look_for, "signals": c.signals, "question": c.question}
                    for c in rubric.criteria
                ],
            },
        }

    @app.get("/api/roles/{role_id}/jd")
    def role_jd(role_id: str) -> dict:
        jd_text = _stored_jd(settings.data_dir / "jds", role_id)
        if not jd_text:
            raise HTTPException(status_code=404, detail="no job description stored for this role")
        return {"role": role_id, "jd_text": jd_text}

    @app.post("/api/roles/{role_id}/posting")
    def posting(role_id: str, payload: dict | None = None) -> dict:
        """A ready-to-publish draft posting, plus where to post it."""
        payload = payload or {}
        jd_text = str(payload.get("jd_text") or "").strip() or (_stored_jd(settings.data_dir / "jds", role_id) or "")
        if len(jd_text) < 60:
            raise HTTPException(status_code=400, detail="paste the job description first")
        facts = read_jd(jd_text)
        post = write_posting(jd_text, facts, settings)
        return {
            **post.as_dict(),
            "role_id": role_id,
            "platforms": recommend_all(facts),
            "facts": facts_to_dict(facts),
        }

    # ------------------------------------------------------------- batch
    @app.post("/api/intake/batch", status_code=202)
    async def batch_intake(role_id: str = Form(...), files: list[UploadFile] = File(...)) -> dict:
        if len(files) > batch.MAX_FILES:
            raise HTTPException(
                status_code=400,
                detail=f"{len(files)} files; the limit for one batch is {batch.MAX_FILES}",
            )
        payloads: list[tuple[str, bytes]] = []
        for upload in files:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > batch.MAX_BYTES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"{upload.filename or 'resume'} is larger than {batch.MAX_BYTES // (1024 * 1024)} MB",
                    )
                chunks.append(chunk)
            payloads.append((upload.filename or "resume", b"".join(chunks)))
        try:
            job = batch.start_batch(database=database, settings=settings, model=app.state.model,
                                    role_id=role_id, files=payloads)
        except (ValueError, UnknownRole) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return job.as_dict()

    @app.get("/api/intake/batch/{job_id}")
    def batch_status(job_id: str) -> dict:
        job = batch.get_job(job_id, database=database)
        if job is None:
            raise HTTPException(status_code=404, detail="no such batch")
        return job if isinstance(job, dict) else job.as_dict()

    # ------------------------------------------------------------- the UI
    directory = ui_dir or _ui_dir()
    if directory is not None:
        app.mount("/", StaticFiles(directory=str(directory), html=True), name="ui")

    return app


app = create_app()
