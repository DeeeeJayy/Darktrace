from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import threading
import time
import csv
import io
import sqlite3
import secrets
import hmac
import subprocess
import atexit
from functools import wraps
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urlsplit, urlunsplit, parse_qsl, urlencode

import requests
from flask import Flask, jsonify, render_template, request, session, redirect, url_for, g, abort, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DARKTRACE_DB", os.path.join(APP_DIR, "darktrace.db"))
TOR_BUNDLE_DIR = os.path.join(APP_DIR, "tor_bundle")
TOR_DATA_DIR = os.path.join(APP_DIR, "tor_data")
TOR_PROXY_OVERRIDE = os.environ.get("DARKTRACE_TOR_PROXY", "").strip()
DEFAULT_TOR_PROXY = "socks5h://127.0.0.1:9050"
MAX_PAGES = int(os.environ.get("DARKTRACE_MAX_PAGES", "15"))
MAX_ACTIVE_SCANS = max(1, int(os.environ.get("DARKTRACE_MAX_ACTIVE_SCANS", "2")))
CONNECT_TIMEOUT = float(os.environ.get("DARKTRACE_CONNECT_TIMEOUT", "15"))
READ_TIMEOUT = float(os.environ.get("DARKTRACE_READ_TIMEOUT", "45"))
FETCH_ATTEMPTS = max(1, min(4, int(os.environ.get("DARKTRACE_FETCH_ATTEMPTS", "3"))))
RETRY_BACKOFF = (1.0, 3.0, 7.0)
MAX_BODY = 1_000_000
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
secret_file = os.path.join(APP_DIR, "darktrace.secret")
def load_secret():
    configured = os.environ.get("DARKTRACE_SECRET_KEY")
    if configured: return configured
    try:
        with open(secret_file, "x", encoding="utf-8") as handle: handle.write(secrets.token_hex(48))
    except FileExistsError: pass
    with open(secret_file, "r", encoding="utf-8") as handle: return handle.read().strip()
app.config.update(SECRET_KEY=load_secret(), SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_SECURE=False, PERMANENT_SESSION_LIFETIME=timedelta(hours=8))

