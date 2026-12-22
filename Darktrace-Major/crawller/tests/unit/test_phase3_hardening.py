"""Regression tests for Phase 3 hardening work."""
from __future__ import annotations

from datetime import UTC, datetime

from src.crawler.checkpoint import CrawlCheckpointStore
from src.extraction.parsers import detect_format, parse_json
from src.normalization.normalizer import _clean_text


def test_json_array_is_detected():
    assert detect_format({}, "https://example.test/data", b'[{"title":"x"}]') == "json"


def test_json_array_parser_extracts_records():
    result = parse_json(
        b'[{"title":"One","content":"first"},{"title":"Two","content":"second"}]',
        "https://example.test/data",
    )
    assert result.success
    assert "first" in result.content
    assert "second" in result.content


def test_utf8_bom_is_removed_from_normalized_text():
    assert _clean_text("\ufeffhello") == "hello"


def test_checkpoint_attempts_are_bounded_and_dead_lettered(tmp_path):
    store = CrawlCheckpointStore(str(tmp_path / "checkpoint.db"))
    try:
        store.save_checkpoint("source-a", "run-a", "https://example.test", "running")
        first = store.record_attempt("source-a", "run-a", "https://example.test")
        assert first["attempts"] == 1
        # Normal checkpoint updates must preserve the durable attempt count.
        store.save_checkpoint("source-a", "run-a", "https://example.test", "running")
        assert store.get_latest("source-a")["attempts"] == 1
        store.record_attempt("source-a", "run-a", "https://example.test")
        third = store.record_attempt("source-a", "run-a", "https://example.test")
        assert third["attempts"] == 3
        fourth = store.record_attempt(
            "source-a", "run-a", "https://example.test", max_attempts=3
        )
        assert fourth["status"] == "dead_letter"
        store.mark_dead_letter(
            "source-a", "run-a", "https://example.test",
            "test terminal failure", attempts=4,
        )
        assert store.get_latest("source-a")["status"] == "dead_letter"
        assert len(store.list_dead_letters()) == 1
        assert store.list_interrupted() == []
    finally:
        store.close()


def test_runner_uses_rss_feed_detection_branch(tmp_path, monkeypatch):
    """Exercise the runner's format-detection branch using a frozen RSS fixture."""
    from pathlib import Path

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import src.pipeline.runner as runner_mod
    from src.crawler.checkpoint import CrawlCheckpointStore
    from src.crawler.engine import CrawlResult
    from src.ingestion.client import IngestionResult
    from src.registry.db import Base
    from src.registry.service import RegistryService

    fixture = Path(__file__).parents[1] / "fixtures" / "feeds" / "sample_rss.xml"
    raw = fixture.read_bytes()
    db_engine = create_engine(
        f"sqlite:///{(tmp_path / 'registry.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=db_engine)
    test_session = sessionmaker(bind=db_engine)
    db = test_session()
    source = RegistryService(db).add_source(
        name="Approved RSS fixture",
        url="https://fixture.example/feed.xml",
        source_type="news",
        auth_ref="TEST-AUTH-REF",
    )
    source_id = source.id
    db.close()

    monkeypatch.setattr(runner_mod, "SessionLocal", test_session)
    monkeypatch.setattr(runner_mod, "configure_logging", lambda run_id=None: run_id)
    monkeypatch.setattr(
        runner_mod._crawl_engine,
        "fetch",
        lambda **kwargs: CrawlResult(
            source_id=source_id,
            url="https://fixture.example/feed.xml",
            crawl_run_id=kwargs["crawl_run_id"],
            http_status=200,
            raw_bytes=raw,
            headers={"content-type": "application/rss+xml"},
            fetch_time=datetime.now(UTC),
            response_ms=12.0,
        ),
    )
    monkeypatch.setattr(
        runner_mod._ingest_client,
        "ingest",
        lambda record: IngestionResult(record_id=record.record_id, success=True, status_code=201),
    )
    store = CrawlCheckpointStore(str(tmp_path / "checkpoint.db"))
    try:
        result = runner_mod.run_pipeline_for_source(
            source_id, run_id="rss-e2e", checkpoint_store=store
        )
        assert result["extracted"] == 1
        assert result["normalized"] == 1
        assert result["ingested"] == 1
    finally:
        store.close()
        db_engine.dispose()


def test_json_parser_decodes_utf16_bom():
    from src.extraction.parsers import parse_json
    payload = '[{"title":"UTF16","content":"decoded"}]'.encode("utf-16")
    result = parse_json(payload, "https://example.test/feed")
    assert result.success
    assert "decoded" in result.content


def test_normalizer_flags_partial_and_empty_payload():
    from src.crawler.engine import CrawlResult
    from src.extraction.parsers import ExtractionResult
    from src.normalization.normalizer import normalize

    crawl = CrawlResult(
        source_id="src_test",
        url="https://example.test/item",
        crawl_run_id="partial-run",
        http_status=206,
        raw_bytes=b"",
        headers={},
        fetch_time=datetime.now(UTC),
        response_ms=5.0,
    )
    extraction = ExtractionResult(content="", error="empty_partial")
    record = normalize(crawl, extraction)
    assert not record.is_valid
    assert "content_empty_after_normalization" in record.validation_errors
    assert "partial_content_response" in record.validation_errors
    assert "empty_or_partial_fetch_payload" in record.validation_errors


def test_quality_gate_uses_configured_thresholds():
    from scripts.quality_gate import evaluate

    metrics = {"success_rate": 0.99, "completeness": 0.98, "dedup_rate": 0.2, "throughput": 8.0}
    thresholds = {
        "min_success_rate": 0.95,
        "min_completeness": 0.95,
        "max_dedup_rate": 0.30,
        "min_throughput_records_per_second": 5.0,
    }
    assert evaluate(metrics, thresholds) == []


def test_quality_gate_fails_when_no_thresholds_are_configured():
    from scripts.quality_gate import evaluate
    assert evaluate({"success_rate": 1.0}, {})
