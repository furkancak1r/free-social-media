"""Disk TTL cache + single-session tests (networkless).

Cache-hit path must never touch the inner provider (and therefore never
start a browser). Session test uses fake api objects: create_sessions must
run exactly once across multiple operations on one provider instance.
"""
import json
import os

import pytest

from app import cli
from app.cache import CachedProvider, DiskCache, cache_key_for
from app.errors import ApiError
from app.provider import EnvTikTokProvider
from app.tiktok_provider import TikTokApiProvider


class _CountingInner:
    name = "counting"

    def __init__(self):
        self.calls = 0

    def profile(self, username):
        self.calls += 1
        return {"provider": self.name, "username": username, "calls": self.calls}


def test_disk_cache_roundtrip_and_expiry(tmp_path):
    now = [1000.0]
    cache = DiskCache(tmp_path, clock=lambda: now[0])
    cache.set("k1", {"a": 1}, ttl_seconds=60)
    assert cache.get("k1") == {"a": 1}
    now[0] += 61
    assert cache.get("k1") is None


def test_disk_cache_corrupt_entry_is_miss(tmp_path):
    cache = DiskCache(tmp_path)
    (tmp_path / "bad.json").write_text("not json{{")
    assert cache.get("bad") is None
    assert cache.get("missing") is None


def test_cached_provider_hit_avoids_inner_and_persists(tmp_path):
    inner = _CountingInner()
    cache = DiskCache(tmp_path)
    prov = CachedProvider(inner, cache)
    first = prov.profile("duolingo")
    second = prov.profile("duolingo")
    assert first == second and inner.calls == 1
    # A brand-new wrapper over the same directory still hits disk (no inner call).
    inner2 = _CountingInner()
    prov2 = CachedProvider(inner2, cache)
    assert prov2.profile("duolingo") == first
    assert inner2.calls == 0


def test_cached_provider_expiry_refetches(tmp_path):
    now = [2000.0]
    inner = _CountingInner()
    prov = CachedProvider(inner, DiskCache(tmp_path, clock=lambda: now[0]), ttls={"profile": 10})
    prov.profile("duolingo")
    now[0] += 11
    prov.profile("duolingo")
    assert inner.calls == 2


