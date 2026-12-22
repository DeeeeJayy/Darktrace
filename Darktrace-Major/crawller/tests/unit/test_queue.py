"""Celery tasks: retry/dead-letter behaviour, routing and beat schedule."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from celery.exceptions import Retry

import src.pipeline.runner as runner
from src.crawler import queue as q
from src.registry.service import AuthorizationError
from src.shared.config import settings


@pytest.fixture(autouse=True)
def eager():
    """Run tasks in-process (no broker). Celery's config object does not support
    monkeypatch deletion, so set and restore the two flags explicitly."""
    conf = q.celery_app.conf
    conf.update(task_always_eager=True, task_eager_propagates=True)
    yield
    conf.update(task_always_eager=False, task_eager_propagates=False)


@pytest.fixture
def dead(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(runner, "mark_source_dead", mock)
    return mock


class TestCrawlSourceTask:
    def test_success_returns_pipeline_metrics(self, monkeypatch, dead):
        monkeypatch.setattr(runner, "run_pipeline_for_source", lambda **kw: {"ingested": 1, **kw})
        out = q.crawl_source.apply(args=["src_1"], kwargs={"run_id": "r1"}).get()
        assert out["ingested"] == 1 and out["source_id"] == "src_1" and out["run_id"] == "r1"
        dead.assert_not_called()

    def test_run_id_generated_when_missing(self, monkeypatch, dead):
        monkeypatch.setattr(runner, "run_pipeline_for_source", lambda **kw: kw)
        assert q.crawl_source.apply(args=["src_1"]).get()["run_id"]

    def test_final_failed_attempt_dead_letters_the_source(self, monkeypatch, dead):
        """Regression: mark_source_dead used to be unreachable (Celery re-raises the
        original error once retries are exhausted)."""
        pipeline = MagicMock(side_effect=RuntimeError("boom"))
        monkeypatch.setattr(runner, "run_pipeline_for_source", pipeline)
        with pytest.raises(RuntimeError, match="boom"):
            q.crawl_source.apply(args=["src_dead"], retries=settings.max_retries, throw=True)
        dead.assert_called_once_with(source_id="src_dead", error="boom")

    @pytest.mark.parametrize("attempt", range(settings.max_retries))
    def test_earlier_failures_schedule_a_backoff_retry_without_dead_lettering(
        self, monkeypatch, dead, attempt
    ):
        monkeypatch.setattr(runner, "run_pipeline_for_source", MagicMock(side_effect=RuntimeError("blip")))
        with pytest.raises(Retry) as info:
            q.crawl_source.apply(args=["src_x"], retries=attempt, throw=True)
        assert info.value.when == q.retry_countdown(attempt)
        dead.assert_not_called()

    def test_eager_end_to_end_retry_then_success(self, monkeypatch, dead):
        pipeline = MagicMock(side_effect=[RuntimeError("blip"), {"ingested": 1}])
        monkeypatch.setattr(runner, "run_pipeline_for_source", pipeline)
        q.celery_app.conf.update(task_eager_propagates=False)
        result = q.crawl_source.apply(args=["src_ok"])
        assert result.get() == {"ingested": 1} and pipeline.call_count == 2
        dead.assert_not_called()

    def test_unauthorized_source_is_not_retried_or_dead_lettered(self, monkeypatch, dead):
        pipeline = MagicMock(side_effect=AuthorizationError("no auth"))
        monkeypatch.setattr(runner, "run_pipeline_for_source", pipeline)
        with pytest.raises(AuthorizationError):
            q.crawl_source.apply(args=["src_x"], throw=True)
        assert pipeline.call_count == 1
        dead.assert_not_called()


class TestOtherTasks:
    def test_health_check_delegates(self, monkeypatch):
        monkeypatch.setattr(runner, "probe_source_health", lambda source_id: {"health": "ok", "id": source_id})
        assert q.health_check_source.apply(args=["s1"]).get() == {"health": "ok", "id": "s1"}

    def test_scheduler_delegates(self, monkeypatch):
        monkeypatch.setattr(runner, "schedule_due_sources", lambda: {"enqueued": 2})
        assert q.run_scheduler.apply().get() == {"enqueued": 2}

    def test_health_sweep_delegates(self, monkeypatch):
        monkeypatch.setattr(runner, "schedule_health_probes", lambda: {"probes": 3})
        assert q.run_health_sweep.apply().get() == {"probes": 3}


class TestConfiguration:
    def test_backoff_is_exponential(self, monkeypatch):
        monkeypatch.setattr(settings, "retry_backoff_base", 2.0)
        assert [q.retry_countdown(n) for n in range(4)] == [1, 2, 4, 8]

    def test_beat_schedule_uses_settings(self):
        sched = q.celery_app.conf.beat_schedule
        assert sched["scheduler"]["task"] == "src.crawler.queue.run_scheduler"
        assert sched["scheduler"]["schedule"] == float(settings.scheduler_interval_s)
        assert sched["health-sweep"]["task"] == "src.crawler.queue.run_health_sweep"
        assert sched["health-sweep"]["schedule"] == float(settings.health_check_interval)

    def test_worker_and_serialization_settings(self):
        conf = q.celery_app.conf
        assert conf.worker_concurrency == settings.crawl_concurrency
        assert conf.task_acks_late and conf.task_reject_on_worker_lost
        assert list(conf.accept_content) == ["json"]
        assert conf.task_time_limit > conf.task_soft_time_limit

    def test_every_task_is_routed(self):
        routes = q.celery_app.conf.task_routes
        for task in (q.crawl_source, q.health_check_source, q.run_scheduler, q.run_health_sweep):
            assert task.name in routes
        assert q.crawl_source.max_retries == settings.max_retries
