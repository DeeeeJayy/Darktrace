# CyArt DarkTrace Projects

This repository contains two independently runnable DarkTrace projects:

- [`Darktrace-Major/`](Darktrace-Major/README.md) — the multi-service dashboard, API, databases, and crawler.
- [`Darktrace-Minor/`](Darktrace-Minor/README.md) — the standalone Flask dashboard.

## Start Darktrace Major

Requirements: Docker Desktop or Docker Engine, Python 3.11+, and Node.js 22.12+. From this folder, run the launcher for your operating system:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\Darktrace-Major\run_project.ps1
```

```bash
bash ./Darktrace-Major/run_project.sh
```

The launcher creates local configuration, installs dependencies, starts the required services, initializes the schemas, and starts the app. Open `http://localhost:5173` when the launcher reports success. Use `-Stop` in PowerShell or `--stop` on Linux to stop the services. For manual configuration, deployment notes, and crawler authorization requirements, see the [Major project guide](Darktrace-Major/README.md).

## Start Darktrace Minor

Requirements: Windows and Python 3.10+. From PowerShell, run:

```powershell
.\Darktrace-Minor\setup.ps1
```

The setup script creates a local Python environment, installs the listed packages, and starts the app. Open `http://127.0.0.1:5000`. See the [Minor project guide](Darktrace-Minor/README.md) for manual setup and Tor configuration.

Each project stores runtime configuration and data locally. Local virtual environments, databases, credentials, logs, caches, and downloaded Tor runtime files are excluded from version control. Setup scripts and dependency manifests are included so these can be recreated on another machine.

Contributor information is in [`CONTRIBUTORS.md`](CONTRIBUTORS.md).
