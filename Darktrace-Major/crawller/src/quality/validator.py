"""
Quality stage: validation + exact/near-duplicate detection.

Exact dedup  : SHA-256 of raw bytes (from provenance)
Near-dedup   : SimHash of normalized content text
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Protocol

from src.shared.config import settings
from src.shared.logging import get_logger
from src.shared.models import NormalizedRecord

log = get_logger(__name__)

# SimHash bit width
SIMHASH_BITS = 64
# Hamming distance threshold for near-duplicate
NEAR_DUP_THRESHOLD = 3


# -----------------------------------------------------------------------
# SimHash implementation (no C extension required)
# -----------------------------------------------------------------------

def _tokenize(text: str) -> list[str]:
    """Split on whitespace into tokens, lowercase."""
    return re.findall(r"\w+", text.lower())


def _simhash(text: str, bits: int = SIMHASH_BITS) -> int:
    """Compute SimHash fingerprint of text."""
    tokens = _tokenize(text)
    if not tokens:
        return 0

    v = [0] * bits
    for token in tokens:
        h = int(hashlib.md5(token.encode()).hexdigest(), 16)
        for i in range(bits):
            bit = (h >> i) & 1
            v[i] += 1 if bit else -1

    result = 0
    for i in range(bits):
        if v[i] > 0:
            result |= 1 << i
    return result


def simhash_hex(text: str) -> str:
    return format(_simhash(text), "016x")


def hamming_distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def hamming_distance_hex(h1: str, h2: str) -> int:
    return hamming_distance(int(h1, 16), int(h2, 16))


# -----------------------------------------------------------------------
# Dedup stores
# -----------------------------------------------------------------------

class DedupStore(Protocol):
    def has_exact(self, sha256: str) -> bool: ...
    def get_exact_id(self, sha256: str) -> str | None: ...
    def add_exact(self, sha256: str, record_id: str) -> None: ...
    def register_exact(self, sha256: str, record_id: str) -> str | None: ...
    def find_near(self, simhash_val: str, exclude_url: str | None = None) -> str | None: ...
    def add_near(self, simhash_val: str, record_id: str, url: str | None = None) -> None: ...
    def discard(self, sha256: str | None, simhash_val: str | None, record_id: str) -> None: ...
    def stats(self) -> dict[str, int]: ...


@dataclass
class InMemoryDedupStore:
    """
    Thread-safe, bounded in-process dedup store (one per worker process).

    - exact hashes: LRU, at most ``max_exact`` entries
    - near fingerprints: sliding window of the most recent ``near_window`` entries
    Use :class:`RedisDedupStore` when several worker processes must share state.
    """
    max_exact: int = 100_000
    near_window: int = 10_000
    _exact: OrderedDict[str, str] = field(default_factory=OrderedDict)  # sha256 -> record_id
    _near: deque[tuple[int, str, str | None]] = field(init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        self._near = deque(maxlen=self.near_window)

    def has_exact(self, sha256: str) -> bool:
        with self._lock:
            return sha256 in self._exact

    def get_exact_id(self, sha256: str) -> str | None:
        with self._lock:
            return self._exact.get(sha256)

    def add_exact(self, sha256: str, record_id: str) -> None:
        with self._lock:
            self._exact[sha256] = record_id
            self._exact.move_to_end(sha256)
            while len(self._exact) > self.max_exact:
                self._exact.popitem(last=False)

    def register_exact(self, sha256: str, record_id: str) -> str | None:
        """Atomically register ``sha256``; return the existing record id if already seen."""
        with self._lock:
            existing = self._exact.get(sha256)
            if existing is not None:
                self._exact.move_to_end(sha256)
                return existing
            self._exact[sha256] = record_id
            while len(self._exact) > self.max_exact:
                self._exact.popitem(last=False)
            return None

    def find_near(self, simhash_val: str, exclude_url: str | None = None) -> str | None:
        """Return record_id of nearest duplicate if within threshold, else None.

        Entries from ``exclude_url`` are ignored: a new version of the same page
        is an update, not a duplicate.
        """
        sh = int(simhash_val, 16)
        with self._lock:
            snapshot = list(self._near)
        for existing_sh, rid, url in snapshot:
            if exclude_url is not None and url == exclude_url:
                continue
            if hamming_distance(sh, existing_sh) <= NEAR_DUP_THRESHOLD:
                return rid
        return None

    def add_near(self, simhash_val: str, record_id: str, url: str | None = None) -> None:
        with self._lock:
            self._near.append((int(simhash_val, 16), record_id, url))

    def discard(self, sha256: str | None, simhash_val: str | None, record_id: str) -> None:
        """Forget a record (only if it is the one that registered the fingerprints)."""
        with self._lock:
            if sha256 and self._exact.get(sha256) == record_id:
                del self._exact[sha256]
            if simhash_val is not None:
                self._near = deque((e for e in self._near if e[1] != record_id), maxlen=self.near_window)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"exact_seen": len(self._exact), "near_seen": len(self._near)}


class RedisDedupStore:
    """Redis-backed dedup store shared by all worker processes.

    Exact hashes are ``SET NX`` keys with a TTL (atomic across workers); near
    fingerprints live in a capped list scanned on lookup.
    """

    def __init__(
        self,
        client: Any,
        *,
        prefix: str = "m2:dedup",
        ttl_s: int = 30 * 86400,
        near_window: int = 10_000,
    ) -> None:
        self._r = client
        self._prefix = prefix
        self._ttl = ttl_s
        self._near_window = near_window

    def _exact_key(self, sha256: str) -> str:
        return f"{self._prefix}:exact:{sha256}"

    @property
    def _near_key(self) -> str:
        return f"{self._prefix}:near"

    def has_exact(self, sha256: str) -> bool:
        return bool(self._r.exists(self._exact_key(sha256)))

    def get_exact_id(self, sha256: str) -> str | None:
        val = self._r.get(self._exact_key(sha256))
        return val.decode() if isinstance(val, bytes) else val

    def add_exact(self, sha256: str, record_id: str) -> None:
        self._r.set(self._exact_key(sha256), record_id, ex=self._ttl)

    def register_exact(self, sha256: str, record_id: str) -> str | None:
        if self._r.set(self._exact_key(sha256), record_id, nx=True, ex=self._ttl):
            return None
        return self.get_exact_id(sha256)

    def find_near(self, simhash_val: str, exclude_url: str | None = None) -> str | None:
        sh = int(simhash_val, 16)
        for raw in self._r.lrange(self._near_key, 0, -1):
            text = raw.decode() if isinstance(raw, bytes) else raw
            hex_val, rid, url = json.loads(text)
            if exclude_url is not None and url == exclude_url:
                continue
            if hamming_distance(sh, int(hex_val, 16)) <= NEAR_DUP_THRESHOLD:
                return rid
        return None

    def add_near(self, simhash_val: str, record_id: str, url: str | None = None) -> None:
        pipe = self._r.pipeline()
        pipe.lpush(self._near_key, json.dumps([simhash_val, record_id, url]))
        pipe.ltrim(self._near_key, 0, self._near_window - 1)
        pipe.execute()

    def discard(self, sha256: str | None, simhash_val: str | None, record_id: str) -> None:
        if sha256 and self.get_exact_id(sha256) == record_id:
            self._r.delete(self._exact_key(sha256))
        if simhash_val is not None:
            for raw in self._r.lrange(self._near_key, 0, -1):
                text = raw.decode() if isinstance(raw, bytes) else raw
                if json.loads(text)[1] == record_id:
                    self._r.lrem(self._near_key, 0, raw)

    def stats(self) -> dict[str, int]:
        exact = sum(1 for _ in self._r.scan_iter(match=f"{self._prefix}:exact:*", count=1000))
        return {"exact_seen": exact, "near_seen": int(self._r.llen(self._near_key))}


def build_dedup_store() -> DedupStore:
    """Create the dedup store selected by ``settings.dedup_backend``."""
    if settings.dedup_backend == "redis":
        import redis

        return RedisDedupStore(
            redis.Redis.from_url(settings.redis_url),
            near_window=settings.dedup_near_window,
        )
    return InMemoryDedupStore(
        max_exact=settings.dedup_max_entries, near_window=settings.dedup_near_window
    )


# -----------------------------------------------------------------------
# Validation rules
# -----------------------------------------------------------------------

REQUIRED_FIELDS = ["source", "url", "content"]
MIN_CONTENT_LENGTH = 10
MAX_URL_LENGTH = 2048


def validate_record(record: NormalizedRecord) -> list[str]:
    """Return list of validation error strings (empty = valid)."""
    errors: list[str] = []

    for f in REQUIRED_FIELDS:
        val = getattr(record, f, None)
        if not val:
            errors.append(f"missing_required_field:{f}")

    if record.url and len(record.url) > MAX_URL_LENGTH:
        errors.append("url_too_long")

    if record.content and len(record.content.strip()) < MIN_CONTENT_LENGTH:
        errors.append(f"content_too_short:{len(record.content.strip())}")

    if not record.provenance.fetch_time:
        errors.append("missing_fetch_time")

    if not record.provenance.crawl_run_id:
        errors.append("missing_crawl_run_id")

    return errors


# -----------------------------------------------------------------------
# Quality checker
# -----------------------------------------------------------------------

@dataclass
class QualityResult:
    record: NormalizedRecord
    validation_errors: list[str]
    is_valid: bool
    is_duplicate: bool
    duplicate_of: str | None
    duplicate_type: str | None  # "exact" | "near" | None


class QualityChecker:
    def __init__(self, dedup_store: DedupStore | None = None) -> None:
        self._store: DedupStore = dedup_store if dedup_store is not None else InMemoryDedupStore()

    def check(self, record: NormalizedRecord) -> QualityResult:
        """Validate, fingerprint, and check for duplicates."""
        # 1. Validate
        errors = validate_record(record)
        errors.extend(record.validation_errors)  # carry forward normalization errors
        is_valid = len(errors) == 0

        # 2. Exact dedup via SHA-256 of raw bytes
        sha256 = record.provenance.content_hash_sha256
        is_exact_dup = False
        dup_of: str | None = None
        dup_type: str | None = None

        if sha256:
            existing = self._store.register_exact(sha256, record.record_id)
            if existing is not None:
                is_exact_dup = True
                dup_of = existing
                dup_type = "exact"
                log.info("dedup_exact", record_id=record.record_id, duplicate_of=dup_of)

        # 3. Near-dedup via SimHash of content
        sh_hex = simhash_hex(record.content)
        record.content_simhash = sh_hex

        if not is_exact_dup:
            near_dup_id = self._store.find_near(sh_hex, exclude_url=record.url)
            if near_dup_id:
                dup_of = near_dup_id
                dup_type = "near"
                log.info("dedup_near", record_id=record.record_id, duplicate_of=dup_of)
            else:
                self._store.add_near(sh_hex, record.record_id, record.url)

        is_duplicate = is_exact_dup or (dup_of is not None)

        # 4. Write back to record
        record.validation_errors = errors
        record.is_valid = is_valid
        record.is_duplicate = is_duplicate
        record.duplicate_of = dup_of

        return QualityResult(
            record=record,
            validation_errors=errors,
            is_valid=is_valid,
            is_duplicate=is_duplicate,
            duplicate_of=dup_of,
            duplicate_type=dup_type,
        )

    def release(self, record: NormalizedRecord) -> None:
        """Un-register a record whose delivery failed, so a retry is not mistaken
        for a duplicate of the copy that never reached the backend."""
        self._store.discard(
            record.provenance.content_hash_sha256, record.content_simhash, record.record_id
        )

    def store_stats(self) -> dict[str, int]:
        return self._store.stats()
