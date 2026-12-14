"""Real TikTok provider via davidteather/TikTok-Api (Playwright/Chromium).

Scope: profile, videos, video, comments via TikTokApi+Playwright, plus
transcript via yt-dlp English captions first with a local Whisper fallback
(mlx-whisper on Apple Silicon, faster-whisper elsewhere; result carries
``source``: ``tiktok-captions`` or ``whisper``), and video search via
Playwright page network capture (serialized on the same provider lock;
an honest 502 when TikTok returns no items). Signing (X-Bogus/X-Gnarly)
is produced by the real browser session; plain HTTP is not used for signed
TikTokApi calls. MS_TOKEN comes from the environment only and is never
logged or stored.

Error policy (upstream-like):
  - private/deleted/unavailable target -> 404 not_found
  - TikTok empty/bot-blocked response -> one fresh-session recovery, then
    502 upstream_blocked with an understandable message
  - TikTokApi not installed -> 503 provider_unavailable
"""
import asyncio
import inspect
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from app.errors import ApiError, bad_request, not_found, provider_unavailable
from app.provider import (
    _extract_hashtags,
    dedupe_search_by_author,
    dedupe_transcript_segments,
    filter_by_excluded_authors,
    filter_by_publish_window,
    filter_comments_by_hashtag,
    filter_comments_by_max_likes,
    filter_comments_by_min_replies,
    filter_search_by_created_range,
    filter_search_by_hashtag,
    filter_search_by_max_likes,
    filter_search_by_max_shares,
    filter_search_by_min_duration,
    filter_segments_by_min_chars,
    filter_videos_by_duration,
    is_short_tiktok_url,
    merge_adjacent_segments,
    normalize_reply_to,
    parse_cursor,
    parse_video_ref,
    slice_segments,
    sort_comment_items,
    sort_video_items,
    transcript_avg_words_per_second,
    transcript_median_segment_ms,
    truncate_segments_by_chars,
    validate_comment_sort,
    validate_dedupe_authors,
    validate_dedupe_segments,
    validate_exclude_authors,
    validate_language,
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
    validate_transcript_format,
    validate_transcript_max_chars,
    validate_transcript_translate,
    validate_transcript_window,
    validate_vad_filter,
    validate_video_sort,
    validate_videos_duration_range,
    validate_whisper_model,
    validate_word_timestamps,
)

try:  # optional dependency; normalization stays importable without it
    from TikTokApi.exceptions import EmptyResponseException, InvalidResponseException
except Exception:  # pragma: no cover - exercised only when lib is absent
    class EmptyResponseException(Exception):  # type: ignore[no-redef]
        pass

    class InvalidResponseException(Exception):  # type: ignore[no-redef]
        pass


def _epoch_iso(value: Any) -> str | None:
    try:
        ts = int(value)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _first(d: dict, *keys, default=None):
    for key in keys:
        if isinstance(d, dict) and d.get(key) is not None:
            return d[key]
    return default


# ---------------------------------------------------------------------------
# Pure normalization (fixture-replay friendly; no network, no TikTokApi)
# ---------------------------------------------------------------------------

def _avatar_url(user: dict) -> str:
    for key in ("avatarLarger", "avatarMedium", "avatarThumb", "avatar_url", "avatarUrl", "avatar"):
        value = user.get(key) if isinstance(user, dict) else None
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict):
            url = value.get("url")
            if isinstance(url, str) and url:
                return url
            url_list = value.get("url_list") or value.get("urlList") or []
            if url_list and isinstance(url_list[0], str):
                return url_list[0]
    return ""


def normalize_profile(raw: dict, username: str) -> dict:
    user_info = raw.get("userInfo") if isinstance(raw, dict) else None
    container = user_info if isinstance(user_info, dict) else raw
    user = container.get("user") or {}
    stats = container.get("stats") or {}
    if not user or not _first(user, "uniqueId", "unique_id"):
        # Empty userInfo is how TikTok surfaces private/deleted/blocked here.
        raise not_found("profile not found or unavailable (private, deleted, or blocked)")
    return {
        "username": _first(user, "uniqueId", "unique_id", default=username),
        "display_name": _first(user, "nickname", "nickName", default=username),
        "bio": _first(user, "signature", default="") or "",
        "avatar_url": _avatar_url(user),
        "followers": _first(stats, "followerCount", default=0) or 0,
        "following": _first(stats, "followingCount", default=0) or 0,
        "likes": _first(stats, "heartCount", "diggCount", default=0) or 0,
        "video_count": _first(stats, "videoCount", default=0) or 0,
        "verified": bool(_first(user, "verified", default=False)),
    }


def normalize_video(
    raw: dict,
    *,
    fallback_id: str | None = None,
    fallback_url: str | None = None,
    duration_unit: str = "ms",
) -> dict:
    """Normalize one aweme dict to the shared video schema.

    duration_unit is supplied by the calling endpoint, not guessed:
    video.info() detail and search-capture awemes carry seconds
    (live-verified: 12 for a 12s clip; 37/136/46 in search results),
    while user item_list awemes carry milliseconds. The default is "ms"
    for direct/list-shaped raws.
    """
    if duration_unit not in ("ms", "s"):
        raise bad_request(f"duration_unit must be 'ms' or 's', got {duration_unit!r}")
    if not isinstance(raw, dict) or not raw:
        raise not_found("video not found or unavailable (private, deleted, or blocked)")
    author = raw.get("author") or {}
    stats = raw.get("stats") or raw.get("statistics") or {}
    video_obj = raw.get("video") or {}
    vid = str(_first(raw, "id", "aweme_id", "awemeId", default=fallback_id or ""))
    if not vid:
        raise not_found("video not found or unavailable (private, deleted, or blocked)")
    username = _first(author, "uniqueId", "unique_id", default="unknown")
    url = fallback_url or f"https://www.tiktok.com/@{username}/video/{vid}"
    raw_duration = _first(video_obj, "duration", default=0) or 0
    try:
        raw_duration = int(raw_duration)
    except (TypeError, ValueError):
        raw_duration = 0
    duration_ms = raw_duration * 1000 if duration_unit == "s" else raw_duration
    caption = _first(raw, "desc", "caption", "description", default="") or ""
    return {
        "id": vid,
        "url": url,
        "author": {
            "username": username,
            "nickname": _first(author, "nickname", "nickName", default=username),
        },
        "caption": caption,
        "hashtags": _extract_hashtags(caption),
        "likes": _first(stats, "diggCount", "like_count", "digg_count", default=0) or 0,
        "comments": _first(stats, "commentCount", "comment_count", default=0) or 0,
        "shares": _first(stats, "shareCount", "share_count", "repost_count", default=0) or 0,
        "views": _first(stats, "playCount", "view_count", "play_count", default=0) or 0,
        "duration_ms": duration_ms,
        "created_at": _epoch_iso(_first(raw, "create_time", "createTime", "timestamp")),
        "music": {
            "title": _first(raw.get("music") or {}, "title", default="") or "",
            "author": _first(raw.get("music") or {}, "author", "authorName", default="") or "",
        },
    }


def normalize_comment(raw: dict, video_id: str, index: int) -> dict:
    user = raw.get("user") or raw.get("author") or {}
    username = _first(user, "unique_id", "uniqueId", default="unknown")
    text = _first(raw, "text", "content", default="") or ""
    replies = _first(raw, "reply_comment_total", "replyCommentTotal", "replies", default=0) or 0
    try:
        has_replies = int(replies) > 0
    except (TypeError, ValueError):
        has_replies = False
    return {
        "id": str(_first(raw, "cid", "id", "comment_id", default=f"{video_id}-c{index + 1}")),
        "author": {"username": username, "nickname": _first(user, "nickname", "nickName", default=username)},
        "text": text,
        "hashtags": _extract_hashtags(text),
        "likes": _first(raw, "digg_count", "diggCount", "likes", default=0) or 0,
        "replies": replies,
        "has_replies": has_replies,
        "created_at": _epoch_iso(_first(raw, "create_time", "createTime")),
    }


