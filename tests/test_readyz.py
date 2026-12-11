"""Shallow readiness endpoint tests: /readyz is side-effect free."""
import pytest
from fastapi.testclient import TestClient

from app.fixture import FixtureProvider
from app.main import create_app


class _CountingProvider(FixtureProvider):
    def __init__(self):
        super().__init__()
        self.warmups = 0
        self.session_health_calls = 0

    def warmup(self):
        self.warmups += 1

    def session_health(self):
        self.session_health_calls += 1
        return super().session_health() if hasattr(super(), "session_health") else {}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ("FREE_SOCIAL_PROVIDER", "TIKTOK_REGION", "TIKTOK_BROWSER", "WHISPER_BACKEND"):
        monkeypatch.delenv(key, raising=False)


def test_readyz_ready_without_side_effects():
    prov = _CountingProvider()
    http = TestClient(create_app(prov))
    r = http.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "provider": "fixture", "config_ok": True}
    assert prov.warmups == 0  # shallow: no browser/session warmup
    assert prov.session_health_calls == 0  # shallow: no deep session probe


def test_readyz_invalid_config_is_shaped_503(monkeypatch):
    monkeypatch.setenv("TIKTOK_REGION", "XX")
    http = TestClient(create_app(FixtureProvider()))
    r = http.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert body["code"] == 503 and body["error"] == "invalid_configuration"
    assert "TIKTOK_REGION" in body["message"]


def test_readyz_unknown_provider_is_shaped_503(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider")
    http = TestClient(create_app())  # env-resolved provider
    r = http.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    # validate_config runs first: unknown provider surfaces there.
    assert body["code"] == 503 and body["error"] == "invalid_configuration"
    assert "FREE_SOCIAL_PROVIDER" in body["message"]


def test_readyz_default_provider_not_resolved():
    # Production path: create_app() with the env-resolved provider and no
    # lifespan. /readyz (and the request logger's provider name) must not
    # resolve it — no provider/limiter/cache construction at all.
    from app.provider import EnvTikTokProvider

    prov = EnvTikTokProvider()
    http = TestClient(create_app(prov))  # no `with`: lifespan never runs
    r = http.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready", "provider": "fixture", "config_ok": True}
    assert prov._instance is None


def test_version_endpoint_without_resolving_provider():
    from app.provider import EnvTikTokProvider

    prov = EnvTikTokProvider()
    http = TestClient(create_app(prov))  # no lifespan: provider must stay lazy
    r = http.get("/version")
    assert r.status_code == 200
    body = r.json()
    assert body["service"] == "free-social-media"
    assert body["version"]  # installed metadata or the 0.1.0 fallback
    assert body["provider"] == "fixture"
    import platform

    assert body["python_version"] == platform.python_version()
    # started_at is the same app-start instant /health reports.
    from datetime import datetime

    started = datetime.fromisoformat(body["started_at"])
    assert started.tzinfo is not None
    assert prov._instance is None  # /version itself resolved nothing
    health = http.get("/health").json()
    assert health["started_at"] == body["started_at"]
    # uptime_seconds: same app-start origin as /health (allow 1s race).
    assert isinstance(body["uptime_seconds"], int) and body["uptime_seconds"] >= 0
    assert abs(body["uptime_seconds"] - health["uptime_seconds"]) <= 1


def test_session_reset_closes_provider_and_is_idempotent():
    class ClosingProvider(FixtureProvider):
        def __init__(self):
            super().__init__()
            self.close_calls = 0

        def close(self):
            self.close_calls += 1

    prov = ClosingProvider()
    http = TestClient(create_app(prov))
    r = http.post("/session/reset")
    assert r.status_code == 200
    assert r.json() == {"status": "reset", "provider": "fixture"}
    assert prov.close_calls == 1
    assert http.post("/session/reset").status_code == 200
    assert prov.close_calls == 2
    assert http.get("/session/reset").status_code == 405


def test_session_reset_does_not_resolve_env_provider():
    from app.provider import EnvTikTokProvider

    prov = EnvTikTokProvider()
    http = TestClient(create_app(prov))  # no lifespan
    r = http.post("/session/reset")
    assert r.status_code == 200
    assert r.json() == {"status": "reset", "provider": "fixture"}
    assert prov._instance is None  # close on an unstarted session is a no-op


def test_health_contract_unchanged():
    http = TestClient(create_app(FixtureProvider()))
    r = http.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert "session" in r.json()
