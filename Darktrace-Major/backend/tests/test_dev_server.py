"""End-to-end tests for the integrated dev backend (dev_server.py).

Needs REAL databases — the point of this file is to prove the wiring,
not a fake. Run against throwaway databases::

    export TEST_DATABASE_URL=<redacted>
    export TEST_MONGO_URL=mongodb://localhost:27017
    export TEST_MONGO_DB=darktrace_test
    pytest tests/test_dev_server.py -v

The fixture wipes users / source / crawl_job / cases / refresh_tokens
and the Mongo alerts / threats / counters collections before every test.
Skipped unless both TEST_DATABASE_URL and TEST_MONGO_URL are set.
"""

import os
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

import dev_server  # noqa: E402
from app.services import mongo_store  # noqa: E402
from dev_server import app  # noqa: E402

PG = os.getenv("TEST_DATABASE_URL")
MONGO_URL = os.getenv("TEST_MONGO_URL")
MONGO_DB = os.getenv("TEST_MONGO_DB", "darktrace_test")

pytestmark = pytest.mark.skipif(
    not (PG and MONGO_URL),
    reason="set TEST_DATABASE_URL and TEST_MONGO_URL to run the dev-server tests",
)

U = {"username": "analyst", "email": "a@example.com", "password": "Str0ngPass!"}

THREAT = {
    "threat_id": "thr-900",
    "title": "Test credential dump",
    "description": "Seeded for the API test.",
    "severity": "high",
    "category": "data-leak",
    "status": "active",
    "source": {"source_id": "src_dev_001", "name": "Test source"},
    "indicators": [{"type": "ip", "value": "1.2.3.4"}],
    "detected_at": "2026-11-20T00:00:00Z",
}


@pytest.fixture
def client():
    import db_utils as db

    os.environ["DATABASE_URL"] = PG
    os.environ["MONGO_URL"] = MONGO_URL
    os.environ["MONGO_DB"] = MONGO_DB
    with TestClient(app) as c:
        # Wipe both stores; the app lifespan already created the schema.
        c.portal.call(_wipe_postgres)
        c.portal.call(_wipe_mongo)
        c.portal.call(_seed_threat)
        yield c
        c.portal.call(_wipe_postgres)
        c.portal.call(_wipe_mongo)


async def _wipe_postgres():
    import db_utils as db

    async with db.connection() as conn:
        await conn.execute(
            "TRUNCATE crawl_job, source, cases, refresh_tokens, users RESTART IDENTITY CASCADE"
        )


async def _wipe_mongo():
    m = mongo_store.mongo()
    for name in ("alerts", "threats", "crawler_records", "counters", "indicators"):
        await m[name].delete_many({})


async def _seed_threat():
    await mongo_store.insert_threat(dict(THREAT))


def _login(c):
    c.portal.call(_ensure_test_user)
    r = c.post("/api/v1/auth/token", data={"username": U["username"], "password": U["password"]})
    assert r.status_code == 200, r.text
    return r.json()


async def _ensure_test_user():
    import db_utils as db
    from app.core.security import hash_password

    if not await db.get_user_by_username(U["username"]):
        await db.create_user(U["username"], U["email"], hash_password(U["password"]))


def _headers(tokens):
    return {"X-CSRF-Token": tokens.get("csrf_token", "")}


async def _set_user_role(username, role):
    import db_utils as db

    user = await db.get_user_by_username(username)
    await db.update_user(user["usr_id"], role=role)