def _next_cursor(raws: list, items: list, limit: int, *, mode: str, start: int = 0) -> str | None:
    """Opaque next cursor for a full page, else None (list exhausted).

    Raw passthrough first: if a raw item embeds an upstream cursor field
    (``max_cursor``/``cursor``), carry it verbatim. Otherwise fall back to
    the endpoint convention: mode="offset" (comments: upstream cursor is
    an item index, so next = start + len(items)) or mode="timestamp"
    (videos: TikTok max_cursor is the last item's create_time epoch-ms).
    The library's internal page cursor/has_more are not exposed on yielded
    items, so the full-page heuristic is the fallback — documented here
    rather than silently fabricating precision.
    """
    if len(items) < limit or not raws:
        return None
    for raw in reversed(raws):
        if isinstance(raw, dict):
            for key in ("max_cursor", "cursor"):
                value = raw.get(key)
                if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
                    return str(value)
    if mode == "offset":
        return str(start + len(items))
    epoch_s = _first(raws[-1], "create_time", "createTime")
    try:
        return str(int(epoch_s) * 1000)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Transcript helpers (pure, fixture-replay friendly)
# ---------------------------------------------------------------------------

_TS_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{3})\s+-->\s+(\d{1,2}):(\d{2}):(\d{2})[.,](\d{3})"
)
_TAG_RE = re.compile(r"<[^>]+>")


def _ts_to_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)


def parse_subtitles(text: str) -> list[dict]:
    """Parse VTT/SRT text into [{start_ms, end_ms, text}] segments."""
    segments: list[dict] = []
    current: dict | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        match = _TS_RE.search(line)
        if match:
            if current and current["text"]:
                current["text"] = " ".join(current["text"].split())
                segments.append(current)
            current = {
                "start_ms": _ts_to_ms(*match.groups()[:4]),
                "end_ms": _ts_to_ms(*match.groups()[4:]),
                "text": "",
            }
            continue
        if not line:
            if current and current["text"]:
                current["text"] = " ".join(current["text"].split())
                segments.append(current)
            current = None
            continue
        if current is None or line == "WEBVTT" or line.isdigit():
            continue  # header / SRT cue-number line
        cleaned = _TAG_RE.sub("", line).strip()
        if cleaned:
            current["text"] = f"{current['text']} {cleaned}".strip()
    if current and current["text"]:
        current["text"] = " ".join(current["text"].split())
        segments.append(current)
    return segments


def _lang_base(tag: str) -> str:
    base = str(tag).split("-")[0].lower()
    return {"eng": "en"}.get(base, base)


def _lang_matches(tag: str, wanted: str) -> bool:
    if wanted == "auto":
        return True
    return _lang_base(tag) == _lang_base(wanted)


def _format_ts(ms: int, *, sep: str) -> str:
    total_s, rem_ms = divmod(max(0, int(ms)), 1000)
    h, rem_s = divmod(total_s, 3600)
    m, s = divmod(rem_s, 60)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{rem_ms:03d}"


def serialize_srt(segments: list[dict]) -> str:
    blocks = [
        f"{i + 1}\n{_format_ts(s['start_ms'], sep=',')} --> {_format_ts(s['end_ms'], sep=',')}\n{s['text']}"
        for i, s in enumerate(segments)
    ]
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def serialize_vtt(segments: list[dict]) -> str:
    blocks = [
        f"{_format_ts(s['start_ms'], sep='.')} --> {_format_ts(s['end_ms'], sep='.')}\n{s['text']}"
        for s in segments
    ]
    return "WEBVTT\n\n" + ("\n\n".join(blocks) + "\n" if blocks else "")


def serialize_transcript(segments: list[dict], fmt: str) -> str:
    """Serialize segments for format=srt|vtt|text (json keeps the segments list)."""
    if fmt == "srt":
        return serialize_srt(segments)
    if fmt == "vtt":
        return serialize_vtt(segments)
    if fmt == "text":
        return " ".join(s["text"] for s in segments)
    raise bad_request(f"format must be one of ['json', 'srt', 'text', 'vtt'], got {fmt!r}")


def subtitle_candidates(
    subtitles: dict | None,
    automatic_captions: dict | None,
    *,
    language: str = "en",
) -> list[dict]:
    """Ordered subtitle-track candidates for the requested language.

    A candidate is {"language", "ext", "url"} or {"language", "ext", "data"}:
    yt-dlp's TikTok auto_video_caption_info path yields embedded SRT in a
    url-less ``data`` field (extractor/tiktok.py), which must be parsed
    directly instead of fetching. Tracks whose ext is neither vtt nor srt
    (e.g. json creator captions) and url-less/data-less tracks are skipped,
    so an unparsable first track never blocks later matching languages.
    Matching is by base subtag (en ~= eng-US); for language="auto" every
    language matches but English sorts first. Non-matching tracks are
    never included (wrong-language trap); callers fall back to Whisper.
    """
    wanted = str(language or "en").strip().lower()
    candidates: list[dict] = []
    for source in (subtitles, automatic_captions):
        if not isinstance(source, dict):
            continue
        matched = [lang for lang in source if _lang_matches(lang, wanted)]
        if wanted == "auto":
            matched.sort(key=lambda lang: (0 if _lang_base(lang) == "en" else 1, lang))
        else:
            matched.sort()
        for lang in matched:
            tracks = source.get(lang) or []
            for pref in ("vtt", "srt"):
                for track in tracks:
                    if track.get("ext") != pref:
                        continue
                    if track.get("data"):
                        candidates.append({"language": lang, "ext": pref, "data": track["data"]})
                    elif track.get("url"):
                        candidates.append({"language": lang, "ext": pref, "url": track["url"]})
    return candidates


def pick_subtitle_lang(
    subtitles: dict | None,
    automatic_captions: dict | None,
    *,
    language: str = "en",
) -> dict | None:
    """First subtitle candidate for the requested language, or None."""
    candidates = subtitle_candidates(subtitles, automatic_captions, language=language)
    return candidates[0] if candidates else None


def extract_search_items(payloads: list) -> list[dict]:
    """All items from captured search payloads, unwrapped and deduped by id.

    Handles both wire shapes seen for TikTok web search:
    ``search_item_list[].aweme_info`` and ``item_list[]`` aweme dicts
    (elements may wrap the aweme under ``aweme_info``/``item``/``aweme``).
    """
    # Accumulate across ALL captured pages (scroll pagination), deduped by
    # aweme id preserving first-seen order.
    collected: list[dict] = []
    seen_ids: set[str] = set()
    for payload in payloads or []:
        # Some responses nest the list under data={item_list: [...]} or are a
        # bare list; unwrap one level before looking up the known keys.
        candidates = [payload]
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            candidates.append(payload["data"])
        for candidate in candidates:
            entries = _entries_from(candidate)
            if not entries:
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                aweme = entry.get("aweme_info") or entry.get("item") or entry.get("aweme") or entry
                if not isinstance(aweme, dict) or not aweme:
                    continue
                aweme_id = str(aweme.get("aweme_id") or aweme.get("id") or "")
                if aweme_id:
                    if aweme_id in seen_ids:
                        continue
                    seen_ids.add(aweme_id)
                collected.append(aweme)
            break  # first list-bearing candidate per payload is enough
    return collected


def _entries_from(payload) -> list | None:
    if isinstance(payload, list) and payload:
        return payload
    if isinstance(payload, dict):
        for key in ("search_item_list", "item_list", "data"):
            value = payload.get(key)
            if isinstance(value, list) and value:
                return value
    return None


def _words_from_whisper(words) -> list[dict]:
    """Normalize backend word dicts/objects (seconds) to ms word entries."""
    out = []
    for word in words or []:
        if isinstance(word, dict):
            wtext, wstart, wend = word.get("word", ""), word.get("start", 0), word.get("end", 0)
            prob = word.get("probability")
        else:
            wtext = getattr(word, "word", "")
            wstart, wend = getattr(word, "start", 0), getattr(word, "end", 0)
            prob = getattr(word, "probability", None)
        wtext = str(wtext).strip()
        if not wtext:
            continue
        entry = {
            "word": wtext,
            "start_ms": int(float(wstart) * 1000),
            "end_ms": int(float(wend) * 1000),
        }
        if prob is not None:
            try:
                entry["probability"] = float(prob)
            except (TypeError, ValueError):
                pass
        out.append(entry)
    return out


