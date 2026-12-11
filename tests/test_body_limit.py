"""POST body size ceiling tests: stream-counted 413, shape preserved."""
import json

from fastapi.testclient import TestClient

from app.fixture import FixtureProvider
from app.main import MAX_BODY_BYTES, create_app


class _CountingProvider(FixtureProvider):
    def __init__(self):
        super().__init__()
        self.profile_calls = 0

    def profile(self, username):
        self.profile_calls += 1
        return super().profile(username)


def _body_of(username_len: int) -> bytes:
    return json.dumps({"username": "a" * username_len}).encode()


def test_oversized_post_is_shaped_413_before_provider():
    prov = _CountingProvider()
    http = TestClient(create_app(prov))
    r = http.post(
        "/free/tiktok/profile", content=_body_of(MAX_BODY_BYTES),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 413
    body = r.json()
    assert body["code"] == 413 and body["error"] == "request_too_large"
    assert "detail" not in body
    assert prov.profile_calls == 0  # rejected before any provider work
    assert r.headers.get("x-request-id")  # logging/correlation flow preserved
    assert r.headers.get("x-content-type-options") == "nosniff"


def test_body_at_exact_limit_passes():
    prov = _CountingProvider()
    http = TestClient(create_app(prov))
    overhead = len(_body_of(0))
    exact = _body_of(MAX_BODY_BYTES - overhead)
    assert len(exact) == MAX_BODY_BYTES
    r = http.post(
        "/free/tiktok/profile", content=exact,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200
    assert prov.profile_calls == 1


def test_normal_post_and_get_unaffected():
    http = TestClient(create_app(FixtureProvider()))
    assert http.post("/free/tiktok/profile", json={"username": "duolingo"}).status_code == 200
    assert http.get("/free/tiktok/profile", params={"username": "duolingo"}).status_code == 200
    assert http.post("/free/tiktok/profile").status_code == 400  # empty body still fine


def test_chunked_body_without_content_length_is_counted():
    # Raw ASGI: no Content-Length header at all, body arrives in chunks —
    # the ceiling counts the stream, so chunked oversize still 413s.
    import asyncio

    app = create_app(FixtureProvider())
    payload = _body_of(MAX_BODY_BYTES)
    chunks = [payload[i:i + 8192] for i in range(0, len(payload), 8192)]
    sent = []

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(0), "more_body": bool(chunks)}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": "/free/tiktok/profile",
        "raw_path": b"/free/tiktok/profile",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],  # no content-length
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
        "scheme": "http",
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 413
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert json.loads(body)["error"] == "request_too_large"
