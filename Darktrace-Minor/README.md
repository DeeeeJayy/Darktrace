# DarkTrace

DarkTrace is a local threat-intelligence review dashboard. It accepts pasted `.onion` URLs or a public directory URL (for example, `https://tor.link/`), extracts onion links, and reviews a bounded set of public text pages for configurable keyword indicators.

## User access

On the first run, visit [http://127.0.0.1:5000/setup](http://127.0.0.1:5000/setup) and create the first administrator account. There is no public registration. Administrators add accounts from the **Users** page and assign one of three roles:

- **Administrator** — full access, including user accounts and detection rules.
- **Analyst** — run and stop scans, review findings, and export results.
- **Viewer** — read-only access to dashboard data and exports.

New accounts and administrator password resets require a password change at first sign-in. Passwords must be at least 12 characters. Sign-in attempts are throttled after repeated failures. The app uses hashed passwords, CSRF checks on state-changing requests, and an eight-hour session. It stores a persistent signing secret in `darktrace.secret`; keep that file private and back it up with the database. Set `DARKTRACE_SECRET_KEY` to provide the secret from your own secret store instead.

## One-file setup

From PowerShell in this folder, run `.\setup.ps1`. It creates `.venv` if needed and installs `requirements.txt`. If it finds no local Tor listener or Tor executable, it downloads the current stable Windows Tor Expert Bundle from the Tor Project, extracts it into `tor_bundle`, and starts the app. DarkTrace starts its bundled Tor client in the background. Keep the terminal open while using DarkTrace. On a machine that blocks local PowerShell scripts, run `powershell.exe -ExecutionPolicy Bypass -File .\setup.ps1` from this folder.

## Run it manually

1. Install Python 3.10+ and start Tor Browser or a local Tor service. Keep it running while using DarkTrace. The Tor configuration panel can auto-detect or manually select its local SOCKS5 port.
2. From this folder, install the dependencies:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. Start the local app and open [http://127.0.0.1:5000](http://127.0.0.1:5000). In PowerShell, run:

   ```powershell
   .\.venv\Scripts\python.exe app.py
   ```

The administrator dashboard has **Tor configuration** controls. Auto mode checks localhost ports 9050 and 9150; manual mode lets you choose a local SOCKS5 port. **Start local Tor** launches the bundled client if installed, and **Test Tor network** verifies a request through that proxy with Tor Project's connection check. The local SOCKS badge means the listener answered; use the network test to confirm the Tor route. You can also use Tor Browser or an existing local Tor service. Public directory pages are fetched directly; only `.onion` pages go through Tor. The Tor Expert Bundle is downloaded from the official Tor Project distribution page when required.

Configuration can also be provided with environment variables: `DARKTRACE_TOR_PROXY` overrides dashboard settings (for example, `socks5h://127.0.0.1:9150`), `DARKTRACE_MAX_PAGES` (default 15), `DARKTRACE_MAX_ACTIVE_SCANS` (default 2), `DARKTRACE_CONNECT_TIMEOUT` (default 15 seconds), `DARKTRACE_READ_TIMEOUT` (default 45 seconds), `DARKTRACE_FETCH_ATTEMPTS` (default 3, maximum 4), `DARKTRACE_DB` (default `darktrace.db` in this folder), and `PORT` (default 5000).

## Dashboard features

- Submit up to 30 URLs per scan; directory pages are fetched once to discover `.onion` links.
- Crawl same-host onion links with a per-response size limit, request timeout, and per-scan page ceiling.
- Run each scan in two stages: collect eligible page text first, then analyze the saved collection for configured indicators. The dashboard shows which stage is active.
- Retry transient connection/read timeouts, interrupted streams, and server errors with bounded backoff; stop immediately on rate limits and access denials; normalize URL variants before crawling to avoid duplicate requests.
- Detect likely CAPTCHA and human-verification interstitials, record them as skipped pages, and continue the rest of the scan without attempting to defeat the challenge.
- Recognize common verification interstitial titles such as “Please Wait” so challenge-only pages do not look like successful empty crawls.
- Search and filter findings by category and analyst review state.
- Inspect the source URL, capture time, matched phrase, and nearby text context.
- Mark a finding as reviewed, escalated, or a false positive; add analyst notes.
- Inspect each scan's collected pages and collection errors.
- Track page progress and queued links, stop active scans, and cap simultaneous runs.
- Show whether the configured local Tor SOCKS listener is reachable.
- Let administrators save a local SOCKS5 endpoint and test end-to-end Tor connectivity.
- Add and remove custom watch phrases and categories in the dashboard.
- Export findings and analyst dispositions as CSV.

Built-in indicator categories and terms live in `CATEGORIES` in `app.py`; custom phrases can be managed from the dashboard. The displayed match level is a simple term-count heuristic, not a statistical confidence score. Rule changes affect future scans, not existing findings.

## Scope and limitations

This is a local prototype, not a production monitoring service. It only reads public text pages, follows same-host onion links, and does not log in to target sites, solve CAPTCHAs, evade anti-bot checks, submit forms, buy items, or download files. Pages requiring human verification are skipped and reported. Keyword matches can be wrong or lack context; they are leads for analyst review and are not proof of illegal activity. DarkTrace binds to localhost; keep it there and do not expose it to a network. Use only for material you are authorized to review and follow applicable law and organizational policy.
