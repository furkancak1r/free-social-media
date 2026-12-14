"""Local rate-limit parity tests (50/hour, 200/day; cache hits exempt)."""
import pytest

from app.cache import CachedProvider, DiskCache
from app.errors import ApiError
from app.rate_limit import RateLimitedProvider, SlidingWindowLimiter, limiter_from_env


class _FakeClock:
    def __init__(self, start=1_700_000_000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class _CountingInner:
    name = "counting"

    def __init__(self):
        self.calls = 0

    def profile(self, username):
        self.calls += 1
        return {"provider": self.name, "username": username}


def test_per_hour_window_blocks_and_recovers():
    clock = _FakeClock()
    limiter = SlidingWindowLimiter(per_hour=3, per_day=1000, clock=clock)
    for _ in range(3):
        limiter.acquire()
    with pytest.raises(ApiError) as exc:
        limiter.acquire()
    assert exc.value.status == 429 and exc.value.error == "rate_limited"
    assert "3 calls/hour" in exc.value.message and "retry after" in exc.value.message
    clock.advance(3601)
    limiter.acquire()  # window slid past the oldest stamps


def test_per_day_window_blocks_independently():
    clock = _FakeClock()
    limiter = SlidingWindowLimiter(per_hour=1000, per_day=2, clock=clock)
    limiter.acquire()
    limiter.acquire()
    with pytest.raises(ApiError) as exc:
        limiter.acquire()
    assert exc.value.status == 429
    assert "2 calls/day" in exc.value.message
    clock.advance(3600)  # hour window passes, day window still full
    with pytest.raises(ApiError):
        limiter.acquire()
    clock.advance(86400)
    limiter.acquire()


def test_limiter_from_env_off_and_overrides(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_RATE_LIMIT", "off")
    assert limiter_from_env() is None
    monkeypatch.delenv("FREE_SOCIAL_RATE_LIMIT")
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_HOUR", "7")
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_DAY", "70")
    limiter = limiter_from_env(clock=_FakeClock())
    assert limiter._per_hour == 7 and limiter._per_day == 70


def test_non_positive_limits_rejected_or_defaulted(monkeypatch):
    with pytest.raises(ValueError):
        SlidingWindowLimiter(per_hour=0, per_day=200)
    with pytest.raises(ValueError):
        SlidingWindowLimiter(per_hour=50, per_day=-1)
    # Env 0/negative falls back to the free-tier defaults instead of IndexError.
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_HOUR", "0")
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_DAY", "-5")
    limiter = limiter_from_env(clock=_FakeClock())
    assert limiter._per_hour == 50 and limiter._per_day == 200
    limiter.acquire()  # does not raise IndexError on an empty deque


def test_rate_limited_provider_counts_and_blocks():
    inner = _CountingInner()
    prov = RateLimitedProvider(inner, SlidingWindowLimiter(per_hour=2, per_day=100, clock=_FakeClock()))
    prov.profile("a")
    prov.profile("b")
    with pytest.raises(ApiError) as exc:
        prov.profile("c")
    assert exc.value.status == 429
    assert inner.calls == 2  # blocked call never reached the provider


def test_cache_hits_do_not_consume_quota(tmp_path):
    inner = _CountingInner()
    limited = RateLimitedProvider(inner, SlidingWindowLimiter(per_hour=1, per_day=100, clock=_FakeClock()))
    prov = CachedProvider(limited, DiskCache(tmp_path))
    assert prov.profile("duolingo")["username"] == "duolingo"
    # Second identical call is a disk hit: no quota consumed, no 429.
    assert prov.profile("duolingo")["username"] == "duolingo"
    assert inner.calls == 1
    # A different (uncached) call does consume the single hourly slot -> 429.
    with pytest.raises(ApiError) as exc:
        prov.profile("someoneelse")
    assert exc.value.status == 429


def test_http_rate_limit_shape_and_health_exempt(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_HOUR", "2")
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_DAY", "100000")
    monkeypatch.delenv("FREE_SOCIAL_RATE_LIMIT", raising=False)
    monkeypatch.delenv("FREE_SOCIAL_CACHE", raising=False)
    http = TestClient(create_app())
    assert http.get("/free/tiktok/profile", params={"username": "alpha"}).status_code == 200
    assert http.get("/free/tiktok/profile", params={"username": "beta"}).status_code == 200
    blocked = http.get("/free/tiktok/profile", params={"username": "gamma"})
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["code"] == 429 and body["error"] == "rate_limited" and "retry after" in body["message"]
    assert "detail" not in body
    # Health/catalog are not provider calls and stay available.
    assert http.get("/health").status_code == 200


def test_limiter_reports_remaining_and_retry_after_attr():
    clock = _FakeClock()
    limiter = SlidingWindowLimiter(per_hour=3, per_day=1000, clock=clock)
    info = limiter.acquire()
    assert info["remaining"] == 2
    assert info["reset"] == int(clock.now + 3600)
    limiter.acquire()
    limiter.acquire()
    with pytest.raises(ApiError) as exc:
        limiter.acquire()
    assert exc.value.status == 429
    assert 3599 < exc.value.retry_after <= 3601


def test_limiter_reset_follows_daily_binding_window():
    clock = _FakeClock()
    limiter = SlidingWindowLimiter(per_hour=1000, per_day=3, clock=clock)
    info = limiter.acquire()
    assert info["remaining"] == 2  # daily is binding (hourly has 999 left)
    assert info["reset"] == int(clock.now + 86400)  # NOT +3600


def test_limiter_both_windows_full_uses_later_retry():
    clock = _FakeClock()
    limiter = SlidingWindowLimiter(per_hour=2, per_day=3, clock=clock)
    limiter.acquire()          # t0
    clock.advance(100)
    limiter.acquire()          # t0+100: hourly full
    clock.advance(3500)        # t0+3600: t0 stamp leaves the hour window
    limiter.acquire()          # stamps [0, 100, 3600]: BOTH windows full now
    with pytest.raises(ApiError) as exc:
        limiter.acquire()
    assert exc.value.status == 429
    # Hourly frees in ~100s, daily only at t0+86400: Retry-After must wait
    # for the daily expiry, not point at a moment that still rejects.
    assert exc.value.retry_after > 80000


def test_http_rate_headers_success_and_429(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.fixture import FixtureProvider
    from app.main import create_app

    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    clock = _FakeClock()
    limiter = SlidingWindowLimiter(per_hour=2, per_day=1000, clock=clock)
    prov = CachedProvider(
        RateLimitedProvider(FixtureProvider(), limiter), DiskCache(tmp_path)
    )
    http = TestClient(create_app(prov))
    first = http.get("/free/tiktok/profile", params={"username": "alpha"})
    assert first.status_code == 200
    assert first.headers.get("x-ratelimit-remaining") == "1"
    assert int(first.headers.get("x-ratelimit-reset")) == int(clock.now + 3600)
    assert "retry-after" not in first.headers
    # Cache hit: limiter untouched, so no quota headers at all.
    cached = http.get("/free/tiktok/profile", params={"username": "alpha"})
    assert cached.status_code == 200
    assert "x-ratelimit-remaining" not in cached.headers
    second = http.get("/free/tiktok/profile", params={"username": "beta"})
    assert second.headers.get("x-ratelimit-remaining") == "0"
    blocked = http.get("/free/tiktok/profile", params={"username": "gamma"})
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limited"
    retry_after = int(blocked.headers.get("retry-after"))
    assert 3599 < retry_after <= 3601
