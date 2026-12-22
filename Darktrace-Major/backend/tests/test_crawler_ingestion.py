import dev_server
from app.services import mongo_store
from fastapi.testclient import TestClient


def _client(monkeypatch):
    async def current_user():
        return {"usr_id": "usr_test", "role": "analyst"}

    monkeypatch.setitem(dev_server.app.dependency_overrides, dev_server._current_user, current_user)
    return TestClient(dev_server.app)


def _record():
    return {
        "record_id": "record-001",
        "source": "src_test",
        "url": "https://example.test/article",
        "content": "Collected article content",
        "source_type": "blog",
        "collected_at": "2026-12-02T00:00:00Z",
        "provenance": {"source_id": "src_test", "crawl_run_id": "run-001"},
    }


def test_crawler_ingestion_is_idempotent_and_api_key_protected(monkeypatch):
    monkeypatch.setenv("CRAWLER_INGEST_API_KEY", "test-crawler-key")
    inserted_ids = set()

    async def insert_record(record):
        if record["record_id"] in inserted_ids:
            return False
        inserted_ids.add(record["record_id"])
        return True

    monkeypatch.setattr(mongo_store, "insert_crawler_record", insert_record)
    client = TestClient(dev_server.app)

    bad_key = client.post(
        "/api/v1/ingest",
        json=_record(),
        headers={"X-API-Key": "wrong", "X-Idempotency-Key": "record-001"},
    )
    assert bad_key.status_code == 401

    headers = {"X-API-Key": "test-crawler-key", "X-Idempotency-Key": "record-001"}
    assert client.post("/api/v1/ingest", json=_record(), headers=headers).status_code == 201
    assert client.post("/api/v1/ingest", json=_record(), headers=headers).status_code == 409
    assert client.post(
        "/api/v1/ingest",
        json=_record(),
        headers={**headers, "X-Idempotency-Key": "another-id"},
    ).status_code == 422


def test_crawl_job_rejects_sources_without_authorization(monkeypatch):
    async def get_source(_source_id):
        return {
            "source_id": "src_test",
            "name": "Unauthorized source",
            "status": "active",
            "auth_ref": "",
            "onion_addr": "https://example.test",
        }

    monkeypatch.setattr(dev_server.db, "get_source", get_source)
    client = _client(monkeypatch)
    response = client.post(
        "/api/v1/crawl-jobs",
        json={"intent_id": "run-001", "source_id": "src_test", "kind": "manual"},
    )
    assert response.status_code == 403


def test_source_creation_requires_admin_role_and_rejects_private_targets(monkeypatch):
    client = _client(monkeypatch)
    payload = {
        "name": "test source", "source_type": "forum",
        "onion_addr": "http://127.0.0.1/private", "auth_ref": "AUTH-1",
    }
    denied = client.post("/api/v1/sources", json=payload)
    assert denied.status_code == 403

    async def supervisor():
        return {"usr_id": "usr_test", "role": "supervisor"}

    monkeypatch.setitem(dev_server.app.dependency_overrides, dev_server._current_user, supervisor)
    blocked = client.post("/api/v1/sources", json=payload)
    assert blocked.status_code == 422


def test_runtime_mirrors_backend_source_into_real_crawler_registry(monkeypatch, tmp_path):
    crawler_db = tmp_path / "crawler-registry.db"
    monkeypatch.setenv("CRAWLER_DATABASE_URL", f"sqlite:///{crawler_db.as_posix()}")
    monkeypatch.setenv("BACKEND_INGEST_URL", "http://127.0.0.1:8000/api/v1/ingest")
    monkeypatch.setenv("BACKEND_API_KEY", "test-crawler-key")

    from app.services.crawler_runtime import (
        _configure_crawler_environment,
        run_source_pipeline,
    )

    _configure_crawler_environment()
    from src.pipeline import runner
    from src.registry.db import SessionLocal, engine
    from src.registry.models import Source

    observed = {}

    def run_pipeline_for_source(*, source_id, run_id):
        observed.update(source_id=source_id, run_id=run_id)
        return {"fetched": 1}

    monkeypatch.setattr(runner, "run_pipeline_for_source", run_pipeline_for_source)
    source = {
        "source_id": "src_bridge_test",
        "name": "Authorized bridge test",
        "source_type": "forum",
        "onion_addr": "https://research.example.test",
        "auth_ref": "AUTH-BRIDGE-1",
        "status": "active",
        "crawl_policy": {"respect_robots": True},
    }

    try:
        assert run_source_pipeline(source, "run-bridge") == {"fetched": 1}
        assert observed == {"source_id": "src_bridge_test", "run_id": "run-bridge"}
        with SessionLocal() as session:
            registered = session.get(Source, "src_bridge_test")
            assert registered is not None
            assert registered.url == source["onion_addr"]
            assert registered.is_queueable()
    finally:
        engine.dispose()
