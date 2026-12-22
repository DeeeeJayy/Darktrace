"""End-to-end pipeline runner tests (real registry DB, respx-mocked network).

These cover the production behaviours that unit tests of the individual stages
cannot: shared dedup, incremental state only advancing after delivery, crash
handling, scheduling, health probes and dead-lettering.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.pipeline.runner as runner
from src.crawler.checkpoint import CrawlCheckpointStore
from src.registry.db import Base
from src.registry.models import CrawlJob, Source
from src.registry.service import AuthorizationError, RegistryService

FIXTURES = Path(__file__).parent.parent / "fixtures" / "html"
INGEST = "http://localhost:8001/api/v1/ingest"
HTML = (FIXTURES / "forum_post.html").read_bytes()


class Env:
    """Registry DB + checkpoint store wired into the runner."""

    def __init__(self, tmp_path, monkeypatch):
        self.engine = create_engine(
            f"sqlite:///{(tmp_path / 'reg.db').as_posix()}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        monkeypatch.setattr(runner, "SessionLocal", self.Session)
        monkeypatch.setattr(runner, "configure_logging", lambda run_id=None: run_id or "run")
        self.store = CrawlCheckpointStore(str(tmp_path / "cp.db"))

    def add(self, n=1, **kw) -> str:
        s = self.Session()
        try:
            kw.setdefault("crawl_policy", {"respect_robots": False, "rate_ppm": 100_000})
            return RegistryService(s).add_source(
                name=f"S{n}", url=f"http://src{n}.test/page", source_type="forum",
                auth_ref="AUTH-1", **kw,
            ).id
        finally:
            s.close()

    def source(self, sid) -> dict:
        s = self.Session()
        try:
            src = s.get(Source, sid)
            return {"cursor": src.crawl_cursor, "etag": src.etag, "active": src.is_active,
                    "health": src.health_status, "last_crawl_at": src.last_crawl_at,
                    "failures": src.consecutive_failures}
        finally:
            s.close()

    def jobs(self, sid) -> list[CrawlJob]:
        s = self.Session()
        try:
            rows = s.query(CrawlJob).filter(CrawlJob.source_id == sid).order_by(CrawlJob.created_at).all()
            s.expunge_all()
            return rows
        finally:
            s.close()

    def run(self, sid, run_id="run1"):
        return runner.run_pipeline_for_source(sid, run_id=run_id, checkpoint_store=self.store)

    def close(self):
        self.store.close()
        self.engine.dispose()


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    yield e
    e.close()


def _page(n=1, body=HTML, **headers):
    return respx.get(f"http://src{n}.test/page").mock(
        return_value=httpx.Response(200, content=body, headers={"content-type": "text/html", **headers})
    )


def _ingest(status=201):
    return respx.post(INGEST).mock(return_value=httpx.Response(status, json={"ok": 1}))


# ---------------------------------------------------------------- happy path

class TestHappyPath:
    @respx.mock
    def test_full_run_ingests_and_records_state(self, env):
        sid = env.add()
        _page(etag='"v1"')
        ingest = _ingest()
        metrics = env.run(sid)

        assert ingest.call_count == 1
        assert metrics["ingested"] == 1 and metrics["fetched"] == 1 and metrics["ingest_failed"] == 0
        state = env.source(sid)
        assert state["etag"] == '"v1"'
        assert state["cursor"]["last_content_hash"] and state["cursor"]["last_run_id"] == "run1"
        assert state["health"] == "healthy" and state["last_crawl_at"] is not None
        job = env.jobs(sid)[0]
        assert job.state == "done" and job.started_at and job.finished_at
        assert env.store.get_latest(sid)["status"] == "done"

    @respx.mock
    def test_second_run_revisits_seed_and_deduplicates_unchanged_content(self, env):
        sid = env.add()
        _page()
        ingest = _ingest()
        env.run(sid, "r1")
        metrics = env.run(sid, "r2")
        assert ingest.call_count == 1
        assert metrics["fetched"] == 1 and metrics["fetch_skipped_incremental"] == 0
        assert metrics["exact_duplicates"] == 1 and metrics["ingested"] == 0
        assert env.jobs(sid)[-1].state == "done"


class TestBoundedLinkDiscovery:
    @respx.mock
    def test_crawls_only_same_origin_links_within_depth_budget(self, env):
        sid = env.add(crawl_policy={
            "respect_robots": False, "rate_ppm": 100_000, "depth": 1, "max_pages": 10,
        })
        root_html = b"""<html><head><title>Seed research</title></head><body>
          <article><p>Root page with enough meaningful research content to normalize safely.</p></article>
          <a href='/thread/2'>same origin</a><a href='http://elsewhere.test/page'>external</a>
        </body></html>"""
        child_html = b"""<html><head><title>Credential report</title></head><body>
          <article><p>A credential dump listing was mentioned in this synthetic test page.</p></article>
          <a href='/thread/3'>depth two</a>
        </body></html>"""
        root = respx.get("http://src1.test/page").mock(
            return_value=httpx.Response(200, content=root_html, headers={"content-type": "text/html"})
        )
        child = respx.get("http://src1.test/thread/2").mock(
            return_value=httpx.Response(200, content=child_html, headers={"content-type": "text/html"})
        )
        external = respx.get("http://elsewhere.test/page").mock(return_value=httpx.Response(200))
        depth_two = respx.get("http://src1.test/thread/3").mock(return_value=httpx.Response(200))
        ingest = _ingest()

        metrics = env.run(sid, "bounded-run")

        assert root.call_count == 1 and child.call_count == 1
        assert external.call_count == 0 and depth_two.call_count == 0
        assert metrics["fetched"] == 2 and metrics["ingested"] == 2
        assert ingest.call_count == 2
        child_record = json.loads(ingest.calls[1].request.content)
        assert child_record["extra"]["crawl_depth"] == 1
        assert child_record["extra"]["review_signals"][0]["category"] == "credential_exposure"

    def test_crawl_bounds_apply_safe_defaults_and_hard_caps(self):
        assert runner._crawl_bounds({}) == (100, 1)
        assert runner._crawl_bounds({"max_pages": 9999, "depth": 99}) == (500, 5)
        assert runner._crawl_bounds({"max_pages": 0, "depth": -1}) == (1, 0)

    def test_same_origin_filter_rejects_credentials_ports_and_non_http(self):
        seed = "http://example.onion/start"
        assert runner._same_origin_url(seed, "../thread") == "http://example.onion/thread"
        assert runner._same_origin_url(seed, "http://other.onion/page") is None
        assert runner._same_origin_url(seed, "http://example.onion:8080/page") is None
        assert runner._same_origin_url(seed, "javascript:alert(1)") is None

    @respx.mock
    def test_seed_recheck_does_not_send_conditional_headers(self, env):
        sid = env.add()
        page = _page(etag='"v1"')
        _ingest()
        env.run(sid, "r1")
        env.run(sid, "r2")
        assert "if-none-match" not in page.calls.last.request.headers
        assert env.source(sid)["etag"] == '"v1"'  # retained for metadata; seed must be re-read to discover links

    @respx.mock
    def test_changed_content_is_ingested_again(self, env):
        sid = env.add()
        page = _page()
        ingest = _ingest()
        env.run(sid, "r1")
        page.mock(return_value=httpx.Response(200, content=HTML.replace(b"<body>", b"<body><p>edited update text</p>"),
                                              headers={"content-type": "text/html"}))
        env.run(sid, "r2")
        assert ingest.call_count == 2          # an updated page is a new version, not a duplicate


# --------------------------------------------------- bug fix: shared dedup

class TestCrossSourceDedup:
    @respx.mock
    def test_identical_content_from_two_sources_is_ingested_once(self, env):
        a, b = env.add(1), env.add(2)
        _page(1)
        _page(2)
        ingest = _ingest()
        first = env.run(a, "r1")
        second = env.run(b, "r2")
        assert ingest.call_count == 1
        assert first["exact_duplicates"] == 0 and first["ingested"] == 1
        assert second["exact_duplicates"] == 1 and second["ingested"] == 0

    @respx.mock
    def test_custom_quality_checker_can_be_injected(self, env):
        from src.quality.validator import InMemoryDedupStore, QualityChecker

        sid = env.add()
        _page()
        _ingest()
        qc = QualityChecker(InMemoryDedupStore())
        runner.run_pipeline_for_source(sid, run_id="r1", checkpoint_store=env.store, quality=qc)
        assert qc.store_stats()["exact_seen"] == 1


# ------------------------------------------- bug fix: failed ingest not lost

class TestIngestFailureDoesNotLoseContent:
    @respx.mock
    def test_cursor_and_etag_not_advanced_when_ingest_fails(self, env):
        sid = env.add()
        _page(etag='"v1"')
        _ingest(503)
        env.run(sid, "r1")
        state = env.source(sid)
        assert state["cursor"] in ({}, None) or "last_content_hash" not in state["cursor"]
        assert state["etag"] is None
        job = env.jobs(sid)[0]
        assert job.state == "failed" and "ingest_failed" in job.error
        assert env.store.get_latest(sid)["status"] == "failed"
        assert runner.get_quality_checker().store_stats() == {"exact_seen": 0, "near_seen": 0}

    @respx.mock
    def test_content_is_retried_and_delivered_on_next_run(self, env):
        sid = env.add()
        page = _page(etag='"v1"')
        ingest = _ingest(503)
        env.run(sid, "r1")
        ingest.mock(return_value=httpx.Response(201))        # backend recovers
        env.run(sid, "r2")
        assert "if-none-match" not in page.calls.last.request.headers   # full re-fetch
        assert ingest.calls.last.response.status_code == 201
        assert runner.get_quality_checker().store_stats()["exact_seen"] == 1
        assert env.source(sid)["cursor"]["last_content_hash"]
        assert env.jobs(sid)[-1].state == "done"

    @respx.mock
    def test_backend_outage_does_not_raise(self, env):
        sid = env.add()
        _page()
        respx.post(INGEST).mock(side_effect=httpx.ConnectError("down"))
        env.run(sid)                      # must not raise -> Celery must not dead-letter the source
        assert env.source(sid)["active"] is True


# ----------------------------------------------- bug fix: redirect + robots

class TestPolicyEnforcedByPipeline:
    @respx.mock
    def test_offsite_redirect_is_not_ingested(self, env):
        sid = env.add()
        respx.get("http://src1.test/page").mock(
            return_value=httpx.Response(302, headers={"location": "http://evil.test/x"})
        )
        evil = respx.get("http://evil.test/x").mock(return_value=httpx.Response(200, content=HTML))
        ingest = _ingest()
        env.run(sid)
        assert not evil.called and not ingest.called
        job = env.jobs(sid)[0]
        assert job.state == "failed" and "redirect_blocked" in job.error
        assert env.source(sid)["failures"] == 1

    @respx.mock
    def test_robots_disallow_stops_the_crawl(self, env):
        sid = env.add(crawl_policy={"respect_robots": True, "rate_ppm": 100_000})
        respx.get("http://src1.test/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
        page = _page()
        ingest = _ingest()
        env.run(sid)
        assert not page.called and not ingest.called
        assert env.jobs(sid)[0].error == "robots_disallowed"

    @respx.mock
    def test_default_policy_respects_robots(self, env):
        s = env.Session()
        sid = RegistryService(s).add_source(
            name="d", url="http://src1.test/page", auth_ref="A", crawl_policy={"rate_ppm": 100_000}
        ).id
        s.close()
        robots = respx.get("http://src1.test/robots.txt").mock(return_value=httpx.Response(404))
        _page()
        _ingest()
        env.run(sid)
        assert robots.called

    @respx.mock
    def test_fetch_failure_marks_job_failed_and_updates_health(self, env):
        sid = env.add()
        respx.get("http://src1.test/page").mock(return_value=httpx.Response(404))
        env.run(sid)
        assert env.jobs(sid)[0].state == "failed"
        assert env.source(sid)["failures"] == 1
        assert env.store.get_latest(sid)["status"] == "failed"


# ------------------------------------------------------------ gate & crashes

class TestGateAndCrash:
    def test_unknown_source_raises(self, env):
        with pytest.raises(ValueError, match="not found"):
            env.run("src_nope")

    def test_unauthorized_source_is_blocked(self, env):
        sid = env.add()
        s = env.Session()
        s.get(Source, sid).is_authorized = False
        s.commit()
        s.close()
        with pytest.raises(AuthorizationError):
            env.run(sid)
        assert env.jobs(sid) == []

    @respx.mock
    def test_crash_marks_job_failed_and_keeps_resumable_checkpoint(self, env, monkeypatch):
        sid = env.add()
        _page()
        monkeypatch.setattr(runner, "normalize", MagicMock(side_effect=RuntimeError("kaboom")))
        with pytest.raises(RuntimeError, match="kaboom"):
            env.run(sid)
        job = env.jobs(sid)[0]
        assert job.state == "failed" and "kaboom" in job.error
        assert env.store.get_latest(sid)["status"] == "running"     # resumable
        assert len(env.store.list_interrupted()) == 1

    @respx.mock
    def test_invalid_record_is_dropped_but_state_advances(self, env):
        sid = env.add()
        _page(body=b"<html></html>")
        ingest = _ingest()
        env.run(sid)
        assert not ingest.called
        assert env.jobs(sid)[0].state == "done"


# ------------------------------------------------------------- dead-letter

class TestMarkDead:
    def test_deactivates_source_and_marks_latest_job_dead(self, env):
        sid = env.add()
        s = env.Session()
        RegistryService(s).create_job(sid, "r1")
        s.close()
        runner.mark_source_dead(sid, "boom")
        state = env.source(sid)
        assert state["active"] is False and state["health"] == "unavailable"
        job = env.jobs(sid)[0]
        assert job.state == "dead" and job.error == "boom"

    def test_unknown_source_is_a_noop(self, env):
        runner.mark_source_dead("src_missing", "x")


# ------------------------------------------------------------- health probes

class TestProbe:
    @respx.mock
    def test_healthy_probe_does_not_touch_last_crawl_at(self, env):
        sid = env.add()
        respx.head("http://src1.test/page").mock(return_value=httpx.Response(200))
        out = runner.probe_source_health(sid)
        assert out["health"] == "healthy"
        assert env.source(sid)["last_crawl_at"] is None

    @respx.mock
    def test_head_405_falls_back_to_get(self, env):
        sid = env.add()
        respx.head("http://src1.test/page").mock(return_value=httpx.Response(405))
        get = respx.get("http://src1.test/page").mock(return_value=httpx.Response(200))
        assert runner.probe_source_health(sid)["health"] == "healthy" and get.called

    @respx.mock
    def test_error_status_and_network_error_degrade(self, env):
        sid = env.add()
        respx.head("http://src1.test/page").mock(return_value=httpx.Response(500))
        assert runner.probe_source_health(sid)["health"] == "degraded"
        respx.head("http://src1.test/page").mock(side_effect=httpx.ConnectError("x"))
        runner.probe_source_health(sid)
        runner.probe_source_health(sid)
        assert env.source(sid)["health"] == "unavailable"

    @respx.mock
    def test_recovery_after_unavailable(self, env):
        sid = env.add()
        head = respx.head("http://src1.test/page").mock(side_effect=httpx.ConnectError("x"))
        for _ in range(3):
            runner.probe_source_health(sid)
        head.mock(return_value=httpx.Response(200))
        assert runner.probe_source_health(sid)["health"] == "recovered"

    def test_unknown_and_unauthorized_sources(self, env):
        assert runner.probe_source_health("nope") == {"error": "not_found"}
        sid = env.add()
        s = env.Session()
        s.get(Source, sid).is_authorized = False
        s.commit()
        s.close()
        assert runner.probe_source_health(sid)["error"] == "not_authorized"


# ----------------------------------------------------------------- scheduler

class TestScheduler:
    @pytest.fixture
    def enqueue(self, monkeypatch):
        import src.crawler.queue as q

        mock = MagicMock()
        monkeypatch.setattr(q.crawl_source, "apply_async", mock)
        return mock

    def test_only_due_sources_are_enqueued(self, env, enqueue):
        due, fresh = env.add(1), env.add(2)
        s = env.Session()
        s.get(Source, fresh).last_crawl_at = datetime.now(UTC)
        s.commit()
        s.close()
        out = runner.schedule_due_sources()
        assert out["enqueued"] == 1
        assert enqueue.call_args.kwargs["kwargs"]["source_id"] == due
        assert enqueue.call_args.kwargs["queue"] == "crawl"

    def test_frequency_elapsed_makes_source_due_again(self, env, enqueue):
        sid = env.add(crawl_frequency_seconds=60)
        s = env.Session()
        s.get(Source, sid).last_crawl_at = datetime.now(UTC) - timedelta(seconds=120)
        s.commit()
        s.close()
        assert runner.schedule_due_sources()["enqueued"] == 1

    def test_unavailable_and_busy_and_unauthorized_are_skipped(self, env, enqueue):
        down, busy, unauth, ok = env.add(1), env.add(2), env.add(3), env.add(4)
        s = env.Session()
        s.get(Source, down).health_status = "unavailable"
        s.get(Source, unauth).is_authorized = False
        s.commit()
        RegistryService(s).create_job(busy, "r")
        s.close()
        out = runner.schedule_due_sources()
        assert (out["enqueued"], out["skipped_unavailable"], out["skipped_busy"]) == (1, 1, 1)
        assert enqueue.call_args.kwargs["kwargs"]["source_id"] == ok

    def test_health_sweep_probes_only_unavailable_queueable_sources(self, env, monkeypatch):
        import src.crawler.queue as q

        probe = MagicMock()
        monkeypatch.setattr(q.health_check_source, "apply_async", probe)
        down, healthy = env.add(1), env.add(2)
        s = env.Session()
        s.get(Source, down).health_status = "unavailable"
        s.commit()
        s.close()
        assert runner.schedule_health_probes() == {"probes": 1}
        assert probe.call_args.kwargs["args"] == [down]
        assert healthy  # silence unused warning


# --------------------------------------------------------------- singletons

class TestSingletons:
    def test_quality_checker_is_shared(self):
        assert runner.get_quality_checker() is runner.get_quality_checker()

    def test_default_checkpoint_store_is_created_once(self, tmp_path, monkeypatch):
        monkeypatch.setattr(runner.settings, "crawl_checkpoint_db", str(tmp_path / "d" / "cp.db"))
        a = runner._get_default_checkpoint_store()
        assert a is runner._get_default_checkpoint_store()
        a.close()
