# DarkTrace development setup

This repository is the starter implementation for the CyArt DarkTrace platform
blueprint. Read [`docs/PROJECT_READINESS.md`](docs/PROJECT_READINESS.md) for the
requirement gap map and implementation sequence. The blueprint PDF is retained
at [`docs/reference/CyArt_DarkTrace.pdf`](docs/reference/CyArt_DarkTrace.pdf).

The local frontend uses `backend/dev_server.py`. It stores users, sources,
crawl jobs, cases, and token revocation markers in PostgreSQL; alerts, threats,
and normalized crawler records are stored in MongoDB. Manual crawl jobs run the
real pipeline in `crawller/` and ingest through the backend API.

## Requirements

- Node.js 22.12+
- Python 3.11+
- PostgreSQL and MongoDB URLs reachable from the backend

## One-command local setup (Windows)

Install Docker Desktop, Python 3.11+, and Node.js 22.12+. From PowerShell in
the repository folder, run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\run_project.ps1
```

The launcher creates a local `backend/.env` with generated development secrets
if one does not already exist, starts persistent PostgreSQL, MongoDB, RustFS,
and Tor proxy Docker containers, installs Python and Node dependencies, initializes the
database schemas, prompts for the first sysadmin if needed, and starts the API
and frontend. It writes app logs under `backend/` and `frontend/`. Open
`http://localhost:5173` after it reports success. Stop the services with
`.\run_project.ps1 -Stop`; this stops containers but keeps their named data
volumes. Existing environment files are preserved. Service ports bind to
localhost, and the launcher selects free nearby ports when its containers are
stopped and the configured ports are occupied. The Windows launcher checks
MongoDB AVX support and uses the documented local-only MongoDB 4.4 fallback
when the Docker VM does not expose AVX.

This is a local development launcher, not a production deployment. Docker must
be running and able to pull the service images and install packages.

On Linux, install Docker Engine, Python 3.11+ with its venv/ensurepip package,
Node.js 22.12+, and `curl`, then
run `bash ./run_project.sh` from the repository root. It starts the same local
services and app processes; stop them with `bash ./run_project.sh --stop`.
The Python virtual environment is stored under `~/.venvs/darktrace` so package
installation runs on Linux's filesystem instead of the slower `/mnt/c` mount.
If PostgreSQL, MongoDB, or the object store's ports are already occupied, the launcher
selects a nearby free localhost port and saves it in `backend/.env`.
If Docker requires elevated privileges on your system, configure the Docker
group for your user before starting the launcher.
On Kali, if `sudo docker info` works but `docker info` gets permission denied,
run `sudo usermod -aG docker "$USER"`, then log out/in (or run `newgrp docker`).
Run the launcher as your normal user, not with `sudo`.

The local S3-compatible object store is RustFS, which supports the bucket
Object Lock and retention used by evidence capture. MongoDB 5+ requires AVX. On x86_64 hosts without AVX exposed, the Linux
launcher warns and uses MongoDB 4.4 with a separate local data volume so the
development app can start. MongoDB 4.4 is end-of-life and must not be used for
production or sensitive data; enable AVX in the host/VM to use MongoDB 7.

## Configure and run the backend

From the repository root, open a PowerShell terminal:

```powershell
Set-Location backend
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Edit .env locally: set DATABASE_URL, MONGO_URL, and JWT_SECRET_KEY.
python -m pip install -r requirements-dev.txt
uvicorn dev_server:app --reload --port 8000
```

Keep credentials in `backend/.env` or your hosting provider's secret
configuration. Do not put database URLs containing passwords in source files,
README content, or version control. `.env` is ignored by Git.

Browser sessions use `HttpOnly` access and refresh cookies plus a readable
double-submit CSRF cookie. For HTTPS deployments, set `APP_ENV=production`
or explicitly set `COOKIE_SECURE=true`. `COOKIE_SAMESITE` defaults to `lax`;
cross-site frontend/API deployments may require `COOKIE_SAMESITE=none` and
`COOKIE_SECURE=true`, with HTTPS enabled on both sides. Login and refresh
responses do not expose bearer tokens to JavaScript.

The crawler has its own registry database. In development it defaults to
`crawller/data/backend_registry.db` (SQLite); set `CRAWLER_DATABASE_URL` to a
durable SQLAlchemy-compatible URL when deploying. Set
`CRAWLER_INGEST_API_KEY` in the backend environment and use the same value for
the crawler's `BACKEND_API_KEY`. `CRAWLER_INGEST_URL` defaults to
`http://127.0.0.1:8000/api/v1/ingest`; configure it if the backend listens on a
different host or port.

Integrated crawls also capture raw response bytes before parsing. Configure an
S3-compatible endpoint with bucket-level Object Lock enabled using
`EVIDENCE_ENDPOINT`, `EVIDENCE_ACCESS_KEY`, `EVIDENCE_SECRET_KEY`,
`EVIDENCE_BUCKET`, and `EVIDENCE_SECURE`. The backend fails the crawl if
immutable storage or evidence metadata cannot be committed. The integrated
bridge requires `CRAWLER_INGEST_API_KEY` to be set to a non-default secret and
uses `CRAWLER_EVIDENCE_CAPTURE_URL` when the backend is hosted elsewhere. Do
not use placeholder values in `.env.example` outside local setup.

