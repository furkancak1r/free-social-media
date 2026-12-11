"""ETag + Cache-Control tests for GET /free/tiktok/* (304 short-circuit)."""
from fastapi.testclient import TestClient

from app.fixture import FixtureProvider
from app.main import create_app


def test_get_etag_and_ttl_aligned_cache_control():
    http = TestClient(create_app(FixtureProvider()))
    r = http.get("/free/tiktok/profile", params={"username": "duolingo"})
    assert r.status_code == 200
    etag = r.headers.get("etag")
    assert etag and etag.startswith('"') and etag.endswith('"')
    assert r.headers.get("cache-control") == "private, max-age=3600"  # profile TTL
    assert r.headers.get("x-request-id")  # logging flow preserved

    s = http.get("/free/tiktok/search", params={"q": "claude code"})
    assert s.headers.get("cache-control") == "private, max-age=120"  # search TTL
    assert s.headers.get("etag") != etag


def test_if_none_match_returns_empty_304():
    http = TestClient(create_app(FixtureProvider()))
    first = http.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 2})
    etag = first.headers["etag"]
    second = http.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 2},
        headers={"If-None-Match": etag},
    )
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers.get("etag") == etag
    assert second.headers.get("cache-control") == "private, max-age=300"
    # Stale tag -> full body again.
    stale = http.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 2},
        headers={"If-None-Match": '"deadbeef"'},
    )
    assert stale.status_code == 200 and stale.json()["count"] == 2
    # Weak validator and star forms also match.
    weak = http.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 2},
        headers={"If-None-Match": f"W/{etag}"},
    )
    assert weak.status_code == 304
    star = http.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 2},
        headers={"If-None-Match": "*"},
    )
    assert star.status_code == 304


def test_post_and_no_cache_are_no_store_without_etag():
    http = TestClient(create_app(FixtureProvider()))
    posted = http.post("/free/tiktok/profile", json={"username": "duolingo"})
    assert posted.status_code == 200
    assert posted.headers.get("cache-control") == "no-store"
    assert "etag" not in posted.headers

    fresh = http.get("/free/tiktok/profile", params={"username": "duolingo", "no_cache": "true"})
    assert fresh.headers.get("cache-control") == "no-store"
    assert "etag" not in fresh.headers


def test_errors_and_health_untouched():
    http = TestClient(create_app(FixtureProvider()))
    bad = http.get("/free/tiktok/search")  # missing q -> shaped 400
    assert bad.status_code == 400
    assert "etag" not in bad.headers
    assert "cache-control" not in bad.headers
    health = http.get("/health")
    assert "etag" not in health.headers


def test_etag_with_gzip_roundtrip():
    http = TestClient(create_app(FixtureProvider()))
    gz = http.get(
        "/free/tiktok/search",
        params={"q": "claude code", "limit": 20},
        headers={"Accept-Encoding": "gzip"},
    )
    assert gz.status_code == 200
    assert gz.headers.get("content-encoding") == "gzip"
    etag = gz.headers["etag"]
    again = http.get(
        "/free/tiktok/search",
        params={"q": "claude code", "limit": 20},
        headers={"Accept-Encoding": "gzip", "If-None-Match": etag},
    )
    assert again.status_code == 304 and again.content == b""
