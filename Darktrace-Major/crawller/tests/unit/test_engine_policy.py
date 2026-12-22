"""CrawlEngine: redirects, response limits, robots.txt, per-source policy, retries."""
from __future__ import annotations

import httpx
import pytest
import respx
from tenacity import wait_none

import src.crawler.engine as engine_mod
from src.crawler.engine import CrawlEngine, CrawlResult, FetchPolicy, FetchRefused, RateLimiter
from src.shared.config import settings

URL = "http://a.test/page"
HTML = b"<html><body><p>hello world content</p></body></html>"


@pytest.fixture
def engine() -> CrawlEngine:
    eng = CrawlEngine(wait=wait_none())
    eng._rate_limiter = RateLimiter(10_000_000)   # tests must not sleep between fetches
    return eng


def _ok(body: bytes = HTML) -> httpx.Response:
    return httpx.Response(200, content=body, headers={"content-type": "text/html"})


# ---------------------------------------------------------------- redirects

class TestRedirects:
    def test_onion_target_requires_socks5h_remote_dns(self, engine):
        engine._proxy = ""
        with pytest.raises(FetchRefused, match="tor_socks5h_proxy_required_for_onion"):
            engine._assert_public_target("http://example.onion/")
        engine._proxy = "socks5://127.0.0.1:9150"
        with pytest.raises(FetchRefused, match="tor_socks5h_proxy_required_for_onion"):
            engine._assert_public_target("http://example.onion/")
        engine._proxy = "socks5h://127.0.0.1:9150"
        engine._assert_public_target("http://example.onion/")

    @respx.mock
    def test_same_host_redirect_is_followed(self, engine):
        respx.get(URL).mock(return_value=httpx.Response(302, headers={"location": "/moved"}))
        respx.get("http://a.test/moved").mock(return_value=_ok())
        res = engine.fetch("s", URL)
        assert res.success
        assert res.url == URL                      # registered URL is preserved
        assert res.final_url == "http://a.test/moved"

    @respx.mock
    def test_cross_host_redirect_is_blocked_and_never_requested(self, engine):
        respx.get(URL).mock(
            return_value=httpx.Response(302, headers={"location": "http://evil.test/x"})
        )
        evil = respx.get("http://evil.test/x").mock(return_value=_ok(b"<html>offsite</html>"))
        res = engine.fetch("s", URL)
        assert not res.success
        assert res.error == "redirect_blocked:host:evil.test"
        assert res.raw_bytes == b""
        assert not evil.called

    @respx.mock
    def test_allow_listed_redirect_host_is_followed(self, engine):
        respx.get(URL).mock(
            return_value=httpx.Response(301, headers={"location": "http://cdn.test/page"})
        )
        respx.get("http://cdn.test/page").mock(return_value=_ok())
        res = engine.fetch("s", URL, policy={"respect_robots": False,
                                             "allowed_redirect_hosts": ["CDN.test"]})
        assert res.success and res.final_url == "http://cdn.test/page"

    @respx.mock
    def test_non_http_scheme_redirect_blocked(self, engine):
        respx.get(URL).mock(
            return_value=httpx.Response(302, headers={"location": "ftp://a.test/file"})
        )
        res = engine.fetch("s", URL)
        assert res.error == "redirect_blocked:scheme:ftp"

    @respx.mock
    def test_redirect_loop_is_bounded(self, engine):
        route = respx.get(URL).mock(
            return_value=httpx.Response(302, headers={"location": URL})
        )
        res = engine.fetch("s", URL)
        assert res.error == "redirect_blocked:too_many_redirects"
        assert route.call_count == settings.max_redirects + 1

    @respx.mock
    def test_redirect_status_without_location_is_a_failure(self, engine):
        respx.get(URL).mock(return_value=httpx.Response(302))
        res = engine.fetch("s", URL)
        assert not res.success and res.error == "http_302"


# ---------------------------------------------------------- response limits

class TestResponseLimits:
    @respx.mock
    def test_declared_content_length_over_limit_refused(self, engine, monkeypatch):
        monkeypatch.setattr(settings, "max_response_bytes", 2048)
        respx.get(URL).mock(
            return_value=httpx.Response(200, content=b"x" * 10, headers={"content-length": "999999"})
        )
        res = engine.fetch("s", URL)
        assert res.error.startswith("response_too_large")

    @respx.mock
    def test_streamed_body_over_limit_refused(self, engine, monkeypatch):
        monkeypatch.setattr(settings, "max_response_bytes", 2048)

        def chunks():
            for _ in range(10):
                yield b"y" * 1000

        respx.get(URL).mock(return_value=httpx.Response(200, content=chunks()))
        res = engine.fetch("s", URL)
        assert res.error.startswith("response_too_large")
        assert res.raw_bytes == b""

    @respx.mock
    def test_body_under_limit_ok(self, engine):
        respx.get(URL).mock(return_value=_ok())
        assert engine.fetch("s", URL).success