def segments_from_whisper(segments) -> list[dict]:
    """Convert whisper segment dicts/objects (seconds float) to ms segments.

    When a backend segment carries ``words`` (word_timestamps on), each
    segment gains a normalized ``words`` list (additive field).
    """
    out = []
    for seg in segments:
        if isinstance(seg, dict):
            start, end, text = seg.get("start", 0), seg.get("end", 0), seg.get("text", "")
            raw_words = seg.get("words")
        else:
            start, end, text = getattr(seg, "start", 0), getattr(seg, "end", 0), getattr(seg, "text", "")
            raw_words = getattr(seg, "words", None)
        text = " ".join(str(text).split())
        if text:
            entry = {"start_ms": int(float(start) * 1000), "end_ms": int(float(end) * 1000), "text": text}
            words = _words_from_whisper(raw_words)
            if words:
                entry["words"] = words
            out.append(entry)
    return out


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------

def _browser_from_env() -> str:
    """TIKTOK_BROWSER normalized exactly as validate_config accepts it."""
    return os.environ.get("TIKTOK_BROWSER", "chromium").strip().lower() or "chromium"


def _ms_token() -> str | None:
    return os.environ.get("MS_TOKEN") or os.environ.get("TIKTOK_MS_TOKEN") or None


def _upstream_timeout() -> float | None:
    """FREE_SOCIAL_TIMEOUT_SECONDS as a positive int of seconds, else None.

    Unset/invalid means no operation timeout (the pre-existing behavior:
    only the search goto had a fixed 60s cap). validate_config flags
    invalid values at startup; runtime falls back to unbounded.
    """
    raw = os.environ.get("FREE_SOCIAL_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return float(value) if value > 0 else None


def _headless_from_env() -> bool:
    """TIKTOK_HEADLESS: unset/1/true -> headless; 0/false/no/off -> headed."""
    value = os.environ.get("TIKTOK_HEADLESS", "").strip().lower()
    return value not in ("0", "false", "no", "off")


def _headed_fallback_enabled() -> bool:
    """TIKTOK_HEADED_FALLBACK: unset/1/true -> on; 0/false/no/off -> off.

    When on (default), an empty headless search capture is retried once with
    a headed session (a visible browser window). Set it off for unattended
    runs that must never open a window.
    """
    value = os.environ.get("TIKTOK_HEADED_FALLBACK", "").strip().lower()
    return value not in ("0", "false", "no", "off")


def _hidden_window_from_env() -> bool:
    """TIKTOK_HIDDEN_WINDOW: unset/0 -> normal headed window; 1/true -> off-screen.

    Headed sessions pass bot checks more reliably than headless ones, so this
    keeps the headed benefits while parking the window far off-screen. The
    Dock icon may still appear briefly on macOS.
    """
    value = os.environ.get("TIKTOK_HIDDEN_WINDOW", "").strip().lower()
    return value in ("1", "true", "yes", "on")


def _state_file_path() -> str | None:
    """FREE_SOCIAL_STATE_FILE: existing Playwright storage_state path or None.

    The file holds the user's own login cookies/tokens locally; it is never
    written by this code and must stay out of version control. Unset means
    no saved profile; set-but-missing/corrupt is a loud 503, never a silent
    fallback to a misleading tokenless search.
    """
    import json as _json

    raw = os.environ.get("FREE_SOCIAL_STATE_FILE", "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_file():
        raise provider_unavailable(
            f"FREE_SOCIAL_STATE_FILE is set to '{raw}' but no such file exists; "
            "save a login profile there or unset the variable"
        )
    try:
        _json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise provider_unavailable(
            f"FREE_SOCIAL_STATE_FILE '{raw}' is not a readable storage_state JSON file: {exc}"
        ) from exc
    return raw


def _default_api_factory():
    try:
        from TikTokApi import TikTokApi
    except ImportError as exc:
        raise provider_unavailable(
            "TikTokApi is not installed; install the project extra: pip install '.[tiktok]'"
        ) from exc
    return TikTokApi()


class TikTokApiProvider:
    name = "tiktok"

    def __init__(
        self,
        api_factory: Callable[[], Any] | None = None,
        *,
        subtitle_info: Callable[[str], dict] | None = None,
        subtitle_fetcher: Callable[[str], str] | None = None,
        audio_downloader: Callable[[str, str], str] | None = None,
        whisper_transcriber: Callable[[str], tuple[list, str | None]] | None = None,
        short_link_resolver: Callable[[str], str] | None = None,
        search_capturer: Callable[[str, int, str], Awaitable[list]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self._api_factory = api_factory or _default_api_factory
        self._subtitle_info = subtitle_info or _default_subtitle_info
        self._subtitle_fetcher = subtitle_fetcher or _default_fetch_text
        self._audio_downloader = audio_downloader or _default_download_audio
        self._whisper_transcriber = whisper_transcriber or _default_transcribe
        self._short_link_resolver = short_link_resolver or _default_resolve_short_link
        # None (default) = capture via the persistent TikTokApi session
        # page; an injected capturer (tests) replaces that entirely.
        self._search_capturer = search_capturer
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._session_headless = True
        self._session_locale: str | None = None
        self._headless_override: bool | None = None
        # Single persistent Playwright session on a dedicated loop thread:
        # create_sessions runs once, not per request (see _run_on_loop).
        self._api = None
        self._loop = None
        self._loop_thread = None
        self._loop_ready = threading.Event()
        self._session_lock = threading.Lock()
        self._op_lock = None  # asyncio.Lock, created on the loop thread

    # -- session plumbing -------------------------------------------------
    async def _open_session(self, api):
        token = _ms_token()
        headless = self._headless_override if self._headless_override is not None else _headless_from_env()
        # Session locale from env region, fixed for the session context's
        # lifetime. A search for another region opens a sibling context
        # with that locale (see _session_page) instead of changing this.
        session_locale = _REGION_LOCALES.get(
            os.environ.get("TIKTOK_REGION", "US").strip().upper(), "en-US"
        )
        context_options: dict = {"locale": session_locale}
        state_file = _state_file_path()
        if state_file:
            context_options["storage_state"] = state_file
        browser_args = (
            ["--window-position=-32000,-32000", "--window-size=1280,800"]
            if not headless and _hidden_window_from_env()
            else None
        )
        try:
            await api.create_sessions(
                ms_tokens=[token] if token else None,
                num_sessions=1,
                sleep_after=3,
                browser=_browser_from_env(),
                headless=headless,
                context_options=context_options,
                override_browser_args=browser_args,
            )
        except EmptyResponseException:
            raise
        except Exception as exc:
            raise provider_unavailable(
                "TikTok browser session could not start "
                f"({type(exc).__name__}: {exc}); install the browser with "
                "'playwright install chromium' and the project extra '.[tiktok]'"
            ) from exc
        self._session_locale = session_locale

    # -- single persistent session on a dedicated loop thread -------------
    def _ensure_loop(self):
        if self._loop is not None:
            return self._loop
        with self._session_lock:
            if self._loop is not None:
                return self._loop
            self._loop_ready = threading.Event()

            def _loop_main():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._loop_ready.set()
                loop.run_forever()

            self._loop_thread = threading.Thread(
                target=_loop_main, name="tiktok-provider-loop", daemon=True
            )
            self._loop_thread.start()
            self._loop_ready.wait(timeout=10)
            return self._loop

    async def _ensure_session(self):
        if self._api is None:
            api = self._api_factory()
            await api.__aenter__()
            try:
                await self._open_session(api)
            except BaseException:
                try:
                    await api.__aexit__(None, None, None)
                except Exception:
                    pass
                raise
            self._api = api
            self._session_headless = (
                self._headless_override if self._headless_override is not None else _headless_from_env()
            )
        return self._api

    async def _close_session(self):
        if self._api is not None:
            api, self._api = self._api, None
            try:
                await api.__aexit__(None, None, None)
            except Exception:
                pass

    def session_health(self) -> dict:
        """Snapshot of the persistent session (never starts a browser)."""
        empty = {
            "valid_sessions": 0,
            "total_sessions": 0,
            "invalid_sessions": 0,
            "has_browser": False,
            "started": False,
        }
        api = self._api
        if api is None:
            return empty
        try:
            stats_fn = getattr(api, "get_resource_stats", None)
            if callable(stats_fn):
                s = stats_fn()
                return {
                    "valid_sessions": int(s.get("valid_sessions", 0)),
                    "total_sessions": int(s.get("total_sessions", 0)),
                    "invalid_sessions": int(s.get("invalid_sessions", 0)),
                    "has_browser": bool(s.get("has_browser")),
                    "started": True,
                }
        except Exception:
            pass
        return {**empty, "started": True}

    def preload_whisper(self) -> bool:
        """Optionally preload the Whisper model now (FREE_SOCIAL_WHISPER_PRELOAD=1).

        Moves model download/load cost from the first captionless transcript
        to startup. Best-effort: any backend/model failure returns False and
        startup continues (transcript then surfaces the honest shaped error).
        """
        if not _preload_enabled():
            return False
        try:
            import platform

            backend = _whisper_backend_from_env()
            model_env = os.environ.get("WHISPER_MODEL", "").strip() or None
            on_apple_silicon = platform.system() == "Darwin" and platform.machine() == "arm64"
            if backend in ("auto", "mlx") and on_apple_silicon:
                try:
                    _preload_mlx(model_env or "mlx-community/whisper-small-mlx")
                    return True
                except ImportError:
                    if backend == "mlx":
                        return False
                    # auto: fall through to faster-whisper below
            _load_faster_model(model_env or "small")
            return True
        except Exception:
            return False

    def warmup(self) -> None:
        """Establish the single browser session now (called at server startup)."""
        self.preload_whisper()  # best-effort, never raises
        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(self._ensure_session(), loop).result()

    def close(self) -> None:
        """Close the persistent session and stop the loop thread (idempotent).

        Resets loop/event/op-lock state so the provider stays usable: the
        next call starts a fresh loop thread instead of dereferencing None.
        """
        with self._session_lock:
            if self._loop is None:
                return
            loop, self._loop = self._loop, None
            self._loop_ready = None
            self._op_lock = None
            self._headless_override = None
            self._session_headless = True
            self._session_locale = None
            thread, self._loop_thread = self._loop_thread, None
        try:
            asyncio.run_coroutine_threadsafe(self._close_session(), loop).result(timeout=10)
        except Exception:
            pass
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=5)

    async def _session_page(self, api, locale: str | None = None):
        """A fresh page on the persistent session's browser.

        Returns (page, owned, extra_context): owned pages must be closed
        by the caller; the session's own page is borrowed and never
        closed. Locale semantics (a live context's locale is fixed at
        creation, so this never silently echoes a region it did not
        apply):

        - locale unset or EQUAL to the session locale: reuse the session
          context page (identity cookies/storage_state intact).
        - locale differs: open a sibling context on the SAME browser
          with that locale, carrying the session's storage_state file
          and every session cookie (msToken/login) transferred via
          add_cookies — a bare new context would search anonymously.
          The sibling is returned as extra_context for the caller to
          close. If the browser handle/new_context is unavailable,
          fail shaped (503) rather than answering in the wrong locale.
        """
        sessions = getattr(api, "sessions", None) or []
        if sessions:
            session = sessions[0]
            context = getattr(session, "context", None)
            if context is None and isinstance(session, dict):
                context = session.get("context")
            if locale and locale != self._session_locale:
                browser = getattr(context, "browser", None) if context is not None else None
                if browser is None or not hasattr(browser, "new_context"):
                    raise provider_unavailable(
                        f"search region locale {locale} cannot be applied: "
                        "session browser exposes no new-context handle"
                    )
                new_context_kwargs: dict = {"locale": locale}
                state_file = _state_file_path()
                if state_file:
                    new_context_kwargs["storage_state"] = state_file
                extra_context = await browser.new_context(**new_context_kwargs)
                try:
                    cookies = await context.cookies() if hasattr(context, "cookies") else []
                    if cookies:
                        await extra_context.add_cookies(cookies)
                    page = await extra_context.new_page()
                except BaseException:
                    try:
                        await extra_context.close()
                    except Exception:
                        pass
                    raise
                return page, True, extra_context
            if context is not None and hasattr(context, "new_page"):
                return await context.new_page(), True, None
            page = getattr(session, "page", None)
            if page is None and isinstance(session, dict):
                page = session.get("page")
            if page is not None:
                return page, False, None
        raise provider_unavailable(
            "TikTokApi session exposes no browser context/page for search capture"
        )

    async def _capture_via_session(self, url: str, limit: int, region: str = "US") -> list:
        """Capture search payloads on the persistent session (one browser).

        The capture page runs under the requested region's locale (the
        session context itself when it matches, otherwise a sibling
        context carrying the session identity), so ?region= actually
        shapes the search page instead of only being validated/echoed.
        """
        locale = _REGION_LOCALES.get(region)

        async def op(api):
            page, owned, extra_context = await self._session_page(api, locale=locale)
            try:
                return await _capture_payloads_from_page(
                    page, url, limit=limit, timeout_seconds=_upstream_timeout()
                )
            finally:
                if owned:
                    try:
                        await page.close()
                    except Exception:
                        pass
                if extra_context is not None:
                    try:
                        await extra_context.close()
                    except Exception:
                        pass

        first_exc: Exception | None = None
        try:
            payloads = await self._run_on_loop(op, _already_locked=True)
        except ApiError as exc:
            payloads, first_exc = [], exc
        if extract_search_items(payloads):
            return payloads
        if self._session_headless and _headed_fallback_enabled():
            # One headed retry on the same provider: recreate the session
            # headed once; a headed launch failure (no display) falls
            # through to the original result/error below.
            await self._close_session()
            self._headless_override = False
            try:
                retry = await self._run_on_loop(op, _already_locked=True)
            except Exception:
                retry = []
            finally:
                self._headless_override = None
            if extract_search_items(retry):
                return retry
        if first_exc is not None:
            raise first_exc
        return payloads

    async def _run_on_loop(self, operation, *, recover_keyerror=False, invalid_terminal="502", _already_locked=False):
        # Serialize all operations on the single session: concurrent first
        # requests must not double-create the session at await points, and a
        # recovery close must not tear down a session another op is using.
        # _already_locked is for search, whose outer wrapper holds the lock.
        if _already_locked:
            return await self._run_locked(
                operation, recover_keyerror=recover_keyerror, invalid_terminal=invalid_terminal
            )
        if self._op_lock is None:
            self._op_lock = asyncio.Lock()
        async with self._op_lock:
            return await self._run_locked(
                operation, recover_keyerror=recover_keyerror, invalid_terminal=invalid_terminal
            )

    async def _run_locked(self, operation, *, recover_keyerror=False, invalid_terminal="502"):
        """Run operation on the persistent session, with one recovery.

        Recoverable (retry once with a fresh session): EmptyResponseException,
        KeyError when recover_keyerror (profile/videos empty-userInfo parse),
        InvalidResponseException, and generic upstream exceptions.
        Terminal mapping after recovery:
          - profile/videos persistent KeyError -> 404 (deleted/private/
            nonexistent; a parsed-but-empty user also 404s in normalization)
          - video persistent InvalidResponseException -> 404 (invalid_terminal)
          - everything else exhausted -> 502 upstream_blocked (shaped, never 500)
        ApiError raised by the operation itself always propagates unchanged.
        Session-start failures (provider_unavailable from _open_session) and
        ApiError from the operation propagate immediately without consuming
        the recovery attempt.
        """
        # FREE_SOCIAL_TIMEOUT_SECONDS bounds each attempt (session start
        # and operation); a timeout is a recoverable generic failure:
        # one fresh-session retry, then the terminal shaped 502 below.
        timeout = _upstream_timeout()
        last_exc: Exception | None = None
        for _attempt in range(2):
            try:
                if timeout is not None:
                    api = await asyncio.wait_for(self._ensure_session(), timeout)
                else:
                    api = await self._ensure_session()
            except ApiError:
                raise
            except TimeoutError as exc:
                last_exc = exc
                await self._close_session()
                continue
            except EmptyResponseException as exc:
                last_exc = exc
                await self._close_session()
                continue
            try:
                if timeout is not None:
                    return await asyncio.wait_for(operation(api), timeout)
                return await operation(api)
            except ApiError:
                raise
            except TimeoutError as exc:  # bounded attempt exceeded its budget
                last_exc = exc
            except EmptyResponseException as exc:  # bot detection / empty reply
                last_exc = exc
            except InvalidResponseException as exc:
                last_exc = exc
            except KeyError as exc:
                if not recover_keyerror:
                    raise
                last_exc = exc
            except Exception as exc:  # generic upstream failure -> shaped 502 below
                last_exc = exc
            await self._close_session()
        if recover_keyerror and isinstance(last_exc, KeyError):
            raise not_found("profile not found or unavailable (private, deleted, or blocked)") from last_exc
        if invalid_terminal == "404" and isinstance(last_exc, InvalidResponseException):
            raise not_found("video not found or unavailable (private, deleted, or blocked)") from last_exc
        raise ApiError(
            502,
            "TikTok returned an empty or invalid response (bot detection suspected). "
            "Check MS_TOKEN is fresh, headless setting, or try again later.",
            "upstream_blocked",
        ) from last_exc

    def _run(self, operation, *, recover_keyerror: bool = False, invalid_terminal: str = "502"):
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(
            self._run_on_loop(operation, recover_keyerror=recover_keyerror, invalid_terminal=invalid_terminal),
            loop,
        )
        return future.result()

    def _collect(self, make_gen, limit: int, *, recover_keyerror: bool = False) -> list[dict]:
        async def op(api):
            raws = []
            async for item in make_gen(api):
                raws.append(item.as_dict if hasattr(item, "as_dict") else item)
                if len(raws) >= limit:
                    break
            return raws

        return self._run(op, recover_keyerror=recover_keyerror)

    # -- protocol ----------------------------------------------------------
    def profile(self, username: str) -> dict:
        async def op(api):
            return await api.user(username).info()

        # KeyError here is the library's empty-userInfo parse failure: recover
        # once with a fresh session, then 404 (persistent emptiness is treated
        # as deleted/private/nonexistent at this layer). A parsed-but-empty
        # user also becomes 404 in normalize_profile.
        raw = self._run(op, recover_keyerror=True)
        return {"provider": self.name, **normalize_profile(raw, username)}

    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        sort = validate_video_sort(sort)
        publish_window = validate_publish_window(publish_window)
        min_duration_ms, max_duration_ms = validate_videos_duration_range(min_duration_ms, max_duration_ms)
        hashtag = validate_search_hashtag(hashtag)
        videos_publish_window = publish_window
        start = parse_cursor(cursor)
        raws = self._collect(
            lambda api: api.user(username).videos(count=limit, cursor=start),
            limit,
            recover_keyerror=True,
        )
        items = [normalize_video(r, fallback_url=None, duration_unit="ms") for r in raws]
        # Cursor comes from the raw/upstream page BEFORE page-internal
        # sorting/filtering, so following it never skips or repeats.
        next_cursor = _next_cursor(raws, items, limit, mode="timestamp")
        items = filter_by_publish_window(items, videos_publish_window, now_epoch=self._clock().timestamp())
        items = filter_videos_by_duration(items, min_duration_ms, max_duration_ms)
        items = filter_search_by_hashtag(items, hashtag)
        return {
            "provider": self.name,
            "username": username,
            "count": len(items),
            "next_cursor": next_cursor,
            "items": sort_video_items(items, sort),
        }

    def _resolve_short_link(self, video_id: str, url: str | None) -> tuple[str, str | None]:
        """Resolve vt/vm.tiktok.com share links to (id, canonical url).

        Plain urllib redirects — no browser session needed. Any failure is
        a shaped 502 (never a guessed id); non-short input passes through.
        """
        # Id precedence (matches parse_video_ref and the fixture guard): an
        # explicit valid id wins and the short URL is never resolved — a
        # dead share link must not fail a request that already has its id.
        if video_id and str(video_id).strip().isdigit():
            return video_id, url
        if not is_short_tiktok_url(url):
            return video_id, url
        try:
            canonical = self._short_link_resolver(url)
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(
                502,
                "short TikTok link could not be resolved (redirect failed or upstream error).",
                "upstream_blocked",
            ) from exc
        # Validate the redirect target before trusting it anywhere: only a
        # tiktok.com host with a /video/<id> path is canonical. Anything
        # else (profile/login pages, look-alike hosts) is an upstream
        # failure (502), never a client 400 and never a guessed id.
        parsed = urlparse(canonical)
        host = (parsed.hostname or "").lower()
        if not (host == "tiktok.com" or host.endswith(".tiktok.com")) or not re.search(
            r"/video/\d+(?:/|$)", parsed.path or ""
        ):
            raise ApiError(
                502,
                "short TikTok link redirected to a URL without a video id.",
                "upstream_blocked",
            )
        try:
            vid, canon = parse_video_ref(canonical, None)
        except ApiError as exc:
            raise ApiError(
                502,
                "short TikTok link redirected to a URL without a video id.",
                "upstream_blocked",
            ) from exc
        if not vid:  # redirect landed on another short link
            raise ApiError(
                502,
                "short TikTok link redirected to a URL without a video id.",
                "upstream_blocked",
            )
        return vid, canon

    def video(self, video_id: str, url: str | None) -> dict:
        video_id, url = self._resolve_short_link(video_id, url)
        if not url:
            raise bad_request(
                "TikTokApi video.info() requires a URL; pass url= (id-only lookup is not supported by this provider)"
            )

        async def op(api):
            try:
                return await api.video(url=url).info()
            except TypeError as exc:
                raise bad_request(f"video.info() requires url: {exc}") from exc
            except KeyError as exc:
                # Deleted/private videos surface as ItemModule[id] KeyError.
                # InvalidResponseException is NOT caught here: _run recovers
                # once with a fresh session, then maps it to 404 (terminal).
                raise not_found("video not found or unavailable (private, deleted, or blocked)") from exc

        raw = self._run(op, invalid_terminal="404")
        return {"provider": self.name, **normalize_video(raw, fallback_id=video_id, fallback_url=url, duration_unit="s")}

    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None) -> dict:
        sort = validate_comment_sort(sort)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        min_replies = validate_min_replies(min_replies)
        max_likes = validate_max_likes(max_likes)
        video_id, url = self._resolve_short_link(video_id, url)
        reply_to = normalize_reply_to(reply_to)
        start = parse_cursor(cursor)
        if reply_to is not None:
            # Replies bypass Comment.replies(): the library sends item_id=<comment author user_id>
            # instead of the video id, so we call comment/list/reply/ directly
            # with the correct item_id on the persistent session, following
            # the envelope cursor/has_more like the library's own loop
            # (20-sized pages) until limit reached or the list is exhausted.
            async def op(api):
                collected: list = []
                page_cursor = start
                envelope_cursor: int | None = None
                has_more = False
                while len(collected) < limit:
                    resp = await api.make_request(
                        url="https://www.tiktok.com/api/comment/list/reply/",
                        params={"count": 20, "cursor": page_cursor, "item_id": video_id, "comment_id": reply_to},
                    )
                    if resp is None:
                        raise InvalidResponseException(resp, "TikTok returned an invalid response.")
                    page = resp.get("comments", []) if isinstance(resp, dict) else []
                    if not isinstance(page, list) or not page:
                        has_more = False
                        break
                    collected.extend(page[: limit - len(collected)])
                    has_more = bool(resp.get("has_more", False))
                    raw_cursor = resp.get("cursor")
                    envelope_cursor = int(raw_cursor) if raw_cursor is not None else None
                    if not has_more or len(collected) >= limit:
                        break
                    if envelope_cursor is None:
                        break  # no cursor to advance with; stop rather than spin
                    page_cursor = envelope_cursor
                # Offset semantics: we may have truncated a 20-item upstream
                # page to `limit`, so the resume point is start+consumed —
                # never the envelope cursor (that would skip the remainder
                # of the fetched page, e.g. items 3..20 when limit=2).
                next_cursor = str(start + len(collected)) if has_more else None
                return collected, next_cursor

            raws, next_cursor = self._run(op)
            items = sort_comment_items(
                filter_comments_by_max_likes(
                    filter_comments_by_min_replies(
                        filter_comments_by_hashtag(
                            filter_by_excluded_authors(
                                [normalize_comment(r, video_id, i) for i, r in enumerate(raws)],
                                exclude_authors,
                            ),
                            hashtag,
                        ),
                        min_replies,
                    ),
                    max_likes,
                ),
                sort,
            )
            return {
                "provider": self.name,
                "video_id": video_id,
                "reply_to": reply_to,
                "total_comments": None,
                "count": len(items),
                "next_cursor": next_cursor,
                "items": items,
            }

        def make_gen(api):
            # Always the id form: callers already parsed video_id, and the url
            # form triggers the library's synchronous, timeout-free HEAD lookup
            # (uncaught requests errors there can hang or escape as 500).
            return api.video(id=video_id).comments(count=limit, cursor=start)

        try:
            raws = self._collect(make_gen, limit)
        except (KeyError, TypeError, InvalidResponseException) as exc:
            raise not_found("video not found or unavailable (private, deleted, or blocked)") from exc
        # Empty list is a legitimate result (zero/disabled comments on a public
        # video) -> count=0 below, not 404. Deleted targets raise above.
        normalized = [normalize_comment(r, video_id, i) for i, r in enumerate(raws)]
        # Cursor from the raw/unfiltered page (approach contract): the
        # author filter below must not shrink the page the cursor
        # heuristic measures, or pagination would stop early.
        next_cursor = _next_cursor(raws, normalized, limit, mode="offset", start=start)
        items = sort_comment_items(
            filter_comments_by_max_likes(
                filter_comments_by_min_replies(
                    filter_comments_by_hashtag(
                        filter_by_excluded_authors(normalized, exclude_authors), hashtag
                    ),
                    min_replies,
                ),
                max_likes,
            ),
            sort,
        )
        return {
            "provider": self.name,
            "video_id": video_id,
            "total_comments": None,
            "count": len(items),
            "next_cursor": next_cursor,
            "items": items,
        }

    async def _search_async(self, query: str, *, publish_window: str, sort: str, limit: int, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=(), hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict:
        # Same serialization as every other operation: at most one browser
        # capture at a time, shared with the persistent-session lock.
        if self._op_lock is None:
            self._op_lock = asyncio.Lock()
        async with self._op_lock:
            return await self._search_locked(query, publish_window=publish_window, sort=sort, limit=limit, region=region, offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares)

    async def _search_locked(self, query: str, *, publish_window: str, sort: str, limit: int, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=(), hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict:
        offset = validate_search_offset(offset)
        min_likes = validate_min_likes(min_likes)
        created_lo, created_hi = validate_search_date_range(created_after, created_before)
        min_duration_ms = validate_min_duration_ms(min_duration_ms)
        max_likes = validate_max_likes(max_likes, min_likes)
        max_shares = validate_max_shares(max_shares)
        from urllib.parse import quote_plus

        # TikHub App V3 fetch_video_search_result mapping: publish_time
        # 1/7/30/90/180/0 and sort_type 0=relevance, 1=most liked. These are
        # unverified page-URL hints only — correctness never depends on
        # them: most_liked/most_viewed/newest/oldest are re-sorted locally below.
        publish_param = {"24h": 1, "7d": 7, "30d": 30, "90d": 90, "180d": 180, "all": 0}[publish_window]
        sort_param = 1 if sort == "most_liked" else 0
        target_url = (
            "https://www.tiktok.com/search"
            f"?q={quote_plus(query)}&t={publish_param}&sort_type={sort_param}"
        )
        # Accumulate up to 3x raw items for windowed searches so the local
        # publish-window filter still leaves a full page when possible.
        # offset pages need offset+limit surviving items, so the capture
        # target grows with the offset (same 3x windowed headroom).
        wanted = offset + limit
        target_count = wanted if publish_window == "all" else min(wanted * 3, 180)
        try:
            if self._search_capturer is not None:
                # Session captures are bounded inside _run_locked; bound the
                # injected capturer the same way (TimeoutError -> 502 below).
                timeout = _upstream_timeout()
                if timeout is not None:
                    payloads = await asyncio.wait_for(
                        self._search_capturer(target_url, target_count, region), timeout
                    )
                else:
                    payloads = await self._search_capturer(target_url, target_count, region)
            else:
                payloads = await self._capture_via_session(target_url, target_count, region)
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(
                502,
                "TikTok search page could not be loaded (bot detection or login challenge suspected); "
                "a fresh MS_TOKEN that has performed a search may be required.",
                "upstream_blocked",
            ) from exc
        raw_items = extract_search_items(payloads)
        if not raw_items:
            # Honest failure: never silently substitute user search results
            # or an empty success for a video search that returned nothing.
            raise ApiError(
                502,
                "TikTok search returned no video results (login/search challenge or bot detection suspected); "
                "a fresh MS_TOKEN that has performed a search may be required.",
                "upstream_blocked",
            )
        items = []
        for raw in raw_items:
            try:
                # Search awemes carry duration in seconds (live-verified
                # 2026-12-10: 37/136/46 for real clips), like detail raws.
                items.append(normalize_video(raw, duration_unit="s"))
            except ApiError:
                continue  # skip malformed/unavailable entries in the payload
        if not items:
            # Every captured entry was unusable: that is an upstream shape
            # failure, not a legitimate zero-result search. Never silent-empty.
            raise ApiError(
                502,
                "TikTok search returned only unusable results (shape changed or entries unavailable)",
                "upstream_blocked",
            )
        window_days = {"24h": 1, "7d": 7, "30d": 30, "90d": 90, "180d": 180, "all": None}[publish_window]
        if window_days is not None:
            cutoff = self._clock().timestamp() - window_days * 86400

            def _within(item):
                # Unknown/unparseable dates cannot prove window membership:
                # exclude them (the page t= hint is unverified, so it cannot
                # justify keeping them). publish_window="all" keeps them.
                try:
                    return datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")).timestamp() >= cutoff
                except Exception:
                    return False

            items = [v for v in items if _within(v)]
        items = filter_search_by_created_range(items, created_lo, created_hi)
        if min_likes:
            items = [v for v in items if v["likes"] >= min_likes]
        items = filter_by_excluded_authors(items, exclude_authors)
        items = filter_search_by_hashtag(items, hashtag)
        items = filter_search_by_min_duration(items, min_duration_ms)
        items = filter_search_by_max_likes(items, max_likes)
        items = filter_search_by_max_shares(items, max_shares)
        # Local re-sort for every non-relevance sort, so a page that ignored
        # sort_type can never silently return the wrong order.
        if sort == "most_liked":
            items.sort(key=lambda v: v["likes"], reverse=True)
        elif sort == "most_viewed":
            items.sort(key=lambda v: v["views"], reverse=True)
        elif sort == "newest":
            items.sort(key=lambda v: v["created_at"] or "", reverse=True)
        elif sort == "oldest":
            items.sort(key=lambda v: v["created_at"] or "")
        # Dedupe AFTER sorting (mirrors the fixture): with a sort active
        # the kept item per author is the first in sorted order, not the
        # first captured. relevance: preserve server order above.
        items = dedupe_search_by_author(items, dedupe_authors)
        # offset slices after filtering/sorting, exactly like the fixture.
        items = items[offset:offset + limit]
        return {
            "provider": self.name,
            "query": query,
            "publish_window": publish_window,
            "sort": sort,
            "region": region,
            "count": len(items),
            "items": items,
        }

    def search(self, query: str, *, publish_window: str, sort: str, limit: int, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict:
        region = validate_region(region)
        offset = validate_search_offset(offset)
        min_likes = validate_min_likes(min_likes)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        dedupe_authors = validate_dedupe_authors(dedupe_authors)
        validate_search_date_range(created_after, created_before)  # shaped 400 before any capture
        min_duration_ms = validate_min_duration_ms(min_duration_ms)
        max_likes = validate_max_likes(max_likes, min_likes)
        max_shares = validate_max_shares(max_shares)
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(
            self._search_async(query, publish_window=publish_window, sort=sort, limit=limit, region=region, offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares), loop
        )
        return future.result()

    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False) -> dict:
        from_ms, to_ms = validate_transcript_window(from_ms, to_ms)
        max_chars = validate_transcript_max_chars(max_chars)
        merge_gap_ms = validate_merge_gap_ms(merge_gap_ms)
        min_segment_chars = validate_min_segment_chars(min_segment_chars)
        dedupe_segments = validate_dedupe_segments(dedupe_segments)
        whisper_model = validate_whisper_model(whisper_model)
        translate = validate_transcript_translate(translate)
        word_timestamps = validate_word_timestamps(word_timestamps)
        vad_filter = validate_vad_filter(vad_filter)
        video_id, url = self._resolve_short_link(video_id, url)
        language = validate_language(language)
        format = validate_transcript_format(format)

        def _finish(source: str, lang: str, segs: list[dict]) -> dict:
            segs = truncate_segments_by_chars(
                dedupe_transcript_segments(
                    filter_segments_by_min_chars(
                        merge_adjacent_segments(slice_segments(segs, from_ms, to_ms), merge_gap_ms),
                        min_segment_chars,
                    ),
                    dedupe_segments,
                ),
                max_chars,
            )
            out = {
                "provider": self.name,
                "video_id": video_id,
                "source": source,
                "language": lang,
                "text": " ".join(s["text"] for s in segs),
                "segments": segs,
                "segment_count": len(segs),
                "avg_segment_ms": (
                    sum(max(0, s["end_ms"] - s["start_ms"]) for s in segs) // len(segs)
                    if segs else 0
                ),
                "median_segment_ms": transcript_median_segment_ms(segs),
                "max_segment_ms": max(
                    (max(0, s["end_ms"] - s["start_ms"]) for s in segs), default=0
                ),
                "segment_duration_range_ms": (
                    max(durations) - min(durations) if len(durations := [
                        max(0, s["end_ms"] - s["start_ms"]) for s in segs
                    ]) > 1 else 0
                ),
                "avg_words_per_second": transcript_avg_words_per_second(segs),
                "avg_gap_ms": (
                    sum(
                        max(0, segs[i + 1]["start_ms"] - segs[i]["end_ms"])
                        for i in range(len(segs) - 1)
                    ) // (len(segs) - 1)
                    if len(segs) > 1 else 0
                ),
                "gap_range_ms": (
                    max(gaps) - min(gaps) if len(gaps := [
                        max(0, segs[i + 1]["start_ms"] - segs[i]["end_ms"])
                        for i in range(len(segs) - 1)
                    ]) > 1 else 0
                ),
                "total_overlap_ms": sum(
                    max(0, segs[i]["end_ms"] - segs[i + 1]["start_ms"])
                    for i in range(len(segs) - 1)
                ),
                "avg_overlap_ms": (
                    sum(overlaps) // len(overlaps) if len(overlaps := [
                        ov for ov in (
                            max(0, segs[i]["end_ms"] - segs[i + 1]["start_ms"])
                            for i in range(len(segs) - 1)
                        ) if ov > 0
                    ]) else 0
                ),
                "min_overlap_ms": min(
                    (
                        max(0, segs[i]["end_ms"] - segs[i + 1]["start_ms"])
                        for i in range(len(segs) - 1)
                        if segs[i]["end_ms"] > segs[i + 1]["start_ms"]
                    ),
                    default=0,
                ),
            }
            if format != "json":
                out["format"] = format
                out["content"] = serialize_transcript(segs, format)
            return out
        # yt-dlp resolves TikTok videos by id regardless of handle
        # (live-verified 2026-12-10), so id-only callers use @unknown.
        target_url = url or f"https://www.tiktok.com/@unknown/video/{video_id}"
        try:
            info = _fetch_subtitles_with_retry(lambda: self._subtitle_info(target_url, language))
        except ApiError:
            raise  # e.g. missing yt-dlp -> honest 503, never remapped to 502
        except Exception as exc:
            message = str(exc).lower()
            if any(word in message for word in ("not available", "removed", "private", "404", "deleted")):
                raise not_found("video not found or unavailable (private, deleted, or blocked)") from exc
            raise ApiError(
                502,
                "TikTok metadata could not be fetched for transcript (bot detection suspected or upstream error).",
                "upstream_blocked",
            ) from exc

        # Try every English candidate in order: embedded-data tracks parse
        # directly, url tracks are fetched; a candidate that yields no
        # segments never blocks later English languages.
        for candidate in subtitle_candidates(info.get("subtitles"), info.get("automatic_captions"), language=language):
            try:
                if "data" in candidate:
                    text = candidate["data"]
                else:
                    text = _fetch_subtitles_with_retry(lambda: self._subtitle_fetcher(candidate["url"]))
                segments = parse_subtitles(text)
            except Exception:
                segments = []  # this candidate failed -> try the next one
            if segments:
                return _finish("tiktok-captions", candidate["language"], segments)

        # Whisper backends accept primary codes only (en/es/pt...): eng-US
        # would raise Unsupported language, so map via base subtag first.
        whisper_hint = "auto" if language == "auto" else _lang_base(language)
        try:
            with tempfile.TemporaryDirectory(prefix="free-social-transcript-") as tmp:
                audio_path = self._audio_downloader(target_url, tmp)
                whisper_segments, detected = _call_whisper_transcriber(
                    self._whisper_transcriber, audio_path, whisper_hint, whisper_model,
                    task="translate" if translate else None,
                    word_timestamps=word_timestamps,
                    vad_filter=vad_filter,
                )
        except ApiError:
            raise  # missing backend/download dep -> honest 503, preserved
        except Exception as exc:
            raise ApiError(
                502,
                f"speech transcription failed ({type(exc).__name__}: {exc}); "
                "check ffmpeg and the local Whisper backend, or try again later.",
                "upstream_blocked",
            ) from exc
        segments = segments_from_whisper(whisper_segments)
        if not segments:
            # Speechless/music-only video: an empty success would violate the
            # project's no-silent-empty-success rule, so fail shaped instead.
            raise ApiError(
                502,
                "no speech could be transcribed from this video (empty transcript)",
                "upstream_blocked",
            )
        # Translate output is English regardless of the detected source
        # language backends report (e.g. "tr" with English text).
        out_language = "en" if translate else (detected or (language if language != "auto" else "unknown"))
        return _finish("whisper", out_language, segments)


# ---------------------------------------------------------------------------
# Default transcript backends (lazy imports; missing deps -> honest 503)
# ---------------------------------------------------------------------------

def _default_subtitle_info(url: str, language: str = "en") -> dict:
    try:
        import yt_dlp
    except ImportError as exc:
        raise provider_unavailable(
            "yt-dlp is not installed; install the project extra: pip install '.[tiktok]'"
        ) from exc
    # yt-dlp's parameter is `subtitleslangs` (regex list); the requested
    # language actually reaches the fetch instead of a hardcoded English set.
    if language == "auto":
        patterns = ["all"]
    else:
        base = _lang_base(language)
        patterns = list(dict.fromkeys([f"{language}.*", language, f"{base}.*", base]))
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": patterns,
        "sub_format": "vtt/srt/best",
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


class _ShortLinkRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Restrict redirect targets to http(s) on tiktok.com hosts.

    The final-URL host check in _resolve_short_link runs too late on its
    own: urllib would otherwise happily follow (and fetch) a redirect to
    an arbitrary host. Returning None aborts the chain with HTTPError,
    which the caller maps to a shaped 502.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or not (
            host == "tiktok.com" or host.endswith(".tiktok.com")
        ):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_resolve_short_link(url: str) -> str:
    """Follow vt.tiktok.com / vm.tiktok.com redirects; return final URL."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"},
        method="GET",
    )
    opener = urllib.request.build_opener(_ShortLinkRedirectHandler())
    with opener.open(req, timeout=15) as resp:
        return resp.geturl()


_PERMANENT_SUBTITLE_MARKERS = ("not available", "removed", "private", "deleted", "404")
_TRANSIENT_SUBTITLE_MARKERS = (
    "timed out", "timeout", "connection reset", "connection aborted",
    "connection refused", "broken pipe", "eof occurred", "temporarily",
    "urlopen error", "network is unreachable", "name or service not known",
    "too many requests", "bad gateway", "service unavailable", "gateway timeout",
    "502", "503", "504",
)


def _is_transient_subtitle_error(exc: BaseException) -> bool:
    """True only for plausibly-temporary fetch failures worth one retry.

    Shaped ApiErrors (e.g. missing yt-dlp 503) and permanent-looking
    failures (not available/private/deleted/404) are never retried;
    HTTPError retries only on 408/429/5xx-class codes.
    """
    if isinstance(exc, ApiError):
        return False
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 429, 500, 502, 503, 504)
    message = str(exc).lower()
    if any(marker in message for marker in _PERMANENT_SUBTITLE_MARKERS):
        return False
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return True
    return any(marker in message for marker in _TRANSIENT_SUBTITLE_MARKERS)


def _fetch_subtitles_with_retry(fn):
    """Call fn(); on a transient failure sleep briefly and retry exactly once.

    A second failure (or a non-transient first failure) propagates
    unchanged into transcript()'s existing shaped-error mapping.
    """
    try:
        return fn()
    except Exception as exc:
        if not _is_transient_subtitle_error(exc):
            raise
        time.sleep(0.5)
        return fn()


def _default_fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


def _default_download_audio(url: str, dest_dir: str) -> str:
    try:
        import yt_dlp
    except ImportError as exc:
        raise provider_unavailable(
            "yt-dlp is not installed; install the project extra: pip install '.[tiktok]'"
        ) from exc
    opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "bestaudio/best",
        "outtmpl": str(Path(dest_dir) / "audio.%(ext)s"),
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    files = sorted(Path(dest_dir).glob("audio.*"))
    if not files:
        raise ApiError(502, "audio download produced no file", "upstream_blocked")
    return str(files[0])


def _whisper_backend_from_env() -> str:
    # Strip+lower exactly as validate_config accepts (auto/mlx/faster).
    return os.environ.get("WHISPER_BACKEND", "auto").strip().lower() or "auto"


def _call_whisper_transcriber(fn, audio_path: str, language: str, model: str | None, task: str | None = None, word_timestamps: bool = False, vad_filter: bool = False):
    """Call a transcriber, passing model=/task= only if it accepts them.

    Injected test doubles with the historical (path, language) signature
    keep working when neither override was requested; an explicit
    per-request override against a transcriber that cannot accept it is
    a shaped 503, never a silent ignore.
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs = {}
    if "model" in params or accepts_kwargs:
        kwargs["model"] = model
    elif model is not None:
        raise provider_unavailable(
            "configured Whisper transcriber does not accept a per-request model override"
        )
    if "task" in params or accepts_kwargs:
        kwargs["task"] = task
    elif task is not None:
        raise provider_unavailable(
            "configured Whisper transcriber does not accept a translate task override"
        )
    if "word_timestamps" in params or accepts_kwargs:
        kwargs["word_timestamps"] = bool(word_timestamps)
    elif word_timestamps:
        raise provider_unavailable(
            "configured Whisper transcriber does not accept word timestamps"
        )
    if "vad_filter" in params or accepts_kwargs:
        kwargs["vad_filter"] = bool(vad_filter)
    elif vad_filter:
        raise provider_unavailable(
            "configured Whisper transcriber does not accept a voice activity filter"
        )
    return fn(audio_path, language, **kwargs)


def _default_transcribe(audio_path: str, language: str = "en", model: str | None = None, task: str | None = None, word_timestamps: bool = False, vad_filter: bool = False) -> tuple[list, str | None]:
    """Local Whisper only: mlx-whisper on Apple Silicon, else faster-whisper.

    `language` is a hint ("auto" = detect); both backends accept it.
    `model` (per-request override) beats WHISPER_MODEL env, which beats
    the backend default (mlx small repo / faster "small").
    `task="translate"` (Whisper fallback only) translates to English.
    """
    import platform

    backend = _whisper_backend_from_env()
    requested = str(model).strip() if model else ""
    model_env = requested or os.environ.get("WHISPER_MODEL", "").strip() or None
    hint = None if language == "auto" else _lang_base(language)
    on_apple_silicon = platform.system() == "Darwin" and platform.machine() == "arm64"

    if backend in ("auto", "mlx") and on_apple_silicon:
        try:
            import mlx_whisper
        except ImportError:
            if backend == "mlx":
                raise provider_unavailable(
                    "mlx-whisper is not installed; install the project extra: pip install '.[transcript]'"
                )
        else:
            mlx_kwargs = {"task": task} if task else {}
            if word_timestamps:
                mlx_kwargs["word_timestamps"] = True
            if vad_filter:
                # mlx-whisper has no vad_filter decoding option: passing
                # it would land in **decode_options and raise TypeError,
                # surfacing as a misleading 502. Honest shaped 503 here;
                # faster-whisper (below) does support vad_filter.
                raise provider_unavailable(
                    "the mlx-whisper backend does not support vad_filter; "
                    "omit vad_filter or use the faster-whisper backend "
                    "(WHISPER_BACKEND=faster)"
                )
            result = mlx_whisper.transcribe(
                audio_path,
                path_or_hf_repo=model_env or "mlx-community/whisper-small-mlx",
                language=hint,
                **mlx_kwargs,
            )
            return result.get("segments", []), result.get("language")

    try:
        model = _load_faster_model(model_env or "small")
    except ImportError as exc:
        raise provider_unavailable(
            "no local Whisper backend is installed (mlx-whisper on Apple Silicon, "
            "faster-whisper elsewhere); install the project extra: pip install '.[transcript]'"
        ) from exc
    faster_kwargs = {"task": task} if task else {}
    if word_timestamps:
        faster_kwargs["word_timestamps"] = True
    if vad_filter:
        faster_kwargs["vad_filter"] = True
    segments, info = model.transcribe(audio_path, language=hint, **faster_kwargs)
    return list(segments), getattr(info, "language", None)


_MODEL_CACHE: dict[tuple[str, str], Any] = {}
_MODEL_CACHE_LOCK = threading.Lock()


def _preload_enabled() -> bool:
    return os.environ.get("FREE_SOCIAL_WHISPER_PRELOAD", "").strip().lower() in ("1", "true", "yes", "on")


def _load_faster_model(name: str):
    # Locked check-then-set: concurrent first transcripts (sync endpoints
    # run in a threadpool) must not each construct a WhisperModel.
    key = ("faster", name)
    with _MODEL_CACHE_LOCK:
        if key not in _MODEL_CACHE:
            from faster_whisper import WhisperModel

            _MODEL_CACHE[key] = WhisperModel(name)
        return _MODEL_CACHE[key]


def _preload_mlx(model_name: str) -> None:
    # Warm mlx-whisper's own ModelHolder/download cache by transcribing
    # silence once — the same path _default_transcribe later reuses.
    # (Caching a loader-built model here would duplicate it unused.)
    import wave

    import mlx_whisper  # noqa: F401  (real API: load_models is a submodule, not callable)

    with tempfile.TemporaryDirectory(prefix="free-social-preload-") as tmp:
        silent = Path(tmp) / "silence.wav"
        with wave.open(str(silent), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 4000)
        mlx_whisper.transcribe(str(silent), path_or_hf_repo=model_name, language="en")


_REGION_LOCALES = {"US": "en-US", "GB": "en-GB", "TR": "tr-TR", "DE": "de-DE", "JP": "ja-JP", "FR": "fr-FR"}


async def _capture_payloads_from_page(page, url: str, *, limit: int, timeout_seconds: float | None = None) -> list:
    """Navigate a search page, capture item-search responses until enough
    unique items accumulated (scroll pagination) or polls are exhausted.

    timeout_seconds (FREE_SOCIAL_TIMEOUT_SECONDS) derives both the goto
    timeout and the 1s-poll budget; None keeps the historical fixed caps
    (60s goto, 30 polls).
    """
    captured: list = []

    def on_response(resp):
        # The search page fires general/full (mixed cards; video entries are
        # unwrapped by extract_search_items) and item/full depending on tab/
        # login state. Live check 2026-12-10: tokenless general/full returns
        # 200 with an empty body, so captures may still yield no items -> 502.
        if "/api/search/item" in resp.url or "/api/search/general/full" in resp.url:
            captured.append(resp)

    page.on("response", on_response)
    goto_timeout = 60000 if timeout_seconds is None else int(timeout_seconds * 1000)
    await page.goto(url, wait_until="domcontentloaded", timeout=goto_timeout)
    payloads: list = []
    seen_resp_ids: set[int] = set()
    max_steps = 30 if timeout_seconds is None else max(1, min(30, int(timeout_seconds)))
    for _step in range(max_steps):
        try:
            await page.evaluate("window.scrollBy(0, 1200)")
        except Exception:
            pass
        await page.wait_for_timeout(1000)
        for resp in captured:
            if id(resp) in seen_resp_ids:
                continue
            seen_resp_ids.add(id(resp))
            try:
                data = await resp.json()
            except Exception:
                continue
            if isinstance(data, dict):
                payloads.append(data)
        if len(extract_search_items(payloads)) >= limit:
            break
    return payloads


# Search capture lives on the persistent TikTokApi session (see
# TikTokApiProvider._capture_via_session): no standalone browser launch
# remains in this module. TikTokApi's search_type only searches users and
# yt-dlp has no TikTok video search (issue #10180), so the signed
# /api/search/item/full/ response is captured from a page on the session's
# own browser context instead. A fresh MS_TOKEN that has performed a
# search (or a login session via storage_state) may be required; when no
# payload arrives the caller surfaces an honest 502.
