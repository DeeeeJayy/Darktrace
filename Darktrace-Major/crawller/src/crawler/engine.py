"""
Crawl engine: fetch authorized sources with rate limiting, retries,
robots.txt compliance, safe redirect handling, response-size limits,
incremental support (ETag / Last-Modified / content digest) and structured logging.

Security properties (see docs/DECISIONS.md D-017..D-020):
- Redirects are never followed blindly. Each hop is validated: only http/https,
  and only to the source's own host (or hosts explicitly allow-listed in the
  source's crawl policy). Anything else is a failed fetch.
- Response bodies are streamed and capped at ``settings.max_response_bytes``.
- The per-source crawl policy (rate, timeout, robots) is enforced here.
"""
from __future__ import annotations

import hashlib
import ipaddress
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.robotparser import RobotFileParser

import httpx
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from tenacity.wait import wait_base

from src.shared.config import settings
from src.shared.logging import get_logger

log = get_logger(__name__)

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})
_ROBOTS_ERROR_TTL_S = 300


# ----------------------------------------------------------------------------
# Errors
# ----------------------------------------------------------------------------

class TransientHTTPError(Exception):
    """Retryable HTTP status (429/502/503/504)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"transient_http_status:{status}")
        self.status = status


class FetchRefused(Exception):
    """A non-retryable, policy-driven refusal (redirect blocked, too large...)."""


# ----------------------------------------------------------------------------
# Data classes
# ----------------------------------------------------------------------------

@dataclass
class CrawlResult:
    """Raw output of one HTTP fetch."""
    source_id: str
    url: str
    crawl_run_id: str
    http_status: int | None
    raw_bytes: bytes
    headers: dict[str, str]
    fetch_time: datetime
    response_ms: float
    error: str | None = None
    skipped: bool = False          # True when incremental check says "not modified"
    skip_reason: str | None = None
    final_url: str | None = None   # URL after (validated) redirects

    @property
    def content_hash_sha256(self) -> str:
        return hashlib.sha256(self.raw_bytes).hexdigest()

    @property
    def success(self) -> bool:
        return (
            self.error is None
            and not self.skipped
            and self.http_status is not None
            and 200 <= self.http_status < 300
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "url": self.url,
            "final_url": self.final_url,
            "crawl_run_id": self.crawl_run_id,
            "http_status": self.http_status,
            "content_hash_sha256": self.content_hash_sha256,
            "fetch_time": self.fetch_time.isoformat(),
            "response_ms": self.response_ms,
            "error": self.error,
            "skipped": self.skipped,
            "skip_reason": self.skip_reason,
            "content_length": len(self.raw_bytes),
        }


@dataclass(frozen=True)
class FetchPolicy:
    """Per-source crawl policy actually enforced by the engine."""
    rate_ppm: int | None = None
    timeout_s: int | None = None
    respect_robots: bool = True
    allowed_redirect_hosts: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> FetchPolicy:
        raw = raw or {}

        def _pos_int(key: str) -> int | None:
            try:
                val = int(raw[key])
            except (KeyError, TypeError, ValueError):
                return None
            return val if val > 0 else None

        hosts = raw.get("allowed_redirect_hosts") or []
        return cls(
            rate_ppm=_pos_int("rate_ppm"),
            timeout_s=_pos_int("timeout_s"),
            respect_robots=bool(raw.get("respect_robots", True)),
            allowed_redirect_hosts=frozenset(str(h).lower() for h in hosts),
        )


class RateLimiter:
    """Minimum-interval rate limiter (pages per minute). Thread-safe."""

    def __init__(self, rate_ppm: int) -> None:
        self._rate_ppm = max(1, rate_ppm)
        self._interval = 60.0 / self._rate_ppm
        self._next_allowed = 0.0
        self._lock = threading.Lock()

    @property
    def rate_ppm(self) -> int:
        return self._rate_ppm

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            sleep_for = self._next_allowed - now
            self._next_allowed = max(now, self._next_allowed) + self._interval
        if sleep_for > 0:
            time.sleep(sleep_for)


# ----------------------------------------------------------------------------
# Engine
# ----------------------------------------------------------------------------

class CrawlEngine:
    """
    Fetches one URL at a time with:
    - Tor SOCKS proxy if configured
    - Global + per-source rate limiting (pages per minute)
    - robots.txt compliance when the source policy asks for it
    - Validated redirects and a response-size cap
    - Incremental support via ETag / Last-Modified / content digest
    - Exponential-backoff retries on network errors and 429/502/503/504
    - Structured provenance logging

    ``fetch(policy=None)`` applies no per-source policy (no robots.txt check);
    the pipeline always passes the source's own ``crawl_policy``.
    """

    def __init__(self, wait: wait_base | None = None) -> None:
        self._proxy = settings.tor_socks_proxy or None
        self._timeout = settings.request_timeout
        self._rate_limiter = RateLimiter(settings.crawl_rate_limit)
        self._source_limiters: dict[str, RateLimiter] = {}
        self._limiters_lock = threading.Lock()
        self._wait: wait_base = wait or wait_exponential(
            multiplier=settings.retry_backoff_base, min=2, max=30
        )
        self._robots_cache: dict[str, tuple[float, RobotFileParser | None, bool]] = {}
        self._robots_lock = threading.Lock()

    # -- HTTP client --------------------------------------------------------

    def _build_client(self, timeout: float | None = None) -> httpx.Client:
        kwargs: dict[str, Any] = {
            "timeout": timeout or self._timeout,
            "follow_redirects": False,  # redirects are validated manually
            "headers": {
                "User-Agent": settings.user_agent,
                "Accept": "text/html,application/xhtml+xml,*/*",
            },
        }
        if self._proxy:
            kwargs["proxy"] = self._proxy
        return httpx.Client(**kwargs)

    def _assert_public_target(self, url: str) -> None:
        """Refuse local/private destinations, including names resolving to them."""
        target = httpx.URL(url)
        host = (target.host or "").rstrip(".").lower()
        if host == "localhost" or host.endswith((".localhost", ".local")):
            raise FetchRefused("private_network_target")
        if host.endswith(".onion"):
            if not self._proxy or not self._proxy.lower().startswith("socks5h://"):
                raise FetchRefused("tor_socks5h_proxy_required_for_onion")
            return
        try:
            addresses = {ipaddress.ip_address(host)}
        except ValueError:
            try:
                addresses = {
                    ipaddress.ip_address(item[4][0])
                    for item in socket.getaddrinfo(
                        host, target.port or (443 if target.scheme == "https" else 80),
                        type=socket.SOCK_STREAM,
                    )
                }
            except socket.gaierror:
                # Let the HTTP client report transient DNS failures; tests and
                # isolated deployments also use non-resolving fixture domains.
                return
        if not addresses or any(not address.is_global for address in addresses):
            raise FetchRefused("private_network_target")

    # -- rate limiting ------------------------------------------------------

    def _wait_for_rate_limit(self, source_id: str, policy: FetchPolicy) -> None:
        self._rate_limiter.wait()
        if policy.rate_ppm:
            with self._limiters_lock:
                limiter = self._source_limiters.get(source_id)
                if limiter is None or limiter.rate_ppm != policy.rate_ppm:
                    limiter = RateLimiter(policy.rate_ppm)
                    self._source_limiters[source_id] = limiter
            limiter.wait()

    # -- redirects / body ---------------------------------------------------

    @staticmethod
    def _validate_redirect(current: str, location: str, allowed_hosts: set[str]) -> str:
        target = httpx.URL(current).join(location)
        if target.scheme not in ("http", "https"):
            raise FetchRefused(f"redirect_blocked:scheme:{target.scheme}")
        host = (target.host or "").lower()
        if host not in allowed_hosts:
            raise FetchRefused(f"redirect_blocked:host:{host}")
        return str(target)

    @staticmethod
    def _read_capped(resp: httpx.Response) -> bytes:
        limit = settings.max_response_bytes
        declared = resp.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise FetchRefused(f"response_too_large:{declared}")
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > limit:
                raise FetchRefused(f"response_too_large:>{limit}")
            chunks.append(chunk)
        return b"".join(chunks)

    def _get(
        self,
        client: httpx.Client,
        url: str,
        headers: dict[str, str],
        allowed_hosts: set[str],
    ) -> tuple[int, dict[str, str], bytes, str]:
        """GET with validated redirects and a capped body.

        Returns (status, headers, body, final_url). Raises FetchRefused for a
        blocked redirect / oversized body, and TransientHTTPError for 429/5xx.
        """
        current = url
        for _ in range(settings.max_redirects + 1):
            self._assert_public_target(current)
            with client.stream("GET", current, headers=headers) as resp:
                if resp.status_code in _REDIRECT_STATUSES and resp.headers.get("location"):
                    current = self._validate_redirect(
                        current, resp.headers["location"], allowed_hosts
                    )
                    continue
                if resp.status_code in _TRANSIENT_STATUSES:
                    raise TransientHTTPError(resp.status_code)
                body = self._read_capped(resp) if resp.status_code != 304 else b""
                return resp.status_code, dict(resp.headers), body, current
        raise FetchRefused("redirect_blocked:too_many_redirects")

    # -- robots.txt ---------------------------------------------------------

    def _robots_allowed(self, url: str, timeout: float | None) -> bool:
        target = httpx.URL(url)
        origin = f"{target.scheme}://{target.netloc.decode()}"
        now = time.monotonic()
        with self._robots_lock:
            cached = self._robots_cache.get(origin)
        if cached and cached[0] > now:
            _, parser, deny_all = cached
        else:
            parser, deny_all, ttl = self._load_robots(origin, target.host or "", timeout)
            with self._robots_lock:
                self._robots_cache[origin] = (now + ttl, parser, deny_all)
        if deny_all:
            return False
        return True if parser is None else parser.can_fetch(settings.user_agent, url)

    def _load_robots(
        self, origin: str, host: str, timeout: float | None
    ) -> tuple[RobotFileParser | None, bool, int]:
        """Return (parser | None, deny_all, cache_ttl). RFC 9309: 4xx = allow all,
        5xx / unreachable = disallow all (re-checked after a short TTL)."""
        robots_url = f"{origin}/robots.txt"
        try:
            with self._build_client(timeout) as client:
                status, _, body, _ = self._get(client, robots_url, {}, {host.lower()})
        except TransientHTTPError:
            log.warning("robots_unavailable", url=robots_url)
            return None, True, _ROBOTS_ERROR_TTL_S
        except (FetchRefused, httpx.HTTPError):
            log.warning("robots_unreachable", url=robots_url)
            return None, True, _ROBOTS_ERROR_TTL_S
        if status >= 500:
            return None, True, _ROBOTS_ERROR_TTL_S
        if status >= 400:
            return None, False, settings.robots_cache_ttl_s
        parser = RobotFileParser()
        parser.parse(body.decode("utf-8", errors="replace").splitlines())
        return parser, False, settings.robots_cache_ttl_s

    # -- public API ---------------------------------------------------------

    def fetch(
        self,
        source_id: str,
        url: str,
        crawl_run_id: str | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        previous_hash: str | None = None,
        policy: dict[str, Any] | None = None,
    ) -> CrawlResult:
        """Fetch a single URL. Returns CrawlResult with skipped=True if unchanged."""
        crawl_run_id = crawl_run_id or str(uuid.uuid4())[:8]
        pol = FetchPolicy.from_dict(policy) if policy is not None else None
        t0 = time.monotonic()

        def _failure(error: str, status: int | None = None) -> CrawlResult:
            return CrawlResult(
                source_id=source_id, url=url, crawl_run_id=crawl_run_id,
                http_status=status, raw_bytes=b"", headers={},
                fetch_time=datetime.now(UTC),
                response_ms=(time.monotonic() - t0) * 1000, error=error,
            )

        self._wait_for_rate_limit(source_id, pol or FetchPolicy())
        t0 = time.monotonic()
        log.info("crawl_fetch_start", source_id=source_id, url=url, crawl_run_id=crawl_run_id)

        timeout = (pol.timeout_s if pol and pol.timeout_s else None)
        if pol is not None and pol.respect_robots and not self._robots_allowed(url, timeout):
            log.warning("crawl_blocked_by_robots", source_id=source_id, url=url)
            return _failure("robots_disallowed")

        allowed_hosts = {(httpx.URL(url).host or "").lower()}
        if pol:
            allowed_hosts |= set(pol.allowed_redirect_hosts)

        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        retrying = Retrying(
            retry=retry_if_exception_type(
                (httpx.TimeoutException, httpx.NetworkError, TransientHTTPError)
            ),
            stop=stop_after_attempt(settings.max_retries),
            wait=self._wait,
            reraise=False,
        )

        def _attempt() -> tuple[int, dict[str, str], bytes, str]:
            with self._build_client(timeout) as client:
                return self._get(client, url, headers, allowed_hosts)

        try:
            status, resp_headers, raw_bytes, final_url = retrying(_attempt)
        except RetryError as exc:
            cause = exc.last_attempt.exception()
            result = _failure(f"{type(cause).__name__}: {cause}")
            log.error("crawl_fetch_failed", source_id=source_id, url=url, error=result.error)
            return result
        except FetchRefused as exc:
            result = _failure(str(exc))
            log.warning("crawl_fetch_refused", source_id=source_id, url=url, error=result.error)
            return result
        except httpx.HTTPError as exc:  # non-retryable httpx error (e.g. invalid URL/protocol)
            result = _failure(f"{type(exc).__name__}: {exc}")
            log.error("crawl_fetch_failed", source_id=source_id, url=url, error=result.error)
            return result

        elapsed_ms = (time.monotonic() - t0) * 1000
        fetch_time = datetime.now(UTC)

        def _result(**extra: Any) -> CrawlResult:
            return CrawlResult(
                source_id=source_id, url=url, crawl_run_id=crawl_run_id,
                http_status=status, raw_bytes=extra.pop("raw", raw_bytes),
                headers=resp_headers, fetch_time=fetch_time, response_ms=elapsed_ms,
                final_url=final_url, **extra,
            )

        if status == 304:
            result = _result(raw=b"", skipped=True, skip_reason="304_not_modified")
        elif previous_hash and previous_hash == hashlib.sha256(raw_bytes).hexdigest():
            result = _result(skipped=True, skip_reason="content_unchanged")
        elif status >= 300:
            result = _result(error=f"http_{status}")
        else:
            result = _result()

        log.info(
            "crawl_fetch_done", source_id=source_id, url=url, success=result.success,
            skipped=result.skipped, status=result.http_status,
            response_ms=round(result.response_ms, 1),
        )
        return result
