# DarkTrace

DarkTrace is a set of cybersecurity tools for reviewing public threat intelligence. This repository includes two separate applications: a full-stack platform with an authorized, bounded crawler, and a smaller standalone Flask dashboard.

## Projects

### DarkTrace Major

The primary platform combines a React dashboard, FastAPI backend, crawler pipeline, PostgreSQL, MongoDB, and S3-compatible evidence storage. It supports source authorization workflows, bounded page collection, analyst review, and account roles.

### DarkTrace Minor

A standalone Flask dashboard for local review of public text pages and onion URLs. It includes user roles, configurable indicators, scan review, and CSV exports.

## Quick start

### Major: Windows

Install Docker Desktop, Python 3.11 or later, and Node.js 22.12 or later. From the repository root, run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\Darktrace-Major\run_project.ps1
```

When setup finishes, open [http://localhost:5173](http://localhost:5173). The launcher starts the local services and prompts you to create the first administrator when needed. Stop the services with:

```powershell
.\Darktrace-Major\run_project.ps1 -Stop
```

### Major: Linux

Install Docker Engine, Python 3.11 or later, Node.js 22.12 or later, and `curl`. From the repository root, run:

```bash
bash ./Darktrace-Major/run_project.sh
```

Open [http://localhost:5173](http://localhost:5173) when the launcher finishes. Stop the services with `bash ./Darktrace-Major/run_project.sh --stop`.

### Minor: Windows

Install Python 3.10 or later. From PowerShell, run:

```powershell
.\Darktrace-Minor\setup.ps1
```

Open [http://127.0.0.1:5000/setup](http://127.0.0.1:5000/setup) on first run to create the administrator account. The setup script installs Python dependencies and can download the Tor Expert Bundle if no local Tor service is available. Keep its terminal open while using the app.

## Usage and safety

These projects are local development tools, not production monitoring services. Use collection features only for sources you are authorized to review. In Major, a source must have a current approval record before it can be registered and crawled. Crawling is bounded and limited to text pages; keyword cues are review hints, not proof or automatic classifications. The apps do not solve CAPTCHAs or bypass access controls.

Keep local `.env` files, signing secrets, database files, and credentials private. They are created or configured on each machine and are excluded from Git. Do not commit real credentials or sensitive collected content.

## Repository layout

```text
Darktrace-Major/   Full-stack dashboard, API, crawler, and service setup
Darktrace-Minor/   Standalone Flask dashboard
CONTRIBUTORS.md    Contributor profiles grouped by module and pod
```

Each project has its own detailed guide:

- [Major setup, configuration, and architecture](Darktrace-Major/README.md)
- [Minor setup and usage](Darktrace-Minor/README.md)
- [Major project readiness and requirement gaps](Darktrace-Major/docs/PROJECT_READINESS.md)

## Contributing

1. Fork this repository and create a branch from `main`.
2. Make a focused change and include or update relevant documentation.
3. Run the checks described in the project guide for the app you changed.
4. Open a pull request to `main` and describe the change and checks performed.

To add your profile, edit the appropriate section in [CONTRIBUTORS.md](CONTRIBUTORS.md) from your own GitHub account and open a pull request. GitHub’s Contributors panel is based on recognized commits, so profile text alone does not add a contributor to that panel.