# --------------------------------------------------------------- robots.txt

class TestRobots:
    POLICY = {"respect_robots": True}

    @respx.mock
    def test_disallowed_path_is_not_fetched(self, engine):
        respx.get("http://a.test/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /page\n")
        )
        page = respx.get(URL).mock(return_value=_ok())
        res = engine.fetch("s", URL, policy=self.POLICY)
        assert res.error == "robots_disallowed" and not res.success
        assert not page.called

    @respx.mock
    def test_allowed_path_is_fetched(self, engine):
        respx.get("http://a.test/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        )
        respx.get(URL).mock(return_value=_ok())
        assert engine.fetch("s", URL, policy=self.POLICY).success

    @respx.mock
    def test_missing_robots_means_allowed(self, engine):
        respx.get("http://a.test/robots.txt").mock(return_value=httpx.Response(404))
        respx.get(URL).mock(return_value=_ok())
        assert engine.fetch("s", URL, policy=self.POLICY).success

    @respx.mock
    def test_robots_server_error_means_disallowed(self, engine):
        respx.get("http://a.test/robots.txt").mock(return_value=httpx.Response(500))
        page = respx.get(URL).mock(return_value=_ok())
        res = engine.fetch("s", URL, policy=self.POLICY)
        assert res.error == "robots_disallowed" and not page.called

    @respx.mock
    def test_unreachable_robots_means_disallowed(self, engine):
        respx.get("http://a.test/robots.txt").mock(side_effect=httpx.ConnectError("down"))
        page = respx.get(URL).mock(return_value=_ok())
        assert engine.fetch("s", URL, policy=self.POLICY).error == "robots_disallowed"
        assert not page.called

    @respx.mock
    def test_robots_is_cached_per_origin(self, engine):
        robots = respx.get("http://a.test/robots.txt").mock(return_value=httpx.Response(404))
        respx.get(URL).mock(return_value=_ok())
        engine.fetch("s", URL, policy=self.POLICY)
        engine.fetch("s", URL, policy=self.POLICY)
        assert robots.call_count == 1

    @respx.mock
    def test_respect_robots_false_skips_robots(self, engine):
        robots = respx.get("http://a.test/robots.txt").mock(return_value=httpx.Response(500))
        respx.get(URL).mock(return_value=_ok())
        res = engine.fetch("s", URL, policy={"respect_robots": False})
        assert res.success and not robots.called

    @respx.mock
    def test_no_policy_means_no_robots_check(self, engine):
        robots = respx.get("http://a.test/robots.txt").mock(return_value=httpx.Response(500))
        respx.get(URL).mock(return_value=_ok())
        assert engine.fetch("s", URL).success and not robots.called


# ------------------------------------------------------------ policy / rate

class TestPolicy:
    def test_from_dict_defaults_and_cleanup(self):
        p = FetchPolicy.from_dict(None)
        assert p.respect_robots is True and p.rate_ppm is None and p.timeout_s is None
        p = FetchPolicy.from_dict({"rate_ppm": "bad", "timeout_s": -4, "respect_robots": False,
                                   "allowed_redirect_hosts": ["A.Test"]})
        assert p.rate_ppm is None and p.timeout_s is None and p.respect_robots is False
        assert p.allowed_redirect_hosts == frozenset({"a.test"})
        assert FetchPolicy.from_dict({"rate_ppm": 12, "timeout_s": 7}).rate_ppm == 12

    @respx.mock
    def test_timeout_from_policy_is_used(self, engine, monkeypatch):
        seen = []
        real = engine._build_client

        def spy(timeout=None):
            seen.append(timeout)
            return real(timeout)

        monkeypatch.setattr(engine, "_build_client", spy)
        respx.get(URL).mock(return_value=_ok())
        engine.fetch("s", URL, policy={"timeout_s": 7, "respect_robots": False})
        assert seen == [7]

    def test_rate_limiter_spaces_calls(self, monkeypatch):
        clock = {"t": 100.0}
        slept: list[float] = []
        monkeypatch.setattr(engine_mod.time, "monotonic", lambda: clock["t"])
        monkeypatch.setattr(engine_mod.time, "sleep", lambda s: slept.append(s))
        rl = RateLimiter(60)  # one per second
        rl.wait()
        rl.wait()
        rl.wait()
        assert slept == [pytest.approx(1.0), pytest.approx(2.0)]
        assert rl.rate_ppm == 60

    @respx.mock
    def test_per_source_rate_limit_is_applied(self, engine, monkeypatch):
        waits: list[int] = []
        monkeypatch.setattr(engine._rate_limiter, "wait", lambda: None)
        monkeypatch.setattr(engine_mod.RateLimiter, "wait", lambda self: waits.append(self.rate_ppm))
        respx.get(URL).mock(return_value=_ok())
        engine.fetch("s", URL, policy={"rate_ppm": 6, "respect_robots": False})
        engine.fetch("s", URL, policy={"rate_ppm": 6, "respect_robots": False})
        assert waits == [6, 6]
        assert len(engine._source_limiters) == 1

    def test_private_network_targets_are_refused(self, engine):
        for url in (
            "http://127.0.0.1/admin",
            "http://10.0.0.1/",
            "http://[::1]/",
            "http://localhost/",
        ):
            result = engine.fetch("s", url, policy={"respect_robots": False})
            assert result.error == "private_network_target"


# ------------------------------------------------------------------ retries

class TestRetries:
    @respx.mock
    @pytest.mark.parametrize("status", [429, 502, 503, 504])
    def test_transient_status_is_retried_then_succeeds(self, engine, status):
        route = respx.get(URL).mock(side_effect=[httpx.Response(status), _ok()])
        assert engine.fetch("s", URL).success
        assert route.call_count == 2

    @respx.mock
    def test_persistent_503_fails_after_max_retries(self, engine):
        route = respx.get(URL).mock(return_value=httpx.Response(503))
        res = engine.fetch("s", URL)
        assert not res.success and "503" in res.error
        assert route.call_count == settings.max_retries

    @respx.mock
    def test_timeout_is_retried(self, engine):
        route = respx.get(URL).mock(side_effect=[httpx.ReadTimeout("slow"), _ok()])
        assert engine.fetch("s", URL).success and route.call_count == 2

    @respx.mock
    def test_network_error_exhausts_retries(self, engine):
        route = respx.get(URL).mock(side_effect=httpx.ConnectError("boom"))
        res = engine.fetch("s", URL)
        assert not res.success and "ConnectError" in res.error
        assert route.call_count == settings.max_retries

    @respx.mock
    @pytest.mark.parametrize("status", [400, 403, 404, 410, 500])
    def test_client_and_plain_server_errors_are_not_retried(self, engine, status):
        route = respx.get(URL).mock(return_value=httpx.Response(status))
        res = engine.fetch("s", URL)
        assert res.error == f"http_{status}" and not res.success
        assert route.call_count == 1

    def test_unsupported_protocol_is_a_clean_failure(self, engine):
        res = engine.fetch("s", "ftp://a.test/file")
        assert not res.success and res.error


# --------------------------------------------------------------- incremental

class TestIncremental:
    @respx.mock
    def test_conditional_headers_sent_and_304_skipped(self, engine):
        route = respx.get(URL).mock(return_value=httpx.Response(304))
        res = engine.fetch("s", URL, etag='"e"', last_modified="Mon, 01 Jan 2024 00:00:00 GMT")
        sent = route.calls.last.request.headers
        assert sent["if-none-match"] == '"e"' and "if-modified-since" in sent
        assert res.skipped and res.skip_reason == "304_not_modified" and not res.success

    @respx.mock
    def test_unchanged_content_hash_is_skipped(self, engine):
        respx.get(URL).mock(return_value=_ok())
        first = engine.fetch("s", URL)
        second = engine.fetch("s", URL, previous_hash=first.content_hash_sha256)
        assert second.skip_reason == "content_unchanged"


def test_crawl_result_success_requires_2xx():
    base = dict(source_id="s", url=URL, crawl_run_id="r", raw_bytes=b"", headers={},
                fetch_time=__import__("datetime").datetime.now(), response_ms=1.0)
    assert CrawlResult(http_status=200, **base).success
    assert not CrawlResult(http_status=302, **base).success
    assert not CrawlResult(http_status=200, error="x", **base).success
    assert CrawlResult(http_status=200, final_url="http://a.test/z", **base).to_dict()["final_url"]
