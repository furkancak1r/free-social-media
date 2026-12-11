"""Security headers middleware tests (nosniff + frame protection)."""
from fastapi.testclient import TestClient

from app.fixture import FixtureProvider
from app.main import create_app


def _assert_security_headers(resp):
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "no-referrer"
    perms = resp.headers.get("permissions-policy", "")
    assert "camera=()" in perms and "microphone=()" in perms and "geolocation=()" in perms
    csp = resp.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'" in csp
    assert "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'" in csp
    assert "img-src 'self' data:" in csp


def test_security_headers_on_success_and_errors():
    http = TestClient(create_app(FixtureProvider()))
    ok = http.get("/health")
    assert ok.status_code == 200
    _assert_security_headers(ok)
    assert ok.headers.get("x-request-id")  # logging/request-id flow preserved

    missing = http.get("/definitely-not-a-route")
    assert missing.status_code == 404
    _assert_security_headers(missing)

    bad = http.get("/free/tiktok/search")  # missing q -> shaped 400
    assert bad.status_code == 400
    _assert_security_headers(bad)


def test_security_headers_on_docs():
    http = TestClient(create_app(FixtureProvider()))
    docs = http.get("/docs")
    assert docs.status_code == 200
    _assert_security_headers(docs)
    spec = http.get("/openapi.json")
    assert spec.status_code == 200
    _assert_security_headers(spec)


def test_security_headers_with_gzip_and_post():
    http = TestClient(create_app(FixtureProvider()))
    gz = http.get(
        "/free/tiktok/search",
        params={"q": "claude code", "limit": 20},
        headers={"Accept-Encoding": "gzip"},
    )
    assert gz.status_code == 200
    assert gz.headers.get("content-encoding") == "gzip"
    _assert_security_headers(gz)

    posted = http.post("/free/tiktok/profile", json={"username": "duolingo"})
    assert posted.status_code == 200
    _assert_security_headers(posted)


def test_health_endpoints_are_no_store():
    http = TestClient(create_app(FixtureProvider()))
    for path in ("/health", "/health/cache", "/readyz", "/version"):
        resp = http.get(path)
        assert resp.status_code == 200, path
        assert resp.headers.get("cache-control") == "no-store", path
    # TikTok GETs keep their TTL-aligned caching (ETag layer), not no-store.
    search = http.get("/free/tiktok/search", params={"q": "claude code", "limit": 1})
    assert search.status_code == 200
    assert search.headers.get("cache-control") != "no-store"
    assert search.headers.get("cache-control", "").startswith("private, max-age=")
    # Non-health, non-TikTok paths are untouched by the rule.
    root = http.get("/")
    assert root.headers.get("cache-control") != "no-store"


def test_security_headers_on_synthesized_500():
    class BoomProvider:
        name = "boom"

        def profile(self, username):
            raise RuntimeError("boom")

    http = TestClient(create_app(BoomProvider()), raise_server_exceptions=False)
    r = http.get("/free/tiktok/profile", params={"username": "duolingo"})
    assert r.status_code == 500
    _assert_security_headers(r)
    assert r.headers.get("x-request-id")  # correlation header also survives
