"""DarkTrace development API — now backed by real databases.

This is the API the frontend runs against in development
(``uvicorn dev_server:app --reload --port 8000``). It used to keep
accounts, sessions, sources and jobs in memory and alerts in Redis,
so everything except alerts vanished on every restart. Since the
database integration it stores:

  PostgreSQL (``backend/db_utils.py`` + ``database/SQL/schema.sql``) —
  users, sources, crawl jobs, cases, and hashed revoked-token markers.
  MongoDB (``backend/app/services/mongo_store.py``,
  collections in ``database/noSQL/``) — alerts, threats, and crawler records.

Redis is no longer used by this backend at all.
Crawl requests are persisted in PostgreSQL and consumed by a lifespan worker;
queued work survives an API restart. Workers renew a database lease while a job
runs; expired leases become failed jobs that can be explicitly retried.

Setup (see ``database/SQL/README.md`` and ``backend/.env.example``)::

    # Create/provision PostgreSQL and MongoDB separately; set their URLs in the backend environment.
    Copy-Item .env.example .env
    uvicorn dev_server:app --reload --port 8000

From the repository root, optionally load Mongo seed data with
``python -m database.noSQL.seed`` (set ``MONGO_URL`` / ``MONGO_DB`` in that
process environment when they differ from the local defaults).

Frontend and crawler endpoints include:
  POST /api/v1/auth/register  POST /api/v1/auth/token
  POST /api/v1/auth/refresh   POST /api/v1/auth/logout
  GET  /api/v1/auth/me
  GET  /api/v1/alerts         POST /api/v1/alerts
  GET  /api/v1/threats        GET  /api/v1/threats/{threat_id}
  PATCH /api/v1/threats/{threat_id}
  GET  /api/v1/dashboard/summary
  GET  /api/v1/sources        POST /api/v1/sources
  GET  /api/v1/crawl-jobs     POST /api/v1/crawl-jobs (durably queues an M2 crawler job)
  POST /api/v1/ingest         GET  /api/v1/crawler/records

Auth is JWT (``backend/app/core/security.py``: scrypt passwords, 15-minute
access tokens, 7-day refresh tokens). Revocation markers are SHA-256 hashes
stored in the existing SQL ``refresh_tokens`` table, so raw JTIs are not
stored and revoked tokens remain rejected after a restart.

``backend/main.py`` is a compatibility import for this development API. The
earlier incomplete prototype is retained as ``backend/main_prototype.py``.
Case/evidence foundations exist, but ES / Neo4j / SIEM / blockchain integrations
are not deployed here.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
from typing import Literal
import uuid
from urllib.parse import parse_qs, urlsplit

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

load_dotenv()

import db_utils as db  # noqa: E402
from app.api.v1.auth import _issue as _issue_tokens  # noqa: E402  (same JWT stack)
from app.core.security import (  # noqa: E402
    ACCESS,
    REFRESH,
    TokenError,
    decode_token,
    hash_password,
    revoke_token as revoke_token_in_memory,
    verify_password,
)
from app.schemas.auth import RefreshRequest, RegisterRequest  # noqa: E402
from app.services import mongo_store  # noqa: E402
from app.services import user_store, evidence_store  # noqa: E402

logger = logging.getLogger(__name__)
_CRAWL_WORKER_ID = uuid.uuid4().hex
_CRAWLER_PAUSED = False

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail fast, like app/main_jwt_demo.py: a dev server that silently
    # runs without its databases is worse than one that refuses to start.
    worker = None
    stop_worker = asyncio.Event()
    await db.init_pool()
    try:
        await db.init_schema()
        await mongo_store.init_mongo_store()
        interrupted = await db.fail_interrupted_jobs()
        if interrupted:
            logger.warning("Marked %s interrupted crawler job(s) as retryable failures", interrupted)
        worker = asyncio.create_task(
            _crawl_worker_loop(_CRAWL_WORKER_ID, stop_worker), name="durable-crawl-worker"
        )
        yield
    finally:
        if worker is not None:
            stop_worker.set()
            await worker
        try:
            await mongo_store.close_mongo_store()
        finally:
            await db.close_pool()


try:
    _cors_origins = json.loads(os.getenv("CORS_ORIGINS", '["http://localhost:5173"]'))
except json.JSONDecodeError as exc:
    raise RuntimeError("CORS_ORIGINS must be a JSON array of origins") from exc
if not isinstance(_cors_origins, list) or not all(isinstance(origin, str) for origin in _cors_origins):
    raise RuntimeError("CORS_ORIGINS must be a JSON array of origins")


app = FastAPI(title="DarkTrace development API", version="0.2.0-dev", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def protect_cookie_authenticated_mutations(request: Request, call_next):
    """Require a double-submit CSRF token when browser auth cookies are present."""
    unsafe = request.method in {"POST", "PUT", "PATCH", "DELETE"}
    has_auth_cookie = bool(request.cookies.get("dt_access") or request.cookies.get("dt_refresh"))
    if unsafe and has_auth_cookie:
        cookie = request.cookies.get("dt_csrf", "")
        header = request.headers.get("x-csrf-token", "")
        if not cookie or not header or not hmac.compare_digest(cookie, header):
            return JSONResponse(status_code=403, content={"detail": "CSRF token missing or invalid"})
    return await call_next(request)


def _cookie_options() -> tuple[bool, str]:
    secure = os.getenv("COOKIE_SECURE", "true" if os.getenv("APP_ENV") == "production" else "false").lower() in {"1", "true", "yes"}
    same_site = os.getenv("COOKIE_SAMESITE", "lax").lower()
    if same_site not in {"lax", "strict", "none"}:
        raise RuntimeError("COOKIE_SAMESITE must be lax, strict, or none")
    if same_site == "none" and not secure:
        raise RuntimeError("COOKIE_SECURE=true is required when COOKIE_SAMESITE=none")
    return secure, same_site


def _set_session_cookies(response: Response, tokens: dict) -> str:
    secure, same_site = _cookie_options()
    access_minutes = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "15"))
    refresh_days = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))
    response.set_cookie("dt_access", tokens["access_token"], max_age=access_minutes * 60,
                        httponly=True, secure=secure, samesite=same_site, path="/api/v1")
    response.set_cookie("dt_refresh", tokens["refresh_token"], max_age=refresh_days * 86400,
                        httponly=True, secure=secure, samesite=same_site, path="/api/v1")
    csrf_token = secrets.token_urlsafe(32)
    response.set_cookie("dt_csrf", csrf_token, max_age=refresh_days * 86400,
                        httponly=False, secure=secure, samesite=same_site, path="/")
    return csrf_token


def _clear_session_cookies(response: Response) -> None:
    secure, same_site = _cookie_options()
    for name, path in (("dt_access", "/api/v1"), ("dt_refresh", "/api/v1"), ("dt_csrf", "/")):
        response.delete_cookie(name, path=path, secure=secure, httponly=name != "dt_csrf", samesite=same_site)


# --------------------------------------------------------------------- auth


def _user_out(user: dict) -> dict:
    return {
        "usr_id": user["usr_id"],
        "username": user["username"],
        "email": user["email"],
        "role": user.get("role", "analyst"),
        "mfa_enabled": user.get("mfa_enabled", False),
        "status": user.get("status", "active"),
        "created_at": user["created_at"],
        "last_login_at": user.get("last_login_at"),
    }


def _require_roles(user: dict, *roles: str) -> None:
    if user.get("role") not in roles:
        raise HTTPException(status_code=403, detail="Insufficient role")


def _request_ip(request: Request) -> str | None:
    host = request.client.host if request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def _validate_crawl_target(url: str | None) -> None:
    """Reject local and private targets before a URL can become a crawl source."""
    parsed = urlsplit(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=422, detail="Source must have an absolute HTTP(S) URL")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise HTTPException(status_code=422, detail="Local network crawl targets are not allowed")
    try:
        addresses = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addresses = {
                ipaddress.ip_address(item[4][0])
                for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
            }
        except socket.gaierror:
            # Unresolvable domains are rejected by the crawler when fetched. This
            # keeps registration independent of transient DNS outages.
            return
    if not addresses or any(not address.is_global for address in addresses):
        raise HTTPException(status_code=422, detail="Private or non-public crawl targets are not allowed")


async def _revoke_in_db(payload: dict, token_type: str) -> None:
    """Revoke one JWT durably (Postgres) and in-process (security.py)."""
    jti = payload.get("jti")
    username = payload.get("sub")
    exp = payload.get("exp")
    if not jti or not username or not exp:
        return
    user = await user_store.get_user(username)
    if not user:
        return
    expires_at = datetime.fromtimestamp(exp, tz=timezone.utc)
    await db.revoke_token(jti, user["usr_id"], token_type, expires_at)
    revoke_token_in_memory(jti)


async def _current_user(request: Request, authorization: str = Header(default="")) -> dict:
    access_token = authorization[len("Bearer "):] if authorization.startswith("Bearer ") else request.cookies.get("dt_access", "")
    if not access_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    try:
        payload = decode_token(access_token, ACCESS)
    except TokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    # Durable revocation check — decode_token only knows the in-memory set.
    if await db.is_token_revoked(payload["jti"], ACCESS):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    user = await user_store.get_user(payload["sub"])
    if not user or user["status"] != "active":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    return user


@app.get("/health", tags=["System"])
async def health() -> dict:
    pg = await db.health_check()
    mg = await mongo_store.mongo_health_check()
    return {
        "status": "ok" if pg["ok"] and mg["ok"] else "degraded",
        "service": "darktrace-development-api",
        "storage": {"postgres": pg, "mongodb": mg},
    }


@app.get("/api/v1/crawler/status", tags=["Crawler Ingestion"])
async def crawler_runtime_status(_: dict = Depends(_current_user)) -> dict:
    """Expose safe Tor configuration state without disclosing the proxy URL."""
    proxy = os.getenv("CRAWLER_TOR_SOCKS_PROXY") or os.getenv("TOR_SOCKS_PROXY", "")
    try:
        parsed = urlsplit(proxy)
        configured = parsed.scheme.lower() == "socks5h" and bool(parsed.hostname and parsed.port)
    except ValueError:
        configured = False
    return {
        "tor_proxy_configured": configured,
        "onion_supported": configured,
        "proxy_scheme": "SOCKS5H" if configured else None,
        "status": "configured" if configured else "missing",
        "crawler_paused": _CRAWLER_PAUSED,
    }


class CrawlerControlPayload(BaseModel):
    action: Literal["pause", "resume"]


@app.post("/api/v1/crawler/control", tags=["Crawler Ingestion"])
async def crawler_control(payload: CrawlerControlPayload, request: Request,
                          user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor")
    global _CRAWLER_PAUSED
    _CRAWLER_PAUSED = payload.action == "pause"
    await _audit_request(request, user, f"crawler.{payload.action}", "crawler", "worker",
                         {"active_jobs_finish": True})
    return {
        "crawler_paused": _CRAWLER_PAUSED,
        "message": "New jobs are paused; any active crawl will finish its current run." if _CRAWLER_PAUSED
        else "Crawler queue resumed.",
    }


@app.post("/api/v1/auth/register", status_code=status.HTTP_201_CREATED, tags=["Auth"])
async def register(payload: RegisterRequest) -> dict:
    raise HTTPException(status_code=403, detail="Self-service registration is disabled; request an account from an administrator")


class AdminUserPayload(RegisterRequest):
    role: Literal["analyst", "investigator", "supervisor", "auditor", "readonly"] = "analyst"


@app.post("/api/v1/admin/users", status_code=status.HTTP_201_CREATED, tags=["Administration"])
async def provision_user(payload: AdminUserPayload, request: Request,
                         admin: dict = Depends(_current_user)) -> dict:
    _require_roles(admin, "sysadmin")
    try:
        user = await user_store.create_user(
            payload.username, payload.email, hash_password(payload.password), payload.role
        )
    except db.DuplicateError:
        raise HTTPException(status_code=409, detail="Username or email already exists")
    await db.append_audit_event(
        usr_id=admin["usr_id"], action="user.provision", entity_type="user",
        entity_id=user["usr_id"], details={"role": user["role"]},
        ip_address=_request_ip(request),
    )
    return _user_out(user)


class AdminUserUpdate(BaseModel):
    role: Literal["analyst", "investigator", "supervisor", "auditor", "readonly"] | None = None
    status: Literal["active", "disabled"] | None = None


@app.get("/api/v1/admin/users", tags=["Administration"])
async def list_managed_users(user: dict = Depends(_current_user)) -> list[dict]:
    _require_roles(user, "sysadmin")
    return await db.list_users()


@app.patch("/api/v1/admin/users/{usr_id}", tags=["Administration"])
async def update_managed_user(usr_id: str, payload: AdminUserUpdate, request: Request,
                              admin: dict = Depends(_current_user)) -> dict:
    _require_roles(admin, "sysadmin")
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=422, detail="At least one user field must be provided")
    if usr_id == admin["usr_id"] and updates.get("status") == "disabled":
        raise HTTPException(status_code=422, detail="A sysadmin cannot disable their own account")
    try:
        updated = await db.update_user(usr_id, **updates)
    except db.NotFoundError:
        raise HTTPException(status_code=404, detail="User not found")
    await _audit_request(request, admin, "user.update", "user", usr_id, updates)
    return updated


class AuthorizationPayload(BaseModel):
    auth_ref: str = Field(min_length=3, max_length=120)
    legal_basis: str = Field(min_length=3, max_length=2000)
    purpose: str = Field(min_length=3, max_length=1000)
    jurisdiction: str = Field(min_length=2, max_length=120)
    retention_days: int = Field(ge=1, le=36500)
    valid_from: datetime
    valid_until: datetime

    @field_validator("valid_from", "valid_until")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("authorization timestamps must include a timezone")
        return value


async def _audit_request(request: Request, user: dict, action: str,
                         entity_type: str, entity_id: str, details: dict | None = None) -> None:
    await db.append_audit_event(
        usr_id=user["usr_id"], action=action, entity_type=entity_type,
        entity_id=entity_id, details=details or {},
        ip_address=_request_ip(request),
    )


@app.post("/api/v1/authorizations", status_code=201, tags=["Governance"])
async def request_authorization(payload: AuthorizationPayload, request: Request,
                                user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor")
    try:
        record = await db.create_authorization(
            payload.auth_ref, payload.legal_basis, payload.purpose, payload.jurisdiction,
            user["usr_id"], payload.valid_from, payload.valid_until, payload.retention_days,
        )
    except db.DuplicateError:
        raise HTTPException(status_code=409, detail="Authorization reference already exists")
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await _audit_request(request, user, "authorization.request", "authorization", payload.auth_ref)
    return {**record, "approval_count": 0}


@app.get("/api/v1/authorizations/{auth_ref}", tags=["Governance"])
async def read_authorization(auth_ref: str, user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "auditor")
    record = await db.get_authorization(auth_ref)
    if not record:
        raise HTTPException(status_code=404, detail="Authorization not found")
    return record


@app.get("/api/v1/authorizations", tags=["Governance"])
async def list_authorization_records(status_filter: str | None = None,
                                     user: dict = Depends(_current_user)) -> list[dict]:
    _require_roles(user, "sysadmin", "supervisor", "auditor")
    try:
        return await db.list_authorizations(status=status_filter)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/v1/authorizations/{auth_ref}/approve", tags=["Governance"])
async def approve_authorization(auth_ref: str, request: Request,
                                user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor")
    try:
        record = await db.approve_authorization(auth_ref, user["usr_id"])
    except db.NotFoundError:
        raise HTTPException(status_code=404, detail="Authorization not found")
    except db.InvalidStateTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except db.DuplicateError:
        raise HTTPException(status_code=409, detail="This user has already approved the authorization")
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await _audit_request(request, user, "authorization.approve", "authorization", auth_ref,
                         {"approval_count": record["approval_count"], "status": record["status"]})
    return record


@app.post("/api/v1/authorizations/{auth_ref}/revoke", tags=["Governance"])
async def revoke_authorization(auth_ref: str, request: Request,
                               user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor")
    try:
        record = await db.revoke_authorization(auth_ref, user["usr_id"])
    except db.InvalidStateTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    await _audit_request(request, user, "authorization.revoke", "authorization", auth_ref)
    return record


@app.post("/api/v1/auth/token", tags=["Auth"])
async def login(request: Request, response: Response) -> dict:
    form = parse_qs((await request.body()).decode("utf-8"))
    username = form.get("username", [""])[0]
    password = form.get("password", [""])[0]
    user = await user_store.get_user(username)
    # Dummy hash keeps the timing the same whether the user exists or not.
    ok = verify_password(password, user["password_hash"] if user else "scrypt$AAAA$AAAA")
    if not user or not ok or user["status"] != "active":
        await db.append_audit_event(
            usr_id=user["usr_id"] if user else None, action="auth.login_failed",
            entity_type="user", entity_id=user["usr_id"] if user else None,
            details={"username": username, "reason": "invalid_credentials_or_disabled"},
            ip_address=_request_ip(request),
        )
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    await db.record_login(user["usr_id"])
    await db.append_audit_event(
        usr_id=user["usr_id"], action="auth.login", entity_type="user", entity_id=user["usr_id"],
        ip_address=_request_ip(request),
    )
    tokens = _issue_tokens(user["username"]).model_dump()
    csrf_token = _set_session_cookies(response, tokens)
    return {"token_type": "bearer", "csrf_token": csrf_token}


@app.post("/api/v1/auth/refresh", tags=["Auth"])
async def refresh(request: Request, response: Response, body: RefreshRequest | None = None) -> dict:
    refresh_token = body.refresh_token if body and body.refresh_token else request.cookies.get("dt_refresh", "")
    try:
        payload = decode_token(refresh_token, REFRESH)
    except TokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")
    if await db.is_token_revoked(payload["jti"], REFRESH):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")
    account = await user_store.get_user(payload["sub"])
    if not account or account["status"] != "active":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token")
    # Rotation: the old refresh token is single-use.
    await _revoke_in_db(payload, "refresh")
    tokens = _issue_tokens(payload["sub"]).model_dump()
    csrf_token = _set_session_cookies(response, tokens)
    return {"token_type": "bearer", "csrf_token": csrf_token}


@app.post(
    "/api/v1/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    tags=["Auth"],
)
async def logout(
    request: Request,
    response: Response,
    body: RefreshRequest | None = None,
    authorization: str = Header(default=""),
) -> Response:
    access_token = authorization[len("Bearer "):] if authorization.startswith("Bearer ") else request.cookies.get("dt_access", "")
    if authorization.startswith("Bearer "):
        try:
            await _revoke_in_db(decode_token(access_token, ACCESS), "access")
        except TokenError:
            pass
    try:
        refresh_token = body.refresh_token if body and body.refresh_token else request.cookies.get("dt_refresh", "")
        if refresh_token:
            await _revoke_in_db(decode_token(refresh_token, REFRESH), "refresh")
    except TokenError:
        pass
    if access_token and not authorization.startswith("Bearer "):
        try:
            await _revoke_in_db(decode_token(access_token, ACCESS), "access")
        except TokenError:
            pass
    _clear_session_cookies(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@app.get("/api/v1/auth/me", tags=["Auth"])
async def me(user: dict = Depends(_current_user)) -> dict:
    return _user_out(user)


# ------------------------------------------------------------------- alerts


class AlertPayload(BaseModel):
    title: str = Field(min_length=1)
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    ioc: str | None = None
    type: str | None = None
    source: str | None = None
    description: str | None = None


@app.get("/api/v1/alerts", tags=["Alerting"])
async def list_alerts(
    severity: str | None = None, _: dict = Depends(_current_user)
) -> list[dict]:
    if severity and severity not in ("critical", "high", "medium", "low"):
        raise HTTPException(status_code=422, detail="Invalid severity")
    return await mongo_store.list_alerts(severity=severity)


@app.post("/api/v1/alerts", status_code=status.HTTP_201_CREATED, tags=["Alerting"])
async def create_alert(payload: AlertPayload, request: Request,
                       user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    alert = await mongo_store.create_alert(
        title=payload.title,
        severity=payload.severity,
        ioc=payload.ioc,
        type=payload.type,
        source=payload.source,
        description=payload.description,
        created_by=user["usr_id"],
    )
    await _audit_request(request, user, "alert.create", "alert", alert["id"],
                         {"severity": payload.severity})
    return alert


class AlertStatusPayload(BaseModel):
    status: Literal["active", "acknowledged", "resolved", "false_positive"]


@app.patch("/api/v1/alerts/{alert_id}", tags=["Alerting"])
async def update_alert_status(
    alert_id: str,
    payload: AlertStatusPayload,
    request: Request,
    user: dict = Depends(_current_user),
) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    try:
        alert = await mongo_store.update_alert_status(alert_id, payload.status)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    await _audit_request(request, user, "alert.status_update", "alert", alert_id,
                         {"status": payload.status})
    return alert


# ------------------------------------------------------------------ threats


class ThreatPatch(BaseModel):
    status: Literal["active", "triaged", "contained", "closed", "false_positive"] | None = None
    case_id: str | None = None
    assigned_to: str | None = None


@app.get("/api/v1/threats", tags=["Threat Intelligence"])
async def list_threats(
    severity: str | None = None,
    category: str | None = None,
    status_filter: str | None = None,
    source_id: str | None = None,
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
    _: dict = Depends(_current_user),
) -> list[dict]:
    return await mongo_store.list_threats(
        severity=severity, category=category, status=status_filter,
        source_id=source_id, q=q, limit=limit, offset=offset,
    )


@app.get("/api/v1/threats/{threat_id}", tags=["Threat Intelligence"])
async def get_threat(threat_id: str, _: dict = Depends(_current_user)) -> dict:
    threat = await mongo_store.get_threat(threat_id)
    if not threat:
        raise HTTPException(status_code=404, detail="Threat not found")
    return threat


@app.patch("/api/v1/threats/{threat_id}", tags=["Threat Intelligence"])
async def patch_threat(
    threat_id: str, payload: ThreatPatch, request: Request, user: dict = Depends(_current_user)
) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    try:
        threat = await mongo_store.update_threat(
            threat_id, payload.model_dump(exclude_unset=True)
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not threat:
        raise HTTPException(status_code=404, detail="Threat not found")
    await _audit_request(request, user, "threat.update", "threat", threat_id,
                         payload.model_dump(exclude_unset=True))
    return threat


# ---------------------------------------------------------------- dashboard


@app.get("/api/v1/dashboard/summary", tags=["Dashboard"])
async def dashboard_summary(_: dict = Depends(_current_user)) -> dict:
    cases = await db.count_cases()
    return {
        "total_cases": cases["total"],
        "open_cases": cases["open"],
        "alerts_by_severity": await mongo_store.alerts_by_severity(),
        "total_threats": await mongo_store.count_threats(),
    }


class CasePayload(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=10000)
    priority: Literal["low", "medium", "high", "critical"] = "medium"


class CaseUpdatePayload(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=10000)
    status: Literal["open", "in_progress", "on_hold", "closed"] | None = None
    priority: Literal["low", "medium", "high", "critical"] | None = None


class InvestigationPayload(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    summary: str = Field(default="", max_length=10000)


MAX_EVIDENCE_BYTES = int(os.getenv("MAX_EVIDENCE_BYTES", str(50 * 1024 * 1024)))


@app.post("/api/v1/evidence/capture", status_code=201, tags=["Evidence"])
async def capture_crawler_evidence(
    file: UploadFile = File(...),
    source_id: str = Form(...),
    auth_ref: str = Form(...),
    crawl_run_id: str = Form(...),
    fetched_url: str = Form(...),
    crawler_build: str = Form(default="unknown"),
    tor_circuit_id: str = Form(default=""),
    api_key: str = Header(default="", alias="X-API-Key"),
) -> dict:
    if not hmac.compare_digest(api_key, _crawler_ingest_key()):
        raise HTTPException(status_code=401, detail="Invalid crawler API key")
    source = await db.get_source(source_id)
    if not source or source.get("status") != "active" or source.get("auth_ref") != auth_ref:
        raise HTTPException(status_code=403, detail="Evidence source is not registered and authorized")
    authorization = await db.get_authorization(auth_ref, current_only=True)
    if not authorization:
        raise HTTPException(status_code=403, detail="Source authorization is missing, expired, or revoked")
    body = await file.read(MAX_EVIDENCE_BYTES + 1)
    if not body:
        raise HTTPException(status_code=422, detail="Evidence payload cannot be empty")
    if len(body) > MAX_EVIDENCE_BYTES:
        raise HTTPException(status_code=413, detail="Evidence payload exceeds the configured size limit")
    digest = hashlib.sha256(body).hexdigest()
    mime_type = (file.content_type or "application/octet-stream")[:255]
    safe_name = (file.filename or "capture.bin").replace("\\", "/").split("/")[-1][:255] or "capture.bin"
    run_key = hashlib.sha256(crawl_run_id.encode("utf-8")).hexdigest()
    object_key = f"raw/{source_id}/{run_key}/{digest}"
    retain_until = datetime.now(timezone.utc) + timedelta(days=authorization["retention_days"])
    already_captured = await db.get_crawl_evidence(source_id, crawl_run_id, digest)
    if already_captured:
        return {"evidence_id": already_captured["evidence_id"], "sha256": digest,
                "retained_until": None, "stored": True, "duplicate": True}
    try:
        storage_uri = await run_in_threadpool(
            evidence_store.put_raw_evidence, object_key, body, mime_type, retain_until, digest
        )
    except Exception as exc:
        logger.exception("Evidence object-store write failed", extra={"source_id": source_id, "crawl_run_id": crawl_run_id})
        raise HTTPException(status_code=503, detail="Immutable evidence storage is unavailable") from exc
    try:
        async with db.transaction() as conn:
            evidence = await db.create_crawl_evidence(
                source_id=source_id, auth_ref=auth_ref, crawl_run_id=crawl_run_id,
                source_url=source.get("onion_addr") or fetched_url, fetched_url=fetched_url,
                crawler_build=crawler_build[:120], tor_circuit_id=tor_circuit_id[:120],
                file_name=safe_name, mime_type=mime_type,
                file_size_bytes=len(body), sha256=digest, storage_uri=storage_uri, conn=conn,
            )
            await db.append_custody_event(
                evidence["evidence_id"], "uploaded", None,
                "Captured from authorized crawler before extraction", conn=conn,
            )
            await db.append_audit_event(
                usr_id=None, action="evidence.capture", entity_type="evidence",
                entity_id=evidence["evidence_id"],
                details={"source_id": source_id, "crawl_run_id": crawl_run_id, "sha256": digest},
                conn=conn,
            )
    except db.DuplicateError:
        # A concurrent retry may win after the idempotency pre-check.
        already_captured = await db.get_crawl_evidence(source_id, crawl_run_id, digest)
        if already_captured:
            return {"evidence_id": already_captured["evidence_id"], "sha256": digest,
                    "retained_until": None, "stored": True, "duplicate": True}
        raise HTTPException(status_code=503, detail="Evidence metadata could not be committed")
    except Exception:
        logger.exception("Evidence metadata write failed", extra={"source_id": source_id, "crawl_run_id": crawl_run_id})
        raise HTTPException(status_code=503, detail="Evidence metadata could not be committed")
    return {"evidence_id": evidence["evidence_id"], "sha256": digest,
            "retained_until": retain_until.isoformat(), "stored": True}


@app.get("/api/v1/cases", tags=["Cases"])
async def list_cases(status_filter: str | None = None, limit: int = 100, offset: int = 0,
                     user: dict = Depends(_current_user)) -> list[dict]:
    try:
        return await db.list_cases(status=status_filter, limit=limit, offset=offset)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/v1/cases", status_code=201, tags=["Cases"])
async def create_case(payload: CasePayload, request: Request,
                      user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    try:
        case = await db.create_case(payload.title, payload.description, user["usr_id"], payload.priority)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await _audit_request(request, user, "case.create", "case", case["case_id"],
                         {"priority": payload.priority})
    return case


@app.get("/api/v1/cases/{case_id}", tags=["Cases"])
async def get_case(case_id: str, user: dict = Depends(_current_user)) -> dict:
    case = await db.get_case(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    return case


@app.patch("/api/v1/cases/{case_id}", tags=["Cases"])
async def patch_case(case_id: str, payload: CaseUpdatePayload, request: Request,
                     user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator")
    try:
        case = await db.update_case(case_id, **payload.model_dump(exclude_unset=True))
    except db.NotFoundError:
        raise HTTPException(status_code=404, detail="Case not found")
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await _audit_request(request, user, "case.update", "case", case_id,
                         payload.model_dump(exclude_unset=True))
    return case


@app.post("/api/v1/cases/{case_id}/investigations", status_code=201, tags=["Cases"])
async def create_investigation(case_id: str, payload: InvestigationPayload, request: Request,
                               user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator")
    if not await db.get_case(case_id):
        raise HTTPException(status_code=404, detail="Case not found")
    try:
        investigation = await db.create_investigation(case_id, payload.title, payload.summary, user["usr_id"])
    except db.ReferenceViolationError:
        raise HTTPException(status_code=404, detail="Case or lead user not found")
    await _audit_request(request, user, "investigation.create", "investigation",
                         investigation["investigation_id"], {"case_id": case_id})
    return investigation


@app.get("/api/v1/cases/{case_id}/investigations", tags=["Cases"])
async def list_case_investigations(case_id: str, user: dict = Depends(_current_user)) -> list[dict]:
    if not await db.get_case(case_id):
        raise HTTPException(status_code=404, detail="Case not found")
    return await db.list_investigations(case_id)


@app.post("/api/v1/cases/{case_id}/alerts/{alert_id}", tags=["Cases"])
async def link_alert_to_case(case_id: str, alert_id: str, request: Request,
                             user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    if not await db.get_case(case_id):
        raise HTTPException(status_code=404, detail="Case not found")
    alert = await mongo_store.attach_alert_to_case(alert_id, case_id)
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    await _audit_request(request, user, "case.link_alert", "alert", alert_id, {"case_id": case_id})
    return alert


@app.get("/api/v1/cases/{case_id}/alerts", tags=["Cases"])
async def list_case_alerts(case_id: str, user: dict = Depends(_current_user)) -> list[dict]:
    if not await db.get_case(case_id):
        raise HTTPException(status_code=404, detail="Case not found")
    return await mongo_store.list_alerts(case_id=case_id)


@app.get("/api/v1/admin/audit", tags=["Administration"])
async def read_audit(limit: int = 100, offset: int = 0,
                     user: dict = Depends(_current_user)) -> list[dict]:
    _require_roles(user, "sysadmin", "auditor")
    try:
        return await db.list_audit_events(limit=limit, offset=offset)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/api/v1/admin/audit/verify", tags=["Administration"])
async def verify_audit(user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "auditor")
    return await db.verify_audit_chain()


# ------------------------------------------------------------------ sources


class SourcePayload(BaseModel):
    name: str = Field(min_length=1)
    source_type: Literal["onion_site", "forum", "marketplace", "paste", "blog", "i2p_site"]
    onion_addr: str | None = None
    auth_ref: str = Field(min_length=1, description="Legal authorization record — mandatory")
    crawl_policy: dict = Field(default_factory=dict)
    health: dict = Field(default_factory=dict)


@app.get("/api/v1/sources", tags=["Sources"])
async def list_sources(
    status_filter: str | None = None, _: dict = Depends(_current_user)
) -> list[dict]:
    try:
        return await db.list_sources(status=status_filter)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/v1/sources", status_code=status.HTTP_201_CREATED, tags=["Sources"])
async def create_source(payload: SourcePayload, request: Request, user: dict = Depends(_current_user)) -> dict:
    _require_roles(user, "sysadmin", "supervisor")
    _validate_crawl_target(payload.onion_addr)
    authorization = await db.get_authorization(payload.auth_ref, current_only=True)
    if not authorization:
        raise HTTPException(status_code=403, detail="Source requires a current, approved authorization record")
    try:
        source = await db.create_source(
            payload.name, payload.source_type, payload.auth_ref, user["usr_id"],
            onion_addr=payload.onion_addr,
            crawl_policy=payload.crawl_policy,
            health=payload.health,
        )
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await _audit_request(request, user, "source.create", "source", source["source_id"],
                         {"auth_ref": payload.auth_ref})
    return source


# --------------------------------------------------------------- crawl jobs


class CrawlJobPayload(BaseModel):
    intent_id: str = Field(min_length=1)
    source_id: str
    kind: Literal["scheduled", "incremental", "manual"] = "manual"


@app.get("/api/v1/crawl-jobs", tags=["Crawl Jobs"])
async def list_crawl_jobs(
    state: str | None = None, _: dict = Depends(_current_user)
) -> list[dict]:
    try:
        return await db.list_crawl_jobs(state=state)
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/v1/crawl-jobs", status_code=status.HTTP_201_CREATED, tags=["Crawl Jobs"])
async def create_crawl_job(
    payload: CrawlJobPayload,
    request: Request,
    user: dict = Depends(_current_user),
) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    source = await db.get_source(payload.source_id)
    if not source or source["status"] != "active":
        raise HTTPException(status_code=404, detail="Active source not found")
    auth_ref = source.get("auth_ref")
    if not isinstance(auth_ref, str) or not auth_ref.strip():
        raise HTTPException(status_code=403, detail="Source has no authorization record")
    authorization = await db.get_authorization(auth_ref or "", current_only=True)
    if not authorization:
        raise HTTPException(status_code=403, detail="Source authorization is missing, expired, or revoked")
    url = source.get("onion_addr")
    _validate_crawl_target(url)
    try:
        job = await db.create_crawl_job(payload.intent_id, payload.source_id, payload.kind)
    except db.ReferenceViolationError:
        raise HTTPException(status_code=404, detail="Active source not found")
    except db.InvalidValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await _audit_request(request, user, "crawl.queue", "crawl_job", job["job_id"],
                         {"source_id": source["source_id"], "intent_id": payload.intent_id})
    return job


@app.post("/api/v1/crawl-jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED, tags=["Crawl Jobs"])
async def retry_crawl_job(
    job_id: str,
    request: Request,
    user: dict = Depends(_current_user),
) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    job = await db.get_crawl_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Crawl job not found")
    source = await db.get_source(job["source_id"])
    if not source or source.get("status") != "active":
        raise HTTPException(status_code=403, detail="Source is not active")
    auth_ref = source.get("auth_ref")
    if not auth_ref or not await db.get_authorization(auth_ref, current_only=True):
        raise HTTPException(status_code=403, detail="Source authorization is missing, expired, or revoked")
    try:
        retried = await db.retry_job(job_id)
    except db.InvalidStateTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _audit_request(request, user, "crawl.retry", "crawl_job", job_id,
                         {"source_id": source["source_id"]})
    return retried


def _crawler_ingest_key() -> str:
    key = os.getenv("CRAWLER_INGEST_API_KEY") or os.getenv("BACKEND_API_KEY") or "mock-api-key"
    if os.getenv("APP_ENV") == "production" and key == "mock-api-key":
        raise HTTPException(status_code=503, detail="Configure a non-default crawler API key")
    return key


@app.post("/api/v1/ingest", tags=["Crawler Ingestion"])
async def ingest_crawler_record(
    payload: dict,
    idempotency_key: str = Header(default="", alias="X-Idempotency-Key"),
    api_key: str = Header(default="", alias="X-API-Key"),
) -> Response:
    if not hmac.compare_digest(api_key, _crawler_ingest_key()):
        raise HTTPException(status_code=401, detail="Invalid crawler API key")
    record_id = payload.get("record_id")
    if not isinstance(record_id, str) or not record_id or idempotency_key != record_id:
        raise HTTPException(status_code=422, detail="X-Idempotency-Key must match record_id")
    if not all(isinstance(payload.get(key), str) and payload[key].strip() for key in ("source", "url", "content")):
        raise HTTPException(status_code=422, detail="Crawler record requires source, url and content")
    if not isinstance(payload.get("provenance"), dict):
        raise HTTPException(status_code=422, detail="Crawler record requires provenance")
    inserted = await mongo_store.insert_crawler_record(payload)
    return Response(status_code=201 if inserted else 409)


@app.get("/api/v1/crawler/records", tags=["Crawler Ingestion"])
async def list_crawler_records(
    limit: int = 100, offset: int = 0, _: dict = Depends(_current_user)
) -> dict:
    if limit < 1 or limit > 1000 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-1000 and offset >= 0")
    records = await mongo_store.list_crawler_records(limit=limit, offset=offset)
    return {"records": records, "total": await mongo_store.count_crawler_records()}


class CrawlerRecordReviewPayload(BaseModel):
    status: Literal["relevant", "not_relevant", "needs_follow_up"]
    note: str = Field(default="", max_length=2000)


@app.patch("/api/v1/crawler/records/{record_id}/review", tags=["Crawler Ingestion"])
async def review_crawler_record(
    record_id: str,
    payload: CrawlerRecordReviewPayload,
    request: Request,
    user: dict = Depends(_current_user),
) -> dict:
    _require_roles(user, "sysadmin", "supervisor", "investigator", "analyst")
    record = await mongo_store.review_crawler_record(
        record_id, status=payload.status, note=payload.note, reviewed_by=user["usr_id"]
    )
    if not record:
        raise HTTPException(status_code=404, detail="Crawler record not found")
    await _audit_request(
        request, user, "crawler_record.review", "crawler_record", record_id,
        {"status": payload.status, "note": payload.note.strip()},
    )
    return record


async def _crawl_worker_loop(worker_id: str, stop: asyncio.Event) -> None:
    """Consume jobs persisted in Postgres so API restarts do not lose queued work."""
    last_reap = 0.0
    while not stop.is_set():
        try:
            now = asyncio.get_running_loop().time()
            if now - last_reap >= 30:
                await db.fail_interrupted_jobs()
                last_reap = now
            if _CRAWLER_PAUSED:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
                continue
            job = await db.claim_next_job(only_active_sources=False, worker_id=worker_id)
            if job is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
                continue
            source = await db.get_source(job["source_id"])
            if source is None:
                await db.fail_job(job["job_id"], "Source was removed before the crawl started")
                continue
            await _run_crawler_job(job, source, worker_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Durable crawler worker loop failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass


async def _heartbeat_crawl_job(job_id: str, worker_id: str) -> None:
    while True:
        await asyncio.sleep(15)
        try:
            if not await db.heartbeat_job(job_id, worker_id):
                return
        except Exception:
            logger.exception("Could not renew crawler job lease", extra={"job_id": job_id})


async def _run_crawler_job(job: dict, source: dict, worker_id: str) -> None:
    heartbeat = asyncio.create_task(_heartbeat_crawl_job(job["job_id"], worker_id))
    try:
        # The source/auth snapshot used to enqueue a background task may have
        # become stale while it waited in the durable queue. Recheck authorization before
        # allowing the crawler to make its first request.
        current_source = await db.get_source(source["source_id"])
        if (not current_source or current_source.get("status") != "active"
                or current_source.get("auth_ref") != source.get("auth_ref")
                or not await db.get_authorization(current_source.get("auth_ref") or "", current_only=True)):
            await db.fail_job(job["job_id"], "Source authorization expired, was revoked, or changed before execution")
            return
        source = current_source
        metrics = await run_in_threadpool(_execute_actual_crawler, source, job["intent_id"])
        if metrics["fetch_failed"] or metrics["ingest_failed"] or metrics.get("evidence_failed", 0):
            errors = []
            if metrics["fetch_failed"]:
                errors.append(f'{metrics["fetch_failed"]} fetch(es) failed')
            if metrics["ingest_failed"]:
                errors.append(f'{metrics["ingest_failed"]} record(s) failed ingestion')
            if metrics.get("evidence_failed", 0):
                errors.append(f'{metrics["evidence_failed"]} evidence capture(s) failed')
            await db.fail_job(job["job_id"], "; ".join(errors), stats=metrics)
            return
        await db.finish_job(job["job_id"], stats=metrics)
    except Exception as exc:
        try:
            await db.fail_job(job["job_id"], f"{type(exc).__name__}: {exc}")
        except db.DatabaseError:
            logger.exception("Could not persist crawler job failure", extra={"job_id": job["job_id"]})
        logger.exception("Crawler job failed", extra={"job_id": job["job_id"]})
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass


def _execute_actual_crawler(source: dict, run_id: str) -> dict:
    from app.services.crawler_runtime import run_source_pipeline

    return run_source_pipeline(source, run_id)