CATEGORIES = {
    "Drugs": ["cocaine", "heroin", "fentanyl", "methamphetamine", "mdma", "cannabis", "drug marketplace"],
    "Weapons": ["firearm", "handgun", "rifle", "explosive", "ammunition", "weapon for sale"],
    "Trafficking": ["human trafficking", "forced labor", "trafficking", "escort service"],
    "Leaked data": ["database dump", "breach data", "stolen credentials", "combo list", "credit card dump", "leaked database"],
    "Malware and cybercrime": ["ransomware", "botnet", "malware", "exploit kit", "ddos for hire", "stolen account"],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
 id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, status TEXT NOT NULL,
 submitted TEXT NOT NULL, pages_seen INTEGER NOT NULL DEFAULT 0, error TEXT,
 queued_count INTEGER NOT NULL DEFAULT 0, error_count INTEGER NOT NULL DEFAULT 0,
 stage TEXT NOT NULL DEFAULT 'crawling', analysis_done INTEGER NOT NULL DEFAULT 0, analysis_total INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS findings (
 id INTEGER PRIMARY KEY AUTOINCREMENT, scan_id INTEGER NOT NULL, url TEXT NOT NULL,
 title TEXT, category TEXT NOT NULL, confidence TEXT NOT NULL, evidence TEXT NOT NULL,
 captured_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Needs review', analyst_note TEXT NOT NULL DEFAULT '',
 FOREIGN KEY(scan_id) REFERENCES scans(id)
);
CREATE TABLE IF NOT EXISTS pages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, scan_id INTEGER NOT NULL, url TEXT NOT NULL,
 title TEXT, fetched_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'collected', note TEXT NOT NULL DEFAULT '',
 content TEXT NOT NULL DEFAULT '',
 FOREIGN KEY(scan_id) REFERENCES scans(id)
);
CREATE TABLE IF NOT EXISTS detection_rules (
 id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, term TEXT NOT NULL COLLATE NOCASE UNIQUE,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL COLLATE NOCASE UNIQUE,
 password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','analyst','viewer')),
 active INTEGER NOT NULL DEFAULT 1, must_change INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_attempts (
 id INTEGER PRIMARY KEY AUTOINCREMENT, identity TEXT NOT NULL, attempted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_identity_time ON login_attempts(identity, attempted_at);
CREATE TABLE IF NOT EXISTS app_settings (
 key TEXT PRIMARY KEY, value TEXT NOT NULL
);
"""

@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()

with db() as con:
    con.executescript(SCHEMA)
    # Add fields for databases created by earlier DarkTrace versions.
    columns = {row[1] for row in con.execute("PRAGMA table_info(findings)")}
    if "status" not in columns: con.execute("ALTER TABLE findings ADD COLUMN status TEXT NOT NULL DEFAULT 'Needs review'")
    if "analyst_note" not in columns: con.execute("ALTER TABLE findings ADD COLUMN analyst_note TEXT NOT NULL DEFAULT ''")
    scan_columns = {row[1] for row in con.execute("PRAGMA table_info(scans)")}
    if "queued_count" not in scan_columns: con.execute("ALTER TABLE scans ADD COLUMN queued_count INTEGER NOT NULL DEFAULT 0")
    if "error_count" not in scan_columns: con.execute("ALTER TABLE scans ADD COLUMN error_count INTEGER NOT NULL DEFAULT 0")
    if "stage" not in scan_columns: con.execute("ALTER TABLE scans ADD COLUMN stage TEXT NOT NULL DEFAULT 'crawling'")
    if "analysis_done" not in scan_columns: con.execute("ALTER TABLE scans ADD COLUMN analysis_done INTEGER NOT NULL DEFAULT 0")
    if "analysis_total" not in scan_columns: con.execute("ALTER TABLE scans ADD COLUMN analysis_total INTEGER NOT NULL DEFAULT 0")
    page_columns = {row[1] for row in con.execute("PRAGMA table_info(pages)")}
    if "status" not in page_columns: con.execute("ALTER TABLE pages ADD COLUMN status TEXT NOT NULL DEFAULT 'collected'")
    if "note" not in page_columns: con.execute("ALTER TABLE pages ADD COLUMN note TEXT NOT NULL DEFAULT ''")
    if "content" not in page_columns: con.execute("ALTER TABLE pages ADD COLUMN content TEXT NOT NULL DEFAULT ''")
    # Earlier crawler versions stored common verification interstitials as empty
    # successful pages. Correct those records so analysts see why no results exist.
    old_challenges = con.execute("SELECT scan_id,COUNT(*) AS n FROM pages WHERE lower(trim(COALESCE(title,''))) IN ('please wait','just a moment','attention required') AND status='collected' GROUP BY scan_id").fetchall()
    for challenge in old_challenges:
        note = "A human-verification or anti-bot interstitial was previously counted as a page. No page content was analyzed. DarkTrace does not bypass these checks."
        con.execute("UPDATE pages SET status='challenge',note=? WHERE scan_id=? AND lower(trim(COALESCE(title,''))) IN ('please wait','just a moment','attention required') AND status='collected'", (note, challenge["scan_id"]))
        con.execute("UPDATE scans SET status=CASE WHEN status='complete' THEN 'partial' ELSE status END,error=COALESCE(error,'') || ?,error_count=error_count+?,pages_seen=MAX(0,pages_seen-?) WHERE id=?", (f"\n{note}", challenge["n"], challenge["n"], challenge["scan_id"]))
    reconciled = con.execute("SELECT value FROM app_settings WHERE key='legacy_challenge_page_counts_reconciled'").fetchone()
    if not reconciled:
        legacy_counts = con.execute("SELECT scan_id,COUNT(*) AS n FROM pages WHERE status='challenge' AND note LIKE 'A human-verification or anti-bot interstitial was previously counted%' GROUP BY scan_id").fetchall()
        for challenge in legacy_counts:
            con.execute("UPDATE scans SET pages_seen=MAX(0,pages_seen-?) WHERE id=?", (challenge["n"], challenge["scan_id"]))
        con.execute("INSERT INTO app_settings(key,value) VALUES('legacy_challenge_page_counts_reconciled','1')")
    con.execute("UPDATE scans SET status='failed', error=COALESCE(error,'') || '\nInterrupted when DarkTrace restarted.' WHERE status IN ('running','cancelling')")

SCAN_EVENTS = {}
SCAN_EVENTS_LOCK = threading.Lock()
SCAN_START_LOCK = threading.Lock()
TOR_PROCESS = None
TOR_PROCESS_LOCK = threading.Lock()

def user_count():
    with db() as con: return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]

@app.before_request
def authenticate_request():
    if "csrf_token" not in session: session["csrf_token"] = secrets.token_urlsafe(32)
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        if not hmac.compare_digest(str(supplied), str(session.get("csrf_token", ""))):
            return jsonify(error="Your session token expired. Reload the page and try again."), 400
    g.user = None
    user_id = session.get("user_id")
    if user_id:
        with db() as con: row = con.execute("SELECT id,username,role,active,must_change FROM users WHERE id=?", (user_id,)).fetchone()
        if row and row["active"]: g.user = dict(row)
        else: session.clear()
    endpoint = request.endpoint or ""
    if endpoint in ("static", "favicon", "setup", "login"): return
    if user_count() == 0:
        if request.path.startswith("/api/"): return jsonify(error="Initial administrator setup is required."), 428
        return redirect(url_for("setup"))
    if not g.user:
        if request.path.startswith("/api/"): return jsonify(error="Authentication required."), 401
        return redirect(url_for("login", next=request.path))
    if g.user["must_change"] and endpoint not in ("change_password", "logout"):
        if request.path.startswith("/api/"): return jsonify(error="Change your initial password to continue."), 403
        return redirect(url_for("change_password"))

def roles_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not g.user or g.user["role"] not in roles:
                if request.path.startswith("/api/"): return jsonify(error="Your account does not have access to this action."), 403
                abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return decorator

def password_ok(password):
    return isinstance(password, str) and 12 <= len(password) <= 1024

def active_tor_proxy():
    if TOR_PROXY_OVERRIDE: return TOR_PROXY_OVERRIDE
    try:
        with db() as con:
            saved = con.execute("SELECT value FROM app_settings WHERE key='tor_proxy'").fetchone()
        if saved: return saved["value"]
    except sqlite3.Error:
        pass
    for port in (9050, 9150):
        ok, _ = probe_socks5("127.0.0.1", port, timeout=0.25)
        if ok: return f"socks5h://127.0.0.1:{port}"
    return DEFAULT_TOR_PROXY

def tor_proxy_source():
    if TOR_PROXY_OVERRIDE: return "environment"
    try:
        with db() as con:
            saved = con.execute("SELECT value FROM app_settings WHERE key='tor_proxy'").fetchone()
        if saved: return "dashboard"
    except sqlite3.Error:
        pass
    return "auto-detect"

def tor_bootstrap_status():
    log_path = os.path.join(APP_DIR, "tor_logs", "tor.log")
    percent, message = 0, "Tor has not reported bootstrap progress yet."
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as log_file:
            for line in log_file:
                match = re.search(r"Bootstrapped\s+(\d+)%\s*\(([^)]*)\):\s*(.*)", line)
                if match:
                    percent = int(match.group(1))
                    message = match.group(3).strip() or match.group(2).replace("_", " ")
                elif "Failed to" in line or "failed" in line.lower() or "error" in line.lower():
                    message = line.strip()[-220:]
    except OSError:
        pass
    return percent, message

def find_tor_executable():
    configured = os.environ.get("DARKTRACE_TOR_EXE", "").strip()
    if configured and os.path.isfile(configured): return configured
    if not os.path.isdir(TOR_BUNDLE_DIR): return None
    for root, _, files in os.walk(TOR_BUNDLE_DIR):
        if "tor.exe" in files: return os.path.join(root, "tor.exe")
    return None

def start_managed_tor():
    global TOR_PROCESS
    with TOR_PROCESS_LOCK:
        ready, _, detail = tor_proxy_status()
        if ready: return True, "A SOCKS5 listener is already available. Use Test Tor network to verify the Tor circuit.", False
        if TOR_PROCESS is not None and TOR_PROCESS.poll() is None:
            return True, "DarkTrace's Tor process is starting. Wait briefly, then test the Tor network.", True
        executable = find_tor_executable()
        if not executable:
            return False, "Tor is not installed. Run setup.ps1 to download the official Tor Expert Bundle, or set DARKTRACE_TOR_EXE to an existing tor.exe.", False
        proxy_url = active_tor_proxy()
        try:
            proxy = urlparse(proxy_url)
            scheme, host, port = proxy.scheme, proxy.hostname, proxy.port
        except ValueError:
            scheme, host, port = None, None, None
        if scheme not in ("socks5", "socks5h") or host not in ("127.0.0.1", "localhost", "::1") or not port:
            return False, "Managed Tor can only bind to a local SOCKS5 address. Choose localhost or 127.0.0.1 and a valid port.", False
        os.makedirs(TOR_DATA_DIR, exist_ok=True)
        os.makedirs(os.path.join(APP_DIR, "tor_logs"), exist_ok=True)
        log_path = os.path.join(APP_DIR, "tor_logs", "tor.log")
        torrc_path = os.path.join(TOR_DATA_DIR, "darktrace.torrc")
        bundle_root = os.path.dirname(os.path.dirname(executable))
        bundle_data = os.path.join(bundle_root, "data")
        def torrc_quote(path):
            return '"' + os.path.abspath(path).replace("\\", "/").replace('"', '\\"') + '"'
        torrc_lines = [
            f"SocksPort {host}:{port}",
            f"DataDirectory {torrc_quote(TOR_DATA_DIR)}",
            "ClientOnly 1",
        ]
        geoip_path = os.path.join(bundle_data, "geoip")
        geoip6_path = os.path.join(bundle_data, "geoip6")
        if os.path.isfile(geoip_path): torrc_lines.append(f"GeoIPFile {torrc_quote(geoip_path)}")
        if os.path.isfile(geoip6_path): torrc_lines.append(f"GeoIPv6File {torrc_quote(geoip6_path)}")
        with open(torrc_path, "w", encoding="utf-8", newline="\n") as config_file:
            config_file.write("\n".join(torrc_lines) + "\n")
        args = [executable, "-f", torrc_path]
        try:
            log_file = open(log_path, "w", encoding="utf-8")
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                TOR_PROCESS = subprocess.Popen(args, cwd=os.path.dirname(executable), stdin=subprocess.DEVNULL,
                    stdout=log_file, stderr=subprocess.STDOUT, creationflags=creationflags, close_fds=True)
            finally:
                log_file.close()
            return True, f"DarkTrace started Tor in the background. Bootstrap details are in tor_logs/tor.log. {detail}", True
        except OSError as exc:
            TOR_PROCESS = None
            return False, f"Could not start tor.exe: {str(exc)[:220]}", False

def stop_managed_tor():
    global TOR_PROCESS
    with TOR_PROCESS_LOCK:
        process = TOR_PROCESS
        if process is None: return False
        if process.poll() is None:
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        TOR_PROCESS = None
        return True

atexit.register(stop_managed_tor)

def probe_socks5(host, port, timeout=0.7):
    try:
        with socket.create_connection((host, port), timeout=timeout) as conn:
            conn.settimeout(timeout)
            conn.sendall(b"\x05\x01\x00")
            reply = b""
            while len(reply) < 2:
                chunk = conn.recv(2 - len(reply))
                if not chunk: break
                reply += chunk
    except OSError:
        return False, "The SOCKS listener did not accept a connection."
    if reply == b"\x05\x00": return True, "SOCKS5 listener is ready."
    if reply == b"\x05\xff": return False, "The SOCKS5 listener requires authentication, which is not configured."
    return False, "A service answered on this port, but it did not complete a SOCKS5 handshake."

def tor_proxy_status():
    proxy_url = active_tor_proxy()
    try:
        proxy = urlparse(proxy_url)
        host, port = proxy.hostname, proxy.port
    except ValueError:
        return False, proxy_url, "DARKTRACE_TOR_PROXY is malformed. Use socks5h://127.0.0.1:9050 or socks5h://127.0.0.1:9150."
    if proxy.scheme not in ("socks5", "socks5h") or not host or not port:
        return False, proxy_url, "DARKTRACE_TOR_PROXY must be a SOCKS5 URL, such as socks5h://127.0.0.1:9050."
    ready, message = probe_socks5(host, port)
    if ready: return True, proxy_url, f"Tor SOCKS5 listener is ready at {host}:{port}."
    if not TOR_PROXY_OVERRIDE:
        return False, proxy_url, f"No SOCKS5 listener responded on ports 9050 or 9150. {message} Start Tor Browser or Tor, then retry."
    return False, proxy_url, f"Tor SOCKS5 check failed at {host}:{port}. {message} Start Tor or correct DARKTRACE_TOR_PROXY."

def friendly_fetch_error(exc, *, via_tor=False, url=""):
    target = f" for {url}" if url else ""
    retry_count = max(0, int(getattr(exc, "darktrace_retries", 0)))
    retry_note = f" Retried {retry_count} time(s) with no response." if retry_count else ""
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return f"Could not establish a connection{target}.{retry_note} The onion service may be offline, overloaded, or unreachable through the current Tor circuit. Retry later."
    if isinstance(exc, requests.exceptions.ReadTimeout):
        return f"The site accepted the connection but did not finish sending a response{target}.{retry_note} It may be overloaded; try again later."
    if isinstance(exc, requests.exceptions.Timeout):
        return f"The request exceeded its time limit{target}.{retry_note} The site may be offline or slow; retry later."
    if isinstance(exc, requests.exceptions.SSLError):
        return f"TLS certificate verification failed{target}. The crawler skipped this page for safety."
    if isinstance(exc, requests.exceptions.HTTPError):
        status = exc.response.status_code if exc.response is not None else "unknown"
        if status == 429:
            return f"The site rate-limited the request{target}. DarkTrace stopped immediately to respect the limit; wait before trying again."
        if status in (401, 403):
            return f"The site denied access with HTTP {status}{target}. DarkTrace will not bypass access controls."
        return f"The site returned HTTP {status}{target}. Check that the URL is correct and publicly accessible."
    if isinstance(exc, requests.exceptions.ConnectionError):
        if via_tor:
            ready, proxy_url, guidance = tor_proxy_status()
            if not ready:
                return f"Tor could not reach the onion service{target}.{retry_note} {guidance} Selected proxy: {proxy_url}"
            return (f"Tor's SOCKS5 proxy is listening at {urlparse(proxy_url).hostname}:{urlparse(proxy_url).port}, "
                    f"but it could not connect to the onion service{target}.{retry_note} Confirm Tor Browser is connected; "
                    "the onion site may be offline or the address may be invalid. Retry later or check the onion URL.")
        return f"Could not connect to the public directory{target}. Check your internet connection and the URL."
    if isinstance(exc, requests.exceptions.RequestException):
        return f"Network request failed{target}: {str(exc)[:180]}"
    return str(exc)[:240]

def friendly_saved_scan_error(error):
    if not error or not any(marker in error for marker in ("SOCKSHTTPConnectionPool", "SOCKSHTTPSConnectionPool", "SOCKSConnection(")):
        return error
    ready, proxy_url, detail = tor_proxy_status()
    if ready:
        guidance = f"Tor SOCKS5 is reachable through {proxy_url}, but the onion connection failed. The onion service may be offline or its address may be invalid. Confirm Tor is connected, then retry."
    else:
        guidance = detail
    return "Earlier crawl connection error: " + guidance

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def validate_url(url: str, allow_surface=False) -> str:
    url = url.strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise ValueError("Use a complete http:// or https:// URL without embedded credentials.")
    host = p.hostname.lower().rstrip(".")
    if host.endswith(".onion"):
        if allow_surface:
            return url
        return url
    if not allow_surface:
        raise ValueError("Crawl targets must be .onion URLs. Submit a public directory URL separately to extract onion links.")
    if host in ("localhost",) or host.endswith((".local", ".localhost", ".internal")):
        raise ValueError("Private or local network addresses are not allowed.")
    try:
        addr = ipaddress.ip_address(host)
        if not addr.is_global:
            raise ValueError("Private or non-public network addresses are not allowed.")
    except ValueError as exc:
        if "not allowed" in str(exc):
            raise
        # Hostnames are resolved and checked again before the request.
    return url

TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "msclkid", "yclid", "ref_src", "ref_url"}

def canonical_url(url: str) -> str:
    """Normalize equivalent URL spellings for queue and visited-set deduplication."""
    p = urlsplit(url.strip())
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        raise ValueError("Use a complete http:// or https:// URL.")
    host = p.hostname.lower().rstrip(".")
    try: port = p.port
    except ValueError as exc: raise ValueError("The URL contains an invalid port.") from exc
    if ":" in host: host = f"[{host}]"
    netloc = host
    if port and not ((p.scheme.lower() == "http" and port == 80) or (p.scheme.lower() == "https" and port == 443)):
        netloc += f":{port}"
    path = p.path or "/"
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_")]
    query.sort(key=lambda item: (item[0].lower(), item[1]))
    return urlunsplit((p.scheme.lower(), netloc, path, urlencode(query, doseq=True), ""))

def safe_resolve(host: str):
    if host.lower().endswith(".onion"):
        return
    for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
        addr = ipaddress.ip_address(item[4][0])
        if not addr.is_global:
            raise ValueError("The directory resolved to a private or non-public address.")

class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.title = ""
        self.in_title = False
        self.title_parts = []
        self.text_parts = []
        self.ignored = 0
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg", "template"):
            self.ignored += 1
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        if tag == "title": self.in_title = True
    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title": self.in_title = False
        if tag in ("script", "style", "noscript", "svg", "template") and self.ignored:
            self.ignored -= 1
    def handle_data(self, data):
        if self.ignored: return
        self.text_parts.append(data)
        if self.in_title: self.title_parts.append(data)

class CrawlChallenge(Exception):
    """A page presents an anti-bot or human-verification challenge."""

def is_human_verification_page(html, title="", visible_text=""):
    sample = f"{title} {visible_text} {html[:MAX_BODY]}".lower()
    normalized_title = re.sub(r"\s+", " ", title).strip().lower()
    if normalized_title in {"please wait", "just a moment", "attention required", "security check"}:
        return True
    strong_markers = (
        "g-recaptcha", "grecaptcha", "recaptcha/api", "h-captcha", "hcaptcha.com",
        "cf-chl-", "challenge-platform", "turnstile", "challenges.cloudflare.com",
    )
    if any(marker in sample for marker in strong_markers): return True
    human_prompts = (
        "verify you are human", "verify that you are human", "are you a robot",
        "confirm you are not a robot", "prove you are human", "human verification",
        "complete the captcha", "solve the captcha", "checking your browser",
        "performing security verification", "enable javascript and cookies to continue",
        "please wait while we verify", "please wait while your browser", "please wait while we check",
        "one more step", "checking if the site connection is secure",
    )
    return any(prompt in sample for prompt in human_prompts)

def get_session(use_tor=True):
    session = requests.Session()
    if use_tor:
        proxy = active_tor_proxy()
        session.proxies.update({"http": proxy, "https": proxy})
    else:
        # Public directory discovery does not need Tor. Disable inherited proxies
        # so its route is predictable and does not silently reuse a stale proxy.
        session.trust_env = False
    session.headers.update({"User-Agent": "DarkTrace-Research/1.0 (public threat-intelligence review)", "Accept": "text/html,application/xhtml+xml,text/plain;q=0.8"})
    return session

def _fetch_once(session, url, allow_surface=False, original_host=None):
    for _ in range(6):
        p = urlparse(url)
        if not p.hostname or not p.hostname.lower().endswith(".onion"):
            safe_resolve(p.hostname or "")
        response = session.get(url, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT), allow_redirects=False, stream=True)
        if response.is_redirect:
            location = response.headers.get("Location")
            response.close()
            if not location: break
            url = canonical_url(urljoin(url, location))
            validate_url(url, allow_surface=allow_surface)
            next_host = (urlparse(url).hostname or "").lower()
            if allow_surface and next_host != original_host:
                raise ValueError("Directory redirects to another hostname are blocked.")
            continue
        try:
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").lower()
            if not any(kind in content_type for kind in ("text/html", "application/xhtml+xml", "text/plain")):
                raise ValueError("Skipped non-text content.")
            body = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk: continue
                remaining = MAX_BODY + 1 - len(body)
                body.extend(chunk[:remaining])
                if len(body) > MAX_BODY: break
            if len(body) > MAX_BODY: del body[MAX_BODY:]
            return url, bytes(body).decode(response.encoding or "utf-8", errors="replace")
        finally:
            response.close()
    raise ValueError("Too many redirects.")

def fetch(session, url, allow_surface=False, original_host=None):
    url = canonical_url(url)
    last_error = None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            return _fetch_once(session, url, allow_surface=allow_surface, original_host=original_host)
        except requests.exceptions.RequestException as exc:
            last_error = exc
            status = exc.response.status_code if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None else None
            # Do not retry 429: honor the site's rate limit instead of adding load.
            transient_http = status is not None and 500 <= status <= 599
            retryable = (isinstance(exc, requests.exceptions.Timeout)
                         or (isinstance(exc, requests.exceptions.ConnectionError) and not isinstance(exc, requests.exceptions.SSLError))
                         or isinstance(exc, requests.exceptions.ChunkedEncodingError)
                         or transient_http)
            if not retryable or attempt + 1 >= FETCH_ATTEMPTS:
                try: exc.darktrace_retries = attempt
                except Exception: pass
                raise
            time.sleep(RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)])
    raise last_error

def classify(text, custom_rules=()):
    findings = []
    normalized = re.sub(r"\s+", " ", text).lower()
    all_rules = {category: list(terms) for category, terms in CATEGORIES.items()}
    for rule in custom_rules: all_rules.setdefault(rule["category"], []).append(rule["term"])
    for category, terms in all_rules.items():
        hits = [term for term in terms if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", normalized)]
        if hits:
            confidence = "High" if len(hits) >= 3 else "Medium" if len(hits) == 2 else "Low"
            snippets = []
            for term in hits[:5]:
                pos = normalized.find(term)
                snippets.append({"term": term, "context": normalized[max(0, pos - 90):min(len(normalized), pos + len(term) + 130)][:220]})
            findings.append((category, confidence, snippets))
    return findings

def run_scan(scan_id, seeds):
    seen = set()
    queue = list(dict.fromkeys(canonical_url(seed) for seed in seeds))
    pages_seen = 0
    session = get_session(use_tor=True)
    try:
        with db() as con: custom_rules = [dict(r) for r in con.execute("SELECT id,category,term FROM detection_rules")]
        while queue and pages_seen < MAX_PAGES:
            with SCAN_EVENTS_LOCK:
                stop_requested = SCAN_EVENTS.get(scan_id, threading.Event()).is_set()
            if stop_requested: break
            url = canonical_url(queue.pop(0))
            if url in seen: continue
            seen.add(url)
            try:
                final_url, html = fetch(session, url)
                parser = LinkParser(); parser.feed(html)
                title = " ".join(parser.title_parts).strip()[:300]
                text = re.sub(r"\s+", " ", " ".join(parser.text_parts)).strip()
                if is_human_verification_page(html, title, text):
                    raise CrawlChallenge(f"Human-verification or anti-bot challenge detected at {final_url}. DarkTrace skipped this page and will not solve or bypass the challenge.")
                pages_seen += 1
                with db() as con:
                    con.execute("INSERT INTO pages(scan_id,url,title,fetched_at,status,content) VALUES(?,?,?,?,?,?)", (scan_id, final_url, title, now(), "collected", text))
                    con.execute("UPDATE scans SET pages_seen=?, queued_count=? WHERE id=?", (pages_seen, len(queue), scan_id))
                origin = urlparse(final_url)
                for href in parser.links:
                    target = urljoin(final_url, href).split("#", 1)[0]
                    try:
                        validate_url(target)
                        target = canonical_url(target)
                    except ValueError: continue
                    p = urlparse(target)
                    if p.hostname == origin.hostname and target not in seen and target not in queue:
                        queue.append(target)
                with db() as con: con.execute("UPDATE scans SET queued_count=? WHERE id=?", (len(queue), scan_id))
                time.sleep(0.4)
            except CrawlChallenge as exc:
                challenge_note = str(exc)[:500]
                with db() as con:
                    con.execute("INSERT INTO pages(scan_id,url,title,fetched_at,status,note) VALUES(?,?,?,?,?,?)", (scan_id, final_url, title, now(), "challenge", challenge_note))
                    con.execute("UPDATE scans SET error=COALESCE(error,'') || ?, error_count=error_count+1, pages_seen=?, queued_count=? WHERE id=?", (f"\n{challenge_note}", pages_seen, len(queue), scan_id))
            except Exception as exc:
                # Keep the failure reason bounded and visible for analyst review.
                error_text = friendly_fetch_error(exc, via_tor=True, url=url)
                with db() as con:
                    con.execute("UPDATE scans SET error=COALESCE(error,'') || ?, error_count=error_count+1, pages_seen=?, queued_count=? WHERE id=?", (f"\n{error_text}", pages_seen, len(queue), scan_id))
        with db() as con:
            analysis_total = con.execute("SELECT COUNT(*) FROM pages WHERE scan_id=? AND status='collected'", (scan_id,)).fetchone()[0]
            con.execute("UPDATE scans SET stage='analyzing',analysis_done=0,analysis_total=?,queued_count=0 WHERE id=?", (analysis_total, scan_id))
            collected_pages = con.execute("SELECT id,url,title,content FROM pages WHERE scan_id=? AND status='collected' ORDER BY id", (scan_id,)).fetchall()
        for page in collected_pages:
            for category, confidence, evidence in classify(page["content"], custom_rules):
                with db() as con:
                    con.execute("INSERT INTO findings(scan_id,url,title,category,confidence,evidence,captured_at) VALUES(?,?,?,?,?,?,?)",
                                (scan_id, page["url"], page["title"], category, confidence, json.dumps(evidence), now()))
            with db() as con:
                con.execute("UPDATE scans SET analysis_done=analysis_done+1 WHERE id=?", (scan_id,))
        with SCAN_EVENTS_LOCK:
            cancelled = SCAN_EVENTS.get(scan_id, threading.Event()).is_set()
        with db() as con:
            current = con.execute("SELECT error_count FROM scans WHERE id=?", (scan_id,)).fetchone()
            final_status = "cancelled" if cancelled else "partial" if current and current["error_count"] else "complete"
            con.execute("UPDATE scans SET status=?, stage='complete', pages_seen=?, queued_count=? WHERE id=?", (final_status, pages_seen, len(queue), scan_id))
    except Exception as exc:
        with db() as con: con.execute("UPDATE scans SET status='failed',stage='failed', pages_seen=?, error=COALESCE(error,'') || ?, error_count=error_count+1 WHERE id=?", (pages_seen, f"\nAnalysis or crawl failure: {str(exc)[:500]}", scan_id))
    finally:
        session.close()
        with SCAN_EVENTS_LOCK: SCAN_EVENTS.pop(scan_id, None)

def start_scan(seeds, label):
    with SCAN_START_LOCK:
        with db() as con:
            active = con.execute("SELECT COUNT(*) FROM scans WHERE status IN ('running','cancelling')").fetchone()[0]
            if active >= MAX_ACTIVE_SCANS: raise ValueError(f"There are already {MAX_ACTIVE_SCANS} active scans. Wait for one to finish or cancel it.")
            cur = con.execute("INSERT INTO scans(created_at,status,submitted,queued_count) VALUES(?,?,?,?)", (now(), "running", label, len(seeds)))
            scan_id = cur.lastrowid
        event = threading.Event()
        with SCAN_EVENTS_LOCK: SCAN_EVENTS[scan_id] = event
        threading.Thread(target=run_scan, args=(scan_id, seeds), daemon=True).start()
    return scan_id

@app.get("/")
def index(): return render_template("index.html", user=g.user, csrf_token=session["csrf_token"])

@app.get("/favicon.ico")
def favicon(): return send_from_directory(os.path.join(APP_DIR, "static"), "favicon.svg", mimetype="image/svg+xml")

@app.route("/setup", methods=["GET", "POST"])
def setup():
    if user_count(): return redirect(url_for("login"))
    error = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username): error = "Use 3–32 letters, numbers, dots, dashes, or underscores for the username."
        elif not password_ok(password): error = "Choose a password with at least 12 characters."
        elif password != confirm: error = "The passwords do not match."
        else:
            try:
                with db() as con:
                    con.execute("BEGIN IMMEDIATE")
                    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0]: return redirect(url_for("login"))
                    con.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)", (username, generate_password_hash(password), "admin", now()))
                return redirect(url_for("login", created="1"))
            except sqlite3.IntegrityError: error = "That username is already in use."
    return render_template("setup.html", error=error, csrf_token=session["csrf_token"])

@app.route("/login", methods=["GET", "POST"])
def login():
    if user_count() == 0: return redirect(url_for("setup"))
    if g.get("user"):
        return redirect(url_for("change_password" if g.user["must_change"] else "index"))
    error = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        identity = (username.lower()[:80] + "|" + (request.remote_addr or "unknown")[:80])[:180]
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(timespec="seconds")
        with db() as con:
            con.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (cutoff,))
            failed = con.execute("SELECT COUNT(*) FROM login_attempts WHERE identity=? AND attempted_at>=?", (identity, cutoff)).fetchone()[0]
            account = con.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE AND active=1", (username,)).fetchone()
        if failed >= 8:
            error = "Too many unsuccessful attempts. Wait 15 minutes, then try again."
        elif not account or not check_password_hash(account["password_hash"], password):
            with db() as con: con.execute("INSERT INTO login_attempts(identity,attempted_at) VALUES(?,?)", (identity, now()))
            error = "Username or password is incorrect."
        else:
            with db() as con: con.execute("DELETE FROM login_attempts WHERE identity=?", (identity,))
            session.clear()
            session.permanent = True
            session["user_id"] = account["id"]
            session["csrf_token"] = secrets.token_urlsafe(32)
            next_path = request.args.get("next", "")
            if not next_path.startswith("/") or next_path.startswith("//"): next_path = url_for("index")
            if account["must_change"]: next_path = url_for("change_password")
            return redirect(next_path)
    return render_template("login.html", error=error, csrf_token=session["csrf_token"], created=request.args.get("created") == "1")

@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/account/password", methods=["GET", "POST"])
def change_password():
    error = ""
    success = False
    if request.method == "POST":
        old_password = request.form.get("old_password", "")
        new_password = request.form.get("new_password", "")
        confirm = request.form.get("confirm", "")
        with db() as con: account = con.execute("SELECT password_hash FROM users WHERE id=?", (g.user["id"],)).fetchone()
        if not g.user["must_change"] and (not account or not check_password_hash(account["password_hash"], old_password)): error = "Current password is incorrect."
        elif not password_ok(new_password): error = "Choose a password with at least 12 characters."
        elif new_password != confirm: error = "The new passwords do not match."
        elif old_password and old_password == new_password: error = "Choose a new password different from the current one."
        else:
            with db() as con: con.execute("UPDATE users SET password_hash=?,must_change=0 WHERE id=?", (generate_password_hash(new_password), g.user["id"]))
            success = True
    return render_template("password.html", user=g.user, csrf_token=session["csrf_token"], error=error, success=success)

@app.get("/users")
@roles_required("admin")
def users_page(): return render_template("users.html", user=g.user, csrf_token=session["csrf_token"])

@app.get("/api/users")
@roles_required("admin")
def list_users():
    with db() as con: rows = [dict(r) for r in con.execute("SELECT id,username,role,active,must_change,created_at FROM users ORDER BY username")]
    return jsonify(users=rows)

@app.post("/api/users")
@roles_required("admin")
def create_user():
    data = request.get_json(silent=True) or {}
    username, password, role = data.get("username", ""), data.get("password", ""), data.get("role", "analyst")
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username.strip()): return jsonify(error="Use 3–32 letters, numbers, dots, dashes, or underscores for the username."), 400
    if not password_ok(password): return jsonify(error="Initial password must contain at least 12 characters."), 400
    if role not in ("admin", "analyst", "viewer"): return jsonify(error="Choose admin, analyst, or viewer role."), 400
    try:
        with db() as con: cur = con.execute("INSERT INTO users(username,password_hash,role,must_change,created_at) VALUES(?,?,?,?,?)", (username.strip(), generate_password_hash(password), role, 1, now()))
    except sqlite3.IntegrityError: return jsonify(error="That username is already in use."), 409
    return jsonify(id=cur.lastrowid), 201

@app.patch("/api/users/<int:user_id>")
@roles_required("admin")
def update_user(user_id):
    data = request.get_json(silent=True) or {}
    role, active = data.get("role"), data.get("active")
    password = data.get("password", "")
    if role not in ("admin", "analyst", "viewer") or not isinstance(active, bool): return jsonify(error="Choose a valid role and active setting."), 400
    if password and not password_ok(password): return jsonify(error="A reset password must contain at least 12 characters."), 400
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        target = con.execute("SELECT id,role,active FROM users WHERE id=?", (user_id,)).fetchone()
        if not target: return jsonify(error="User not found."), 404
        if user_id == g.user["id"] and (not active or role != "admin"): return jsonify(error="You cannot deactivate or demote your own administrator account."), 400
        if target["role"] == "admin" and target["active"] and (role != "admin" or not active):
            others = con.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id<>?", (user_id,)).fetchone()[0]
            if not others: return jsonify(error="At least one active administrator must remain."), 400
        if password:
            con.execute("UPDATE users SET role=?,active=?,password_hash=?,must_change=1 WHERE id=?", (role, int(active), generate_password_hash(password), user_id))
        else:
            con.execute("UPDATE users SET role=?,active=? WHERE id=?", (role, int(active), user_id))
    return jsonify(ok=True)

@app.get("/api/health")
@roles_required("admin", "analyst", "viewer")
def health():
    reachable, proxy_url, detail = tor_proxy_status()
    try:
        proxy = urlparse(proxy_url)
        proxy_host, proxy_port = proxy.hostname or "invalid", proxy.port
    except ValueError:
        proxy_host, proxy_port = "invalid", None
    return jsonify(ok=reachable, proxy_host=proxy_host, proxy_port=proxy_port, detail=detail, max_pages=MAX_PAGES, max_active_scans=MAX_ACTIVE_SCANS)

@app.get("/api/tor/config")
@roles_required("admin")
def tor_config():
    ready, proxy_url, detail = tor_proxy_status()
    try:
        proxy = urlparse(proxy_url)
        host, port = proxy.hostname or "127.0.0.1", proxy.port
    except ValueError:
        host, port = "127.0.0.1", None
    bootstrap, bootstrap_message = tor_bootstrap_status()
    return jsonify(host=host, port=port or 9050, source=tor_proxy_source(),
                   environment_override=bool(TOR_PROXY_OVERRIDE), socks_ready=ready, detail=detail,
                   managed_running=TOR_PROCESS is not None and TOR_PROCESS.poll() is None,
                   bootstrap=bootstrap, bootstrap_message=bootstrap_message)

@app.post("/api/tor/config")
@roles_required("admin")
def save_tor_config():
    data = request.get_json(silent=True) or {}
    if TOR_PROXY_OVERRIDE:
        return jsonify(error="Tor is configured by DARKTRACE_TOR_PROXY in the environment. Remove that override to configure it here."), 409
    mode = data.get("mode", "custom")
    if mode not in ("auto", "custom"): return jsonify(error="Choose auto-detect or manual configuration."), 400
    if mode == "auto":
        with db() as con: con.execute("DELETE FROM app_settings WHERE key='tor_proxy'")
        ready, _, detail = tor_proxy_status()
        return jsonify(ok=True, source="auto-detect", socks_ready=ready, detail=detail)
    host, port = data.get("host", "127.0.0.1"), data.get("port")
    if host not in ("127.0.0.1", "localhost", "::1"):
        return jsonify(error="For safety, DarkTrace accepts only a Tor SOCKS listener on this computer."), 400
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return jsonify(error="Enter a valid SOCKS port from 1 to 65535."), 400
    proxy_host = f"[{host}]" if ":" in host else host
    proxy_url = f"socks5h://{proxy_host}:{port}"
    with db() as con: con.execute("INSERT INTO app_settings(key,value) VALUES('tor_proxy',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (proxy_url,))
    ready, _, detail = tor_proxy_status()
    return jsonify(ok=True, source="dashboard", socks_ready=ready, detail=detail)

@app.post("/api/tor/test")
@roles_required("admin")
def test_tor_network():
    ready, proxy_url, detail = tor_proxy_status()
    if not ready: return jsonify(connected=False, detail=detail, stage="socks")
    proxy = urlparse(proxy_url)
    session = requests.Session()
    session.trust_env = False
    session.proxies.update({"http": proxy_url, "https": proxy_url})
    try:
        response = session.get("https://check.torproject.org/api/ip", timeout=(75, 45))
        response.raise_for_status()
        result = response.json()
        connected = result.get("IsTor") is True
        message = "Tor network connection verified by the Tor Project check service." if connected else "The proxy reached the check service, but the request was not identified as coming from Tor. Confirm the configured SOCKS endpoint."
        return jsonify(connected=connected, detail=message, stage="network")
    except requests.exceptions.RequestException as exc:
        return jsonify(connected=False, detail="The local SOCKS5 listener is ready, but the Tor network check could not complete. Confirm Tor Browser or Tor is fully connected, then retry. " + friendly_fetch_error(exc, via_tor=True), stage="network")
    except (ValueError, TypeError):
        return jsonify(connected=False, detail="The Tor check service returned an unexpected response. Retry in a moment.", stage="network")
    finally:
        session.close()

@app.post("/api/tor/start")
@roles_required("admin")
def start_tor_route():
    ok, detail, managed = start_managed_tor()
    ready, _, check_detail = tor_proxy_status()
    return jsonify(ok=ok, managed=managed, socks_ready=ready, detail=detail if ok else detail + " " + check_detail), (200 if ok else 503)

@app.post("/api/tor/stop")
@roles_required("admin")
def stop_tor_route():
    stopped = stop_managed_tor()
    ready, _, detail = tor_proxy_status()
    return jsonify(ok=True, stopped=stopped, socks_ready=ready,
                   detail="DarkTrace stopped its managed Tor process." if stopped else "DarkTrace has no managed Tor process to stop. Any separately running Tor service was left untouched.")

@app.get("/api/rules")
@roles_required("admin", "analyst", "viewer")
def list_rules():
    with db() as con: rules = [dict(r) for r in con.execute("SELECT id,category,term,created_at FROM detection_rules ORDER BY category,term")]
    return jsonify(built_in=CATEGORIES, custom=rules)

@app.post("/api/rules")
@roles_required("admin")
def add_rule():
    data = request.get_json(silent=True) or {}
    category = data.get("category", "")
    term = data.get("term", "")
    if not isinstance(category, str) or not isinstance(term, str): return jsonify(error="Category and term must be text."), 400
    category, term = category.strip(), re.sub(r"\s+", " ", term.strip())
    if not category or len(category) > 60: return jsonify(error="Category must contain 1 to 60 characters."), 400
    if not term or len(term) > 80 or len(term.split()) > 8: return jsonify(error="Term must contain 1 to 80 characters and at most 8 words."), 400
    if not re.search(r"[a-zA-Z0-9]", term): return jsonify(error="Term must include a letter or number."), 400
    try:
        with db() as con: cur = con.execute("INSERT INTO detection_rules(category,term,created_at) VALUES(?,?,?)", (category, term, now()))
    except sqlite3.IntegrityError: return jsonify(error="That term is already configured."), 409
    return jsonify(id=cur.lastrowid, category=category, term=term), 201

@app.delete("/api/rules/<int:rule_id>")
@roles_required("admin")
def delete_rule(rule_id):
    with db() as con: cur = con.execute("DELETE FROM detection_rules WHERE id=?", (rule_id,))
    if not cur.rowcount: return jsonify(error="Custom rule not found."), 404
    return jsonify(ok=True)

@app.post("/api/scans")
@roles_required("admin", "analyst")
def create_scan():
    data = request.get_json(silent=True) or {}
    raw = data.get("urls", "")
    if not isinstance(raw, str): return jsonify(error="URLs must be submitted as text, one per line."), 400
    urls = [line.strip() for line in raw.splitlines() if line.strip()]
    if not urls: return jsonify(error="Paste one or more URLs first."), 400
    if len(urls) > 30: return jsonify(error="Submit up to 30 URLs per scan."), 400
    seeds = []
    try:
        for url in urls:
            validated = validate_url(url, allow_surface=True)
            p = urlparse(validated)
            if p.hostname.lower().endswith(".onion"):
                seeds.append(validated)
            else:
                safe_resolve(p.hostname)
                # Directory pages are fetched once to discover onion links.
                directory_session = get_session(use_tor=False)
                try:
                    page_url, html = fetch(directory_session, validated, allow_surface=True, original_host=p.hostname.lower())
                finally:
                    directory_session.close()
                if is_human_verification_page(html):
                    return jsonify(error="The public directory returned a human-verification or anti-bot challenge. DarkTrace will not bypass it; paste onion URLs directly or use a directory that permits automated access."), 403
                parser = LinkParser(); parser.feed(html)
                for href in parser.links:
                    target = urljoin(page_url, href).split("#", 1)[0]
                    if urlparse(target).hostname and urlparse(target).hostname.lower().endswith(".onion"):
                        seeds.append(target)
        seeds = list(dict.fromkeys(canonical_url(seed) for seed in seeds))[:30]
        if not seeds: return jsonify(error="No onion links were found. Check the directory URL or paste onion URLs directly."), 400
    except Exception as exc:
        message = friendly_fetch_error(exc, via_tor=False, url=url) if isinstance(exc, requests.exceptions.RequestException) else str(exc)[:240]
        return jsonify(error=f"Could not process submitted URL: {message}"), 400
    ready, proxy_url, tor_message = tor_proxy_status()
    if not ready:
        return jsonify(error=f"Onion links were found, but crawling cannot start. {tor_message} Selected proxy: {proxy_url}"), 503
    try: scan_id = start_scan(seeds, "\n".join(urls))
    except ValueError as exc: return jsonify(error=str(exc)), 429
    return jsonify(id=scan_id, accepted=len(seeds)), 202

@app.get("/api/scans")
@roles_required("admin", "analyst", "viewer")
def list_scans():
    with db() as con:
        scans = [dict(r) for r in con.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 50")]
        findings = [dict(r) for r in con.execute("SELECT f.*,s.created_at AS scan_created FROM findings f JOIN scans s ON s.id=f.scan_id ORDER BY f.id DESC LIMIT 250")]
        counts = {r["category"]: r["n"] for r in con.execute("SELECT category,COUNT(*) AS n FROM findings GROUP BY category")}
        summary = dict(con.execute("SELECT COUNT(*) AS finding_total, SUM(CASE WHEN confidence='High' THEN 1 ELSE 0 END) AS multi_indicator, SUM(CASE WHEN status='Needs review' THEN 1 ELSE 0 END) AS needs_review FROM findings").fetchone())
        summary["pages_total"] = con.execute("SELECT COALESCE(SUM(pages_seen),0) FROM scans").fetchone()[0]
        summary["active_scans"] = con.execute("SELECT COUNT(*) FROM scans WHERE status IN ('running','cancelling')").fetchone()[0]
        all_categories = [r[0] for r in con.execute("SELECT DISTINCT category FROM findings ORDER BY category")]
    for scan in scans: scan["error"] = friendly_saved_scan_error(scan["error"])
    for f in findings: f["evidence"] = json.loads(f["evidence"])
    return jsonify(scans=scans, findings=findings, counts=counts, categories=all_categories, summary=summary, max_pages=MAX_PAGES, max_active_scans=MAX_ACTIVE_SCANS)

@app.get("/api/scans/<int:scan_id>")
@roles_required("admin", "analyst", "viewer")
def scan_detail(scan_id):
    with db() as con:
        scan = con.execute("SELECT * FROM scans WHERE id=?", (scan_id,)).fetchone()
        if not scan: return jsonify(error="Scan not found."), 404
        pages = [dict(r) for r in con.execute("SELECT id,scan_id,url,title,fetched_at,status,note FROM pages WHERE scan_id=? ORDER BY id", (scan_id,))]
        findings = [dict(r) for r in con.execute("SELECT * FROM findings WHERE scan_id=? ORDER BY id", (scan_id,))]
    for f in findings: f["evidence"] = json.loads(f["evidence"])
    scan_data = dict(scan)
    scan_data["error"] = friendly_saved_scan_error(scan_data["error"])
    return jsonify(scan=scan_data, pages=pages, findings=findings)

@app.post("/api/scans/<int:scan_id>/cancel")
@roles_required("admin", "analyst")
def cancel_scan(scan_id):
    with db() as con:
        scan = con.execute("SELECT status FROM scans WHERE id=?", (scan_id,)).fetchone()
        if not scan: return jsonify(error="Scan not found."), 404
        if scan["status"] != "running": return jsonify(error=f"This scan is {scan['status']} and cannot be cancelled."), 409
        con.execute("UPDATE scans SET status='cancelling' WHERE id=?", (scan_id,))
    with SCAN_EVENTS_LOCK:
        event = SCAN_EVENTS.get(scan_id)
        if event: event.set()
    return jsonify(ok=True, status="cancelling")

@app.patch("/api/findings/<int:finding_id>")
@roles_required("admin", "analyst")
def update_finding(finding_id):
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    note = data.get("analyst_note", "")
    allowed = {"Needs review", "Reviewed", "Escalated", "False positive"}
    if status not in allowed: return jsonify(error="Choose a valid review status."), 400
    if not isinstance(note, str) or len(note) > 2000: return jsonify(error="Analyst notes must be 2,000 characters or fewer."), 400
    with db() as con:
        cur = con.execute("UPDATE findings SET status=?, analyst_note=? WHERE id=?", (status, note.strip(), finding_id))
        if not cur.rowcount: return jsonify(error="Finding not found."), 404
    return jsonify(ok=True)

@app.get("/api/export.csv")
@roles_required("admin", "analyst", "viewer")
def export_csv():
    with db() as con:
        rows = con.execute("SELECT f.id,f.scan_id,f.captured_at,f.category,f.confidence,f.status,f.title,f.url,f.evidence,f.analyst_note FROM findings f ORDER BY f.id DESC").fetchall()
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["finding_id", "scan_id", "captured_at_utc", "category", "heuristic_confidence", "review_status", "page_title", "source_url", "evidence_context_json", "analyst_note"])
    for row in rows: writer.writerow([*row[:8], row[8], row[9]])
    from flask import Response
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=darktrace-findings.csv"})

if __name__ == "__main__":
    ready, _, _ = tor_proxy_status()
    if not ready and find_tor_executable():
        started, message, _ = start_managed_tor()
        print(f"DarkTrace Tor startup: {message}")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
