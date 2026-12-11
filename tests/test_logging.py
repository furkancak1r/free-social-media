"""Structured HTTP request logging tests (stderr JSON lines, networkless)."""
import json

from fastapi.testclient import TestClient

from app.main import create_app


def _client(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("FREE_SOCIAL_LOG", raising=False)
    monkeypatch.delenv("FREE_SOCIAL_LOG_LEVEL", raising=False)
    monkeypatch.delenv("FREE_SOCIAL_RATE_LIMIT", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return TestClient(create_app())


def _log_entries(capsys):
    err = capsys.readouterr().err
    return [json.loads(line) for line in err.splitlines() if line.startswith("{")], err


def test_request_log_records_cache_miss_then_hit(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path)
    assert http.get("/free/tiktok/profile", params={"username": "duolingo"}).status_code == 200
    assert http.get("/free/tiktok/profile", params={"username": "duolingo"}).status_code == 200
    entries, err = _log_entries(capsys)
    profile_logs = [e for e in entries if e["path"] == "/free/tiktok/profile"]
    assert len(profile_logs) == 2
    assert profile_logs[0]["cache"] == "miss"
    assert profile_logs[1]["cache"] == "hit"
    for entry in profile_logs:
        assert entry["event"] == "request"
        assert entry["method"] == "GET"
        assert entry["status"] == 200
        assert isinstance(entry["duration_ms"], int) and entry["duration_ms"] >= 0
        assert entry["provider"] == "fixture"
        assert entry["rate_limited"] is False
    # Query values (potential secrets) are never logged.
    assert "duolingo" not in err


def test_server_timing_header_reports_total_and_cache(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path)
    first = http.get("/free/tiktok/profile", params={"username": "duolingo"})
    assert "total;dur=" in first.headers.get("server-timing", "")
    assert 'cache;desc="miss"' in first.headers["server-timing"]
    second = http.get("/free/tiktok/profile", params={"username": "duolingo"})
    assert 'cache;desc="hit"' in second.headers["server-timing"]
    # Non-provider routes still carry the total, without a cache entry.
    health = http.get("/health")
    timing = health.headers.get("server-timing", "")
    assert "total;dur=" in timing and "cache;desc" not in timing


def test_request_log_rate_limited_flag(monkeypatch, tmp_path, capsys):
    http = _client(
        monkeypatch, tmp_path,
        FREE_SOCIAL_RATE_PER_HOUR="1", FREE_SOCIAL_RATE_PER_DAY="100000",
    )
    assert http.get("/free/tiktok/profile", params={"username": "alpha"}).status_code == 200
    assert http.get("/free/tiktok/profile", params={"username": "beta"}).status_code == 429
    entries, _err = _log_entries(capsys)
    blocked = [e for e in entries if e["status"] == 429]
    assert blocked and blocked[-1]["rate_limited"] is True
    assert blocked[-1]["cache"] == "miss"


def test_request_log_unknown_route_status(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path)
    assert http.get("/nope").status_code == 404
    entries, _err = _log_entries(capsys)
    assert entries[-1]["status"] == 404
    assert entries[-1]["path"] == "/nope"


def test_request_log_disabled_by_env(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path, FREE_SOCIAL_LOG="off")
    assert http.get("/health").status_code == 200
    entries, _err = _log_entries(capsys)
    assert entries == []


def test_request_id_generated_and_matches_log(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path)
    r = http.get("/health")
    rid = r.headers.get("x-request-id")
    assert rid and len(rid) == 32  # uuid4 hex
    entries, _err = _log_entries(capsys)
    assert entries[0]["request_id"] == rid


def test_request_id_echoes_valid_incoming(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path)
    r = http.get("/health", headers={"x-request-id": "corr-test-123"})
    assert r.headers.get("x-request-id") == "corr-test-123"
    entries, _err = _log_entries(capsys)
    assert entries[0]["request_id"] == "corr-test-123"


def test_request_id_invalid_incoming_is_replaced(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path)
    r = http.get("/health", headers={"x-request-id": "bad id with spaces"})
    rid = r.headers.get("x-request-id")
    assert rid != "bad id with spaces" and len(rid) == 32
    entries, _err = _log_entries(capsys)
    assert entries[0]["request_id"] == rid


def test_request_id_header_present_when_logging_disabled(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path, FREE_SOCIAL_LOG="off")
    r = http.get("/health")
    assert r.status_code == 200
    assert r.headers.get("x-request-id")  # header survives log-off path


def test_request_log_error_level_only_logs_failures(monkeypatch, tmp_path, capsys):
    http = _client(monkeypatch, tmp_path, FREE_SOCIAL_LOG_LEVEL="error")
    ok = http.get("/health")
    assert ok.status_code == 200
    assert ok.headers.get("x-request-id")  # header present even when log line is skipped
    assert http.get("/nope").status_code == 404
    entries, _err = _log_entries(capsys)
    assert len(entries) == 1 and entries[0]["status"] == 404


def test_unhandled_exception_logs_500_and_carries_request_id(capsys):
    from fastapi.testclient import TestClient

    from app.main import create_app

    class BoomProvider:
        name = "boom"

        def profile(self, username):
            raise RuntimeError("boom-secret-detail")

    http = TestClient(create_app(BoomProvider()), raise_server_exceptions=False)
    r = http.get("/free/tiktok/profile", params={"username": "duolingo"})
    assert r.status_code == 500
    assert r.json() == {"code": 500, "message": "internal error", "error": "internal_error"}
    rid = r.headers.get("x-request-id")
    assert rid
    entries, err = _log_entries(capsys)
    assert entries[-1]["status"] == 500
    assert entries[-1]["request_id"] == rid
    assert "boom-secret-detail" not in err  # exception detail never logged
    assert "boom-secret-detail" not in r.text
