"""Registry: URL validation, policy defaults, due-source selection, active jobs."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.registry.db import Base
from src.registry.models import CrawlJob
from src.registry.service import (
    DEFAULT_CRAWL_POLICY,
    AuthorizationError,
    RegistryService,
    validate_source_url,
)


@pytest.fixture
def svc():
    from sqlalchemy.pool import StaticPool

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    session = sessionmaker(bind=eng)()
    yield RegistryService(session)
    session.close()
    eng.dispose()


def _add(svc, n=1, **kw):
    return svc.add_source(name=f"S{n}", url=f"http://h{n}.test/x", auth_ref="AUTH", **kw)


class TestValidation:
    @pytest.mark.parametrize("url", ["", "ftp://a.test/x", "file:///etc/passwd", "/relative",
                                     "http://", "javascript:alert(1)"])
    def test_bad_urls_rejected(self, url):
        with pytest.raises(ValueError):
            validate_source_url(url)

    @pytest.mark.parametrize("url", ["http://a.test/x", "https://a.test:8443/p?q=1"])
    def test_good_urls_accepted(self, url):
        assert validate_source_url(url) == url

    def test_add_source_rejects_bad_url(self, svc):
        with pytest.raises(ValueError):
            svc.add_source(name="x", url="ftp://a.test", auth_ref="AUTH")

    def test_add_source_rejects_bad_frequency(self, svc):
        with pytest.raises(ValueError):
            _add(svc, crawl_frequency_seconds=0)

    def test_auth_gate_still_enforced(self, svc):
        with pytest.raises(AuthorizationError):
            svc.add_source(name="x", url="http://a.test/x", auth_ref="")

    def test_partial_policy_keeps_robots_on(self, svc):
        src = _add(svc, crawl_policy={"rate_ppm": 5})
        assert src.crawl_policy["rate_ppm"] == 5
        assert src.crawl_policy["respect_robots"] is True
        assert src.crawl_policy["timeout_s"] == DEFAULT_CRAWL_POLICY["timeout_s"]

    def test_policy_can_explicitly_disable_robots(self, svc):
        assert _add(svc, crawl_policy={"respect_robots": False}).crawl_policy["respect_robots"] is False


class TestDueSources:
    def test_never_crawled_is_due(self, svc):
        src = _add(svc)
        assert svc.is_due(src)
        assert [s.id for s in svc.list_due_sources()] == [src.id]

    def test_recently_crawled_not_due_until_frequency_elapses(self, svc):
        src = _add(svc, crawl_frequency_seconds=600)
        now = datetime.now(UTC)
        src.last_crawl_at = now - timedelta(seconds=100)
        assert not svc.is_due(src, now) and svc.list_due_sources(now) == []
        assert svc.is_due(src, now + timedelta(seconds=500))
        assert len(svc.list_due_sources(now + timedelta(seconds=500))) == 1

    def test_naive_datetimes_from_sqlite_are_handled(self, svc):
        src = _add(svc, crawl_frequency_seconds=60)
        src.last_crawl_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)   # naive
        assert svc.is_due(src)

    def test_unauthorized_or_inactive_never_due(self, svc):
        a, b = _add(svc, 1), _add(svc, 2)
        a.is_authorized = False
        b.is_active = False
        svc._db.commit()
        assert svc.list_due_sources() == []


class TestActiveJobs:
    def test_queued_or_running_job_blocks(self, svc):
        src = _add(svc)
        assert not svc.has_active_job(src.id)
        job = svc.create_job(src.id, "run1")
        assert svc.has_active_job(src.id)
        svc.update_job(job.id, state="running")
        assert svc.has_active_job(src.id)

    def test_finished_job_does_not_block(self, svc):
        src = _add(svc)
        job = svc.create_job(src.id, "run1")
        svc.update_job(job.id, state="done")
        assert not svc.has_active_job(src.id)

    def test_abandoned_job_does_not_block_forever(self, svc):
        src = _add(svc)
        job = svc.create_job(src.id, "run1")
        job.created_at = datetime.now(UTC) - timedelta(hours=5)
        svc._db.commit()
        assert not svc.has_active_job(src.id, stale_after_s=3600)
        assert svc.has_active_job(src.id, stale_after_s=10 * 3600)

    def test_other_sources_jobs_ignored(self, svc):
        a, b = _add(svc, 1), _add(svc, 2)
        svc.create_job(a.id, "r")
        assert not svc.has_active_job(b.id)
        assert svc._db.query(CrawlJob).count() == 1


class TestProbeDoesNotTouchCrawlTime:
    def test_touch_crawl_false_leaves_last_crawl_at(self, svc):
        src = _add(svc)
        svc.update_health(src.id, success=True, response_ms=5, touch_crawl=False)
        assert src.last_crawl_at is None and src.last_success_at is not None
        svc.update_health(src.id, success=True, response_ms=5)
        assert src.last_crawl_at is not None
