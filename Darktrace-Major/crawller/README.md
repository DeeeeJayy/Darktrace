# M2 Crawling Pipeline

Dark Web Intelligence and Early Warning System — M2 Crawling Team.

Collects, extracts, normalizes, deduplicates, and ingests content from
registered, authorized research sources. All crawling is restricted to sources
with explicit authorization records; a source with no authorization record
cannot be queued.

---

## Pipeline

```
Source Registry
     │  (auth gate: no-auth source blocked here)
     ▼
Bounded same-origin frontier
     │  per-source depth/page budget; no cross-service discovery
     ▼
Crawler (CrawlEngine; Tor SOCKS for .onion)
     ▼
Extractor (format-aware: HTML forum/paste/blog, RSS, Atom, JSON)
     │
     ▼
Normalizer → NormalizedRecord v1.0
     │
     ▼
Quality (validation + exact/near-duplicate detection, SimHash-64)
     │
     ▼
Backend Ingestion (idempotent, X-Idempotency-Key per record)
     │
     ▼
Metrics / Pipeline-health report
```

---

## Setup

Requires Python 3.12+.

```bash
python -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt # runtime only: requirements.txt
cp .env.example .env                # then edit
```

## Running

### One-command demo (no live network, no real backend, no database)

```bash
python scripts/demo.py
```

### Full stack with Docker (Postgres + Redis + mock backend + worker + beat)

```bash
docker compose up --build
```

`init-db` creates the schema, `load-sources` registers `config/sources.json`,
then the worker and the Celery beat scheduler start. The mock backend is a
development sink only: point `BACKEND_INGEST_URL` at the real backend in production.

### Without Docker

```bash
# needs PostgreSQL and Redis (or set DATABASE_URL=sqlite:///dev.db for a quick try)
python scripts/init_db.py
python scripts/load_sources.py            # or: python scripts/seed_sources.py
python scripts/mock_backend.py            # terminal 1 (dev sink, port 8001)
celery -A src.crawler.queue.celery_app worker -Q crawl,health,scheduler -l INFO   # terminal 2
celery -A src.crawler.queue.celery_app beat -l INFO                                # terminal 3
```

Beat runs the scheduler every `SCHEDULER_INTERVAL_S` seconds (enqueues sources
whose `crawl_frequency_seconds` has elapsed) and a health sweep every
`HEALTH_CHECK_INTERVAL` seconds (probes `unavailable` sources so they can recover).
After a crash, run `python scripts/resume_crawls.py` while no worker is mid-crawl.

### Benchmark

```bash
python scripts/benchmark.py
```

Measured on a 300-item synthetic set, in-process, mocked ingestion:
**~509 records/s**, extract 1.4 ms, normalize 0.05 ms, quality 0.23 ms per record.

## Tests

```bash
ruff check .
pytest --cov=src --cov-report=term-missing     # fails below 90% coverage
```

The unit suite uses no live network or Postgres/Redis (SQLite, respx, fakeredis).
The same pipeline was also verified end-to-end
against real PostgreSQL 16 + Redis 7 with real Celery worker/beat processes
(see CHANGELOG.md).

## Configuration

All settings are environment variables (see `.env.example`).

| Variable | Default | Meaning |
|---|---|---|
| `APP_ENV` | `development` | `production` enforces: non-default API key, non-SQLite DB, `DEDUP_BACKEND=redis` |
| `DATABASE_URL` / `CRAWLER_DATABASE_URL` | local Postgres | Registry DB (SQLite also supported, incl. `:memory:`); `CRAWLER_DATABASE_URL` takes precedence when embedded in DarkTrace |
| `REDIS_URL` | `redis://localhost:6379/0` | Celery broker/result backend and shared dedup store |
| `BACKEND_INGEST_URL` / `BACKEND_API_KEY` | mock | Ingestion endpoint and key. For DarkTrace, point the URL to `/api/v1/ingest` and use the backend's `CRAWLER_INGEST_API_KEY` value. |
| `TOR_SOCKS_PROXY` | empty in library settings; local Linux launcher uses `socks5h://127.0.0.1:9150` | `socks5h` resolves onion hostnames through the Tor proxy; `.onion` requests fail closed without it |
| `CRAWL_RATE_LIMIT` | 30 | Global pages/minute ceiling per process |
| `MAX_RETRIES` | 3 | HTTP, ingestion and Celery retry budget |
| `MAX_REDIRECTS` / `MAX_RESPONSE_BYTES` | 5 / 10 MiB | Redirect and body-size limits |
| `CRAWL_CONCURRENCY` | 4 | Celery worker processes |
| `SCHEDULER_INTERVAL_S` / `HEALTH_CHECK_INTERVAL` | 60 / 300 | Beat intervals |
| `DEDUP_BACKEND` | `memory` | `redis` shares dedup state across workers |

