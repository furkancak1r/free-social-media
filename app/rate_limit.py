"""Local rate limiting with Monid free-tier parity (50/hour, 200/day).

Sliding-window counters with an injectable clock. The limiter sits inside
the disk cache (CachedProvider(RateLimitedProvider(inner))), so cache hits
return before the limiter and never consume quota — only upstream/provider
calls count, exactly mirroring "empty results that cost us nothing don't
count" economics locally. Exceeding either window raises the Monid-shaped
429: {"code": 429, "message": ..., "error": "rate_limited"}.

Disable with FREE_SOCIAL_RATE_LIMIT=off; override windows with
FREE_SOCIAL_RATE_PER_HOUR / FREE_SOCIAL_RATE_PER_DAY.
"""
import contextvars
import os
import threading
import time
from collections import deque

from app.errors import ApiError

# Per-request holder for structured logging (see app/cache.py CACHE_STATE).
RATE_STATE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "free_social_rate_state", default=None
)

DEFAULT_PER_HOUR = 50
DEFAULT_PER_DAY = 200


def _rate_limited(message: str) -> ApiError:
    return ApiError(429, message, "rate_limited")


class SlidingWindowLimiter:
    """Thread-safe sliding-window limiter over the last hour and day.

    Named for what it does: hard sliding windows (Monid's 50/hour and
    200/day quotas), not a gradual-refill token bucket — refilling would
    let bursts exceed the hourly quota Monid enforces.
    """

    def __init__(self, *, per_hour: int = DEFAULT_PER_HOUR, per_day: int = DEFAULT_PER_DAY, clock=time.time):
        if per_hour <= 0 or per_day <= 0:
            raise ValueError(f"rate limits must be > 0 (per_hour={per_hour}, per_day={per_day})")
        self._per_hour = per_hour
        self._per_day = per_day
        self._clock = clock
        self._stamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> dict:
        """Consume one slot and return quota info for response headers.

        Returns {"remaining": min(hourly, daily remaining after this call),
        "reset": epoch seconds when the oldest in-window stamp expires}.
        On rejection the shaped 429 ApiError carries a ``retry_after``
        attribute (seconds) for the HTTP Retry-After header.
        """
        with self._lock:
            # Read the clock inside the lock so concurrent acquires append
            # timestamps in non-decreasing order (deque invariants hold).
            now = self._clock()
            while self._stamps and now - self._stamps[0] >= 86400:
                self._stamps.popleft()
            count_hour = sum(1 for s in self._stamps if now - s < 3600)
            # Collect every full window's retry delay and take the LATEST:
            # when both windows are full, the earlier expiry still leaves
            # the other window rejecting, so Retry-After must not point there.
            retries: list[int] = []
            if count_hour >= self._per_hour:
                retries.append(max(1, int(self._stamps[-self._per_hour] + 3600 - now) + 1))
            if len(self._stamps) >= self._per_day:
                retries.append(max(1, int(self._stamps[-self._per_day] + 86400 - now) + 1))
            if retries:
                retry_after = max(retries)
                err = _rate_limited(
                    f"rate limit exceeded: {self._per_hour} calls/hour, {self._per_day} calls/day local limit; retry after {retry_after}s"
                )
                err.retry_after = retry_after
                raise err
            self._stamps.append(now)
            remaining_hour = self._per_hour - sum(1 for s in self._stamps if now - s < 3600)
            remaining_day = self._per_day - len(self._stamps)
            # Reset follows the BINDING window (smaller remaining; ties go
            # to the daily window, whose expiry is the later one).
            if remaining_day <= remaining_hour:
                reset = int(self._stamps[0] + 86400)
            else:
                oldest_hour = next((s for s in self._stamps if now - s < 3600), now)
                reset = int(oldest_hour + 3600)
            return {
                "remaining": max(0, min(remaining_hour, remaining_day)),
                "reset": reset,
            }


# Backward-compatible alias (the limiter is a sliding window, not a refill bucket).
TokenBucketLimiter = SlidingWindowLimiter


