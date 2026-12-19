-- AI HR Recruiter — schema v1 (SQLite dialect).
--
-- Postgres portability: every type below has a direct Postgres equivalent and the
-- code never relies on SQLite-only SQL. The substitutions are:
--   TEXT ids            -> uuid
--   TEXT timestamps     -> timestamptz
--   REAL score/level    -> numeric(4,1) / numeric(2,1)
--   INTEGER booleans    -> boolean
--   TEXT json           -> jsonb
--   span_start/span_end -> a single int4range column `span` (see docs/postgres.md)
-- app/schema_postgres.sql is the translated file; db.py picks it from DATABASE_URL.
-- Invariants that are triggers here become trigger functions there, same names.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- roles
CREATE TABLE IF NOT EXISTS role (
    id                   TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    active_rubric_version TEXT,
    created_at           TEXT NOT NULL
);

-- ------------------------------------------------------------ documents
-- One row per unique file content. Never modified: re-parsing creates a new row
-- (new id, same sha256 is impossible, so a re-parse bumps kind/version instead).
CREATE TABLE IF NOT EXISTS document (
    id              TEXT PRIMARY KEY,
    sha256          TEXT NOT NULL UNIQUE,
    role_id         TEXT NOT NULL REFERENCES role(id),
    kind            TEXT NOT NULL DEFAULT 'resume' CHECK (kind IN ('resume','transcript')),
    filename        TEXT NOT NULL,
    mime            TEXT NOT NULL,
    storage_key     TEXT NOT NULL,
    pages           INTEGER NOT NULL DEFAULT 1,
    page_offsets    TEXT NOT NULL DEFAULT '[]',   -- JSON array of page start offsets
    text            TEXT NOT NULL,                -- normalized, offsets stable forever
    candidate_email TEXT,
    anomalies       TEXT NOT NULL DEFAULT '[]',
    extractor_model TEXT,
    created_at      TEXT NOT NULL,
    deleted_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_document_email ON document(candidate_email);

-- ---------------------------------------------------------- applications
CREATE TABLE IF NOT EXISTS application (
    id                  TEXT PRIMARY KEY,
    role_id             TEXT NOT NULL REFERENCES role(id),
    rubric_version      TEXT NOT NULL,           -- fixed at intake
    state               TEXT NOT NULL CHECK (state IN (
                            'intake','extracting','scoring','awaiting_review',
                            'held','approved','sent','interviewing','closed',
                            'quarantined','needs_ocr')),
    candidate_email     TEXT,
    primary_document_id TEXT NOT NULL REFERENCES document(id),
    close_reason        TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    deleted_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_application_state ON application(state);
CREATE INDEX IF NOT EXISTS idx_application_email ON application(candidate_email);

CREATE TABLE IF NOT EXISTS application_document (
    application_id TEXT NOT NULL REFERENCES application(id),
    document_id    TEXT NOT NULL REFERENCES document(id),
    PRIMARY KEY (application_id, document_id)
);

-- ---------------------------------------------------------------- claims
-- A claim exists only with a verbatim quote located at [span_start, span_end).
-- The trigger below makes that a database invariant, not a convention.
CREATE TABLE IF NOT EXISTS claim (
    id                TEXT PRIMARY KEY,
    application_id    TEXT NOT NULL REFERENCES application(id),
    document_id       TEXT NOT NULL REFERENCES document(id),
    source            TEXT NOT NULL DEFAULT 'resume' CHECK (source IN ('resume','transcript')),
    criterion_id      TEXT NOT NULL,
    statement         TEXT NOT NULL,
    quote             TEXT NOT NULL,
    page              INTEGER NOT NULL DEFAULT 1,
    span_start        INTEGER,
    span_end          INTEGER,
    strength          TEXT NOT NULL CHECK (strength IN ('explicit','implied','listed')),
    extractor_version TEXT NOT NULL,
    dropped           INTEGER NOT NULL DEFAULT 0 CHECK (dropped IN (0,1)),
    drop_reason       TEXT,
    created_at        TEXT NOT NULL,
    -- A kept claim must be locatable; a dropped claim has no span.
    CHECK (dropped = 1 OR (span_start IS NOT NULL AND span_end IS NOT NULL AND span_end > span_start))
);
CREATE INDEX IF NOT EXISTS idx_claim_application ON claim(application_id, criterion_id);

CREATE TRIGGER IF NOT EXISTS trg_claim_quote_is_substring
BEFORE INSERT ON claim
FOR EACH ROW WHEN NEW.dropped = 0
BEGIN
    SELECT RAISE(ABORT, 'claim.quote is not a verbatim substring of document.text at span')
    WHERE (SELECT substr(d.text, NEW.span_start + 1, NEW.span_end - NEW.span_start)
             FROM document d WHERE d.id = NEW.document_id) IS NOT NEW.quote;
END;

CREATE TRIGGER IF NOT EXISTS trg_claim_dropped_has_reason
BEFORE INSERT ON claim
FOR EACH ROW WHEN NEW.dropped = 1 AND (NEW.drop_reason IS NULL OR trim(NEW.drop_reason) = '')
BEGIN
    SELECT RAISE(ABORT, 'a dropped claim must record a drop_reason');
END;

CREATE TABLE IF NOT EXISTS extraction_anomaly (
    id             TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES application(id),
    document_id    TEXT NOT NULL REFERENCES document(id),
    kind           TEXT NOT NULL,
    detail         TEXT,
    payload        TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_anomaly_application ON extraction_anomaly(application_id);

-- --------------------------------------------------- injection reviews
-- A quarantined application holds no score. One dismissal by a named reviewer
-- releases it, with the reason on the record. Dismissing is a reviewed act,
-- never an automatic pass: the application re-enters the pipeline at extraction
-- and is scored exactly as any other.
CREATE TABLE IF NOT EXISTS injection_review (
    id             TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES application(id),
    reviewer       TEXT NOT NULL,
    reason         TEXT NOT NULL,
    findings       TEXT NOT NULL DEFAULT '[]',
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_injection_review_application ON injection_review(application_id);

-- ------------------------------------------------------------ score runs
CREATE TABLE IF NOT EXISTS score_run (
    id                TEXT PRIMARY KEY,
    application_id    TEXT NOT NULL REFERENCES application(id),
    document_id       TEXT NOT NULL REFERENCES document(id),
    kind              TEXT NOT NULL DEFAULT 'resume' CHECK (kind IN ('resume','interview','merged')),
    document_sha256   TEXT NOT NULL,
    rubric_version    TEXT NOT NULL,
    scorer_version    TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    model_id          TEXT NOT NULL,
    prompt_version    TEXT NOT NULL,
    score             REAL NOT NULL,
    must_have_pass    INTEGER NOT NULL CHECK (must_have_pass IN (0,1)),
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_score_run_application ON score_run(application_id, created_at);

-- level is REAL because the merged resume+interview score is a 50/50 blend of two
-- integer levels (doc §8). Resume-only and interview-only runs always store integers.
CREATE TABLE IF NOT EXISTS criterion_score (
    score_run_id              TEXT NOT NULL REFERENCES score_run(id),
    criterion_id              TEXT NOT NULL,
    level                     REAL NOT NULL CHECK (level >= 0 AND level <= 3),
    weight                    INTEGER NOT NULL,
    evidence_claim_ids        TEXT NOT NULL DEFAULT '[]',  -- JSON array
    no_evidence               INTEGER NOT NULL DEFAULT 0 CHECK (no_evidence IN (0,1)),
    missing_evidence          TEXT,
    extraction_may_have_missed INTEGER NOT NULL DEFAULT 0 CHECK (extraction_may_have_missed IN (0,1)),
    note                      TEXT,
    reason_code               TEXT,   -- why this level: listed_only, above_bar, duration_below_bar, ...
    PRIMARY KEY (score_run_id, criterion_id)
);

-- Invariant: a level above zero exists only with at least one claim behind it.
CREATE TRIGGER IF NOT EXISTS trg_criterion_score_needs_evidence
BEFORE INSERT ON criterion_score
FOR EACH ROW WHEN NEW.level > 0 AND (NEW.evidence_claim_ids IS NULL OR NEW.evidence_claim_ids IN ('', '[]'))
BEGIN
    SELECT RAISE(ABORT, 'criterion_score with level > 0 requires at least one evidence claim');
END;

CREATE TRIGGER IF NOT EXISTS trg_criterion_score_evidence_exists
BEFORE INSERT ON criterion_score
FOR EACH ROW WHEN NEW.level > 0
BEGIN
    SELECT RAISE(ABORT, 'criterion_score references a claim that is missing or was dropped')
    WHERE EXISTS (
        SELECT 1 FROM json_each(NEW.evidence_claim_ids) je
        LEFT JOIN claim c ON c.id = je.value
        WHERE c.id IS NULL OR c.dropped = 1
    );
END;

-- ----------------------------------------------------------- drafts/gate
CREATE TABLE IF NOT EXISTS draft (
    id             TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES application(id),
    kind           TEXT NOT NULL,
    recipient      TEXT NOT NULL,
    subject        TEXT NOT NULL,
    body           TEXT NOT NULL,
    sha256         TEXT NOT NULL,     -- recomputed on every edit
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_draft_application ON draft(application_id);

CREATE TABLE IF NOT EXISTS approval (
    id             TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES application(id),
    reviewer_id    TEXT NOT NULL,
    decision       TEXT NOT NULL CHECK (decision IN ('approve','hold','reject')),
    draft_id       TEXT REFERENCES draft(id),
    draft_sha256   TEXT,
    recipient      TEXT,
    edited_diff    TEXT,              -- JSON: {field: [old, new]}
    expires_at     TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approval_application ON approval(application_id);

-- The send record points at the approval, never at the draft, so a draft edited
-- after approval cannot be sent on the old approval.
CREATE TABLE IF NOT EXISTS send (
    id                TEXT PRIMARY KEY,
    approval_id       TEXT NOT NULL UNIQUE REFERENCES approval(id),  -- idempotency
    draft_id          TEXT NOT NULL REFERENCES draft(id),
    message_id        TEXT,
    sent_at           TEXT NOT NULL,
    provider_response TEXT
);

CREATE TRIGGER IF NOT EXISTS trg_send_requires_approve_decision
BEFORE INSERT ON send
FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'send requires an approval whose decision is approve')
    WHERE NOT EXISTS (SELECT 1 FROM approval a WHERE a.id = NEW.approval_id AND a.decision = 'approve');
    SELECT RAISE(ABORT, 'send draft hash does not match the approved draft hash')
    WHERE NOT EXISTS (
        SELECT 1 FROM approval a JOIN draft d ON d.id = NEW.draft_id
        WHERE a.id = NEW.approval_id AND a.draft_sha256 = d.sha256 AND a.draft_id = d.id
    );
END;

CREATE TABLE IF NOT EXISTS suppression (
    email      TEXT PRIMARY KEY,
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- ------------------------------------------------------------ interviews
CREATE TABLE IF NOT EXISTS interview (
    id                     TEXT PRIMARY KEY,
    application_id         TEXT NOT NULL REFERENCES application(id),
    provider               TEXT NOT NULL DEFAULT 'retell',
    provider_call_id       TEXT UNIQUE,
    status                 TEXT NOT NULL CHECK (status IN ('scheduled','in_progress','completed','failed')),
    transcript_document_id TEXT REFERENCES document(id),
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interview_question (
    id               TEXT PRIMARY KEY,
    interview_id     TEXT NOT NULL REFERENCES interview(id),
    criterion_id     TEXT NOT NULL,
    text             TEXT NOT NULL,
    trigger_claim_id TEXT REFERENCES claim(id),
    no_claim         INTEGER NOT NULL DEFAULT 0 CHECK (no_claim IN (0,1))
);

CREATE TABLE IF NOT EXISTS transcript_segment (
    id           TEXT PRIMARY KEY,
    interview_id TEXT NOT NULL REFERENCES interview(id),
    speaker      TEXT NOT NULL CHECK (speaker IN ('agent','candidate')),
    text         TEXT NOT NULL,
    start_ms     INTEGER NOT NULL,
    end_ms       INTEGER NOT NULL
);

-- ------------------------------------------------------- audit (append-only)
CREATE TABLE IF NOT EXISTS audit_event (
    id          TEXT PRIMARY KEY,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    actor_role  TEXT NOT NULL,
    action      TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    before      TEXT,
    after       TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_event(entity_type, entity_id);

CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_event
BEGIN SELECT RAISE(ABORT, 'audit_event is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_event
BEGIN SELECT RAISE(ABORT, 'audit_event is append-only'); END;

-- ------------------------------------------------------------- caches
CREATE TABLE IF NOT EXISTS extraction_cache (
    key        TEXT PRIMARY KEY,     -- sha256 of (doc hash, extractor, prompt, model, pass)
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- --------------------------------------------------------- calibration
CREATE TABLE IF NOT EXISTS calibration_label (
    set_id       TEXT NOT NULL,
    case_id      TEXT NOT NULL,
    criterion_id TEXT NOT NULL,
    level        INTEGER NOT NULL CHECK (level BETWEEN 0 AND 3),
    PRIMARY KEY (set_id, case_id, criterion_id)
);

CREATE TABLE IF NOT EXISTS calibration_run (
    id             TEXT PRIMARY KEY,
    set_id         TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    agreement      INTEGER NOT NULL,
    total          INTEGER NOT NULL,
    report         TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

-- ------------------------------------------------------------ agent runs
-- A run is one pass over a batch with a stated goal. Its plan and its decision
-- log are both stored, because a run that cannot say what it did and skipped is
-- not accountable. The log is append-only, like the audit trail.
CREATE TABLE IF NOT EXISTS run (
    id          TEXT PRIMARY KEY,
    role_id     TEXT NOT NULL REFERENCES role(id),
    goal        TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN
                    ('planning','running','waiting_for_answer','done','failed')),
    plan        TEXT NOT NULL DEFAULT '[]',
    result      TEXT,
    created_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_run_role ON run(role_id, created_at);

CREATE TABLE IF NOT EXISTS run_decision (
    id      TEXT PRIMARY KEY,
    run_id  TEXT NOT NULL REFERENCES run(id),
    seq     INTEGER NOT NULL,
    ts      TEXT NOT NULL,
    step    TEXT NOT NULL,
    action  TEXT NOT NULL,
    target  TEXT,
    reason  TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    outcome TEXT
);
CREATE INDEX IF NOT EXISTS idx_run_decision_run ON run_decision(run_id, seq);

CREATE TRIGGER IF NOT EXISTS trg_run_decision_no_update
BEFORE UPDATE ON run_decision
BEGIN SELECT RAISE(ABORT, 'run_decision is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_run_decision_no_delete
BEFORE DELETE ON run_decision
BEGIN SELECT RAISE(ABORT, 'run_decision is append-only'); END;

-- ------------------------------------------------ reviewer overrides and rules
-- An override is a reviewer's own decision on one candidate. A rule is that
-- decision generalised from the written reason by pattern matching in code. Both
-- are kept: the override always applies to its candidate, the rule can be applied
-- to the batch.
CREATE TABLE IF NOT EXISTS criterion_override (
    id             TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES application(id),
    criterion_id   TEXT NOT NULL,
    level          INTEGER NOT NULL CHECK (level BETWEEN 0 AND 3),
    reason         TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    reviewer       TEXT NOT NULL,
    rule_id        TEXT,
    source         TEXT NOT NULL DEFAULT 'reviewer' CHECK (source IN ('reviewer','rule')),
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_override_application ON criterion_override(application_id);

CREATE TABLE IF NOT EXISTS rule (
    id                    TEXT PRIMARY KEY,
    role_id               TEXT NOT NULL REFERENCES role(id),
    criterion_id          TEXT NOT NULL,
    kind                  TEXT NOT NULL CHECK (kind IN ('presence','absence')),
    keyword               TEXT NOT NULL,
    level                 INTEGER NOT NULL CHECK (level BETWEEN 0 AND 3),
    source_application_id TEXT NOT NULL,
    reason_excerpt        TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked')),
    revoked_at            TEXT,
    created_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rule_role ON rule(role_id, created_at);

-- ------------------------------------------------------- run questions
-- When a criterion's number rests on thin or contradictory evidence, the run
-- stops and asks one question instead of guessing. Three at most per run; the
-- rest are carried to the summary as unresolved, with the reason.
CREATE TABLE IF NOT EXISTS run_question (
    id             TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL REFERENCES run(id),
    seq            INTEGER NOT NULL,
    application_id TEXT NOT NULL,
    criterion_id   TEXT NOT NULL,
    text           TEXT NOT NULL,
    options        TEXT NOT NULL,
    evidence       TEXT NOT NULL DEFAULT '[]',
    answer         TEXT,
    answer_kind    TEXT,
    created_at     TEXT NOT NULL,
    answered_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_run_question_run ON run_question(run_id, seq);

CREATE TABLE IF NOT EXISTS run_memory (
    id                       TEXT PRIMARY KEY,
    run_id                   TEXT NOT NULL REFERENCES run(id),
    source_run_id            TEXT,
    role_id                  TEXT NOT NULL REFERENCES role(id),
    rules_count              INTEGER NOT NULL DEFAULT 0,
    overrides_count          INTEGER NOT NULL DEFAULT 0,
    answered_questions_count INTEGER NOT NULL DEFAULT 0,
    summary                  TEXT NOT NULL,
    created_at               TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_memory_run ON run_memory(run_id);

CREATE TABLE IF NOT EXISTS batch_job (
    id             TEXT PRIMARY KEY,
    role_id        TEXT NOT NULL,
    role_name      TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    state          TEXT NOT NULL,
    payload        TEXT NOT NULL,
    started_at     TEXT NOT NULL,
    finished_at    TEXT
);