Per-source `crawl_policy` (set in `config/sources.json`): `rate_ppm`, `timeout_s`,
`respect_robots` and `allowed_redirect_hosts` are **enforced**. `depth` and
`max_pages` are stored but reserved: only the registered URL is fetched.

## Production checklist

- Set `APP_ENV=production`, a real `BACKEND_API_KEY`, a Postgres `DATABASE_URL`,
  `DEDUP_BACKEND=redis` (the app refuses to start otherwise).
- Mount a persistent volume at `/app/data` (crash/resume checkpoints).
- Run exactly **one** beat process; run as many workers as needed.
- Redirects off the source's host are refused unless listed in the source's
  `allowed_redirect_hosts`.
- Schema management is `create_all` (no migrations yet); add Alembic before changing models.

---

## Project structure

```
├── config/
│   └── sources.json          # registered sources (config-driven)
├── docker/                   # Dockerfile(s)
├── docker-compose.yml        # Postgres, Redis, mock backend, worker, beat
├── Dockerfile                # app image (worker / beat)
├── Makefile                  # install, lint, test, cov, demo, worker, beat
├── .github/workflows/ci.yml  # lint + tests + demo
├── docs/
│   ├── AUDIT.md
│   ├── DECISIONS.md          # D-001..D-021 architectural decisions
│   └── INTERFACE.md          # frozen NormalizedRecord v1.0 contract
├── requirements.txt
├── pyproject.toml
├── scripts/
│   ├── demo.py               # one-command end-to-end demo
│   ├── benchmark.py          # throughput / latency benchmark
│   ├── seed_sources.py       # seed synthetic sources
│   ├── load_sources.py       # load sources from config/sources.json
│   ├── init_db.py            # initialize registry DB schema
│   ├── resume_crawls.py      # re-run crawls interrupted by a crash
│   └── mock_backend.py       # local mock ingestion server
├── src/
│   ├── crawler/              # CrawlEngine, queue, checkpoint/resume
│   ├── extraction/           # HTML/RSS/Atom/JSON parsers, format detection
│   ├── ingestion/            # BackendIngestionClient
│   ├── monitoring/           # PipelineMetrics, health reports
│   ├── normalization/        # normalize() → NormalizedRecord
│   ├── pipeline/             # runner: end-to-end orchestration
│   ├── quality/              # validation, SimHash-64 exact/near-dedup
│   ├── registry/             # source registry, crawl policies, auth gate
│   └── shared/               # config, structured logging, models
└── tests/
    ├── fixtures/             # frozen HTML / RSS / Atom / JSON fixtures
    ├── integration/          # full-pipeline integration tests
    └── unit/                 # per-module unit tests
```

---

## Responsible-use constraints

- Crawling is restricted to sources registered in the source registry with a
  valid authorization record. A source with no `auth_ref` cannot be queued —
  the check is enforced at the pipeline entry point.
- No bypassing of access controls, no captcha solving, no use of unauthorized
  credentials.
- Incremental crawling skips already-collected, permitted content only; it
  never bypasses restrictions.
- No onion sources are configured by default. The integrated Linux launcher
  starts a localhost-only Tor SOCKS proxy, but collection still requires an
  approved source URL and an explicit crawl job.
- No automated purchasing, system compromise, or enforcement actions.

---

## Known limitations

- **Backend is a mock/sink in development.** `BACKEND_INGEST_URL` must point to a
  real endpoint in production.
- **Single-URL crawling.** Each source fetches its registered URL only; `depth` and
  `max_pages` are reserved for a future link-following crawler.
- **No migrations.** Tables are created with `create_all`; introduce Alembic before schema changes.
- **Near-duplicate lookup is a linear scan** over the most recent `DEDUP_NEAR_WINDOW`
  fingerprints (default 10,000); use an LSH index for much larger windows.
- **Docker files are provided but were not built in the development sandbox**
  (no Docker available there); the same stack was verified natively instead.


## Phase 3–5 validation additions

The merged package includes:
- `scripts/benchmark_resources.py` for process CPU and peak RSS reporting.
- `scripts/quality_gate.py` for checking measured benchmark JSON against reviewer-approved thresholds.
- `config/quality_thresholds.example.json` as a template (copy it to `quality_thresholds.json` and set approved values).
- `docs/REPORT.md`, `docs/KNOWN_LIMITATIONS.md`, and `docs/VALIDATION_NOTES.md` for final reporting and handoff.
- Additional Phase 3 hardening regression tests, including JSON-array detection, BOM normalization, checkpoint retry bounds, and feed-format runner behavior.

After installing dependencies, run:
```bash
python -m pytest -q
python scripts/demo.py
python scripts/benchmark.py --items 1000 --json docs/phase3-benchmark.json
python scripts/benchmark_resources.py --items 1000 --json docs/phase4-benchmark.json
```
Do not claim benchmark or QA results until they have been run in the target environment.
