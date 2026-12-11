"""Local-only CORS tests: localhost allowed, everything else not."""
import pytest
from fastapi.testclient import TestClient

from app.fixture import FixtureProvider
from app.main import create_app


@pytest.fixture(autouse=True)
def clean_cors_env(monkeypatch):
    monkeypatch.delenv("FREE_SOCIAL_CORS_ORIGINS", raising=False)


def test_localhost_origin_allowed_on_actual_request():
    http = TestClient(create_app(FixtureProvider()))
    r = http.get(
        "/free/tiktok/profile",
        params={"username": "duolingo"},
        headers={"Origin": "http://localhost:5173"},
    )
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert r.headers.get("access-control-allow-credentials") != "true"
    assert "etag" in r.headers.get("access-control-expose-headers", "").lower()
    assert "link" in r.headers.get("access-control-expose-headers", "").lower()


def test_non_localhost_origins_not_allowed():
    http = TestClient(create_app(FixtureProvider()))
    for origin in ("https://evil.example", "https://localhost.evil.example", "null"):
        r = http.get(
            "/free/tiktok/profile",
            params={"username": "duolingo"},
            headers={"Origin": origin},
        )
        assert r.status_code == 200  # server still answers; browser blocks
        assert "access-control-allow-origin" not in r.headers, origin


def test_preflight_from_localhost():
    http = TestClient(create_app(FixtureProvider()))
    r = http.options(
        "/free/tiktok/transcript",
        headers={
            "Origin": "http://127.0.0.1:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, if-none-match, x-request-id",
        },
    )
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == "http://127.0.0.1:3000"
    allow_methods = r.headers.get("access-control-allow-methods", "").upper()
    assert "POST" in allow_methods and "GET" in allow_methods
    allow_headers = r.headers.get("access-control-allow-headers", "").lower()
    assert "content-type" in allow_headers and "if-none-match" in allow_headers


def test_wildcard_env_origin_is_dropped(monkeypatch):
    # FREE_SOCIAL_CORS_ORIGINS=* must not silently widen to any origin
    # (validate_config flags it; runtime drops it regardless).
    monkeypatch.setenv("FREE_SOCIAL_CORS_ORIGINS", "*")
    http = TestClient(create_app(FixtureProvider()))
    r = http.get(
        "/free/tiktok/profile",
        params={"username": "duolingo"},
        headers={"Origin": "https://evil.example"},
    )
    assert "access-control-allow-origin" not in r.headers


def test_cors_headers_on_synthesized_500():
    # CORS is the outermost layer: even the logging middleware's
    # synthesized 500 response carries the allowed origin header.
    class BoomProvider(FixtureProvider):
        def profile(self, username):
            raise RuntimeError("boom")

    http = TestClient(create_app(BoomProvider()), raise_server_exceptions=False)
    r = http.get(
        "/free/tiktok/profile",
        params={"username": "duolingo"},
        headers={"Origin": "http://localhost:5173"},
    )
    assert r.status_code == 500
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_extra_origins_from_env(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_CORS_ORIGINS", "https://tools.example, http://127.0.0.1:8080")
    http = TestClient(create_app(FixtureProvider()))
    r = http.get(
        "/free/tiktok/profile",
        params={"username": "duolingo"},
        headers={"Origin": "https://tools.example"},
    )
    assert r.headers.get("access-control-allow-origin") == "https://tools.example"