The crawler UI is source-driven: choose a currently approved authorization from
the registration form, register sources, then queue bounded crawls for those
sources. The form lists only approved records that are inside their validity
window; the backend independently checks authorization at registration, queue,
retry, and worker start. The Stop crawler control pauses
the worker queue; a crawl already in progress finishes its current run. Resume
the queue with Start crawler. This pause is held by the running API process and
resets if that process restarts. Use an HTTP(S) start URL; `.onion`
hosts require `TOR_SOCKS_PROXY` or `CRAWLER_TOR_SOCKS_PROXY` to use
`socks5h://`. The UI reports whether that proxy setting is configured, not
whether a live Tor circuit is reachable; a successful onion crawl confirms
runtime connectivity. The integrated crawler does not route I2P or Telegram,
or discover the entire Tor network automatically. Open onion result URLs in
Tor Browser; the dashboard browser does not inherit the crawler's Tor route.
External `.onion` links found on ingested pages appear in the dashboard as
discovery candidates. Candidates require analyst review and a current approved
authorization before they can be registered and crawled.

For an authorized live crawl, sign in with a provisioned supervisor or sysadmin
account, open **Dark Web Crawler**, paste the URL, select a current approved
authorization, and submit **Register & start crawl**. With exactly one current
authorization it is preselected. The form registers the URL and queues its
bounded crawl in one action. The backend rechecks authorization at registration,
queue time, and worker start. Open **Collected records** for each fetched page's
text preview, frequent terms, registered source type, extracted link count, and
low-confidence keyword cues. The readout reports potential content or offer
mentions while leaving legitimacy and legality undetermined; those require
analyst review and context. The crawl also needs a reachable `socks5h://` Tor
proxy and working evidence-store configuration. An onion URL by itself cannot
bypass the approved-authorization workflow.

To explore the collected-records interface without live crawl results, open
**Collected Records** and select **Load demo data**. The three fictional
records are marked synthetic in the page and remain local to the frontend; they
are not inserted into crawler storage or counted as live records.

For a meeting presentation without signing in or starting the backend, open
[`frontend/demo.html`](frontend/demo.html) directly in a browser. This
standalone offline page includes searchable sample records, review-cue filters,
page detail previews, JSON download, and print / save as PDF controls. Its
sample data is fictional and clearly marked; it makes no network requests.

The crawler attaches low-confidence, analyst-review-only keyword cues for
possible drug, weapons, trafficking, stolen-data, counterfeit, credential,
ransomware, access-broker, and malware activity. These cues do not establish
that a page or person is engaged in criminal activity. Analysts can record
relevant, not relevant, or follow-up assessments with notes from the command
center. Assessments are stored separately from crawler-derived cues and each
change is appended to the backend audit log. A crawler record with review cues
also creates one deduplicated, low-severity dashboard alert; analysts can
acknowledge, resolve, or mark that alert as a false positive. These are local
dashboard alerts only and are not sent to an external SIEM.

`db_utils.init_schema()` applies the canonical, idempotent
[`database/SQL/schema.sql`](database/SQL/schema.sql) at startup. The
development API also creates its MongoDB indexes at startup. For hosted
deployments, configure the same variables directly on the backend host rather
than copying `.env` files between services. Set `CORS_ORIGINS` to a JSON array
containing the deployed frontend origin, and set `VITE_API_URL` in the
frontend's build environment to the backend URL.

Optional MongoDB seed data can be loaded from the repository root with
`python -m database.noSQL.seed`; provide `MONGO_URL` and `MONGO_DB` in that
process environment if using non-local database settings.

Check backend and database connectivity:

```powershell
Invoke-RestMethod http://localhost:8000/health
```

## Run the frontend

In another PowerShell terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Provision the first administrator from a trusted terminal after the backend
environment is configured:

```powershell
Set-Location backend
python provision_admin.py
```

Open [http://localhost:5173](http://localhost:5173) and sign in. Self-service
registration is disabled. Sysadmins provision vetted accounts through the admin
API; only sysadmins and supervisors can register sources, while analysts,
investigators, supervisors, and sysadmins can queue crawls.

## Current backend coverage

- Register, sign in, sign out, token refresh, and session validation
- Sources and crawl jobs in PostgreSQL
- Authorized source crawling through the real fetch, extraction, normalization,
  quality, deduplication, and ingestion pipeline in `crawller/`
- Idempotent crawler ingestion and stored normalized records in MongoDB
- Alerts and threat intelligence in MongoDB
- The frontend shows only registered sources, actual crawl jobs, and crawler
  records returned by the backend. It does not generate sample crawler activity
  or seeded threat cards. Collected content is not presented as a threat
  classification.

Sources require an authorization record approved by two distinct
sysadmins/supervisors, a current validity window, and an absolute HTTP(S) URL
before a job can be queued. The Linux launcher starts a localhost-only Tor SOCKS
proxy and the crawler routes requests through it. Each run starts from the
approved source URL and discovers same-origin links up to the source's configured
depth and page budget (maximum 5 levels and 500 pages per run). It does not
enumerate the Tor network or follow links to other services; each additional
service needs its own approved source record. Keyword cues are low-confidence
analyst review hints, not threat classifications. For current requirement gaps, see
[`docs/PROJECT_READINESS.md`](docs/PROJECT_READINESS.md).

Crawl jobs are stored in PostgreSQL and consumed by the API's worker loop. A
worker lease marks abandoned jobs failed after a missed heartbeat; users with
crawl permissions can retry a failed job from the crawler screen. A running job
still shares the API process, so this is a durability improvement, not worker
network isolation or a horizontally deployed queue service.

`backend/main.py`, `backend/app/main.py`, and `backend/main_darkstress.py` are
compatibility imports for the same supported local development API. The earlier
incomplete prototypes are retained as `main_prototype.py` and
`main_darkstress_prototype.py`; they are not runnable services. Start the local
API with `uvicorn dev_server:app` from `backend/`.

## Verify

```powershell
Set-Location backend
python -m pytest
Set-Location ..\frontend
npm run build
```
