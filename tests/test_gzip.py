"""Gzip middleware tests: large payloads compress, small/plain untouched."""
from fastapi.testclient import TestClient

from app.fixture import FixtureProvider
from app.main import create_app


def _client():
    return TestClient(create_app(FixtureProvider()))


def test_large_search_response_is_gzipped_when_accepted():
    http = _client()
    gz = http.get("/free/tiktok/search", params={"q": "claude code", "limit": 20},
                  headers={"Accept-Encoding": "gzip"})
    assert gz.status_code == 200
    assert gz.headers.get("content-encoding") == "gzip"
    plain = http.get("/free/tiktok/search", params={"q": "claude code", "limit": 20},
                     headers={"Accept-Encoding": "identity"})
    assert plain.headers.get("content-encoding") is None
    assert gz.json() == plain.json()  # transparent decode yields identical payload
    assert gz.headers.get("x-request-id")  # logging middleware still applies


def test_small_response_is_not_compressed():
    http = _client()
    r = http.get("/health", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") is None


def test_gzip_can_be_disabled_by_env(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_GZIP", "off")
    http = TestClient(create_app(FixtureProvider()))
    r = http.get("/free/tiktok/search", params={"q": "claude code", "limit": 20},
                 headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") is None
