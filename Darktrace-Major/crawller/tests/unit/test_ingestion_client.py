"""BackendIngestionClient: success, idempotency, retries, failure results."""
from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
import respx
from tenacity import wait_none

from src.ingestion.client import BackendIngestionClient
from src.shared.config import settings
from src.shared.models import NormalizedRecord, RecordProvenance

URL = settings.backend_ingest_url


def _rec(rid: str = "rec-1") -> NormalizedRecord:
    return NormalizedRecord(
        record_id=rid, source="src", url="http://a.test/p", content="some content here",
        provenance=RecordProvenance(
            source_id="src", source_url="http://a.test/p", fetched_url="http://a.test/p",
            fetch_time=datetime.now(UTC), crawl_run_id="run", http_status=200,
            content_hash_sha256="a" * 64,
        ),
    )


@pytest.fixture
def client():
    c = BackendIngestionClient(wait=wait_none())
    yield c
    c.close()


class TestIngest:
    @respx.mock
    def test_success_sends_idempotency_and_api_key(self, client):
        route = respx.post(URL).mock(return_value=httpx.Response(201, json={"ok": 1}))
        res = client.ingest(_rec("rec-77"))
        assert res.success and res.status_code == 201 and not res.skipped
        sent = route.calls.last.request.headers
        assert sent["x-idempotency-key"] == "rec-77"
        assert sent["x-api-key"] == settings.backend_api_key

    @respx.mock
    def test_200_is_success(self, client):
        respx.post(URL).mock(return_value=httpx.Response(200))
        assert client.ingest(_rec()).success

    @respx.mock
    def test_409_means_already_ingested(self, client):
        respx.post(URL).mock(return_value=httpx.Response(409))
        res = client.ingest(_rec())
        assert res.success and res.skipped and res.status_code == 409

    @respx.mock
    def test_client_error_is_failure_without_retry(self, client):
        route = respx.post(URL).mock(return_value=httpx.Response(400, text="bad payload"))
        res = client.ingest(_rec())
        assert not res.success and res.status_code == 400 and res.error == "bad payload"
        assert route.call_count == 1

    @respx.mock
    @pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
    def test_transient_status_retried_then_ok(self, client, status):
        route = respx.post(URL).mock(side_effect=[httpx.Response(status), httpx.Response(201)])
        assert client.ingest(_rec()).success
        assert route.call_count == 2

    @respx.mock
    def test_persistent_503_returns_failure_result_not_exception(self, client):
        route = respx.post(URL).mock(return_value=httpx.Response(503, text="down"))
        res = client.ingest(_rec())
        assert not res.success and res.status_code == 503
        assert route.call_count == settings.max_retries

    @respx.mock
    def test_network_errors_return_failure_result(self, client):
        route = respx.post(URL).mock(side_effect=httpx.ConnectError("refused"))
        res = client.ingest(_rec())
        assert not res.success and "ConnectError" in res.error
        assert route.call_count == settings.max_retries

    @respx.mock
    def test_timeout_is_retried(self, client):
        route = respx.post(URL).mock(side_effect=[httpx.ReadTimeout("t"), httpx.Response(201)])
        assert client.ingest(_rec()).success and route.call_count == 2

    def test_non_retryable_exception_returns_failure(self, client, monkeypatch):
        monkeypatch.setattr(client, "_url", "not-a-url")
        res = client.ingest(_rec())
        assert not res.success and res.error

    @respx.mock
    def test_batch(self, client):
        respx.post(URL).mock(return_value=httpx.Response(201))
        results = client.ingest_batch([_rec("a"), _rec("b")])
        assert [r.record_id for r in results] == ["a", "b"] and all(r.success for r in results)


class TestConnectionReuse:
    def test_one_pooled_client_is_reused_and_recreated_after_close(self):
        with BackendIngestionClient() as c:
            first = c._get_client()
            assert c._get_client() is first
            c.close()
            assert first.is_closed
            assert c._get_client() is not first
