-- =====================================================================
-- DarkTrace - Relational schema (PostgreSQL 13+), public schema
-- Run:  psql -U postgres -d darktrace -f schema.sql
-- Idempotent (IF NOT EXISTS) - safe to re-run, safe alongside
-- backend/db_utils.py init_schema(). To wipe a DEV db use reset_dev.sql.
--
-- Core tables users / source / crawl_job are IDENTICAL to the Database
-- Schema Report and to backend/db_utils.py + the models in main.py
-- (TEXT ids like usr_001 / src_001 / job_001). All other tables follow
-- the same conventions (TEXT prefixed ids, FK -> users(usr_id)).
-- =====================================================================

-- helper: auto-update updated_at
CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ---------------------------------------------------------------------
-- ID sequences. The first three are used by db_utils.next_id().
-- The rest give DB-side defaults ('alr_001', 'case_001', ...).
-- ---------------------------------------------------------------------
CREATE SEQUENCE IF NOT EXISTS usr_id_seq;
CREATE SEQUENCE IF NOT EXISTS src_id_seq;
CREATE SEQUENCE IF NOT EXISTS job_id_seq;
CREATE SEQUENCE IF NOT EXISTS alr_id_seq;
CREATE SEQUENCE IF NOT EXISTS ioc_id_seq;
CREATE SEQUENCE IF NOT EXISTS case_id_seq;
CREATE SEQUENCE IF NOT EXISTS inv_id_seq;
CREATE SEQUENCE IF NOT EXISTS evd_id_seq;
CREATE SEQUENCE IF NOT EXISTS anc_id_seq;
CREATE SEQUENCE IF NOT EXISTS rpt_id_seq;