def test_cli_no_cache_bypasses_seeded_entry(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    cache = DiskCache(tmp_path)
    args = {"q": "claude code", "publish_window": "30d", "sort": "most_liked", "limit": 2, "region": "US", "offset": 0, "min_likes": 0, "exclude_authors": [], "hashtag": None, "dedupe_authors": False, "created_after": None, "created_before": None, "min_duration_ms": 0, "max_likes": None, "max_shares": None}
    key = cache_key_for("fixture", "search", args)
    cache.set(key, {"provider": "fixture", "query": "seeded", "count": 999, "items": []}, ttl_seconds=3600)

    assert cli.main(["search", "--q", "claude code", "--limit", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 999

    assert cli.main(["search", "--q", "claude code", "--limit", "2", "--no-cache"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 2
    # --no-cache refreshed the stored entry: a normal call now serves the
    # fresh value, not the seeded stale one.
    assert cli.main(["search", "--q", "claude code", "--limit", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 2


def test_env_provider_resolves_once(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_CACHE", "off")
    env = EnvTikTokProvider()
    assert env.name == "fixture"
    first = env._resolve()
    assert env._resolve() is first


# -- single persistent session (fake api) -----------------------------------

class _FakeItem:
    def __init__(self, raw):
        self.as_dict = raw


class _FakeUser:
    async def info(self):
        return {"userInfo": {"user": {"uniqueId": "duolingo", "nickname": "Duolingo", "signature": "", "verified": True},
                              "stats": {"followerCount": 1, "followingCount": 0, "heartCount": 2, "videoCount": 3},
                              "shareMeta": {}}}

    def videos(self, count=10, cursor=0):
        async def gen():
            yield _FakeItem({"id": "7712218992793881870", "desc": "x", "create_time": 1796000000,
                             "author": {"uniqueId": "duolingo", "nickname": "Duolingo"},
                             "stats": {"diggCount": 1, "commentCount": 2, "shareCount": 3, "playCount": 4},
                             "video": {"duration": 14000}})

        return gen()


class _FakeApi:
    def __init__(self):
        self.sessions = 0
        self.entered = 0
        self.exited = 0

    async def __aenter__(self):
        self.entered += 1
        return self

    async def __aexit__(self, *exc):
        self.exited += 1
        return False

    async def create_sessions(self, **kwargs):
        self.sessions += 1

    def user(self, username=None, **kwargs):
        return _FakeUser()


def test_single_session_reused_across_operations(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi()
    prov = TikTokApiProvider(api_factory=lambda: api)
    try:
        prov.profile("duolingo")
        prov.videos("duolingo", limit=1)
        prov.profile("duolingo")
        assert api.sessions == 1  # create_sessions ran once for three operations
        assert api.entered == 1
    finally:
        prov.close()
    assert api.exited == 1
    prov.close()  # idempotent
    assert api.exited == 1


def test_cache_write_failure_never_fails_response(tmp_path):
    inner = _CountingInner()
    cache = DiskCache(tmp_path)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    cache.set = boom  # instance-level sabotage of the write path
    prov = CachedProvider(inner, cache)
    out = prov.profile("duolingo")
    assert out["username"] == "duolingo" and inner.calls == 1


def test_cache_hit_is_fast_and_skips_inner(tmp_path):
    import time

    inner = _CountingInner()
    prov = CachedProvider(inner, DiskCache(tmp_path))
    prov.profile("duolingo")
    start = time.monotonic()
    prov.profile("duolingo")
    elapsed = time.monotonic() - start
    assert inner.calls == 1
    assert elapsed < 1.0  # disk hit only; a browser session would take seconds


def test_concurrent_first_requests_create_one_session(tmp_path, monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.delenv("MS_TOKEN", raising=False)

    class SlowApi(_FakeApi):
        async def create_sessions(self, **kwargs):
            self.sessions += 1
            await asyncio.sleep(0.05)  # widen the race window at the await point

    created = []

    def factory():
        api = SlowApi()
        created.append(api)
        return api

    prov = TikTokApiProvider(api_factory=factory)
    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: prov.profile("duolingo"), range(5)))
        assert all(r["username"] == "duolingo" for r in results)
        assert len(created) == 1
        assert created[0].sessions == 1
    finally:
        prov.close()


def test_provider_usable_after_close(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    apis = [_FakeApi(), _FakeApi()]
    calls = {"n": 0}

    def factory():
        api = apis[min(calls["n"], len(apis) - 1)]
        calls["n"] += 1
        return api

    prov = TikTokApiProvider(api_factory=factory)
    prov.profile("duolingo")
    prov.close()
    # Reuse after close must start a fresh loop/session, not dereference None.
    out = prov.profile("duolingo")
    assert out["username"] == "duolingo"
    assert apis[1].sessions == 1
    prov.close()


def test_disk_cache_counters_and_stats(tmp_path):
    now = [3000.0]
    cache = DiskCache(tmp_path, clock=lambda: now[0])
    cache.set("k1", {"a": 1}, ttl_seconds=60)
    assert cache.get("k1") == {"a": 1}       # hit
    assert cache.get("missing") is None       # miss
    (tmp_path / "bad.json").write_text("not json{{")
    assert cache.get("bad") is None           # miss + corrupt
    (tmp_path / "binbad.json").write_bytes(b"\xff\xfe\x00bad-bytes")
    assert cache.get("binbad") is None        # invalid UTF-8: miss + corrupt, never raises
    now[0] += 61
    assert cache.get("k1") is None            # expired: miss, not corrupt
    stats = cache.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 4
    assert stats["corrupts"] == 2
    assert stats["entries"] >= 2              # k1 + bad files on disk
    assert stats["bytes"] > 0


def test_cached_provider_stats_counts_hits_and_misses(tmp_path):
    inner = _CountingInner()
    prov = CachedProvider(inner, DiskCache(tmp_path))
    prov.profile("duolingo")
    prov.profile("duolingo")
    stats = prov.cache_stats()
    assert stats["hits"] == 1 and stats["misses"] == 1 and stats["corrupts"] == 0
    assert stats["hit_rate"] == 0.5  # hits / (hits + misses)
    assert stats["entries"] == 1 and stats["bytes"] > 0
    assert set(stats) == {"hits", "misses", "corrupts", "entries", "bytes", "oldest_entry_age_seconds", "expired_entries", "hit_rate"}


def test_http_health_cache_endpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("FREE_SOCIAL_RATE_LIMIT", raising=False)
    http = TestClient(create_app())
    assert http.get("/free/tiktok/profile", params={"username": "duolingo"}).status_code == 200
    assert http.get("/free/tiktok/profile", params={"username": "duolingo"}).status_code == 200
    body = http.get("/health/cache").json()
    assert set(body) == {"hits", "misses", "corrupts", "entries", "bytes", "oldest_entry_age_seconds", "expired_entries", "hit_rate"}
    assert body["hits"] >= 1 and body["misses"] >= 1
    assert body["entries"] >= 1 and body["bytes"] > 0
    assert http.get("/health").status_code == 200  # unchanged shape still OK


def test_env_resolve_concurrent_single_instance(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import app.provider as provider_mod

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_CACHE", "off")
    creations = []
    real_get = provider_mod.get_provider

    def counting_get_provider(**kwargs):
        creations.append(1)
        return real_get(**kwargs)

    monkeypatch.setattr(provider_mod, "get_provider", counting_get_provider)
    env = EnvTikTokProvider()
    with ThreadPoolExecutor(max_workers=8) as pool:
        names = list(pool.map(lambda _: env.name, range(16)))
    assert names == ["fixture"] * 16
    assert len(creations) == 1  # double-checked locking: one instance total


def test_http_no_cache_bypasses_and_refreshes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("FREE_SOCIAL_CACHE", raising=False)
    args = {"q": "claude code", "publish_window": "30d", "sort": "most_liked", "limit": 2, "region": "US", "offset": 0, "min_likes": 0, "exclude_authors": [], "hashtag": None, "dedupe_authors": False, "created_after": None, "created_before": None, "min_duration_ms": 0, "max_likes": None, "max_shares": None}
    key = cache_key_for("fixture", "search", args)
    DiskCache(tmp_path).set(key, {"provider": "fixture", "query": "seeded", "count": 999, "items": []}, 3600)

    http = TestClient(create_app())
    assert http.get("/free/tiktok/search", params={"q": "claude code", "limit": 2}).json()["count"] == 999
    fresh = http.get("/free/tiktok/search", params={"q": "claude code", "limit": 2, "no_cache": "true"})
    assert fresh.json()["count"] == 2
    # Refreshed: a normal call now serves the fresh entry, not the seed.
    assert http.get("/free/tiktok/search", params={"q": "claude code", "limit": 2}).json()["count"] == 2


def test_mcp_no_cache_argument_bypasses(tmp_path, monkeypatch):
    import subprocess
    import sys
    from pathlib import Path

    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    args = {"q": "claude code", "publish_window": "30d", "sort": "most_liked", "limit": 2, "region": "US", "offset": 0, "min_likes": 0, "exclude_authors": [], "hashtag": None, "dedupe_authors": False, "created_after": None, "created_before": None, "min_duration_ms": 0, "max_likes": None, "max_shares": None}
    key = cache_key_for("fixture", "search", args)
    DiskCache(tmp_path).set(key, {"provider": "fixture", "query": "seeded", "count": 999, "items": []}, 3600)
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "tiktok_search", "arguments": {"q": "claude code", "limit": 2, "no_cache": True}}},
    ]
    env = dict(os.environ, FREE_SOCIAL_PROVIDER="fixture", FREE_SOCIAL_CACHE_DIR=str(tmp_path))
    env.pop("FREE_SOCIAL_CACHE", None)
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp"],
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True, text=True,
        cwd=Path(__file__).resolve().parents[1], env=env, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    by_id = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines()}
    payload = json.loads(by_id[2]["result"]["content"][0]["text"])
    assert payload["count"] == 2  # fresh fixture result, not the seeded 999


def test_lifespan_warmup_runs_once_at_startup():
    from fastapi.testclient import TestClient

    from app.main import create_app

    class WarmupFake:
        name = "fake"

        def __init__(self):
            self.warmups = 0
            self.closes = 0

        def warmup(self):
            self.warmups += 1

        def close(self):
            self.closes += 1

        def profile(self, username):
            return {"provider": self.name, "username": username}

    fake = WarmupFake()
    with TestClient(create_app(fake)) as http:
        assert fake.warmups == 1  # established at startup, before any request
        assert http.get("/free/tiktok/profile", params={"username": "duolingo"}).status_code == 200
        assert fake.warmups == 1
    assert fake.closes == 1


def test_cached_transcript_language_normalized_before_keying(tmp_path):
    class FakeInner:
        name = "fake"

        def __init__(self):
            self.calls = 0

        def transcript(self, video_id, url, *, language="en", format="json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False):
            self.calls += 1
            return {"provider": self.name, "video_id": video_id, "language": language, "text": "x", "segments": []}

    from app.errors import ApiError

    inner = FakeInner()
    prov = CachedProvider(inner, DiskCache(tmp_path))
    prov.transcript("123", None, language="EN")
    prov.transcript("123", None, language="en")
    assert inner.calls == 1  # EN/en share one cache entry after normalization
    with pytest.raises(ApiError) as exc:
        prov.transcript("123", None, language="!!")
    assert exc.value.status == 400 and inner.calls == 1  # invalid never reaches inner


def test_fixture_seed_partitions_cache_keys(tmp_path, monkeypatch):
    # Regression: changing FREE_SOCIAL_FIXTURE_SEED must not serve the
    # previous seed's cached payloads until TTL expiry.
    from app.fixture import FixtureProvider

    monkeypatch.delenv("FREE_SOCIAL_FIXTURE_SEED", raising=False)
    prov = CachedProvider(FixtureProvider(), DiskCache(tmp_path))
    kwargs = dict(publish_window="all", sort="relevance", limit=3)
    default = prov.search("seeded demo", **kwargs)
    monkeypatch.setenv("FREE_SOCIAL_FIXTURE_SEED", "demo42")
    seeded = prov.search("seeded demo", **kwargs)
    assert {v["id"] for v in seeded["items"]} != {v["id"] for v in default["items"]}
    again = prov.search("seeded demo", **kwargs)  # same seed: cached, identical
    assert again == seeded
    monkeypatch.delenv("FREE_SOCIAL_FIXTURE_SEED")
    assert prov.search("seeded demo", **kwargs) == default  # unset namespace intact


class _NotFoundInner:
    name = "fake404"

    def __init__(self, status=404):
        self.calls = 0
        self._status = status

    def profile(self, username):
        self.calls += 1
        raise ApiError(self._status, "profile not found or unavailable (private, deleted, or blocked)", "not_found")


def test_negative_cache_replays_404_without_upstream(tmp_path):
    from app.errors import ApiError

    inner = _NotFoundInner()
    prov = CachedProvider(inner, DiskCache(tmp_path))
    for _ in range(3):
        with pytest.raises(ApiError) as exc:
            prov.profile("ghost")
    assert exc.value.status == 404 and exc.value.error == "not_found"
    assert inner.calls == 1  # repeats served from the negative entry
    with pytest.raises(ApiError):
        prov.profile("someoneelse")  # different key still goes upstream
    assert inner.calls == 2


def test_negative_cache_expires_after_ttl(tmp_path):
    now = [7000.0]
    inner = _NotFoundInner()
    prov = CachedProvider(inner, DiskCache(tmp_path, clock=lambda: now[0]), negative_ttl=60)
    with pytest.raises(ApiError):
        prov.profile("ghost")
    now[0] += 61
    with pytest.raises(ApiError):
        prov.profile("ghost")
    assert inner.calls == 2  # expired negative entry refetched


def test_negative_cache_not_used_for_other_errors(tmp_path):
    from app.errors import ApiError

    inner = _NotFoundInner(status=502)
    prov = CachedProvider(inner, DiskCache(tmp_path))
    for _ in range(2):
        with pytest.raises(ApiError) as exc:
            prov.profile("ghost")
    assert exc.value.status == 502
    assert inner.calls == 2  # only 404s are negatively cached


def test_negative_cache_hit_does_not_consume_rate_quota(tmp_path):
    from app.errors import ApiError
    from app.rate_limit import RateLimitedProvider, TokenBucketLimiter

    inner = _NotFoundInner()
    limited = RateLimitedProvider(inner, TokenBucketLimiter(per_hour=1, per_day=100))
    prov = CachedProvider(limited, DiskCache(tmp_path))
    with pytest.raises(ApiError) as first:
        prov.profile("ghost")
    assert first.value.status == 404  # first call consumed the single hourly slot upstream
    with pytest.raises(ApiError) as second:
        prov.profile("ghost")
    assert second.value.status == 404  # negative hit: 404 again, NOT 429
    assert inner.calls == 1


def test_negative_cache_bypass_reads_reach_inner_and_refresh(tmp_path):
    from app.errors import ApiError

    inner = _NotFoundInner()
    cache = DiskCache(tmp_path)
    prov = CachedProvider(inner, cache)
    with pytest.raises(ApiError):
        prov.profile("ghost")
    assert inner.calls == 1
    bypass = CachedProvider(inner, cache, bypass_reads=True)
    with pytest.raises(ApiError):
        bypass.profile("ghost")  # bypass reads -> upstream again
    assert inner.calls == 2
    with pytest.raises(ApiError):
        prov.profile("ghost")  # refreshed negative entry serves normally
    assert inner.calls == 2


def test_cached_comments_reply_to_normalized_before_keying(tmp_path):
    class FakeInner:
        name = "fake"

        def __init__(self):
            self.calls = 0

        def comments(self, video_id, url, *, limit, cursor=None, reply_to=None, sort=None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None):
            self.calls += 1
            return {"provider": self.name, "video_id": video_id, "reply_to": reply_to,
                    "count": 0, "next_cursor": None, "items": []}

    from app.errors import ApiError

    inner = FakeInner()
    prov = CachedProvider(inner, DiskCache(tmp_path))
    prov.comments("123", None, limit=2, reply_to=456)    # numeric id (MCP-style)
    prov.comments("123", None, limit=2, reply_to="456")  # same normalized key (HTTP-style)
    assert inner.calls == 1
    with pytest.raises(ApiError) as exc:
        prov.comments("123", None, limit=2, reply_to="  ")
    assert exc.value.status == 400 and inner.calls == 1


def test_cached_comments_max_likes_separates_cache_keys(tmp_path):
    class FakeInner:
        name = "fake"

        def __init__(self):
            self.calls = 0
            self.seen_max_likes = []

        def comments(self, video_id, url, *, limit, cursor=None, reply_to=None, sort=None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None):
            self.calls += 1
            self.seen_max_likes.append(max_likes)
            return {"provider": self.name, "video_id": video_id, "reply_to": reply_to,
                    "count": 0, "next_cursor": None, "items": []}

    from app.errors import ApiError

    inner = FakeInner()
    prov = CachedProvider(inner, DiskCache(tmp_path))
    prov.comments("123", None, limit=2, max_likes=5)
    prov.comments("123", None, limit=2, max_likes=5)  # same ceiling: cache hit
    assert inner.calls == 1
    prov.comments("123", None, limit=2, max_likes=9)  # different ceiling: miss
    prov.comments("123", None, limit=2)  # unlimited is its own key: miss
    assert inner.calls == 3
    assert inner.seen_max_likes == [5, 9, None]
    with pytest.raises(ApiError) as exc:
        prov.comments("123", None, limit=2, max_likes=-1)
    assert exc.value.status == 400 and inner.calls == 3  # 400 before keying/inner


def test_cache_counters_persist_across_instances(tmp_path):
    cache = DiskCache(tmp_path)
    cache.set("k1", {"v": 1}, ttl_seconds=3600)
    assert cache.get("k1") is not None     # hit
    assert cache.get("missing") is None    # miss
    (tmp_path / "bad.json").write_text("junk{{")
    assert cache.get("bad") is None        # miss + corrupt
    cache.flush()

    restored = DiskCache(tmp_path)
    stats = restored.stats()
    assert (stats["hits"], stats["misses"], stats["corrupts"]) == (1, 2, 1)
    assert restored.get("k1") == {"v": 1}  # entries themselves untouched by persistence


def test_cache_corrupt_stats_file_starts_from_zero(tmp_path):
    (tmp_path / "stats.json").write_text("not json{{")
    cache = DiskCache(tmp_path)
    assert cache.stats()["hits"] == 0
    cache.set("k", {"v": 1}, ttl_seconds=60)
    assert cache.get("k") is not None  # still functional after silent reset


def test_cache_invalid_stats_values_become_zero(tmp_path):
    (tmp_path / "stats.json").write_text('{"hits": "x", "misses": -1, "corrupts": true}')
    stats = DiskCache(tmp_path).stats()
    assert (stats["hits"], stats["misses"], stats["corrupts"]) == (0, 0, 0)


def test_cache_counters_autoflush_at_threshold(tmp_path):
    cache = DiskCache(tmp_path)
    for _ in range(100):
        assert cache.get("missing") is None
    on_disk = json.loads((tmp_path / "stats.json").read_text())
    assert on_disk["misses"] >= 100  # periodic save happened without explicit flush


def test_cached_provider_close_persists_counters(tmp_path):
    inner = _CountingInner()
    prov = CachedProvider(inner, DiskCache(tmp_path))
    prov.profile("duolingo")
    prov.profile("duolingo")  # cache hit
    prov.close()
    restored = DiskCache(tmp_path).stats()
    assert restored["hits"] == 1 and restored["misses"] == 1


def test_stats_file_is_not_a_cache_entry(tmp_path):
    cache = DiskCache(tmp_path, max_bytes=10**9)
    cache.set("k1", {"v": 1}, ttl_seconds=3600)
    cache.flush()
    stats = cache.stats()
    assert stats["entries"] == 1  # stats.json itself not counted as an entry
    assert cache.get("k1") == {"v": 1}


def test_cache_evicts_oldest_over_max_bytes(tmp_path):
    now = [5000.0]
    # Measure one entry's size first, then bound the cache to two entries.
    probe = DiskCache(tmp_path / "probe", clock=lambda: now[0])
    probe.set("probe", {"data": "x" * 100}, ttl_seconds=3600)
    entry_bytes = (tmp_path / "probe" / "probe.json").stat().st_size

    cache = DiskCache(tmp_path / "bounded", clock=lambda: now[0], max_bytes=entry_bytes * 2)
    cache.set("oldest", {"data": "x" * 100}, ttl_seconds=3600)
    cache.set("middle", {"data": "x" * 100}, ttl_seconds=3600)
    cache.set("newest", {"data": "x" * 100}, ttl_seconds=3600)
    assert cache.get("oldest") is None       # evicted (oldest first)
    assert cache.get("middle") is not None
    assert cache.get("newest") is not None   # just-written entry protected
    stats = cache.stats()
    assert stats["entries"] == 2 and stats["bytes"] <= entry_bytes * 2


def test_prune_expired_removes_only_expired_and_corrupt(tmp_path):
    now = [7000.0]
    cache = DiskCache(tmp_path, clock=lambda: now[0])
    cache.set("short", {"v": 1}, ttl_seconds=10)
    cache.set("long", {"v": 2}, ttl_seconds=3600)
    (tmp_path / "corrupt.json").write_text("not json{{")
    cache.flush()  # stats.json must survive pruning
    now[0] += 11  # short is now expired; long is still live
    removed = cache.prune_expired()
    assert removed == 2  # expired + corrupt
    assert cache.get("long") == {"v": 2}
    assert (tmp_path / "stats.json").exists()
    assert cache.stats()["entries"] == 1
    assert cache.prune_expired() == 0  # idempotent on a clean cache


def test_stats_expired_entries_counts_expired_and_corrupt(tmp_path):
    now = [7000.0]
    cache = DiskCache(tmp_path, clock=lambda: now[0])
    assert cache.stats()["expired_entries"] == 0  # empty cache
    cache.set("short", {"v": 1}, ttl_seconds=10)
    cache.set("long", {"v": 2}, ttl_seconds=3600)
    (tmp_path / "corrupt.json").write_text("not json{{")
    stats = cache.stats()
    assert stats["entries"] == 3 and stats["expired_entries"] == 1  # corrupt only
    now[0] += 11  # short expires too; long stays live
    stats = cache.stats()
    assert stats["entries"] == 3 and stats["expired_entries"] == 2
    assert cache.prune_expired() == 2  # same rule stats() counts
    stats = cache.stats()
    assert stats["entries"] == 1 and stats["expired_entries"] == 0


def test_clear_removes_all_entries_and_resets_counters(tmp_path):
    cache = DiskCache(tmp_path)
    cache.set("live", {"v": 1}, ttl_seconds=3600)
    cache.set("also-live", {"v": 2}, ttl_seconds=3600)
    assert cache.get("live") == {"v": 1}  # hit
    assert cache.get("nope") is None  # miss
    before = cache.stats()
    assert before["entries"] == 2 and before["hits"] == 1 and before["misses"] == 1
    result = cache.clear()
    assert result["removed"] == 2
    assert result["bytes"] == before["bytes"]
    after = cache.stats()
    assert after == {"hits": 0, "misses": 0, "corrupts": 0, "entries": 0, "bytes": 0, "oldest_entry_age_seconds": 0, "expired_entries": 0, "hit_rate": 0}
    assert (tmp_path / "stats.json").exists()  # counters file kept, zeroed
    assert DiskCache(tmp_path).stats()["hits"] == 0  # persisted zeros reload
    assert cache.get("live") is None  # entry really gone (counts a fresh miss)
    cache.set("again", {"v": 3}, ttl_seconds=3600)
    assert cache.get("again") == {"v": 3}  # cache usable after clear
    assert DiskCache(tmp_path / "empty").clear() == {"removed": 0, "bytes": 0}


def test_stats_oldest_entry_age(tmp_path):
    import os
    import time

    cache = DiskCache(tmp_path)
    assert cache.stats()["hit_rate"] == 0  # no hits/misses yet: defined as 0
    assert cache.stats()["oldest_entry_age_seconds"] == 0  # empty cache
    cache.set("old", {"v": 1}, ttl_seconds=3600)
    cache.set("new", {"v": 2}, ttl_seconds=3600)
    files = [p for p in tmp_path.glob("*.json") if p.name != "stats.json"]
    assert len(files) == 2
    past = time.time() - 100
    for path in files:
        os.utime(path, (past, past))
    age = cache.stats()["oldest_entry_age_seconds"]
    assert 100 <= age < 110  # backdated entries report their age, clamped >= 0
    cache.clear()
    assert cache.stats()["oldest_entry_age_seconds"] == 0


def test_cache_just_written_survives_tiny_limit(tmp_path):
    cache = DiskCache(tmp_path, max_bytes=1)
    cache.set("only", {"data": "x" * 100}, ttl_seconds=3600)
    assert cache.get("only") is not None  # protected even though alone over the limit


def test_cache_expired_entries_swept_on_set(tmp_path):
    now = [6000.0]
    cache = DiskCache(tmp_path, clock=lambda: now[0], max_bytes=10**9)
    cache.set("stale", {"v": 1}, ttl_seconds=10)
    now[0] += 100  # stale entry now expired
    cache.set("fresh", {"v": 2}, ttl_seconds=3600)
    assert cache.get("stale") is None
    assert cache.stats()["entries"] == 1  # expired file swept during set()


def test_cache_max_bytes_validation_and_env(tmp_path, monkeypatch):
    from app.cache import default_cache

    with pytest.raises(ValueError):
        DiskCache(tmp_path, max_bytes=0)
    with pytest.raises(ValueError):
        DiskCache(tmp_path, max_bytes=-5)
    monkeypatch.setenv("FREE_SOCIAL_CACHE_MAX_BYTES", "1234")
    assert default_cache()._max_bytes == 1234
    monkeypatch.setenv("FREE_SOCIAL_CACHE_MAX_BYTES", "not-a-number")
    assert default_cache()._max_bytes is None  # invalid env -> unbounded (startup validation flags it)
    monkeypatch.setenv("FREE_SOCIAL_CACHE_MAX_BYTES", "0")
    assert default_cache()._max_bytes is None
