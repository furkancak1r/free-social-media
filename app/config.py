"""Fail-fast environment validation, run once at server startup (lifespan).

validate_config() collects ALL problems (never raises) so operators see
every misconfiguration at boot instead of at first request. The lifespan
prints each error as a shaped JSON line on stderr
{"code": 503, "message": ..., "error": "invalid_configuration"} and the
server still starts — per-request behavior is unchanged (unknown provider
still surfaces as a shaped 503 per request, invalid runtime values fall
back to documented defaults where they already did).
"""
import json
import os
from pathlib import Path

from app.provider import SUPPORTED_REGIONS

_KNOWN_PROVIDERS = {"fixture", "tiktok", "tiktokapi"}
_KNOWN_BROWSERS = {"chromium", "firefox", "webkit"}
_BOOL_VALUES = {"", "on", "off", "true", "false", "1", "0", "yes", "no"}


def _check_bool(errors: list[str], name: str) -> None:
    value = os.environ.get(name, "")
    if value.strip().lower() not in _BOOL_VALUES:
        errors.append(f"{name} must be a boolean value (on/off/true/false/1/0/yes/no), got {value!r}")


def _check_positive_int(errors: list[str], name: str) -> None:
    raw = os.environ.get(name, "")
    if raw.strip() == "":
        return
    try:
        value = int(raw)
    except ValueError:
        errors.append(f"{name} must be a positive integer, got {raw!r}")
        return
    if value <= 0:
        errors.append(f"{name} must be > 0, got {raw!r}")


def validate_config() -> list[str]:
    """Return all configuration problems found in the environment (may be empty)."""
    errors: list[str] = []

    provider = os.environ.get("FREE_SOCIAL_PROVIDER", "fixture").strip().lower()
    if provider not in _KNOWN_PROVIDERS:
        errors.append(
            f"FREE_SOCIAL_PROVIDER must be one of {sorted(_KNOWN_PROVIDERS)}, got {provider!r}"
        )

    _check_bool(errors, "FREE_SOCIAL_CACHE")
    _check_bool(errors, "FREE_SOCIAL_RATE_LIMIT")
    _check_bool(errors, "FREE_SOCIAL_WHISPER_PRELOAD")

    cache_dir = os.environ.get("FREE_SOCIAL_CACHE_DIR", "").strip()
    if cache_dir and Path(cache_dir).is_file():
        errors.append(f"FREE_SOCIAL_CACHE_DIR points to a file, expected a directory: {cache_dir!r}")

    _check_positive_int(errors, "FREE_SOCIAL_RATE_PER_HOUR")
    _check_positive_int(errors, "FREE_SOCIAL_RATE_PER_DAY")
    _check_positive_int(errors, "FREE_SOCIAL_CACHE_MAX_BYTES")
    _check_positive_int(errors, "FREE_SOCIAL_NEGATIVE_TTL_SECONDS")
    _check_positive_int(errors, "FREE_SOCIAL_TIMEOUT_SECONDS")

    cors_origins = [
        o.strip()
        for o in os.environ.get("FREE_SOCIAL_CORS_ORIGINS", "").split(",")
        if o.strip()
    ]
    for origin in cors_origins:
        if origin == "*" or not origin.startswith(("http://", "https://")):
            errors.append(
                f"FREE_SOCIAL_CORS_ORIGINS entries must be http(s) origins (no wildcard), got {origin!r}"
            )
            break

    region = os.environ.get("TIKTOK_REGION", "").strip().upper()
    if region and region not in SUPPORTED_REGIONS:
        errors.append(f"TIKTOK_REGION must be one of {sorted(SUPPORTED_REGIONS)}, got {region!r}")

    browser = os.environ.get("TIKTOK_BROWSER", "").strip().lower()
    if browser and browser not in _KNOWN_BROWSERS:
        errors.append(f"TIKTOK_BROWSER must be one of {sorted(_KNOWN_BROWSERS)}, got {browser!r}")

    _check_bool(errors, "TIKTOK_HEADLESS")
    _check_bool(errors, "TIKTOK_HEADED_FALLBACK")
    _check_bool(errors, "TIKTOK_HIDDEN_WINDOW")

    backend = os.environ.get("WHISPER_BACKEND", "").strip().lower()
    if backend and backend not in ("auto", "mlx", "faster"):
        errors.append(f"WHISPER_BACKEND must be one of ['auto', 'faster', 'mlx'], got {backend!r}")

    state_file = os.environ.get("FREE_SOCIAL_STATE_FILE", "").strip()
    if state_file:
        path = Path(state_file)
        if not path.is_file():
            errors.append(f"FREE_SOCIAL_STATE_FILE is set but no such file exists: {state_file!r}")
        else:
            try:
                json.loads(path.read_text())
            except (OSError, ValueError) as exc:
                errors.append(f"FREE_SOCIAL_STATE_FILE is not a readable storage_state JSON file: {exc}")

    return errors
