# DarkTrace – Relational Database (PostgreSQL)

`schema.sql` is the canonical PostgreSQL schema. The development API applies it
at startup through `backend/db_utils.py`; the backend utility no longer keeps a
separate, competing definition of the `cases` table.

## Quick start

```bash
cd darktrace/database/SQL
createdb -U postgres darktrace
psql -U postgres -d darktrace -f schema.sql     # idempotent, safe to re-run
psql -U postgres -d darktrace -f seed.sql       # optional DEV sample data
psql -U postgres -d darktrace -f queries.sql    # sanity check
# Set DATABASE_URL on the backend host to the PostgreSQL connection URL.
```

Wipe a DEV database: `psql -d darktrace -f reset_dev.sql` then re-run `schema.sql`.

## Migrations (Alembic)

```bash
pip install alembic psycopg2-binary
export DATABASE_URL=postgresql://user:pass@host:5432/darktrace
cd database && alembic upgrade head      # baseline 0001 = schema.sql
alembic downgrade base                   # DEV only (runs reset_dev.sql)
```

Future changes: add `alembic/versions/0002_*.py` (use `op.execute` / `op.add_column`). Do not edit 0001.
`schema.sql` stays idempotent and is the same schema the development API applies.

## Tables (19)

| Group | Tables | Notes |
|---|---|---|
| Core (exact match with db_utils) | `users`, `source`, `crawl_job` | CRUD already in `db_utils.py` |
| Auth extras | `login_history`, `refresh_tokens` | token hashes only; backend revocation markers use this table |
| Threat intel | `alerts`, `iocs`, `alert_iocs`, `alert_history` | `alert_history` = threat history |
| Cases | `cases`, `case_alerts`, `investigations` | |
| Evidence | `evidence`, `evidence_custody_log`, `blockchain_anchors`, `reports` | files in MinIO/S3; SQL has `storage_uri` + `sha256` |
| SIEM / Audit | `siem_forwards`, `audit_log` | |

Views: `v_alert_severity_summary`, `v_alerts_with_iocs`.
Id sequences: `usr/src/job` (used by `db_utils.next_id`) plus `alr/ioc/case/inv/evd/anc/rpt` (DB-side defaults, e.g. `alr_001`).

## Differences from the first draft

- `user_id` UUID -> `usr_id` TEXT; `sources`/`crawl_jobs` -> `source`/`crawl_job`; `crawl_intents` table removed (`intent_id` is a provenance TEXT on `crawl_job`).
- Roles are a `role` CHECK column on `users` (sysadmin, analyst, investigator, supervisor, auditor, readonly); no `roles` table.
- `source`: `address` -> `onion_addr`, `authorization_ref` -> `auth_ref` (NOT NULL), `policy` -> `crawl_policy` JSONB, plus `health` JSONB.
- `crawl_job`: `status` -> `state`, plus `attempt`, `stats` JSONB, `error`.
- No `citext` / `uuid` extensions or custom schema: everything lives in `public`.

## SQL vs NoSQL

| Data | Where |
|---|---|
| Users, cases, jobs, evidence metadata | SQL (here) |
| Development API alerts and threats | MongoDB (`database/noSQL/`); not synchronized with SQL `alerts` |
| Raw crawled pages / documents, raw SIEM payloads, app logs | NoSQL (Mongo/ES) |
| Entity/relationship graph | Neo4j |
| Full-text search | Elasticsearch |
| Evidence files | MinIO/S3 |

The SQL `alerts` table and MongoDB `alerts` collection are separate stores.
The development API reads and writes alerts in MongoDB only; it does not
replicate those documents into the SQL table.

## Team split

| Person | Work |
|---|---|
| 1 & 2 (DB) | schema review, indexes, Alembic migrations, backup script |
| 3 | auth: `login_history`, `refresh_tokens` integration |
| 4 | alerts / iocs / alert_history / dashboard |
| 5 | cases / evidence / reports + sync with NoSQL team |
