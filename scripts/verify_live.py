#!/usr/bin/env python3
"""Live verification runner for the 6 TikTok endpoints (operator-run).

Usage (from the repo root, with the provider selected via env):

    MS_TOKEN=... uv run python scripts/verify_live.py
    FREE_SOCIAL_STATE_FILE=.free-social-state.json uv run python scripts/verify_live.py

Each of the 6 operations is executed once against the real TikTok
provider (cache bypassed via use_cache=False) and a shaped one-line
summary is recorded. Results are printed to stdout and appended to
docs/LIVE_CHECKS.md. Without MS_TOKEN/storage_state the expected
tokenless profile is: video and transcript succeed, search/comments
fail with an honest shaped 502, profile/videos fail shaped — the runner
records whatever actually happens and exits 0 when all checks ran.

Secrets are never printed or written: only presence booleans for
MS_TOKEN / FREE_SOCIAL_STATE_FILE are recorded.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.errors import ApiError  # noqa: E402
from app.provider import get_provider  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER = REPO_ROOT / "docs" / "LIVE_CHECKS.md"

KNOWN_VIDEO_URL = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"
KNOWN_VIDEO_ID = "7707108966790221087"


def _summarize(op: str, result: dict) -> str:
    if op in ("search", "videos", "comments"):
        items = result.get("items") or []
        first_id = items[0].get("id", "-") if items else "-"
        return f"count={result.get('count')} first_id={first_id} next_cursor={result.get('next_cursor')}"
    if op == "profile":
        return f"username={result.get('username')} followers={result.get('followers')}"
    if op == "video":
        return f"id={result.get('id')} likes={result.get('likes')} views={result.get('views')}"
    if op == "transcript":
        return (
            f"source={result.get('source')} language={result.get('language')} "
            f"segments={len(result.get('segments') or [])}"
        )
    return f"keys={sorted(result)[:6]}"


def _scrub_detail(text: str) -> str:
    """Collapse whitespace and scrub credential/path values from a detail string.

    Provider messages can embed the raw state-file path or exception text
    (which may carry paths); the ledger must never persist those values.
    """
    out = " ".join(str(text).split())
    token = os.environ.get("MS_TOKEN") or os.environ.get("TIKTOK_MS_TOKEN")
    if token:
        out = out.replace(token, "***")
    state = os.environ.get("FREE_SOCIAL_STATE_FILE", "").strip()
    if state:
        out = out.replace(state, "<state-file>")
    home = str(Path.home())
    if home and home != "/":
        out = out.replace(home, "~")
    return out


def run_checks(provider) -> list[dict]:
    """Run all 6 operations once; return shaped result rows (never raises)."""
    checks = [
        ("search", lambda: provider.search("claude code", publish_window="30d", sort="most_liked", limit=3)),
        ("profile", lambda: provider.profile("duolingo")),
        ("videos", lambda: provider.videos("duolingo", limit=3)),
        ("video", lambda: provider.video(KNOWN_VIDEO_ID, KNOWN_VIDEO_URL)),
        ("comments", lambda: provider.comments(KNOWN_VIDEO_ID, KNOWN_VIDEO_URL, limit=3)),
        ("transcript", lambda: provider.transcript(KNOWN_VIDEO_ID, KNOWN_VIDEO_URL, language="en")),
    ]
    rows = []
    for op, call in checks:
        started = time.monotonic()
        try:
            result = call()
            rows.append({"op": op, "status": 200, "detail": _summarize(op, result),
                         "elapsed_ms": round((time.monotonic() - started) * 1000)})
        except ApiError as exc:
            # Collapse + scrub first: upstream-wrapped messages can be
            # multiline and embed paths/secrets that must not reach the ledger.
            detail = _scrub_detail(f"{exc.error}: {exc.message}")[:160]
            rows.append({"op": op, "status": exc.status, "detail": detail,
                         "elapsed_ms": round((time.monotonic() - started) * 1000)})
        except Exception as exc:  # record type only; messages may carry secrets
            rows.append({"op": op, "status": 500, "detail": f"unexpected {type(exc).__name__}",
                         "elapsed_ms": round((time.monotonic() - started) * 1000)})
    return rows


def render_section(
    rows: list[dict],
    *,
    generated_at: str,
    token_present: bool,
    state_present: bool,
    provider: str = "tiktok",
) -> str:
    lines = [
        f"## {generated_at}",
        "",
        f"- Provider: {provider}",
        f"- MS_TOKEN: {'set' if token_present else 'unset'}",
        f"- FREE_SOCIAL_STATE_FILE: {'set' if state_present else 'unset'}",
        "",
        "| op | status | elapsed_ms | detail |",
        "|---|---|---|---|",
    ]
    for row in rows:
        # Defense in depth: collapse any newlines and escape pipes so one
        # row is always exactly one markdown table line.
        detail = _scrub_detail(str(row["detail"])).replace("|", "\\|")
        lines.append(f"| {row['op']} | {row['status']} | {row['elapsed_ms']} | {detail} |")
    lines.append("")
    return "\n".join(lines)


def append_ledger(path: Path, section: str) -> None:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "# LIVE_CHECKS — canlı doğrulama kayıt defteri\n\n"
            "Bu dosya `scripts/verify_live.py` çıktısıdır; her koşu tarihli bir bölüm ekler. "
            "Token/state değerleri asla yazılmaz, yalnızca varlıkları (set/unset) işaretlenir.\n\n"
        )
    with path.open("a") as fh:
        fh.write(section)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify_live", description="Run all 6 TikTok endpoints live and record shaped results")
    parser.add_argument("--ledger", default=str(DEFAULT_LEDGER), help="ledger file to append (default docs/LIVE_CHECKS.md)")
    args = parser.parse_args(argv)

    # Force the real provider: an inherited fixture env must never make rows
    # indistinguishable from live ones (and an empty value must not crash).
    os.environ["FREE_SOCIAL_PROVIDER"] = "tiktok"
    provider = None
    try:
        provider = get_provider(use_cache=False)
        rows = run_checks(provider)
        section = render_section(
            rows,
            generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            token_present=bool(os.environ.get("MS_TOKEN") or os.environ.get("TIKTOK_MS_TOKEN")),
            state_present=bool(os.environ.get("FREE_SOCIAL_STATE_FILE", "").strip()),
        )
        append_ledger(Path(args.ledger), section)
        print(section)
        print(json.dumps({"event": "verify_live_complete", "rows": len(rows)}))
        return 0
    finally:
        # Close the persistent browser session (guarded like CLI) so repeated
        # operator runs never orphan Chromium/driver processes.
        if provider is not None and hasattr(provider, "close"):
            provider.close()


if __name__ == "__main__":
    raise SystemExit(main())
