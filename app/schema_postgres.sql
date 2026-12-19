-- AI HR Recruiter — schema v1, Postgres dialect.
-- Translation of schema.sql. Type substitutions: TEXT ids -> uuid, TEXT
-- timestamps -> timestamptz, INTEGER booleans -> boolean, REAL -> numeric,
-- TEXT json -> jsonb, span_start/span_end -> a single int4range column.
-- Not exercised in this repository's test run: no Postgres server was available.
-- See docs/postgres.md before pointing DATABASE_URL at a server.

CREATE TABLE IF NOT EXISTS role (
    id                    uuid PRIMARY KEY,
    name                  text NOT NULL,
    active_rubric_version text,
    created_at            timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS document (
    id              uuid PRIMARY KEY,
    sha256          text NOT NULL UNIQUE,
    role_id         uuid NOT NULL REFERENCES role(id),
    kind            text NOT NULL DEFAULT 'resume' CHECK (kind IN ('resume','transcript')),
    filename        text NOT NULL,
    mime            text NOT NULL,
    storage_key     text NOT NULL,
    pages           integer NOT NULL DEFAULT 1,
    page_offsets    jsonb NOT NULL DEFAULT '[]'::jsonb,
    text            text NOT NULL,
    candidate_email text,
    anomalies       jsonb NOT NULL DEFAULT '[]'::jsonb,
    extractor_model text,
    created_at      timestamptz NOT NULL,
    deleted_at      timestamptz
);
CREATE INDEX IF NOT EXISTS idx_document_email ON document(candidate_email);

CREATE TABLE IF NOT EXISTS application (
    id                  uuid PRIMARY KEY,
    role_id             uuid NOT NULL REFERENCES role(id),
    rubric_version      text NOT NULL,
    state               text NOT NULL CHECK (state IN (
                            'intake','extracting','scoring','awaiting_review',
                            'held','approved','sent','interviewing','closed',
                            'quarantined','needs_ocr')),
    candidate_email     text,
    primary_document_id uuid NOT NULL REFERENCES document(id),
    close_reason        text,
    created_at          timestamptz NOT NULL,
    updated_at          timestamptz NOT NULL,
    deleted_at          timestamptz
);
CREATE INDEX IF NOT EXISTS idx_application_state ON application(state);
CREATE INDEX IF NOT EXISTS idx_application_email ON application(candidate_email);

CREATE TABLE IF NOT EXISTS application_document (
    application_id uuid NOT NULL REFERENCES application(id),
    document_id    uuid NOT NULL REFERENCES document(id),
    PRIMARY KEY (application_id, document_id)
);

CREATE TABLE IF NOT EXISTS claim (
    id                uuid PRIMARY KEY,
    application_id    uuid NOT NULL REFERENCES application(id),
    document_id       uuid NOT NULL REFERENCES document(id),
    source            text NOT NULL DEFAULT 'resume' CHECK (source IN ('resume','transcript')),
    criterion_id      text NOT NULL,
    statement         text NOT NULL,
    quote             text NOT NULL,
    page              integer NOT NULL DEFAULT 1,
    span              int4range,               -- [span_start, span_end)
    strength          text NOT NULL CHECK (strength IN ('explicit','implied','listed')),
    extractor_version text NOT NULL,
    dropped           boolean NOT NULL DEFAULT false,
    drop_reason       text,
    created_at        timestamptz NOT NULL,
    CONSTRAINT claim_span_present CHECK (dropped OR span IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_claim_application ON claim(application_id, criterion_id);

CREATE OR REPLACE FUNCTION claim_quote_is_substring() RETURNS trigger AS $$
BEGIN
    IF NEW.dropped THEN
        IF NEW.drop_reason IS NULL OR btrim(NEW.drop_reason) = '' THEN
            RAISE EXCEPTION 'a dropped claim must record a drop_reason';
        END IF;
        RETURN NEW;
    END IF;
    IF (SELECT substr(d.text, lower(NEW.span) + 1, upper(NEW.span) - lower(NEW.span))
          FROM document d WHERE d.id = NEW.document_id) IS DISTINCT FROM NEW.quote THEN
        RAISE EXCEPTION 'claim.quote is not a verbatim substring of document.text at span';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_claim_quote_is_substring ON claim;
CREATE TRIGGER trg_claim_quote_is_substring
BEFORE INSERT ON claim
FOR EACH ROW EXECUTE FUNCTION claim_quote_is_substring();

CREATE TABLE IF NOT EXISTS extraction_anomaly (
    id             uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES application(id),
    document_id    uuid NOT NULL REFERENCES document(id),
    kind           text NOT NULL,
    detail         text,
    payload        jsonb,
    created_at     timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_anomaly_application ON extraction_anomaly(application_id);

-- --------------------------------------------------- injection reviews
CREATE TABLE IF NOT EXISTS injection_review (
    id             uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES application(id),
    reviewer       text NOT NULL,
    reason         text NOT NULL,
    findings       jsonb NOT NULL DEFAULT '[]',
    created_at     timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_injection_review_application ON injection_review(application_id);

CREATE TABLE IF NOT EXISTS score_run (
    id                uuid PRIMARY KEY,
    application_id    uuid NOT NULL REFERENCES application(id),
    document_id       uuid NOT NULL REFERENCES document(id),
    kind              text NOT NULL DEFAULT 'resume' CHECK (kind IN ('resume','interview','merged')),
    document_sha256   text NOT NULL,
    rubric_version    text NOT NULL,
    scorer_version    text NOT NULL,
    extractor_version text NOT NULL,
    model_id          text NOT NULL,
    prompt_version    text NOT NULL,
    score             numeric(4,1) NOT NULL,
    must_have_pass    boolean NOT NULL,
    created_at        timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_score_run_application ON score_run(application_id, created_at);

CREATE TABLE IF NOT EXISTS criterion_score (
    score_run_id               uuid NOT NULL REFERENCES score_run(id),
    criterion_id               text NOT NULL,
    level                      numeric(2,1) NOT NULL CHECK (level >= 0 AND level <= 3),
    weight                     integer NOT NULL,
    evidence_claim_ids         jsonb NOT NULL DEFAULT '[]'::jsonb,
    no_evidence                boolean NOT NULL DEFAULT false,
    missing_evidence           text,
    extraction_may_have_missed boolean NOT NULL DEFAULT false,
    note                       text,
    reason_code                text,
    PRIMARY KEY (score_run_id, criterion_id),
    CONSTRAINT criterion_score_needs_evidence
        CHECK (level <= 0 OR jsonb_array_length(evidence_claim_ids) > 0)
);

CREATE OR REPLACE FUNCTION criterion_score_evidence_exists() RETURNS trigger AS $$
BEGIN
    IF NEW.level > 0 AND EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(NEW.evidence_claim_ids) AS e(id)
        LEFT JOIN claim c ON c.id = e.id::uuid
        WHERE c.id IS NULL OR c.dropped
    ) THEN
        RAISE EXCEPTION 'criterion_score references a claim that is missing or was dropped';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_criterion_score_evidence_exists ON criterion_score;
CREATE TRIGGER trg_criterion_score_evidence_exists
BEFORE INSERT ON criterion_score
FOR EACH ROW EXECUTE FUNCTION criterion_score_evidence_exists();

CREATE TABLE IF NOT EXISTS draft (
    id             uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES application(id),
    kind           text NOT NULL,
    recipient      text NOT NULL,
    subject        text NOT NULL,
    body           text NOT NULL,
    sha256         text NOT NULL,
    created_at     timestamptz NOT NULL,
    updated_at     timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_draft_application ON draft(application_id);

CREATE TABLE IF NOT EXISTS approval (
    id             uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES application(id),
    reviewer_id    text NOT NULL,
    decision       text NOT NULL CHECK (decision IN ('approve','hold','reject')),
    draft_id       uuid REFERENCES draft(id),
    draft_sha256   text,
    recipient      text,
    edited_diff    jsonb,
    expires_at     timestamptz NOT NULL,
    created_at     timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approval_application ON approval(application_id);

CREATE TABLE IF NOT EXISTS send (
    id                uuid PRIMARY KEY,
    approval_id       uuid NOT NULL UNIQUE REFERENCES approval(id),
    draft_id          uuid NOT NULL REFERENCES draft(id),
    message_id        text,
    sent_at           timestamptz NOT NULL,
    provider_response jsonb
);

CREATE OR REPLACE FUNCTION send_requires_valid_approval() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM approval a WHERE a.id = NEW.approval_id AND a.decision = 'approve') THEN
        RAISE EXCEPTION 'send requires an approval whose decision is approve';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM approval a JOIN draft d ON d.id = NEW.draft_id
        WHERE a.id = NEW.approval_id AND a.draft_sha256 = d.sha256 AND a.draft_id = d.id
    ) THEN
        RAISE EXCEPTION 'send draft hash does not match the approved draft hash';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_send_requires_valid_approval ON send;
CREATE TRIGGER trg_send_requires_valid_approval
BEFORE INSERT ON send
FOR EACH ROW EXECUTE FUNCTION send_requires_valid_approval();

CREATE TABLE IF NOT EXISTS suppression (
    email      text PRIMARY KEY,
    reason     text NOT NULL,
    created_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS interview (
    id                     uuid PRIMARY KEY,
    application_id         uuid NOT NULL REFERENCES application(id),
    provider               text NOT NULL DEFAULT 'retell',
    provider_call_id       text UNIQUE,
    status                 text NOT NULL CHECK (status IN ('scheduled','in_progress','completed','failed')),
    transcript_document_id uuid REFERENCES document(id),
    created_at             timestamptz NOT NULL,
    updated_at             timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS interview_question (
    id               uuid PRIMARY KEY,
    interview_id     uuid NOT NULL REFERENCES interview(id),
    criterion_id     text NOT NULL,
    text             text NOT NULL,
    trigger_claim_id uuid REFERENCES claim(id),
    no_claim         boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS transcript_segment (
    id           uuid PRIMARY KEY,
    interview_id uuid NOT NULL REFERENCES interview(id),
    speaker      text NOT NULL CHECK (speaker IN ('agent','candidate')),
    text         text NOT NULL,
    start_ms     integer NOT NULL,
    end_ms       integer NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_event (
    id          uuid PRIMARY KEY,
    ts          timestamptz NOT NULL,
    actor       text NOT NULL,
    actor_role  text NOT NULL,
    action      text NOT NULL,
    entity_type text NOT NULL,
    entity_id   text NOT NULL,
    before      jsonb,
    after       jsonb
);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_event(entity_type, entity_id);

-- Append-only: no update, no delete, for anyone but the table owner's DBA.
CREATE OR REPLACE FUNCTION audit_event_is_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_event is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_no_update ON audit_event;
CREATE TRIGGER trg_audit_no_update BEFORE UPDATE ON audit_event
FOR EACH ROW EXECUTE FUNCTION audit_event_is_append_only();

DROP TRIGGER IF EXISTS trg_audit_no_delete ON audit_event;
CREATE TRIGGER trg_audit_no_delete BEFORE DELETE ON audit_event
FOR EACH ROW EXECUTE FUNCTION audit_event_is_append_only();

CREATE TABLE IF NOT EXISTS extraction_cache (
    key        text PRIMARY KEY,
    payload    jsonb NOT NULL,
    created_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS calibration_label (
    set_id       text NOT NULL,
    case_id      text NOT NULL,
    criterion_id text NOT NULL,
    level        integer NOT NULL CHECK (level BETWEEN 0 AND 3),
    PRIMARY KEY (set_id, case_id, criterion_id)
);

CREATE TABLE IF NOT EXISTS calibration_run (
    id             uuid PRIMARY KEY,
    set_id         text NOT NULL,
    rubric_version text NOT NULL,
    agreement      integer NOT NULL,
    total          integer NOT NULL,
    report         text NOT NULL,
    created_at     timestamptz NOT NULL
);

-- ------------------------------------------------------------ agent runs
CREATE TABLE IF NOT EXISTS run (
    id          uuid PRIMARY KEY,
    role_id     text NOT NULL REFERENCES role(id),
    goal        text NOT NULL,
    status      text NOT NULL CHECK (status IN
                    ('planning','running','waiting_for_answer','done','failed')),
    plan        jsonb NOT NULL DEFAULT '[]',
    result      jsonb,
    created_at  timestamptz NOT NULL,
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS idx_run_role ON run(role_id, created_at);

CREATE TABLE IF NOT EXISTS run_decision (
    id      uuid PRIMARY KEY,
    run_id  uuid NOT NULL REFERENCES run(id),
    seq     integer NOT NULL,
    ts      timestamptz NOT NULL,
    step    text NOT NULL,
    action  text NOT NULL,
    target  text,
    reason  text NOT NULL CHECK (length(trim(reason)) > 0),
    outcome text
);
CREATE INDEX IF NOT EXISTS idx_run_decision_run ON run_decision(run_id, seq);

CREATE OR REPLACE FUNCTION run_decision_is_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'run_decision is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_run_decision_no_update ON run_decision;
CREATE TRIGGER trg_run_decision_no_update BEFORE UPDATE ON run_decision
FOR EACH ROW EXECUTE FUNCTION run_decision_is_append_only();

DROP TRIGGER IF EXISTS trg_run_decision_no_delete ON run_decision;
CREATE TRIGGER trg_run_decision_no_delete BEFORE DELETE ON run_decision
FOR EACH ROW EXECUTE FUNCTION run_decision_is_append_only();

-- ------------------------------------------------ reviewer overrides and rules
CREATE TABLE IF NOT EXISTS criterion_override (
    id             uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES application(id),
    criterion_id   text NOT NULL,
    level          integer NOT NULL CHECK (level BETWEEN 0 AND 3),
    reason         text NOT NULL CHECK (length(trim(reason)) > 0),
    reviewer       text NOT NULL,
    rule_id        uuid,
    source         text NOT NULL DEFAULT 'reviewer' CHECK (source IN ('reviewer','rule')),
    created_at     timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_override_application ON criterion_override(application_id);

CREATE TABLE IF NOT EXISTS rule (
    id                    uuid PRIMARY KEY,
    role_id               text NOT NULL REFERENCES role(id),
    criterion_id          text NOT NULL,
    kind                  text NOT NULL CHECK (kind IN ('presence','absence')),
    keyword               text NOT NULL,
    level                 integer NOT NULL CHECK (level BETWEEN 0 AND 3),
    source_application_id text NOT NULL,
    reason_excerpt        text NOT NULL,
    status                text NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked')),
    revoked_at            timestamptz,
    created_at            timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rule_role ON rule(role_id, created_at);

-- ------------------------------------------------------- run questions
CREATE TABLE IF NOT EXISTS run_question (
    id             uuid PRIMARY KEY,
    run_id         uuid NOT NULL REFERENCES run(id),
    seq            integer NOT NULL,
    application_id uuid NOT NULL,
    criterion_id   text NOT NULL,
    text           text NOT NULL,
    options        jsonb NOT NULL,
    evidence       jsonb NOT NULL DEFAULT '[]',
    answer         text,
    answer_kind    text,
    created_at     timestamptz NOT NULL,
    answered_at    timestamptz
);
CREATE INDEX IF NOT EXISTS idx_run_question_run ON run_question(run_id, seq);

CREATE TABLE IF NOT EXISTS run_memory (
    id                       uuid PRIMARY KEY,
    run_id                   uuid NOT NULL REFERENCES run(id),
    source_run_id            uuid,
    role_id                  text NOT NULL REFERENCES role(id),
    rules_count              integer NOT NULL DEFAULT 0,
    overrides_count          integer NOT NULL DEFAULT 0,
    answered_questions_count integer NOT NULL DEFAULT 0,
    summary                  text NOT NULL,
    created_at               timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_memory_run ON run_memory(run_id);

CREATE TABLE IF NOT EXISTS batch_job (
    id             uuid PRIMARY KEY,
    role_id        text NOT NULL,
    role_name      text NOT NULL,
    rubric_version text NOT NULL,
    state          text NOT NULL,
    payload        jsonb NOT NULL,
    started_at     timestamptz NOT NULL,
    finished_at    timestamptz
);
