"""Mock ingestion backend used for local development and demos."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from scripts import mock_backend as mb

H = {"X-API-Key": "k", "X-Idempotency-Key": "id-1"}


@pytest.fixture
def client():
    mb.reset()
    return TestClient(mb.app)


def test_requires_api_key(client):
    assert client.post("/api/v1/ingest", json={}, headers={"X-Idempotency-Key": "a"}).status_code == 401


def test_requires_idempotency_key(client):
    assert client.post("/api/v1/ingest", json={}, headers={"X-API-Key": "k"}).status_code == 400


def test_accepts_record_then_409_on_replay(client):
    first = client.post("/api/v1/ingest", json={"url": "http://x"}, headers=H)
    assert first.status_code == 201 and first.json() == {"record_id": "id-1", "status": "accepted"}
    assert client.post("/api/v1/ingest", json={"url": "http://x"}, headers=H).status_code == 409
    assert client.get("/api/v1/records").json()["count"] == 1


@pytest.mark.parametrize("body", [b"notjson", b"", b"\xff\xfe", b"[1, 2]", b'"str"'])
def test_malformed_body_is_400_not_500(client, body):
    resp = client.post("/api/v1/ingest", content=body, headers=H)
    assert resp.status_code == 400


def test_rejected_body_does_not_burn_the_idempotency_key(client):
    client.post("/api/v1/ingest", content=b"notjson", headers=H)
    assert client.post("/api/v1/ingest", json={"url": "u"}, headers=H).status_code == 201


def test_health_and_listing(client):
    client.post("/api/v1/ingest", json={"url": "u"}, headers=H)
    assert client.get("/health").json() == {"status": "ok", "ingested_count": 1}
    assert client.get("/api/v1/records").json()["records"] == [{"url": "u"}]


def test_storage_is_bounded(client, monkeypatch):
    monkeypatch.setattr(mb, "MAX_STORED", 3)
    for i in range(6):
        client.post("/api/v1/ingest", json={"n": i},
                    headers={"X-API-Key": "k", "X-Idempotency-Key": f"id-{i}"})
    assert client.get("/health").json()["ingested_count"] == 3