def test_health_reports_both_databases(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["storage"]["postgres"]["ok"] is True
    assert r.json()["storage"]["mongodb"]["ok"] is True


def test_register_login_me_and_no_synthetic_source(client):
    r = client.post("/api/v1/auth/register", json=U)
    assert r.status_code == 403, r.text
    assert client.post("/api/v1/auth/register", json=U).status_code == 403

    tokens = _login(client)
    assert "access_token" not in tokens and "refresh_token" not in tokens
    me = client.get("/api/v1/auth/me", headers=_headers(tokens))
    assert me.status_code == 200 and me.json()["username"] == "analyst"
    assert client.get("/api/v1/auth/me").status_code == 200  # browser session cookie
    client.cookies.clear()
    assert client.get("/api/v1/auth/me").status_code == 401
    tokens = _login(client)

    sources = client.get("/api/v1/sources", headers=_headers(tokens))
    assert sources.status_code == 200 and sources.json() == []


def test_alerts_live_in_mongodb_and_dashboard_counts_them(client):
    tokens = _login(client)
    h = _headers(tokens)
    created = client.post(
        "/api/v1/alerts",
        json={"title": "Test alert", "severity": "high", "ioc": "1.2.3.4"},
        headers=h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["id"] == "alert_001"
    assert created.json()["sent_to_siem"] is False

    listed = client.get("/api/v1/alerts", headers=h).json()
    assert [a["id"] for a in listed] == ["alert_001"]

    summary = client.get("/api/v1/dashboard/summary", headers=h).json()
    assert summary["alerts_by_severity"] == {"critical": 0, "high": 1, "medium": 0, "low": 0}
    assert summary["total_cases"] == 0 and summary["total_threats"] == 1


def test_threats_list_and_patch(client):
    tokens = _login(client)
    h = _headers(tokens)
    threats = client.get("/api/v1/threats", headers=h).json()
    assert [t["threat_id"] for t in threats] == ["thr-900"]

    patched = client.patch("/api/v1/threats/thr-900", json={"status": "triaged"}, headers=h)
    assert patched.status_code == 200 and patched.json()["status"] == "triaged"
    assert client.get("/api/v1/threats/thr-900", headers=h).json()["status"] == "triaged"
    assert client.get("/api/v1/threats/nope", headers=h).status_code == 404


def test_crawl_jobs_run_the_real_pipeline(client, monkeypatch):
    tokens = _login(client)
    client.portal.call(_set_user_role, U["username"], "sysadmin")
    h = _headers(tokens)
    monkeypatch.setattr(
        dev_server,
        "_execute_actual_crawler",
        lambda source, run_id: {
            "fetched": 1,
            "fetch_skipped_incremental": 0,
            "fetch_failed": 0,
            "ingest_failed": 0,
        },
    )
    auth = client.post("/api/v1/authorizations", json={
        "auth_ref": "AUTH-TEST-1", "legal_basis": "Approved lab test",
        "purpose": "Automated test fixture", "jurisdiction": "test",
        "retention_days": 30,
        "valid_from": "2026-01-01T00:00:00Z", "valid_until": "2027-01-01T00:00:00Z",
    }, headers=h)
    assert auth.status_code == 201, auth.text
    for name in ("reviewer1", "reviewer2"):
        provisioned = client.post("/api/v1/admin/users", json={
            "username": name, "email": f"{name}@example.com", "password": "StrongTestPassword!42",
            "role": "supervisor",
        }, headers=h)
        assert provisioned.status_code == 201, provisioned.text
        reviewer = client.post("/api/v1/auth/token", data={
            "username": name, "password": "StrongTestPassword!42",
        }, headers={"X-CSRF-Token": client.cookies.get("dt_csrf", "")}).json()
        approval = client.post(f"/api/v1/authorizations/AUTH-TEST-1/approve",
                               headers=_headers(reviewer))
        assert approval.status_code == 200, approval.text
    h = {"X-CSRF-Token": client.cookies.get("dt_csrf", "")}
    source = client.post(
        "/api/v1/sources",
        json={
            "name": "Authorized test source",
            "source_type": "forum",
            "onion_addr": "https://research.example.test/source",
            "auth_ref": "AUTH-TEST-1",
        },
        headers=h,
    )
    assert source.status_code == 201, source.text
    created = client.post(
        "/api/v1/crawl-jobs",
        json={"intent_id": "intent_1", "source_id": source.json()["source_id"], "kind": "manual"},
        headers=h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["job_id"] == "job_001"
    assert created.json()["state"] == "queued"
    jobs = client.get("/api/v1/crawl-jobs", headers=h).json()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        jobs = client.get("/api/v1/crawl-jobs", headers=h).json()
        if jobs and jobs[0]["state"] == "done":
            break
        time.sleep(0.05)
    assert jobs[0]["job_id"] == "job_001"
    assert jobs[0]["state"] == "done"
    assert jobs[0]["stats"]["fetched"] == 1

    monkeypatch.setattr(dev_server, "_execute_actual_crawler", lambda source, run_id: {
        "fetched": 0, "fetch_skipped_incremental": 0, "fetch_failed": 1,
        "ingest_failed": 0, "evidence_failed": 0,
    })
    failed = client.post("/api/v1/crawl-jobs", json={
        "intent_id": "intent_retry", "source_id": source.json()["source_id"], "kind": "manual",
    }, headers=h)
    assert failed.status_code == 201
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        latest = client.get("/api/v1/crawl-jobs", headers=h).json()[0]
        if latest["state"] == "failed":
            break
        time.sleep(0.05)
    assert latest["state"] == "failed"
    retried = client.post(f"/api/v1/crawl-jobs/{latest['job_id']}/retry", headers=h)
    assert retried.status_code == 202, retried.text
    monkeypatch.setattr(dev_server, "_execute_actual_crawler", lambda source, run_id: {
        "fetched": 1, "fetch_skipped_incremental": 0, "fetch_failed": 0,
        "ingest_failed": 0, "evidence_failed": 0,
    })
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        jobs = client.get("/api/v1/crawl-jobs", headers=h).json()
        latest = next(job for job in jobs if job["job_id"] == failed.json()["job_id"])
        if latest["state"] == "done":
            break
        time.sleep(0.05)
    assert latest["state"] == "done" and latest["attempt"] == 2
    assert (
        client.post(
            "/api/v1/crawl-jobs",
            json={"intent_id": "intent_2", "source_id": "src_nope", "kind": "manual"},
            headers=h,
        ).status_code
        == 404
    )


def test_refresh_rotates_and_logout_revokes(client):
    tokens = _login(client)
    refreshed = client.post("/api/v1/auth/refresh", headers=_headers(tokens))
    assert refreshed.status_code == 200
    new_tokens = refreshed.json()
    assert (
        client.post("/api/v1/auth/refresh", json={"refresh_token": "invalid"}, headers=_headers(new_tokens)).status_code
        == 401
    )
    assert client.post(
        "/api/v1/auth/logout",
        headers=_headers(new_tokens),
    ).status_code == 204
    assert client.get("/api/v1/auth/me", headers=_headers(new_tokens)).status_code == 401


def test_cookie_auth_requires_csrf_for_mutations(client):
    tokens = _login(client)
    response = client.post("/api/v1/auth/refresh")
    assert response.status_code == 403
    assert client.get("/api/v1/auth/me").status_code == 200


def test_login_issues_http_only_auth_cookies(client):
    _login(client)
    client.cookies.clear()
    response = client.post(
        "/api/v1/auth/token",
        data={"username": U["username"], "password": U["password"]},
    )
    assert response.status_code == 200
    assert "access_token" not in response.json()
    assert "refresh_token" not in response.json()
    cookies = response.headers.get_list("set-cookie")
    assert any("dt_access=" in value and "HttpOnly" in value and "Path=/api/v1" in value for value in cookies)
    assert any("dt_refresh=" in value and "HttpOnly" in value and "Path=/api/v1" in value for value in cookies)
    assert any("dt_csrf=" in value and "HttpOnly" not in value for value in cookies)
