<div align="center">

# `DARKTRACE // CYART`

### Threat intelligence review tools for authorized research

`[ dashboard ]` · `[ crawler ]` · `[ analyst workflow ]`

</div>

```text
┌─ DARKTRACE / LOCAL OPERATIONS ──────────────────────────────┐
│  STATUS   READY FOR LOCAL SETUP                             │
│  SCOPE    AUTHORIZED SOURCES · BOUNDED COLLECTION            │
│  MODE     OBSERVE → REVIEW → RECORD                          │
└─────────────────────────────────────────────────────────────┘
```

DarkTrace is a small family of cybersecurity projects for reviewing public threat intelligence. It contains a full-stack dashboard with an authorization-gated crawler, plus a separate Flask dashboard for local scans.

> **Use responsibly:** collect only from sources you are authorized to review. This software is for local development and analyst review, not production monitoring or automatic threat decisions.

## Systems in this repository

| Project | What it does | Stack |
| --- | --- | --- |
| **[DarkTrace Major](Darktrace-Major/README.md)** | Dashboard, API, source authorization, bounded crawler pipeline, analyst review, and evidence storage | React · FastAPI · PostgreSQL · MongoDB · Docker |
| **[DarkTrace Minor](Darktrace-Minor/README.md)** | Standalone local dashboard for reviewing public text pages and onion URLs | Flask · SQLite · Tor SOCKS |

## Signal path

```mermaid
flowchart LR
    A[Analyst] --> UI[React dashboard]
    UI --> API[FastAPI]
    API --> PG[(PostgreSQL<br/>users · sources · jobs)]
    API --> MG[(MongoDB<br/>alerts · records)]
    API --> CR[Crawler pipeline]
    CR -->|approved source · bounded pages| NET[Configured egress]
    CR --> EV[(Evidence store)]
    CR --> API
    UI -. separate local app .-> FL[Flask dashboard]
```

The Major app checks current authorization records before a source can be registered and crawled. Collection is bounded to the approved source workflow. Review cues are low-confidence hints for analysts, not automatic classifications.

## Feature set

### Major platform

- Role-based accounts and administrator provisioning.
- Authorized source registration and bounded crawl jobs.
- Analyst screens for crawl results, alerts, and threat intelligence.
- PostgreSQL for users, sources, and jobs; MongoDB for alerts and normalized records.
- Evidence capture through an S3-compatible local object store.
- Windows and Linux launchers for local development.

### Minor dashboard

- Local administrator, analyst, and viewer roles.
- Manual or directory-based URL submission and bounded page review.
- Configurable indicator phrases, findings, notes, and CSV export.
- Optional Tor routing for onion pages; public directory pages are fetched directly.
- Windows setup script with local Python environment creation.

## Boot sequence

### Option A — Major platform

Install Docker Desktop or Docker Engine, Python 3.11+, and Node.js 22.12+.

**Windows PowerShell**

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\Darktrace-Major\run_project.ps1
```

**Linux**

```bash
bash ./Darktrace-Major/run_project.sh
```

When startup completes, open [http://localhost:5173](http://localhost:5173). The launcher installs dependencies, starts local services, initializes schemas, and prompts for the first sysadmin when needed. Stop services with `-Stop` on Windows or `--stop` on Linux.

### Option B — Minor dashboard

Install Python 3.10+ on Windows, then run:

```powershell
.\Darktrace-Minor\setup.ps1
```

Open [http://127.0.0.1:5000/setup](http://127.0.0.1:5000/setup) on first run to create the administrator. Keep the setup terminal open while the app runs. Onion scans need a reachable local Tor SOCKS service; the setup script can download the Tor Expert Bundle if needed.

## Manual setup and configuration

Each project has its own guide with manual steps and configuration details:

- [Major: local setup, environment, and architecture](Darktrace-Major/README.md)
- [Minor: setup, user roles, scanning, and configuration](Darktrace-Minor/README.md)
- [Major: requirement traceability and readiness gaps](Darktrace-Major/docs/PROJECT_READINESS.md)

Keep `.env` files, signing keys, database files, and credentials on your machine. Git ignores local secrets, databases, logs, dependencies, and downloaded Tor runtime files. Use `.env.example` as a template and fill in real values locally.

## Project map

```text
.
├── Darktrace-Major/       Full-stack dashboard, API, crawler, and service launchers
│   ├── backend/           FastAPI app and backend tests
│   ├── crawller/          Collection pipeline and crawler tests
│   ├── database/          SQL and MongoDB schemas, migrations, and seed tooling
│   ├── docs/              Readiness notes and project reference
│   └── frontend/          React dashboard
├── Darktrace-Minor/       Standalone Flask dashboard
├── CONTRIBUTORS.md        Module and pod contributor list
└── README.md              This entry point
```

## Checks for contributors

Run checks for the part you changed. From `Darktrace-Major`:

```powershell
# Backend
Set-Location backend
python -m pytest

# Frontend
Set-Location ..\frontend
npm ci
npm run build
```

The crawler has its own test and development instructions in [`crawller/README.md`](Darktrace-Major/crawller/README.md). The Minor app setup and usage are documented in its [project README](Darktrace-Minor/README.md).

## Contribute

1. Fork the repository and create a branch from `main`.
2. Make a focused change and update relevant documentation.
3. Run the checks for the project you changed.
4. Open a pull request to `main` with a short summary and the checks you ran.

To add your display name, edit your own row in [`CONTRIBUTORS.md`](CONTRIBUTORS.md). The GitHub Contributors panel is generated from recognized commits; adding a row alone does not add a profile to that panel.

---

<div align="center">

`DARKTRACE // inspect carefully · collect with permission · review with context`

</div>