def _env_limit(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value > 0 else default  # 0/negative env -> safe default


def limiter_from_env(clock=time.time) -> SlidingWindowLimiter | None:
    flag = os.environ.get("FREE_SOCIAL_RATE_LIMIT", "").strip().lower()
    if flag in ("off", "0", "false", "no"):
        return None
    return SlidingWindowLimiter(
        per_hour=_env_limit("FREE_SOCIAL_RATE_PER_HOUR", DEFAULT_PER_HOUR),
        per_day=_env_limit("FREE_SOCIAL_RATE_PER_DAY", DEFAULT_PER_DAY),
        clock=clock,
    )


class RateLimitedProvider:
    """Provider wrapper: acquires quota before delegating each operation."""

    def __init__(self, inner, limiter: SlidingWindowLimiter):
        self._inner = inner
        self._limiter = limiter

    def _acquire(self) -> None:
        try:
            info = self._limiter.acquire()
        except ApiError as exc:
            state = RATE_STATE.get()
            if state is not None:
                state["rate_limited"] = True
                state["retry_after"] = getattr(exc, "retry_after", None)
            raise
        state = RATE_STATE.get()
        if state is not None and isinstance(info, dict):
            state.update(info)

    @property
    def name(self) -> str:
        return self._inner.name

    def warmup(self) -> None:
        warmup = getattr(self._inner, "warmup", None)
        if callable(warmup):
            warmup()

    def session_health(self) -> dict:
        fn = getattr(self._inner, "session_health", None)
        if callable(fn):
            return fn()
        return {"valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
                "has_browser": False, "started": False}

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if callable(close):
            close()

    def bypass(self):
        inner_bypass = getattr(self._inner, "bypass", None)
        inner = inner_bypass() if callable(inner_bypass) else self._inner
        return RateLimitedProvider(inner, self._limiter)

    def search(self, query: str, *, publish_window: str, sort: str, limit: int, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict:
        from app.provider import (
            validate_dedupe_authors,
            validate_exclude_authors,
            validate_max_likes,
            validate_max_shares,
            validate_min_duration_ms,
            validate_min_likes,
            validate_search_date_range,
            validate_search_hashtag,
            validate_search_offset,
        )

        offset = validate_search_offset(offset)  # invalid: 400 before quota is spent
        min_likes = validate_min_likes(min_likes)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        dedupe_authors = validate_dedupe_authors(dedupe_authors)
        validate_search_date_range(created_after, created_before)
        min_duration_ms = validate_min_duration_ms(min_duration_ms)
        max_likes = validate_max_likes(max_likes, min_likes)
        max_shares = validate_max_shares(max_shares)
        self._acquire()
        return self._inner.search(query, publish_window=publish_window, sort=sort, limit=limit, region=region, offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares)

    def profile(self, username: str) -> dict:
        self._acquire()
        return self._inner.profile(username)

    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        from app.provider import (
            validate_publish_window,
            validate_search_hashtag,
            validate_video_sort,
            validate_videos_duration_range,
        )

        sort = validate_video_sort(sort)  # invalid: 400 before quota is spent
        publish_window = validate_publish_window(publish_window)
        min_duration_ms, max_duration_ms = validate_videos_duration_range(min_duration_ms, max_duration_ms)
        hashtag = validate_search_hashtag(hashtag)
        self._acquire()
        return self._inner.videos(username, limit=limit, cursor=cursor, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)

    def video(self, video_id: str, url: str | None) -> dict:
        self._acquire()
        return self._inner.video(video_id, url)

    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None) -> dict:
        from app.provider import (
            normalize_reply_to,
            validate_comment_sort,
            validate_exclude_authors,
            validate_max_likes,
            validate_min_replies,
            validate_search_hashtag,
        )

        reply_to = normalize_reply_to(reply_to)  # invalid tag: 400 before quota is spent
        sort = validate_comment_sort(sort)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        min_replies = validate_min_replies(min_replies)
        max_likes = validate_max_likes(max_likes)
        self._acquire()
        return self._inner.comments(video_id, url, limit=limit, cursor=cursor, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)

    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False) -> dict:
        from app.provider import (
            validate_dedupe_segments,
            validate_language,
            validate_merge_gap_ms,
            validate_min_segment_chars,
            validate_transcript_format,
            validate_transcript_max_chars,
            validate_transcript_translate,
            validate_transcript_window,
            validate_vad_filter,
            validate_whisper_model,
            validate_word_timestamps,
        )

        language = validate_language(language)  # invalid tag: 400 before quota is spent
        format = validate_transcript_format(format)
        from_ms, to_ms = validate_transcript_window(from_ms, to_ms)
        max_chars = validate_transcript_max_chars(max_chars)
        merge_gap_ms = validate_merge_gap_ms(merge_gap_ms)
        whisper_model = validate_whisper_model(whisper_model)
        translate = validate_transcript_translate(translate)
        word_timestamps = validate_word_timestamps(word_timestamps)
        vad_filter = validate_vad_filter(vad_filter)
        min_segment_chars = validate_min_segment_chars(min_segment_chars)
        dedupe_segments = validate_dedupe_segments(dedupe_segments)
        self._acquire()
        return self._inner.transcript(video_id, url, language=language, format=format, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments)