-- =====================================================================
-- 1. CORE (exact match with db_utils.py SCHEMA_SQL / main.py models)
-- =====================================================================
CREATE TABLE IF NOT EXISTS users (
    usr_id        TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,                      -- bcrypt/argon2 hash, NEVER plain text
    role          TEXT NOT NULL DEFAULT 'analyst'
                  CHECK (role IN ('sysadmin','analyst','investigator',
                                  'supervisor','auditor','readonly')),
    mfa_enabled   BOOLEAN NOT NULL DEFAULT false,
    status        TEXT NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active','disabled')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);

-- Source-level legal basis. Approval is deliberately separate from source
-- registration and requires two distinct, non-requester reviewers.
CREATE TABLE IF NOT EXISTS authorization_records (
    auth_ref       TEXT PRIMARY KEY,
    legal_basis    TEXT NOT NULL CHECK (length(trim(legal_basis)) > 0),
    purpose        TEXT NOT NULL CHECK (length(trim(purpose)) > 0),
    jurisdiction   TEXT NOT NULL CHECK (length(trim(jurisdiction)) > 0),
    requested_by   TEXT NOT NULL REFERENCES users(usr_id),
    retention_days INT NOT NULL CHECK (retention_days BETWEEN 1 AND 36500),
    valid_from     TIMESTAMPTZ NOT NULL,
    valid_until    TIMESTAMPTZ NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','revoked')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_at    TIMESTAMPTZ,
    revoked_by     TEXT REFERENCES users(usr_id),
    revoked_at     TIMESTAMPTZ,
    CHECK (valid_until > valid_from)
);
CREATE INDEX IF NOT EXISTS idx_auth_records_state ON authorization_records(status, valid_until);
ALTER TABLE authorization_records ADD COLUMN IF NOT EXISTS retention_days INT NOT NULL DEFAULT 365
  CHECK (retention_days BETWEEN 1 AND 36500);

CREATE TABLE IF NOT EXISTS authorization_approvals (
    auth_ref       TEXT NOT NULL REFERENCES authorization_records(auth_ref),
    approver_id    TEXT NOT NULL REFERENCES users(usr_id),
    approved_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (auth_ref, approver_id)
);

CREATE TABLE IF NOT EXISTS source (
    source_id    TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    source_type  TEXT NOT NULL
                 CHECK (source_type IN ('onion_site','forum','marketplace',
                                        'paste','blog','i2p_site')),
    onion_addr   TEXT,
    auth_ref     TEXT NOT NULL,                       -- legal authorization record (mandatory)
    crawl_policy JSONB NOT NULL DEFAULT '{}',
    health       JSONB NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active','paused','dead')),
    created_by   TEXT NOT NULL REFERENCES users(usr_id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_source_status ON source(status);

CREATE TABLE IF NOT EXISTS crawl_job (
    job_id      TEXT PRIMARY KEY,
    intent_id   TEXT NOT NULL,                        -- provenance root ID (not a table)
    source_id   TEXT NOT NULL REFERENCES source(source_id),
    kind        TEXT NOT NULL
                CHECK (kind IN ('scheduled','incremental','manual')),
    state       TEXT NOT NULL DEFAULT 'queued'
                CHECK (state IN ('queued','running','done','failed','dead')),
    attempt     INT NOT NULL DEFAULT 0,
    stats       JSONB NOT NULL DEFAULT '{}',
    error       TEXT,
    started_at  TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    worker_id   TEXT,
    heartbeat_at TIMESTAMPTZ
);
ALTER TABLE crawl_job ADD COLUMN IF NOT EXISTS worker_id TEXT;
ALTER TABLE crawl_job ADD COLUMN IF NOT EXISTS heartbeat_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_crawl_job_source ON crawl_job(source_id);
CREATE INDEX IF NOT EXISTS idx_crawl_job_state  ON crawl_job(state);

-- =====================================================================
-- 2. AUTH EXTRAS  (login history, refresh tokens)
-- =====================================================================
CREATE TABLE IF NOT EXISTS login_history (
    login_id           BIGSERIAL PRIMARY KEY,
    usr_id             TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    username_attempted TEXT NOT NULL,
    success            BOOLEAN NOT NULL,
    failure_reason     TEXT,                          -- wrong_password | user_not_found | account_disabled
    ip_address         INET,
    user_agent         TEXT,
    attempted_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_login_hist_user ON login_history(usr_id, attempted_at DESC);
CREATE INDEX IF NOT EXISTS idx_login_hist_ip   ON login_history(ip_address, attempted_at DESC);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_id   BIGSERIAL PRIMARY KEY,
    usr_id     TEXT NOT NULL REFERENCES users(usr_id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,                  -- store HASH only
    issued_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    CONSTRAINT chk_token_exp CHECK (expires_at > issued_at)
);
CREATE INDEX IF NOT EXISTS idx_refresh_user ON refresh_tokens(usr_id);

-- =====================================================================
-- 3. THREAT INTELLIGENCE  (alerts, IOCs, threat history)
-- =====================================================================
CREATE TABLE IF NOT EXISTS alerts (
    alert_id     TEXT PRIMARY KEY DEFAULT ('alr_' || lpad(nextval('alr_id_seq')::text, 3, '0')),
    title        TEXT NOT NULL,
    severity     TEXT NOT NULL CHECK (severity IN ('low','medium','high','critical')),
    status       TEXT NOT NULL DEFAULT 'new'
                 CHECK (status IN ('new','under_review','confirmed','false_positive','resolved')),
    details      TEXT,
    source_id    TEXT REFERENCES source(source_id)  ON DELETE SET NULL,
    job_id       TEXT REFERENCES crawl_job(job_id)  ON DELETE SET NULL,
    created_by   TEXT REFERENCES users(usr_id)      ON DELETE SET NULL,
    reviewed_by  TEXT REFERENCES users(usr_id)      ON DELETE SET NULL,
    reviewed_at  TIMESTAMPTZ,
    detected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_alerts_severity ON alerts(severity, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_status   ON alerts(status);
CREATE INDEX IF NOT EXISTS idx_alerts_source   ON alerts(source_id);
DROP TRIGGER IF EXISTS trg_alerts_updated ON alerts;
CREATE TRIGGER trg_alerts_updated BEFORE UPDATE ON alerts
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS iocs (
    ioc_id     TEXT PRIMARY KEY DEFAULT ('ioc_' || lpad(nextval('ioc_id_seq')::text, 3, '0')),
    ioc_type   TEXT NOT NULL
               CHECK (ioc_type IN ('ip','domain','url','email','hash_md5','hash_sha1',
                                   'hash_sha256','cve','btc_wallet','other')),
    value      TEXT NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (ioc_type, value)
);
CREATE INDEX IF NOT EXISTS idx_iocs_value ON iocs(value);

CREATE TABLE IF NOT EXISTS alert_iocs (
    alert_id TEXT NOT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
    ioc_id   TEXT NOT NULL REFERENCES iocs(ioc_id)     ON DELETE CASCADE,
    PRIMARY KEY (alert_id, ioc_id)
);
CREATE INDEX IF NOT EXISTS idx_alert_iocs_ioc ON alert_iocs(ioc_id);

-- THREAT HISTORY: every alert status change (who, when, why)
CREATE TABLE IF NOT EXISTS alert_history (
    history_id BIGSERIAL PRIMARY KEY,
    alert_id   TEXT NOT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
    old_status TEXT,
    new_status TEXT NOT NULL,
    changed_by TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    note       TEXT,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_alert_hist ON alert_history(alert_id, changed_at DESC);

-- =====================================================================
-- 4. CASES, INVESTIGATIONS, EVIDENCE, REPORTS
-- =====================================================================
CREATE TABLE IF NOT EXISTS cases (
    case_id     TEXT PRIMARY KEY DEFAULT ('case_' || lpad(nextval('case_id_seq')::text, 3, '0')),
    title       TEXT NOT NULL,
    description TEXT,
    status      TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open','in_progress','on_hold','closed')),
    priority    TEXT NOT NULL DEFAULT 'medium'
                CHECK (priority IN ('low','medium','high','critical')),
    owner_id    TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(status);
DROP TRIGGER IF EXISTS trg_cases_updated ON cases;
CREATE TRIGGER trg_cases_updated BEFORE UPDATE ON cases
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS case_alerts (
    case_id   TEXT NOT NULL REFERENCES cases(case_id)   ON DELETE CASCADE,
    alert_id  TEXT NOT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
    linked_by TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    linked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (case_id, alert_id)
);

CREATE TABLE IF NOT EXISTS investigations (
    investigation_id TEXT PRIMARY KEY DEFAULT ('inv_' || lpad(nextval('inv_id_seq')::text, 3, '0')),
    case_id          TEXT NOT NULL REFERENCES cases(case_id) ON DELETE CASCADE,
    title            TEXT NOT NULL,
    summary          TEXT,
    status           TEXT NOT NULL DEFAULT 'active'
                     CHECK (status IN ('active','paused','completed')),
    lead_id          TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_inv_case ON investigations(case_id);
DROP TRIGGER IF EXISTS trg_inv_updated ON investigations;
CREATE TRIGGER trg_inv_updated BEFORE UPDATE ON investigations
  FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Evidence METADATA only; the file lives in MinIO/S3.
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id      TEXT PRIMARY KEY DEFAULT ('evd_' || lpad(nextval('evd_id_seq')::text, 3, '0')),
    investigation_id TEXT REFERENCES investigations(investigation_id) ON DELETE CASCADE,
    source_id        TEXT REFERENCES source(source_id) ON DELETE RESTRICT,
    auth_ref         TEXT REFERENCES authorization_records(auth_ref) ON DELETE RESTRICT,
    crawl_run_id     TEXT,
    source_url       TEXT,
    fetched_url      TEXT,
    crawler_build    TEXT,
    tor_circuit_id   TEXT,
    file_name        TEXT NOT NULL,
    mime_type        TEXT,
    file_size_bytes  BIGINT CHECK (file_size_bytes >= 0),
    sha256           CHAR(64) NOT NULL CHECK (sha256 ~ '^[0-9a-fA-F]{64}$'),
    storage_uri      TEXT NOT NULL,                   -- s3://bucket/key
    uploaded_by      TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    uploaded_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_evidence_inv  ON evidence(investigation_id);
CREATE INDEX IF NOT EXISTS idx_evidence_hash ON evidence(sha256);
ALTER TABLE evidence ALTER COLUMN investigation_id DROP NOT NULL;
ALTER TABLE evidence ADD COLUMN IF NOT EXISTS source_id TEXT REFERENCES source(source_id) ON DELETE RESTRICT;
ALTER TABLE evidence ADD COLUMN IF NOT EXISTS auth_ref TEXT REFERENCES authorization_records(auth_ref) ON DELETE RESTRICT;
ALTER TABLE evidence ADD COLUMN IF NOT EXISTS crawl_run_id TEXT;
ALTER TABLE evidence ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE evidence ADD COLUMN IF NOT EXISTS fetched_url TEXT;
ALTER TABLE evidence ADD COLUMN IF NOT EXISTS crawler_build TEXT;
ALTER TABLE evidence ADD COLUMN IF NOT EXISTS tor_circuit_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_evidence_crawl_identity
  ON evidence(source_id, crawl_run_id, sha256) WHERE source_id IS NOT NULL AND crawl_run_id IS NOT NULL;

-- Chain of custody (append-only: backend must never UPDATE/DELETE)
CREATE TABLE IF NOT EXISTS evidence_custody_log (
    log_id       BIGSERIAL PRIMARY KEY,
    evidence_id  TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE CASCADE,
    action       TEXT NOT NULL
                 CHECK (action IN ('uploaded','viewed','downloaded','anchored','verified','transferred')),
    performed_by TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    note         TEXT,
    performed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_custody_evidence ON evidence_custody_log(evidence_id, performed_at);
CREATE OR REPLACE FUNCTION reject_custody_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'evidence_custody_log is append-only';
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_custody_append_only ON evidence_custody_log;
CREATE TRIGGER trg_custody_append_only BEFORE UPDATE OR DELETE ON evidence_custody_log
  FOR EACH ROW EXECUTE FUNCTION reject_custody_mutation();

CREATE TABLE IF NOT EXISTS blockchain_anchors (
    anchor_id   TEXT PRIMARY KEY DEFAULT ('anc_' || lpad(nextval('anc_id_seq')::text, 3, '0')),
    evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id) ON DELETE CASCADE,
    network     TEXT NOT NULL,                        -- e.g. ethereum-sepolia
    tx_hash     TEXT NOT NULL UNIQUE,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','confirmed','failed')),
    anchored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    verified_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_anchor_evidence ON blockchain_anchors(evidence_id);

CREATE TABLE IF NOT EXISTS reports (
    report_id    TEXT PRIMARY KEY DEFAULT ('rpt_' || lpad(nextval('rpt_id_seq')::text, 3, '0')),
    case_id      TEXT NOT NULL REFERENCES cases(case_id) ON DELETE CASCADE,
    format       TEXT NOT NULL DEFAULT 'pdf' CHECK (format IN ('pdf','docx','json','html')),
    storage_uri  TEXT,
    generated_by TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_reports_case ON reports(case_id);

-- =====================================================================
-- 5. SIEM FORWARDING + AUDIT LOG
-- =====================================================================
CREATE TABLE IF NOT EXISTS siem_forwards (
    forward_id   BIGSERIAL PRIMARY KEY,
    alert_id     TEXT NOT NULL REFERENCES alerts(alert_id) ON DELETE CASCADE,
    destination  TEXT NOT NULL,                       -- splunk / elastic / sentinel
    status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','failed')),
    http_status  INT,
    attempts     INT NOT NULL DEFAULT 0,
    last_error   TEXT,
    forwarded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_siem_alert ON siem_forwards(alert_id);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id    BIGSERIAL PRIMARY KEY,
    usr_id      TEXT REFERENCES users(usr_id) ON DELETE SET NULL,
    action      TEXT NOT NULL,                        -- e.g. alert.review, case.create
    entity_type TEXT,
    entity_id   TEXT,
    details     JSONB,
    ip_address  INET,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    previous_hash CHAR(64),
    entry_hash    CHAR(64)
);
CREATE INDEX IF NOT EXISTS idx_audit_user   ON audit_log(usr_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity_type, entity_id);
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS previous_hash CHAR(64);
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS entry_hash CHAR(64);

CREATE OR REPLACE FUNCTION reject_audit_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only';
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_audit_append_only_update ON audit_log;
CREATE TRIGGER trg_audit_append_only_update BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation();

-- =====================================================================
-- 6. VIEWS
-- =====================================================================
CREATE OR REPLACE VIEW v_alert_severity_summary AS
SELECT severity, COUNT(*) AS total,
       COUNT(*) FILTER (WHERE status = 'new') AS new_count
FROM alerts GROUP BY severity;

CREATE OR REPLACE VIEW v_alerts_with_iocs AS
SELECT a.alert_id, a.title, a.severity, a.status, a.detected_at,
       s.name AS source_name,
       COALESCE(json_agg(json_build_object('type', i.ioc_type, 'value', i.value))
                FILTER (WHERE i.ioc_id IS NOT NULL), '[]') AS iocs
FROM alerts a
LEFT JOIN source s      ON s.source_id = a.source_id
LEFT JOIN alert_iocs ai ON ai.alert_id = a.alert_id
LEFT JOIN iocs i        ON i.ioc_id = ai.ioc_id
GROUP BY a.alert_id, s.name;
