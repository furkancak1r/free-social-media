"""Fail-fast startup configuration validation tests (networkless)."""
import pytest

from app.config import validate_config

ENV_KEYS = [
    "FREE_SOCIAL_PROVIDER",
    "FREE_SOCIAL_CACHE",
    "FREE_SOCIAL_CACHE_DIR",
    "FREE_SOCIAL_CACHE_MAX_BYTES",
    "FREE_SOCIAL_NEGATIVE_TTL_SECONDS",
    "FREE_SOCIAL_TIMEOUT_SECONDS",
    "FREE_SOCIAL_CORS_ORIGINS",
    "FREE_SOCIAL_RATE_LIMIT",
    "FREE_SOCIAL_RATE_PER_HOUR",
    "FREE_SOCIAL_RATE_PER_DAY",
    "TIKTOK_REGION",
    "TIKTOK_BROWSER",
    "TIKTOK_HEADLESS",
    "TIKTOK_HEADED_FALLBACK",
    "TIKTOK_HIDDEN_WINDOW",
    "WHISPER_BACKEND",
    "FREE_SOCIAL_WHISPER_PRELOAD",
    "FREE_SOCIAL_STATE_FILE",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_clean_env_has_no_errors():
    assert validate_config() == []


def test_validate_config_collects_all_problems(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus")
    monkeypatch.setenv("TIKTOK_REGION", "XX")
    monkeypatch.setenv("TIKTOK_BROWSER", "netscape")
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_HOUR", "0")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_MAX_BYTES", "-1")
    monkeypatch.setenv("WHISPER_BACKEND", "cloud")
    monkeypatch.setenv("FREE_SOCIAL_WHISPER_PRELOAD", "maybe")
    monkeypatch.setenv("FREE_SOCIAL_TIMEOUT_SECONDS", "0")
    monkeypatch.setenv("FREE_SOCIAL_CORS_ORIGINS", "*")
    monkeypatch.setenv("TIKTOK_HEADED_FALLBACK", "maybe")
    monkeypatch.setenv("TIKTOK_HIDDEN_WINDOW", "maybe")
    errors = validate_config()
    joined = " | ".join(errors)
    assert "FREE_SOCIAL_PROVIDER" in joined
    assert "TIKTOK_REGION" in joined
    assert "TIKTOK_BROWSER" in joined
    assert "FREE_SOCIAL_RATE_PER_HOUR" in joined
    assert "FREE_SOCIAL_CACHE_MAX_BYTES" in joined
    assert "WHISPER_BACKEND" in joined
    assert "FREE_SOCIAL_WHISPER_PRELOAD" in joined
    assert "FREE_SOCIAL_TIMEOUT_SECONDS" in joined
    assert "FREE_SOCIAL_CORS_ORIGINS" in joined
    assert "TIKTOK_HEADED_FALLBACK" in joined
    assert "TIKTOK_HIDDEN_WINDOW" in joined
    assert len(errors) >= 10


def test_validate_config_state_file_missing_and_corrupt(monkeypatch, tmp_path):
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(tmp_path / "missing.json"))
    errors = validate_config()
    assert any("FREE_SOCIAL_STATE_FILE" in e and "no such file" in e for e in errors)

    corrupt = tmp_path / "state.json"
    corrupt.write_text("not json{{")
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(corrupt))
    errors = validate_config()
    assert any("FREE_SOCIAL_STATE_FILE" in e and "storage_state" in e for e in errors)

    corrupt.write_text('{"cookies": [], "origins": []}')
    assert validate_config() == []


def test_validate_config_cache_dir_pointing_to_file(monkeypatch, tmp_path):
    a_file = tmp_path / "afile"
    a_file.write_text("x")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(a_file))
    errors = validate_config()
    assert any("FREE_SOCIAL_CACHE_DIR" in e for e in errors)


def test_lifespan_surfaces_invalid_config_but_keeps_503_behavior(monkeypatch, capsys):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider")
    with TestClient(create_app()) as http:
        err = capsys.readouterr().err
        assert "invalid_configuration" in err
        assert "FREE_SOCIAL_PROVIDER" in err
        # Startup did not crash; per-request 503 behavior is preserved.
        assert http.get("/health").status_code == 503


def test_runtime_parsing_aligns_with_validation(monkeypatch):
    # Values validation accepts (after strip/case normalization) must be
    # parsed identically at runtime — no accept-here/reject-there split.
    from app.provider import get_provider, validate_region
    from app.tiktok_provider import _browser_from_env

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", " Fixture ")
    monkeypatch.setenv("FREE_SOCIAL_CACHE", "off")
    monkeypatch.setenv("FREE_SOCIAL_RATE_LIMIT", "off")
    assert validate_config() == []
    assert get_provider().name == "fixture"

    monkeypatch.setenv("TIKTOK_BROWSER", " Chromium ")
    assert _browser_from_env() == "chromium"
    assert validate_region(" us ") == "US"

    # Whisper backend + cache dir: padded values validate AND parse the same.
    from pathlib import Path as _Path

    from app.cache import default_cache
    from app.tiktok_provider import _whisper_backend_from_env

    monkeypatch.setenv("WHISPER_BACKEND", " MLX ")
    assert validate_config() == []
    assert _whisper_backend_from_env() == "mlx"
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", "  some/dir  ")
    assert validate_config() == []
    assert default_cache().dir == _Path("some/dir")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", "   ")
    assert default_cache().dir == _Path(".cache/free-social")


def test_cache_false_values_disable_cache_at_runtime(monkeypatch):
    from app.provider import get_provider

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("FREE_SOCIAL_RATE_LIMIT", "off")
    for value in ("false", "0", "no", "off"):
        monkeypatch.setenv("FREE_SOCIAL_CACHE", value)
        prov = get_provider()
        assert type(prov).__name__ == "FixtureProvider", value  # unwrapped = cache disabled


def test_lifespan_clean_config_has_no_validation_errors(monkeypatch, capsys):
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    with TestClient(create_app()) as http:
        assert http.get("/health").status_code == 200
    assert "invalid_configuration" not in capsys.readouterr().err
