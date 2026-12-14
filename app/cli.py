"""CLI over the same provider protocol as the HTTP/MCP layers.

Usage:
  free-social serve --host 127.0.0.1 --port 8000
  free-social search --q "claude code" --publish-window 30d --sort most_liked --limit 20 --json
  free-social profile --username duolingo
  free-social videos --username duolingo --limit 10
  free-social video --url https://www.tiktok.com/@user/video/123
  free-social comments --id 7707108966790221087
  free-social transcript --id 7707108966790221087
  echo '{"op":"search","q":"claude code","limit":2}' | free-social batch
  free-social login  # headed TikTok login, then saves storage_state + MS_TOKEN

Output is JSON on stdout, except with --output/-o (single commands):
the full result goes to that new file and stdout carries only a short
{"output", "bytes"} summary. Errors are the upstream-style
{"code", "message", "error"} body on stderr with exit code 1.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from app.errors import ApiError, bad_request
from app.provider import (
    COMMENTS_DEFAULT_MAX,
    SEARCH_MAX,
    VIDEOS_MAX,
    clean_username,
    get_provider,
    normalize_reply_to,
    parse_cursor,
    parse_platform_ref,
    parse_video_ref,
    validate_comment_sort,
    validate_exclude_authors,
    validate_language,
    validate_limit,
    validate_max_likes,
    validate_max_shares,
    validate_merge_gap_ms,
    validate_min_duration_ms,
    validate_min_likes,
    validate_min_replies,
    validate_min_segment_chars,
    validate_publish_window,
    validate_region,
    validate_search_date_range,
    validate_search_hashtag,
    validate_search_offset,
    validate_sort,
    validate_transcript_format,
    validate_transcript_max_chars,
    validate_transcript_translate,
    validate_transcript_window,
    validate_video_sort,
    validate_videos_duration_range,
    validate_whisper_model,
)


def _add_ref_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--url", default=None, help="TikTok video URL")
    p.add_argument("--id", default=None, help="numeric TikTok video id")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="free-social", description="Local free TikTok data (fixture provider by default)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("search", help="Search TikTok videos")
    p.add_argument("--q", required=True)
    p.add_argument("--publish-window", default="30d")
    p.add_argument("--sort", default="most_liked")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--region", default="US")
    p.add_argument("--offset", type=int, default=0, help="skip this many results before returning the page")
    p.add_argument("--min-likes", type=int, default=0, help="only return results with at least this many likes")
    p.add_argument("--exclude-authors", default=None, help="comma-separated author usernames to drop from results")
    p.add_argument("--hashtag", default=None, help="only return results whose hashtags include this tag (with or without #)")
    p.add_argument("--dedupe-authors", action="store_true", help="keep only the first result per author")
    p.add_argument("--created-after", default=None, help="only return results created on/after this ISO date (YYYY-MM-DD or datetime)")
    p.add_argument("--created-before", default=None, help="only return results created before this ISO date/datetime (date-only covers the whole day)")
    p.add_argument("--min-duration-ms", type=int, default=0, help="only return results at least this long (ms)")
    p.add_argument("--max-likes", type=int, default=None, help="only return results with at most this many likes")
    p.add_argument("--max-shares", type=int, default=None, help="only return results with at most this many shares")
    p.add_argument("--json", action="store_true", help="emit JSON (always on; accepted for agent compatibility)")
    p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
    p.add_argument("--output", "-o", default=None, help="write result JSON to this file instead of stdout (refuses to overwrite)")

    p = sub.add_parser("profile", help="Public TikTok profile")
    p.add_argument("--username", required=True)
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
    p.add_argument("--output", "-o", default=None, help="write result JSON to this file instead of stdout (refuses to overwrite)")

    p = sub.add_parser("videos", help="Account's latest videos")
    p.add_argument("--username", required=True)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--cursor", default=None, help="opaque pagination cursor from a previous next_cursor")
    p.add_argument("--sort", default=None, choices=["newest", "oldest", "most_liked", "least_liked", "most_viewed", "least_viewed", "most_commented", "least_commented", "most_shared", "least_shared"], help="page-internal ordering: newest, oldest, most_liked, least_liked, most_viewed, least_viewed, most_commented, least_commented, most_shared or least_shared")
    p.add_argument("--publish-window", default="all", help="page-internal recency filter: 24h|7d|30d|90d|180d|all (default all)")
    p.add_argument("--min-duration-ms", type=int, default=None, help="page-internal filter: keep videos at least this long (ms)")
    p.add_argument("--max-duration-ms", type=int, default=None, help="page-internal filter: keep videos at most this long (ms)")
    p.add_argument("--hashtag", default=None, help="page-internal filter: keep videos whose hashtags include this tag (with or without #)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
    p.add_argument("--output", "-o", default=None, help="write result JSON to this file instead of stdout (refuses to overwrite)")

    p = sub.add_parser("video", help="Single video details")
    _add_ref_args(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
    p.add_argument("--output", "-o", default=None, help="write result JSON to this file instead of stdout (refuses to overwrite)")

    p = sub.add_parser("comments", help="Video comments")
    _add_ref_args(p)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--cursor", default=None, help="opaque pagination cursor from a previous next_cursor")
    p.add_argument("--reply-to", default=None, help="parent comment id; return its replies instead of top-level comments")
    p.add_argument("--sort", default=None, choices=["top", "newest", "oldest", "most_replies", "least_replies"], help="page-internal ordering: top (likes), newest, oldest, most_replies or least_replies")
    p.add_argument("--exclude-authors", default=None, help="comma-separated author usernames to drop from results")
    p.add_argument("--hashtag", default=None, help="only return comments whose hashtags include this tag (with or without #)")
    p.add_argument("--min-replies", type=int, default=0, help="only return comments with at least this many replies")
    p.add_argument("--max-likes", type=int, default=None, help="only return comments with at most this many likes")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
    p.add_argument("--output", "-o", default=None, help="write result JSON to this file instead of stdout (refuses to overwrite)")

    p = sub.add_parser("transcript", help="Video transcript")
    _add_ref_args(p)
    p.add_argument("--language", default="en", help="subtitle/whisper language tag (default en, or auto)")
    p.add_argument("--format", default="json", choices=["json", "srt", "vtt", "text"], help="output format (default json segments)")
    p.add_argument("--from-ms", type=int, default=None, help="keep segments overlapping [from_ms, to_ms); omit for full transcript")
    p.add_argument("--to-ms", type=int, default=None, help="window end in milliseconds (see --from-ms)")
    p.add_argument("--max-chars", type=int, default=None, help="cap total segment-text characters (default unlimited)")
    p.add_argument("--whisper-model", default=None, help="per-request Whisper model override (default: WHISPER_MODEL env)")
    p.add_argument("--translate", default=None, choices=["en"], help="Whisper fallback only: translate to English")
    p.add_argument("--word-timestamps", action="store_true", help="Whisper fallback only: include per-word timestamps")
    p.add_argument("--merge-gap-ms", type=int, default=None, help="merge segments whose gap is at most this many ms (post-window slicing)")
    p.add_argument("--vad-filter", action="store_true", help="Whisper fallback only: drop likely-silence spans via voice activity detection")
    p.add_argument("--min-segment-chars", type=int, default=None, help="drop segments whose stripped text is shorter than this many characters (after window slicing/merging)")
    p.add_argument("--dedupe-segments", action="store_true", help="keep only the first segment per exact text (after slicing/merging/filtering)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
    p.add_argument("--output", "-o", default=None, help="write result JSON to this file instead of stdout (refuses to overwrite)")

    # Instagram mirrors: same flags as the tiktok commands above, routed to
    # the instagram provider (FREE_SOCIAL_INSTAGRAM_PROVIDER, fixture default).
    def _add_common_tail(p: argparse.ArgumentParser) -> None:
        p.add_argument("--json", action="store_true")
        p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
        p.add_argument("--output", "-o", default=None, help="write result JSON to this file instead of stdout (refuses to overwrite)")

    p = sub.add_parser("ig-search", help="Search Instagram posts")
    p.add_argument("--q", required=True)
    p.add_argument("--publish-window", default="30d")
    p.add_argument("--sort", default="most_liked")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--region", default="US")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--min-likes", type=int, default=0)
    p.add_argument("--exclude-authors", default=None)
    p.add_argument("--hashtag", default=None)
    p.add_argument("--dedupe-authors", action="store_true")
    p.add_argument("--created-after", default=None)
    p.add_argument("--created-before", default=None)
    p.add_argument("--min-duration-ms", type=int, default=0)
    p.add_argument("--max-likes", type=int, default=None)
    p.add_argument("--max-shares", type=int, default=None)
    _add_common_tail(p)

    p = sub.add_parser("ig-profile", help="Public Instagram profile")
    p.add_argument("--username", required=True)
    _add_common_tail(p)

    p = sub.add_parser("ig-videos", help="Account's Instagram posts")
    p.add_argument("--username", required=True)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--cursor", default=None)
    p.add_argument("--sort", default=None)
    p.add_argument("--publish-window", default="all")
    p.add_argument("--min-duration-ms", type=int, default=None)
    p.add_argument("--max-duration-ms", type=int, default=None)
    p.add_argument("--hashtag", default=None)
    _add_common_tail(p)

    p = sub.add_parser("ig-video", help="Single Instagram post")
    _add_ref_args(p)
    _add_common_tail(p)

    p = sub.add_parser("ig-comments", help="Instagram post comments")
    _add_ref_args(p)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--cursor", default=None)
    p.add_argument("--reply-to", default=None)
    p.add_argument("--sort", default=None)
    p.add_argument("--exclude-authors", default=None)
    p.add_argument("--hashtag", default=None)
    p.add_argument("--min-replies", type=int, default=0)
    p.add_argument("--max-likes", type=int, default=None)
    _add_common_tail(p)

    p = sub.add_parser("ig-transcript", help="Instagram post transcript (caption-derived)")
    _add_ref_args(p)
    p.add_argument("--language", default="en")
    p.add_argument("--format", default="json", choices=["json", "srt", "vtt", "text"])
    p.add_argument("--from-ms", type=int, default=None)
    p.add_argument("--to-ms", type=int, default=None)
    p.add_argument("--max-chars", type=int, default=None)
    p.add_argument("--whisper-model", default=None)
    p.add_argument("--translate", default=None, choices=["en"])
    p.add_argument("--word-timestamps", action="store_true")
    p.add_argument("--merge-gap-ms", type=int, default=None)
    p.add_argument("--vad-filter", action="store_true")
    p.add_argument("--min-segment-chars", type=int, default=None)
    p.add_argument("--dedupe-segments", action="store_true")
    _add_common_tail(p)

    # X mirrors: core flags, routed to the X provider
    # (FREE_SOCIAL_X_PROVIDER, fixture default).
    p = sub.add_parser("x-search", help="Search X posts")
    p.add_argument("--q", required=True)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--publish-window", default="30d")
    p.add_argument("--sort", default="most_liked")
    p.add_argument("--region", default="US")
    _add_common_tail(p)

    p = sub.add_parser("x-profile", help="Public X profile")
    p.add_argument("--username", required=True)
    _add_common_tail(p)

    p = sub.add_parser("x-videos", help="Account's X posts")
    p.add_argument("--username", required=True)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--cursor", default=None)
    p.add_argument("--sort", default=None)
    p.add_argument("--publish-window", default="all")
    _add_common_tail(p)

    p = sub.add_parser("x-video", help="Single X post")
    _add_ref_args(p)
    _add_common_tail(p)

    p = sub.add_parser("x-comments", help="X post comments")
    _add_ref_args(p)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--cursor", default=None)
    p.add_argument("--reply-to", default=None)
    p.add_argument("--sort", default=None)
    _add_common_tail(p)

    p = sub.add_parser("x-transcript", help="X post transcript (caption-derived)")
    _add_ref_args(p)
    p.add_argument("--language", default="en")
    p.add_argument("--format", default="json", choices=["json", "srt", "vtt", "text"])
    _add_common_tail(p)

    # YouTube mirrors: core flags, routed to the YouTube provider
    # (FREE_SOCIAL_YOUTUBE_PROVIDER, fixture default).
    p = sub.add_parser("yt-search", help="Search YouTube videos")
    p.add_argument("--q", required=True)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--publish-window", default="30d")
    p.add_argument("--sort", default="most_liked")
    p.add_argument("--region", default="US")
    _add_common_tail(p)

    p = sub.add_parser("yt-profile", help="Public YouTube channel profile")
    p.add_argument("--username", required=True)
    _add_common_tail(p)

    p = sub.add_parser("yt-videos", help="Channel's videos")
    p.add_argument("--username", required=True)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--cursor", default=None)
    p.add_argument("--sort", default=None)
    p.add_argument("--publish-window", default="all")
    _add_common_tail(p)

    p = sub.add_parser("yt-video", help="Single YouTube video")
    _add_ref_args(p)
    _add_common_tail(p)

    p = sub.add_parser("yt-comments", help="YouTube video comments")
    _add_ref_args(p)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--cursor", default=None)
    p.add_argument("--reply-to", default=None)
    p.add_argument("--sort", default=None)
    _add_common_tail(p)

    p = sub.add_parser("yt-transcript", help="YouTube video transcript")
    _add_ref_args(p)
    p.add_argument("--language", default="en")
    p.add_argument("--format", default="json", choices=["json", "srt", "vtt", "text"])
    _add_common_tail(p)

    p = sub.add_parser("cache-prune", help="Delete expired disk-cache entries and print a JSON summary")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("cache-stats", help="Print disk-cache counters/size summary (same schema as GET /health/cache)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("cache-clear", help="Delete ALL disk-cache entries, reset counters, and print a JSON summary")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("doctor", help="Offline diagnostics: config problems, deps, cache stats (no upstream calls)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("completion", help="Print a bash/zsh/fish completion script to stdout")
    p.add_argument("shell", choices=["bash", "zsh", "fish"], help="target shell")

    p = sub.add_parser("config", help="Print effective settings (env-resolved, secret-free) as JSON")
    p.add_argument("--strict", action="store_true", help="exit 1 when config_problems is non-empty (same contract as doctor); summary unchanged")
    sub.add_parser("mcp", help="Start the MCP stdio server (same catalog as free-social-mcp)")

    p = sub.add_parser("serve", help="Start the local HTTP server (uvicorn)")
    p.add_argument("--host", default="127.0.0.1", help="bind host (default loopback only)")
    p.add_argument("--port", type=int, default=8000, help="bind port (default 8000)")
    p.add_argument("--reload", action="store_true", help="dev mode: auto-reload when the app package changes")
    p.add_argument("--no-access-log", action="store_true", help="disable uvicorn access log lines (structured request logs still go to stderr)")

    p = sub.add_parser("login", help="Open a headed TikTok browser, wait for you to log in, then save the session")
    p.add_argument("--state-file", default=".free-social-state.json", help="storage_state output path (gitignored, default .free-social-state.json)")
    p.add_argument("--env-file", default=".env", help="file to write MS_TOKEN into (default .env)")
    p.add_argument("--no-env", action="store_true", help="do not write MS_TOKEN to the env file")
    p.add_argument("--timeout", type=int, default=300, help="seconds to wait for the TikTok login (default 300)")

    p = sub.add_parser("batch", help="Read NDJSON operations from stdin, one JSON result per line")
    p.add_argument("--dry-run", action="store_true", help="validate each line without constructing a provider or calling upstream")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-cache", action="store_true", help="bypass disk TTL cache and fetch fresh")
    return parser


def _param_str(params: dict, name: str, default=None):
    value = params.get(name, default)
    if value is None:
        return None
    if isinstance(value, (bool, list, dict)):
        raise bad_request(f"{name} must be a string")
    return str(value)


def _param_int(params: dict, name: str, default: int) -> int:
    value = params.get(name, default)
    if value is None:
        return default
    if isinstance(value, bool):
        raise bad_request(f"{name} must be an integer")
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise bad_request(f"{name} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise bad_request(f"{name} must be an integer")


def _param_flag(params: dict, name: str) -> bool:
    value = params.get(name, False)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off", ""):
            return False
        raise bad_request(f"{name} must be a boolean")
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise bad_request(f"{name} must be a boolean")


def _run_op(prov, op: str, params: dict, platform: str = "tiktok") -> dict:
    """Execute one operation against an already-effective provider."""
    if op == "search":
        q = _param_str(params, "q")
        if not q or not q.strip():
            raise bad_request("q is required")
        publish_window = _param_str(params, "publish_window", "30d") or "30d"
        sort = _param_str(params, "sort", "most_liked") or "most_liked"
        region = _param_str(params, "region", "US") or "US"
        limit = _param_int(params, "limit", 20)
        validate_publish_window(publish_window)
        validate_sort(sort)
        validate_limit(limit, maximum=SEARCH_MAX)
        return prov.search(q.strip(), publish_window=publish_window, sort=sort, limit=limit, region=region, offset=_param_int(params, "offset", 0), min_likes=_param_int(params, "min_likes", 0), exclude_authors=_param_str(params, "exclude_authors"), hashtag=_param_str(params, "hashtag"), dedupe_authors=_param_flag(params, "dedupe_authors"), created_after=_param_str(params, "created_after"), created_before=_param_str(params, "created_before"), min_duration_ms=_param_int(params, "min_duration_ms", 0), max_likes=_param_int(params, "max_likes", None), max_shares=_param_int(params, "max_shares", None))
    if op == "profile":
        return prov.profile(clean_username(_param_str(params, "username")))
    if op == "videos":
        limit = _param_int(params, "limit", 10)
        validate_limit(limit, maximum=VIDEOS_MAX)
        return prov.videos(clean_username(_param_str(params, "username")), limit=limit, cursor=_param_str(params, "cursor"), sort=_param_str(params, "sort"), publish_window=_param_str(params, "publish_window", "all") or "all", min_duration_ms=_param_int(params, "min_duration_ms", None), max_duration_ms=_param_int(params, "max_duration_ms", None), hashtag=_param_str(params, "hashtag"))
    if op == "video":
        url = _param_str(params, "url")
        vid, canonical = parse_platform_ref(platform, url, _param_str(params, "id"))
        return prov.video(vid, canonical or url)
    if op == "comments":
        limit = _param_int(params, "limit", 20)
        validate_limit(limit, maximum=COMMENTS_DEFAULT_MAX)
        url = _param_str(params, "url")
        vid, canonical = parse_platform_ref(platform, url, _param_str(params, "id"))
        return prov.comments(vid, canonical or url, limit=limit, cursor=_param_str(params, "cursor"), reply_to=_param_str(params, "reply_to"), sort=_param_str(params, "sort"), exclude_authors=_param_str(params, "exclude_authors"), hashtag=_param_str(params, "hashtag"), min_replies=_param_int(params, "min_replies", 0), max_likes=_param_int(params, "max_likes", None))
    if op == "transcript":
        url = _param_str(params, "url")
        vid, canonical = parse_platform_ref(platform, url, _param_str(params, "id"))
        language = _param_str(params, "language", "en") or "en"
        return prov.transcript(
            vid, canonical or url, language=language,
            format=_param_str(params, "format", "json") or "json",
            from_ms=_param_int(params, "from_ms", None), to_ms=_param_int(params, "to_ms", None),
            max_chars=_param_int(params, "max_chars", None), whisper_model=_param_str(params, "whisper_model"), translate=_param_str(params, "translate"), word_timestamps=_param_flag(params, "word_timestamps"), merge_gap_ms=_param_int(params, "merge_gap_ms", None), vad_filter=_param_flag(params, "vad_filter"), min_segment_chars=_param_int(params, "min_segment_chars", None), dedupe_segments=_param_flag(params, "dedupe_segments"),
        )
    raise bad_request(f"unknown op: {op!r} (expected search|profile|videos|video|comments|transcript)")


def _validate_op(op: str, params: dict) -> None:
    """Dry-run validation for one batch line (no provider/upstream).

    Mirrors the pre-provider checks of _run_op plus the pure validators
    providers apply before any upstream call (enums, ranges, tags,
    windows, flags): every parameter the op consumes is coerced and
    validated, values discarded. Upstream-shaped failures (404/502)
    cannot be predicted here and are out of scope by design.
    """
    if op == "search":
        q = _param_str(params, "q")
        if not q or not q.strip():
            raise bad_request("q is required")
        validate_publish_window(_param_str(params, "publish_window", "30d") or "30d")
        validate_sort(_param_str(params, "sort", "most_liked") or "most_liked")
        validate_region(_param_str(params, "region", "US") or "US")
        validate_limit(_param_int(params, "limit", 20), maximum=SEARCH_MAX)
        validate_search_offset(_param_int(params, "offset", 0))
        validate_min_likes(_param_int(params, "min_likes", 0))
        validate_exclude_authors(_param_str(params, "exclude_authors"))
        validate_search_hashtag(_param_str(params, "hashtag"))
        _param_flag(params, "dedupe_authors")
        validate_search_date_range(_param_str(params, "created_after"), _param_str(params, "created_before"))
        validate_min_duration_ms(_param_int(params, "min_duration_ms", 0))
        validate_max_likes(
            _param_int(params, "max_likes", None), _param_int(params, "min_likes", 0)
        )
        validate_max_shares(_param_int(params, "max_shares", None))
        return
    if op == "profile":
        clean_username(_param_str(params, "username"))
        return
    if op == "videos":
        validate_limit(_param_int(params, "limit", 10), maximum=VIDEOS_MAX)
        clean_username(_param_str(params, "username"))
        parse_cursor(_param_str(params, "cursor"))
        validate_video_sort(_param_str(params, "sort"))
        validate_publish_window(_param_str(params, "publish_window", "all") or "all")
        validate_videos_duration_range(
            _param_int(params, "min_duration_ms", None),
            _param_int(params, "max_duration_ms", None),
        )
        validate_search_hashtag(_param_str(params, "hashtag"))
        return
    if op == "video":
        parse_video_ref(_param_str(params, "url"), _param_str(params, "id"))
        return
    if op == "comments":
        validate_limit(_param_int(params, "limit", 20), maximum=COMMENTS_DEFAULT_MAX)
        parse_video_ref(_param_str(params, "url"), _param_str(params, "id"))
        parse_cursor(_param_str(params, "cursor"))
        normalize_reply_to(_param_str(params, "reply_to"))
        validate_comment_sort(_param_str(params, "sort"))
        validate_exclude_authors(_param_str(params, "exclude_authors"))
        validate_search_hashtag(_param_str(params, "hashtag"))
        validate_min_replies(_param_int(params, "min_replies", 0))
        validate_max_likes(_param_int(params, "max_likes", None))
        return
    if op == "transcript":
        parse_video_ref(_param_str(params, "url"), _param_str(params, "id"))
        validate_language(_param_str(params, "language", "en") or "en")
        validate_transcript_format(_param_str(params, "format", "json") or "json")
        validate_transcript_window(
            _param_int(params, "from_ms", None), _param_int(params, "to_ms", None)
        )
        validate_transcript_max_chars(_param_int(params, "max_chars", None))
        validate_merge_gap_ms(_param_int(params, "merge_gap_ms", None))
        validate_min_segment_chars(_param_int(params, "min_segment_chars", None))
        _param_flag(params, "word_timestamps")
        _param_flag(params, "vad_filter")
        _param_flag(params, "dedupe_segments")
        validate_whisper_model(_param_str(params, "whisper_model"))
        validate_transcript_translate(_param_str(params, "translate"))
        return
    raise bad_request(f"unknown op: {op!r} (expected search|profile|videos|video|comments|transcript)")


def _run_batch(args) -> int:
    """NDJSON stdin -> one JSON result line per input line, one provider.

    Success: {"op": <op>, "result": {...}}; failure: {"op": <op|null>,
    "error": {code,message,error}} and processing continues with the next
    line. Exit 1 if any line failed, else 0. Session/cache/rate-limit all
    persist across lines because the provider is created once.

    With --dry-run no provider is constructed at all: each line is
    parsed and validated (_validate_op), printing {"op": ..., "result":
    {"dry_run": true}} for valid lines.
    """
    if getattr(args, "dry_run", False):
        failures = 0
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                params = json.loads(line)
            except ValueError as exc:
                failures += 1
                print(json.dumps({"op": None, "error": bad_request(f"invalid JSON line: {exc}").body()}, ensure_ascii=False), flush=True)
                continue
            if not isinstance(params, dict):
                failures += 1
                print(json.dumps({"op": None, "error": bad_request("line must be a JSON object").body()}, ensure_ascii=False), flush=True)
                continue
            op = params.get("op")
            try:
                _param_flag(params, "no_cache")  # real batch evaluates this per line
                _validate_op(str(op) if op is not None else "", params)
                print(json.dumps({"op": op, "result": {"dry_run": True}}, ensure_ascii=False), flush=True)
            except ApiError as exc:
                failures += 1
                print(json.dumps({"op": op, "error": exc.body()}, ensure_ascii=False), flush=True)
        return 1 if failures else 0
    try:
        prov = get_provider(use_cache=not getattr(args, "no_cache", False))
    except ApiError as exc:
        print(json.dumps({"op": None, "error": exc.body()}, ensure_ascii=False), flush=True)
        return 1
    failures = 0
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                params = json.loads(line)
            except ValueError as exc:
                failures += 1
                print(json.dumps({"op": None, "error": bad_request(f"invalid JSON line: {exc}").body()}, ensure_ascii=False), flush=True)
                continue
            if not isinstance(params, dict):
                failures += 1
                print(json.dumps({"op": None, "error": bad_request("line must be a JSON object").body()}, ensure_ascii=False), flush=True)
                continue
            op = params.get("op")
            try:
                eff = prov.bypass() if (_param_flag(params, "no_cache") and hasattr(prov, "bypass")) else prov
                result = _run_op(eff, str(op) if op is not None else "", params)
                print(json.dumps({"op": op, "result": result}, ensure_ascii=False), flush=True)
            except ApiError as exc:
                failures += 1
                print(json.dumps({"op": op, "error": exc.body()}, ensure_ascii=False), flush=True)
    finally:
        if hasattr(prov, "close"):
            prov.close()
    return 1 if failures else 0


def _write_output_file(path_str: str, result: dict) -> int:
    """Write result JSON to a NEW file atomically; return byte count.

    Refuses to overwrite an existing file (shaped 400) — the caller
    chooses a fresh path. Parent directories are created as needed.
    """
    if path_str is None or not str(path_str).strip():
        raise bad_request("--output path must not be empty")
    path = Path(path_str)
    if path.exists():
        raise bad_request(f"output file already exists: {path}")
    text = json.dumps(result, ensure_ascii=False, indent=2)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        # Exclusive publish: link fails with FileExistsError if the
        # destination appeared after the exists() check (race) or is a
        # dangling symlink — never a silent overwrite.
        try:
            os.link(tmp, path)
        except FileExistsError as exc:
            raise bad_request(f"output file already exists: {path}") from exc
        finally:
            tmp.unlink(missing_ok=True)
    except ApiError:
        raise
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise ApiError(500, f"cannot write output file {path}: {exc}", "internal_error") from exc
    return len(text.encode("utf-8"))


def _chromium_cache_present() -> bool:
    """Best-effort Playwright browser-cache probe; never raises.

    HOME may be unresolvable and cache dirs may vanish mid-scan — both
    are reported as simply "not present" instead of crashing doctor.
    """
    try:
        dirs = [
            Path.home() / ".cache" / "ms-playwright",
            Path.home() / "Library" / "Caches" / "ms-playwright",
        ]
        return any(
            d.is_dir() and any(entry.name.startswith("chromium") for entry in d.iterdir())
            for d in dirs
        )
    except Exception:
        return False


def _playwright_available() -> bool:
    """Whether the optional ``tiktok`` extra is installed; never raises."""
    import importlib.util

    try:
        return importlib.util.find_spec("playwright") is not None
    except Exception:
        return False


def _extract_ms_token(cookies) -> str | None:
    """The first non-empty ``msToken`` cookie value, or None."""
    for cookie in cookies or []:
        if isinstance(cookie, dict) and cookie.get("name") == "msToken" and cookie.get("value"):
            return str(cookie["value"])
    return None


def _write_env_value(path: Path, key: str, value: str) -> None:
    """Set ``key=value`` in an env file, preserving other lines.

    Existing ``key=`` lines are replaced (duplicates dropped) and the key
    is appended when absent. The value is never printed by callers.
    """
    lines = path.read_text().splitlines() if path.exists() else []
    out: list[str] = []
    replaced = False
    for line in lines:
        if line.strip().startswith(f"{key}="):
            if not replaced:
                out.append(f"{key}={value}")
                replaced = True
            continue
        out.append(line)
    if not replaced:
        out.append(f"{key}={value}")
    path.write_text("\n".join(out) + "\n")


def _run_login(args) -> int:
    """Headed TikTok login: wait for the user, then save the session locally.

    Writes a Playwright storage_state file (gitignored) and, when the
    ``msToken`` cookie is present, updates ``MS_TOKEN`` in the env file.
    Secret values are never echoed; only their presence is reported.
    """
    if not _playwright_available():
        err = ApiError(
            503,
            "playwright is not installed; run: uv sync --extra tiktok && uv run playwright install chromium",
            "provider_unavailable",
        )
        print(json.dumps(err.body(), ensure_ascii=False), file=sys.stderr)
        return 1
    import time

    from playwright.sync_api import sync_playwright

    state_path = Path(args.state_file)
    env_path = Path(args.env_file)
    cookies: list = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False)
            context = browser.new_context()
            page = context.new_page()
            page.goto("https://www.tiktok.com/login")
            print(
                f"Log in to TikTok in the opened browser; waiting up to {args.timeout}s...",
                file=sys.stderr,
            )
            deadline = time.time() + max(1, args.timeout)
            logged_in = False
            while time.time() < deadline:
                if any(
                    c.get("name") == "sessionid" and c.get("value")
                    for c in context.cookies()
                ):
                    logged_in = True
                    break
                page.wait_for_timeout(1000)
            if not logged_in:
                err = ApiError(
                    504,
                    f"no TikTok login detected within {args.timeout}s; nothing saved",
                    "upstream_timeout",
                )
                print(json.dumps(err.body(), ensure_ascii=False), file=sys.stderr)
                return 1
            # One search load primes the msToken the real provider expects.
            page.goto("https://www.tiktok.com/search?q=tiktok")
            page.wait_for_timeout(3000)
            cookies = context.cookies()
            context.storage_state(path=str(state_path))
            browser.close()
    except KeyboardInterrupt:
        err = {"code": 499, "message": "login cancelled; nothing saved", "error": "cancelled"}
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # browser/network failure: shape it, never traceback
        err = ApiError(502, f"login browser failed: {exc}", "upstream_error")
        print(json.dumps(err.body(), ensure_ascii=False), file=sys.stderr)
        return 1

    try:
        os.chmod(state_path, 0o600)
    except OSError:
        pass
    ms_token = _extract_ms_token(cookies)
    env_written = False
    if ms_token and not args.no_env:
        try:
            _write_env_value(env_path, "MS_TOKEN", ms_token)
            os.chmod(env_path, 0o600)
            env_written = True
        except OSError as exc:
            print(f"warning: could not write {env_path}: {exc}", file=sys.stderr)
    summary = {
        "logged_in": True,
        "state_file": str(state_path),
        "ms_token": (
            "written" if env_written
            else "skipped" if args.no_env
            else "missing" if not ms_token
            else "write_failed"
        ),
        "env_file": str(env_path) if env_written else None,
        "next": f'FREE_SOCIAL_STATE_FILE={state_path} uv run free-social search --q "..."',
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _doctor_summary() -> dict:
    """Secret-free offline diagnostics (no provider/browser/upstream).

    Presence flags only: token VALUES are never read into the summary,
    and dependency checks use find_spec so nothing is imported/executed.
    """
    import importlib.util
    import platform

    from app.cache import default_cache
    from app.config import validate_config

    def _present(module: str) -> bool:
        try:
            return importlib.util.find_spec(module) is not None
        except Exception:
            return False

    kind = os.environ.get("FREE_SOCIAL_PROVIDER", "fixture").strip().lower() or "fixture"
    provider_name = "tiktok" if kind in ("tiktok", "tiktokapi") else kind
    state_raw = os.environ.get("FREE_SOCIAL_STATE_FILE", "").strip()
    chromium_cache_present = _chromium_cache_present()
    try:
        cache_stats = default_cache().stats()
    except Exception as exc:  # diagnostics must report, not crash
        cache_stats = {"error": type(exc).__name__}
    return {
        "provider": provider_name,
        "config_problems": validate_config(),
        "dependencies": {
            "tiktokapi": _present("TikTokApi"),
            "playwright": _present("playwright"),
            "yt_dlp": _present("yt_dlp"),
            "mlx_whisper": _present("mlx_whisper"),
            "faster_whisper": _present("faster_whisper"),
        },
        "browser": {
            "chromium_cache_present": chromium_cache_present,
            "headless_env": os.environ.get("TIKTOK_HEADLESS", "").strip().lower() or None,
            "browser_env": os.environ.get("TIKTOK_BROWSER", "chromium").strip().lower() or "chromium",
        },
        "whisper": {
            "backend_env": os.environ.get("WHISPER_BACKEND", "auto").strip().lower() or "auto",
            "model_env_present": bool(os.environ.get("WHISPER_MODEL", "").strip()),
            "platform": platform.platform(),
        },
        "auth": {
            "ms_token_present": bool(os.environ.get("MS_TOKEN") or os.environ.get("TIKTOK_MS_TOKEN")),
            "state_file": (
                "unset" if not state_raw else ("exists" if Path(state_raw).exists() else "missing")
            ),
        },
        "cache": cache_stats,
    }


def _completion_script(shell: str) -> str:
    """Generate a completion script from the live argparse definition.

    Walking the parser (not a hand-maintained list) keeps completions in
    sync as commands/flags are added. Output goes to stdout only.
    """
    parser = build_parser()
    sub_action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    commands: list[tuple[str, list[str]]] = []
    for name, subparser in sub_action.choices.items():
        flags: list[str] = []
        for action in subparser._actions:
            flags.extend(action.option_strings)
        commands.append((name, flags))
    command_names = " ".join(name for name, _ in commands)

    if shell == "bash":
        lines = [
            "# bash completion for free-social (generated by `free-social completion bash`)",
            "_free_social() {",
            "    local cur opts",
            "    COMPREPLY=()",
            '    cur="${COMP_WORDS[COMP_CWORD]}"',
            f'    opts="{command_names} --help"',
        ]
        for name, flags in commands:
            lines.append(f'    local opts_{name.replace("-", "_")}="{" ".join(flags)}"')
        lines.append('    if [[ $COMP_CWORD -eq 1 ]]; then')
        lines.append('        COMPREPLY=( $(compgen -W "$opts" -- "$cur") )')
        lines.append("        return 0")
        lines.append("    fi")
        lines.append('    case "${COMP_WORDS[1]}" in')
        for name, _flags in commands:
            var = f"opts_{name.replace('-', '_')}"
            lines.append(f"        {name}) COMPREPLY=( $(compgen -W \"${var}\" -- \"$cur\") ) ;;")
        lines.append("    esac")
        lines.append("}")
        lines.append("complete -F _free_social free-social")
        return "\n".join(lines) + "\n"

    if shell == "fish":
        lines = [
            "# fish completion for free-social (generated by `free-social completion fish`)",
            f'complete -c free-social -n "__fish_use_subcommand" -f -a "{command_names}"',
            "complete -c free-social -n \"__fish_use_subcommand\" -s h -l help -d 'Show help'",
        ]
        for name, subparser in sub_action.choices.items():
            for action in subparser._actions:
                if not action.option_strings:
                    continue
                desc = (action.help or "").replace("'", "\\'")
                spec = f'complete -c free-social -n "__fish_seen_subcommand_from {name}"'
                longs = [o[2:] for o in action.option_strings if o.startswith("--")]
                shorts = [o[1:] for o in action.option_strings if len(o) == 2 and not o.startswith("--")]
                if longs:
                    spec += f" -l {longs[0]}"
                if shorts:
                    spec += f" -s {shorts[0]}"
                if desc:
                    spec += f" -d '{desc}'"
                lines.append(spec)
        return "\n".join(lines) + "\n"

    # zsh
    lines = [
        "#compdef free-social",
        "# zsh completion for free-social (generated by `free-social completion zsh`)",
        "_free_social() {",
        "    local -a commands",
        f"    commands=({command_names})",
        "    if (( CURRENT == 2 )); then",
        "        compadd -- ${commands}",
        "        return 0",
        "    fi",
    ]
    for name, flags in commands:
        var = f"opts_{name.replace('-', '_')}"
        lines.append(f'    local -a {var}=({" ".join(flags)})')
    lines.append("    case ${words[2]} in")
    for name, _flags in commands:
        var = f"opts_{name.replace('-', '_')}"
        lines.append(f"        {name}) compadd -- ${{{var}}} ;;")
    lines.append("    esac")
    lines.append("}")
    lines.append("_free_social \"$@\"")
    return "\n".join(lines) + "\n"


def _config_summary() -> dict:
    """Effective settings as resolved from env (mirrors runtime parsing).

    Secret-free by construction: no token/state values are included,
    only presence flags. Parsing rules deliberately mirror the runtime
    helpers (invalid numerics fall back to defaults; validate_config
    reports the problems separately in config_problems).
    """
    from app.config import validate_config

    def _off(name: str) -> bool:
        return os.environ.get(name, "").strip().lower() in ("off", "0", "false", "no")

    def _pos_int(name: str, default: int) -> int:
        raw = os.environ.get(name, "").strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            return default
        return value if value > 0 else default

    def _pos_int_or_none(name: str) -> int | None:
        raw = os.environ.get(name, "").strip()
        if not raw:
            return None
        try:
            value = int(raw)
        except ValueError:
            return None
        return value if value > 0 else None

    kind = os.environ.get("FREE_SOCIAL_PROVIDER", "fixture").strip().lower() or "fixture"
    state_raw = os.environ.get("FREE_SOCIAL_STATE_FILE", "").strip()
    from app.rate_limit import DEFAULT_PER_DAY, DEFAULT_PER_HOUR

    return {
        "provider": "tiktok" if kind in ("tiktok", "tiktokapi") else kind,
        "cache": {
            "enabled": not _off("FREE_SOCIAL_CACHE"),
            "dir": os.environ.get("FREE_SOCIAL_CACHE_DIR", "").strip() or ".cache/free-social",
            "max_bytes": _pos_int_or_none("FREE_SOCIAL_CACHE_MAX_BYTES"),
            "negative_ttl_seconds": _pos_int("FREE_SOCIAL_NEGATIVE_TTL_SECONDS", 60),
        },
        "rate_limit": {
            "enabled": not _off("FREE_SOCIAL_RATE_LIMIT"),
            "per_hour": _pos_int("FREE_SOCIAL_RATE_PER_HOUR", DEFAULT_PER_HOUR),
            "per_day": _pos_int("FREE_SOCIAL_RATE_PER_DAY", DEFAULT_PER_DAY),
        },
        "timeout_seconds": _pos_int_or_none("FREE_SOCIAL_TIMEOUT_SECONDS"),
        "gzip_enabled": not _off("FREE_SOCIAL_GZIP"),
        "log": {
            "enabled": not _off("FREE_SOCIAL_LOG"),
            "level": os.environ.get("FREE_SOCIAL_LOG_LEVEL", "all").strip().lower() or "all",
        },
        "whisper_preload": os.environ.get("FREE_SOCIAL_WHISPER_PRELOAD", "").strip().lower()
        in ("1", "true", "yes", "on"),
        "fixture_seed_present": bool(os.environ.get("FREE_SOCIAL_FIXTURE_SEED", "").strip()),
        "state_file": (
            "unset" if not state_raw else ("exists" if Path(state_raw).exists() else "missing")
        ),
        "config_problems": validate_config(),
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "login":
        return _run_login(args)
    if args.command == "batch":
        return _run_batch(args)
    if args.command == "config":
        summary = _config_summary()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 1 if args.strict and summary["config_problems"] else 0
    if args.command == "mcp":
        from app.mcp import main as mcp_main

        return mcp_main()
    if args.command == "serve":
        if not str(args.host).strip() or not (1 <= args.port <= 65535):
            err = bad_request("serve requires a non-empty --host and --port within 1..65535")
            print(json.dumps(err.body(), ensure_ascii=False), file=sys.stderr)
            return 1
        import uvicorn

        uvicorn.run(
            "app.main:app", host=args.host, port=args.port, reload=args.reload,
            access_log=not args.no_access_log,
        )
        return 0
    if args.command == "completion":
        sys.stdout.write(_completion_script(args.shell))
        return 0
    if args.command == "doctor":
        summary = _doctor_summary()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 1 if summary["config_problems"] else 0
    if args.command == "cache-stats":
        from app.cache import default_cache

        print(json.dumps(default_cache().stats(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "cache-clear":
        # Operator maintenance only: no provider/browser construction.
        from app.cache import default_cache

        cache = default_cache()
        cleared = cache.clear()
        remaining = cache.stats()
        summary = {
            "removed": cleared["removed"],
            "freed_bytes": cleared["bytes"],
            "entries": remaining["entries"],
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    if args.command == "cache-prune":
        # Operator maintenance only: no provider/browser construction.
        from app.cache import default_cache

        cache = default_cache()
        removed = cache.prune_expired()
        remaining = cache.stats()
        summary = {"removed": removed, "entries": remaining["entries"], "bytes": remaining["bytes"]}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    output = getattr(args, "output", None)
    if output is not None and not str(output).strip():
        err = bad_request("--output path must not be empty")
        print(json.dumps(err.body(), ensure_ascii=False), file=sys.stderr)
        return 1
    if output is not None and Path(output).exists():
        # Fail before spending an upstream call on a doomed write.
        err = bad_request(f"output file already exists: {output}")
        print(json.dumps(err.body(), ensure_ascii=False), file=sys.stderr)
        return 1
    # ig-* commands are the Instagram mirrors of the base ops: same params,
    # same output/error handling, but the instagram provider namespace.
    platform = "tiktok"
    command = args.command
    if command.startswith("ig-"):
        platform = "instagram"
        command = command[3:]
    elif command.startswith("x-"):
        platform = "x"
        command = command[2:]
    elif command.startswith("yt-"):
        platform = "youtube"
        command = command[3:]
    prov = None
    try:
        prov = get_provider(use_cache=not getattr(args, "no_cache", False), platform=platform)
        result = _run_op(prov, command, vars(args), platform=platform)
    except ApiError as exc:
        print(json.dumps(exc.body(), ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        if prov is not None and hasattr(prov, "close"):
            prov.close()
    if output is not None:
        try:
            nbytes = _write_output_file(output, result)
        except ApiError as exc:
            print(json.dumps(exc.body(), ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps({"output": str(Path(output)), "bytes": nbytes}, ensure_ascii=False))
        return 0
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
