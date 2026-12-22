"""Add source authorization approvals and hash-linked append-only audit events.

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE IF NOT EXISTS authorization_records (
        auth_ref TEXT PRIMARY KEY,
        legal_basis TEXT NOT NULL CHECK (length(trim(legal_basis)) > 0),
        purpose TEXT NOT NULL CHECK (length(trim(purpose)) > 0),
        jurisdiction TEXT NOT NULL CHECK (length(trim(jurisdiction)) > 0),
        requested_by TEXT NOT NULL REFERENCES users(usr_id),
        retention_days INT NOT NULL DEFAULT 365 CHECK (retention_days BETWEEN 1 AND 36500),
        valid_from TIMESTAMPTZ NOT NULL,
        valid_until TIMESTAMPTZ NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','revoked')),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        approved_at TIMESTAMPTZ,
        revoked_by TEXT REFERENCES users(usr_id),
        revoked_at TIMESTAMPTZ,
        CHECK (valid_until > valid_from)
    )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS idx_auth_records_state ON authorization_records(status, valid_until)")
    op.execute("ALTER TABLE authorization_records ADD COLUMN IF NOT EXISTS retention_days INT NOT NULL DEFAULT 365 CHECK (retention_days BETWEEN 1 AND 36500)")
    op.execute("""
    CREATE TABLE IF NOT EXISTS authorization_approvals (
        auth_ref TEXT NOT NULL REFERENCES authorization_records(auth_ref),
        approver_id TEXT NOT NULL REFERENCES users(usr_id),
        approved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (auth_ref, approver_id)
    )
    """)
    op.execute("ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS previous_hash CHAR(64)")
    op.execute("ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS entry_hash CHAR(64)")
    op.execute("ALTER TABLE evidence ALTER COLUMN investigation_id DROP NOT NULL")
    op.execute("ALTER TABLE evidence ADD COLUMN IF NOT EXISTS source_id TEXT REFERENCES source(source_id) ON DELETE RESTRICT")
    op.execute("ALTER TABLE evidence ADD COLUMN IF NOT EXISTS auth_ref TEXT REFERENCES authorization_records(auth_ref) ON DELETE RESTRICT")
    op.execute("ALTER TABLE evidence ADD COLUMN IF NOT EXISTS crawl_run_id TEXT")
    op.execute("ALTER TABLE evidence ADD COLUMN IF NOT EXISTS source_url TEXT")
    op.execute("ALTER TABLE evidence ADD COLUMN IF NOT EXISTS fetched_url TEXT")
    op.execute("ALTER TABLE evidence ADD COLUMN IF NOT EXISTS crawler_build TEXT")
    op.execute("ALTER TABLE evidence ADD COLUMN IF NOT EXISTS tor_circuit_id TEXT")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_evidence_crawl_identity ON evidence(source_id, crawl_run_id, sha256) WHERE source_id IS NOT NULL AND crawl_run_id IS NOT NULL")
    op.execute("""
    CREATE OR REPLACE FUNCTION reject_audit_mutation() RETURNS trigger AS $$
    BEGIN RAISE EXCEPTION 'audit_log is append-only'; END;
    $$ LANGUAGE plpgsql
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_audit_append_only_update ON audit_log")
    op.execute("""
    CREATE TRIGGER trg_audit_append_only_update BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation()
    """)
    op.execute("""
    CREATE OR REPLACE FUNCTION reject_custody_mutation() RETURNS trigger AS $$
    BEGIN RAISE EXCEPTION 'evidence_custody_log is append-only'; END;
    $$ LANGUAGE plpgsql
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_custody_append_only ON evidence_custody_log")
    op.execute("""
    CREATE TRIGGER trg_custody_append_only BEFORE UPDATE OR DELETE ON evidence_custody_log
    FOR EACH ROW EXECUTE FUNCTION reject_custody_mutation()
    """)


def downgrade() -> None:
    raise RuntimeError("Authorization and audit history are not safely reversible; restore a backup instead")
