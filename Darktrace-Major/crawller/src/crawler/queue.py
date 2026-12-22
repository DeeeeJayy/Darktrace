"""
Celery app + task definitions for the crawl queue.

Tasks:
- crawl_source: fetch one source URL, run full pipeline, ingest result
- health_check_source: probe one source and update health state
- run_scheduler: scan registry for due sources, enqueue crawl tasks
- run_health_sweep: probe unavailable sources so they can recover

Celery beat runs ``run_scheduler`` every SCHEDULER_INTERVAL_S and
``run_health_sweep`` every HEALTH_CHECK_INTERVAL seconds.
"""
from __future__ import annotations

import uuid
from typing import Any

from celery import Celery
from celery.utils.log import get_task_logger

from src.shared.config import settings

celery_app = Celery(
    "cyart_m2",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    worker_concurrency=settings.crawl_concurrency,
    broker_connection_retry_on_startup=True,
    result_expires=86400,
    task_soft_time_limit=settings.request_timeout * (settings.max_retries + 1) + 120,
    task_time_limit=settings.request_timeout * (settings.max_retries + 1) + 180,
    task_routes={
        "src.crawler.queue.crawl_source": {"queue": "crawl"},
        "src.crawler.queue.health_check_source": {"queue": "health"},
        "src.crawler.queue.run_scheduler": {"queue": "scheduler"},
        "src.crawler.queue.run_health_sweep": {"queue": "scheduler"},
    },
    beat_schedule={
        "scheduler": {
            "task": "src.crawler.queue.run_scheduler",
            "schedule": float(settings.scheduler_interval_s),
        },
        "health-sweep": {
            "task": "src.crawler.queue.run_health_sweep",
            "schedule": float(settings.health_check_interval),
        },
    },
)

logger = get_task_logger(__name__)


def retry_countdown(retries: int) -> int:
    """Exponential backoff in seconds for the given retry number."""
    return int(settings.retry_backoff_base ** retries)


@celery_app.task(
    bind=True,
    name="src.crawler.queue.crawl_source",
    max_retries=settings.max_retries,
)
def crawl_source(self, source_id: str, run_id: str | None = None) -> dict[str, Any]:
    """Full pipeline task for one source.

    On failure the task is retried with exponential backoff. Once the retry
    budget is exhausted the source is dead-lettered (deactivated) and the
    original error is re-raised.
    """
    from src.pipeline.runner import mark_source_dead, run_pipeline_for_source
    from src.registry.service import AuthorizationError

    run_id = run_id or str(uuid.uuid4())[:8]
    logger.info("[%s] crawl_source start: %s", run_id, source_id)

    try:
        result = run_pipeline_for_source(source_id=source_id, run_id=run_id)
        logger.info("[%s] crawl_source done: %s -> %s", run_id, source_id, result)
        return result
    except AuthorizationError:
        # Not retryable: a source without authorization must never be crawled.
        logger.error("[%s] crawl_source unauthorized: %s", run_id, source_id)
        raise
    except Exception as exc:
        logger.error("[%s] crawl_source error: %s: %s", run_id, source_id, exc)
        if self.request.retries >= self.max_retries:
            # Retry budget exhausted -> dead-letter the source, then surface the error.
            mark_source_dead(source_id=source_id, error=str(exc))
            raise
        raise self.retry(exc=exc, countdown=retry_countdown(self.request.retries)) from exc


@celery_app.task(name="src.crawler.queue.health_check_source")
def health_check_source(source_id: str) -> dict[str, Any]:
    """Probe a source and update its health state."""
    from src.pipeline.runner import probe_source_health
    return probe_source_health(source_id=source_id)


@celery_app.task(name="src.crawler.queue.run_scheduler")
def run_scheduler() -> dict[str, Any]:
    """Scan registry for due sources and enqueue crawl tasks."""
    from src.pipeline.runner import schedule_due_sources
    return schedule_due_sources()


@celery_app.task(name="src.crawler.queue.run_health_sweep")
def run_health_sweep() -> dict[str, Any]:
    """Probe every unavailable source so it can recover."""
    from src.pipeline.runner import schedule_health_probes
    return schedule_health_probes()
