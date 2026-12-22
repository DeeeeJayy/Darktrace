# Changelog

## 1.0.0 - production hardening

Fixes for every issue in the test report, plus defects found while writing the new tests.

### Bugs fixed
- **Dead-letter never ran** (`crawler/queue.py`): retry limit now checked explicitly; source is dead-lettered. Unauthorized sources are not retried.
- **Cross-source dedup never fired** (`pipeline/runner.py`): dedup state is now shared (memory per process, or Redis across workers); bounded and thread-safe.
- **Off-host redirects were followed** (`crawler/engine.py`): redirects validated hop by hop.
- **Crawl policy ignored**: `rate_ppm`, `timeout_s`, `respect_robots` enforced; `crawl_frequency_seconds` honoured by the scheduler; `max_retries` honoured by HTTP retries.
- **`pip install .` failed** (`pyproject.toml`): valid `setuptools.build_meta`, package discovery restricted to `src*`.
- **`sqlite:///:memory:` crashed** (`registry/db.py`): pool arguments only for server databases.
- **`TOR_SOCKS_PROXY` crashed**: `httpx[socks]` added to requirements.
- **Mock backend** returned 500 on bad JSON, had no entry point, and was not thread-safe/bounded.
- Dependencies trimmed (unused `scrapy`, `alembic` removed); runtime vs dev requirements split.

### Additional defects found by the new tests
- A failed ingestion left the record registered in the dedup store, so the retry was dropped as a duplicate (content lost) - `QualityChecker.release()`.
- Incremental state advanced before ingestion, so content was never retried after a backend failure.
- A 304 response without an `ETag` header erased the stored ETag.
- Health probes overwrote `last_crawl_at`, making sources look freshly crawled.
- A new version of the same page was flagged as a near-duplicate of its previous version.
- `seed_sources.py` mutated its module-level data; structlog cached a stale `stdout` handle.
- A long crawl could be enqueued twice; unavailable sources were never probed for recovery.

### Added
- Response-size cap, retry on 429/502/503/504 (crawl and ingest), reusable ingestion connection, source URL validation (http/https only), `APP_ENV=production` start-up guards, Redis dedup store, Celery beat schedule + health sweep, `Dockerfile`, hardened `docker-compose.yml`, CI workflow, Makefile, `scripts/resume_crawls.py`.

### Verification
- 314 tests (was 134), 94% coverage (was 82%), `ruff` clean.
- Demo and benchmark run (benchmark 78 -> 509 records/s).
- Manual end-to-end on real PostgreSQL 16 + Redis 7 + Celery worker (3 processes) + beat: 4 sources (2 identical) -> 3 ingested; unchanged content -> 0 new ingests; changed page -> exactly 1; source outage -> `degraded`, no tracebacks; unauthorized source never crawled; robots.txt fetched.
