"""Shared pytest fixtures."""
from __future__ import annotations

import pytest
from tenacity import wait_none

import src.pipeline.runner as runner_mod
from src.crawler.engine import RateLimiter


@pytest.fixture(autouse=True)
def _isolate_runner_state():
    """The runner keeps process-wide singletons (dedup store, checkpoint store,
    HTTP clients). Reset them around every test so no state leaks between tests,
    and remove retry back-off sleeps so failure-path tests are fast."""
    runner_mod._quality_checker = None
    runner_mod._checkpoint_store = None
    engine = runner_mod.CrawlEngine(wait=wait_none())
    engine._rate_limiter = RateLimiter(10_000_000)   # no real sleeping between fetches
    runner_mod._crawl_engine = engine
    runner_mod._ingest_client = runner_mod.BackendIngestionClient(wait=wait_none())
    yield
    runner_mod._ingest_client.close()
    runner_mod._quality_checker = None
    runner_mod._checkpoint_store = None
