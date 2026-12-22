"""Dedup stores (memory + Redis) and QualityChecker integration."""
from __future__ import annotations

import threading
from datetime import UTC, datetime

import fakeredis
import pytest

from src.quality import validator
from src.quality.validator import (
    InMemoryDedupStore,
    QualityChecker,
    RedisDedupStore,
    build_dedup_store,
    simhash_hex,
)
from src.shared.config import settings
from src.shared.models import NormalizedRecord, RecordProvenance

TEXT = "the quick brown fox jumps over the lazy dog " * 12
NEAR_TEXT = TEXT + "extra"


def _record(content: str, url: str, sha: str, rid: str) -> NormalizedRecord:
    return NormalizedRecord(
        record_id=rid, source="src", url=url, content=content,
        provenance=RecordProvenance(
            source_id="src", source_url=url, fetched_url=url,
            fetch_time=datetime.now(UTC), crawl_run_id="run",
            http_status=200, content_hash_sha256=sha,
        ),
    )


@pytest.fixture(params=["memory", "redis"])
def store(request):
    if request.param == "memory":
        return InMemoryDedupStore()
    return RedisDedupStore(fakeredis.FakeRedis(), near_window=5)


class TestStoreContract:
    def test_register_exact_is_first_come(self, store):
        assert store.register_exact("h1", "r1") is None
        assert store.register_exact("h1", "r2") == "r1"
        assert store.has_exact("h1") and not store.has_exact("h2")
        assert store.get_exact_id("h1") == "r1"

    def test_add_exact(self, store):
        store.add_exact("h9", "r9")
        assert store.get_exact_id("h9") == "r9"

    def test_near_match_and_exclude_same_url(self, store):
        sh = simhash_hex(TEXT)
        store.add_near(sh, "r1", "http://x/1")
        assert store.find_near(sh) == "r1"
        assert store.find_near(sh, exclude_url="http://x/1") is None
        assert store.find_near(sh, exclude_url="http://x/other") == "r1"
        assert store.find_near(simhash_hex("totally different words here " * 10)) is None

    def test_stats(self, store):
        store.register_exact("h1", "r1")
        store.add_near(simhash_hex(TEXT), "r1", "u")
        assert store.stats() == {"exact_seen": 1, "near_seen": 1}


class TestMemoryBounds:
    def test_exact_lru_eviction(self):
        s = InMemoryDedupStore(max_exact=2)
        s.register_exact("a", "1")
        s.register_exact("b", "2")
        s.register_exact("a", "x")      # touch a -> b is now oldest
        s.register_exact("c", "3")
        assert s.has_exact("a") and s.has_exact("c") and not s.has_exact("b")
        s.add_exact("d", "4")
        s.add_exact("e", "5")
        assert s.stats()["exact_seen"] == 2

    def test_near_window_is_sliding(self):
        s = InMemoryDedupStore(near_window=2)
        for i in range(4):
            s.add_near(f"{i:016x}", f"r{i}", None)
        assert s.stats()["near_seen"] == 2

    def test_register_exact_is_atomic_across_threads(self):
        s = InMemoryDedupStore()
        winners: list[str | None] = []
        barrier = threading.Barrier(8)

        def work(i: int):
            barrier.wait()
            winners.append(s.register_exact("same", f"r{i}"))

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert winners.count(None) == 1


class TestRedisSpecific:
    def test_near_list_is_capped(self):
        r = fakeredis.FakeRedis()
        s = RedisDedupStore(r, near_window=3)
        for i in range(10):
            s.add_near(f"{i:016x}", f"r{i}", None)
        assert r.llen("m2:dedup:near") == 3

    def test_exact_keys_expire(self):
        r = fakeredis.FakeRedis()
        s = RedisDedupStore(r, ttl_s=60)
        s.add_exact("h", "r")
        assert 0 < r.ttl("m2:dedup:exact:h") <= 60

    def test_state_shared_between_store_instances(self):
        r = fakeredis.FakeRedis()
        a, b = RedisDedupStore(r), RedisDedupStore(r)
        assert a.register_exact("h", "worker-a") is None
        assert b.register_exact("h", "worker-b") == "worker-a"


class TestFactory:
    def test_memory_default(self, monkeypatch):
        monkeypatch.setattr(settings, "dedup_backend", "memory")
        assert isinstance(build_dedup_store(), InMemoryDedupStore)

    def test_redis_backend(self, monkeypatch):
        monkeypatch.setattr(settings, "dedup_backend", "redis")
        monkeypatch.setattr("redis.Redis.from_url", lambda url: fakeredis.FakeRedis())
        assert isinstance(build_dedup_store(), RedisDedupStore)


class TestQualityCheckerWithStores:
    def test_exact_duplicate_across_checkers_sharing_a_store(self, store):
        a, b = QualityChecker(store), QualityChecker(store)
        r1 = a.check(_record(TEXT, "http://s1/p", "f" * 64, "r1"))
        r2 = b.check(_record(TEXT, "http://s2/p", "f" * 64, "r2"))
        assert not r1.is_duplicate
        assert r2.is_duplicate and r2.duplicate_type == "exact" and r2.duplicate_of == "r1"

    def test_near_duplicate_from_other_url_is_flagged(self, store):
        qc = QualityChecker(store)
        qc.check(_record(TEXT, "http://s1/p", "a" * 64, "r1"))
        res = qc.check(_record(NEAR_TEXT, "http://s2/p", "b" * 64, "r2"))
        assert res.is_duplicate and res.duplicate_type == "near"

    def test_updated_version_of_same_url_is_not_a_duplicate(self, store):
        qc = QualityChecker(store)
        qc.check(_record(TEXT, "http://s1/p", "a" * 64, "r1"))
        res = qc.check(_record(NEAR_TEXT, "http://s1/p", "b" * 64, "r2"))
        assert not res.is_duplicate

    def test_default_store_is_in_memory(self):
        assert isinstance(QualityChecker()._store, InMemoryDedupStore)
        assert validator.NEAR_DUP_THRESHOLD == 3


class TestRelease:
    def test_release_lets_a_failed_delivery_be_retried(self, store):
        qc = QualityChecker(store)
        first = qc.check(_record(TEXT, "http://s1/p", "c" * 64, "r1"))
        assert not first.is_duplicate
        qc.release(first.record)                       # delivery failed
        retry = qc.check(_record(TEXT, "http://s1/p", "c" * 64, "r2"))
        assert not retry.is_duplicate                  # not mistaken for a duplicate
        assert store.stats() == {"exact_seen": 1, "near_seen": 1}

    def test_release_only_removes_own_fingerprints(self, store):
        qc = QualityChecker(store)
        owner = qc.check(_record(TEXT, "http://s1/p", "d" * 64, "owner"))
        dup = qc.check(_record(TEXT, "http://s2/p", "d" * 64, "dup"))
        assert dup.is_duplicate
        qc.release(dup.record)                         # releasing the duplicate must not free the owner's hash
        assert store.get_exact_id("d" * 64) == "owner"
        assert owner.record.record_id == "owner"
