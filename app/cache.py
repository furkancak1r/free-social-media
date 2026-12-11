"""Disk TTL cache for normalized provider responses.

One JSON file per entry under the cache directory:
``<sha256-key>.json`` containing ``{"expires_at": epoch, "value": {...}}``.
Writes are atomic (tmp file + os.replace). Corrupt/unreadable/expired
entries are treated as misses. A cache hit never touches the inner
provider — in particular it never starts a browser session. Hit/miss/
corrupt counters persist across restarts via stats.json (periodic +
on-close saves; corrupt stats files restart from zero).

TTL policy (seconds): video/profile long, search/comments short.
"""
import contextvars
import hashlib
import json
import os
import threading
import time
from pathlib import Path

from app.errors import ApiError

# Per-request outcome holder for structured logging. The HTTP middleware
# installs a fresh dict before dispatch; CachedProvider mutates it in the
# (threadpool) handler context, and because it is the same dict object the
# middleware sees the outcome after the response. None outside HTTP.
CACHE_STATE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "free_social_cache_state", default=None
)

DEFAULT_TTLS = {
    "search": 120,
    "profile": 3600,
    "videos": 300,
    "video": 3600,
    "comments": 120,
    "transcript": 86400,
}


def cache_key_for(provider_name: str, method: str, args: dict) -> str:
    payload = json.dumps([provider_name, method, args], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


class DiskCache:
    _STATS_FLUSH_EVERY = 100

    def __init__(self, directory: str | Path, clock=time.time, *, max_bytes: int | None = None):
        if max_bytes is not None and max_bytes <= 0:
            raise ValueError(f"max_bytes must be > 0 or None, got {max_bytes}")
        self.dir = Path(directory)
        self._clock = clock
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._corrupts = 0
        self._dirty = 0
        self._load_counters()

    @property
    def _stats_path(self) -> Path:
        return self.dir / "stats.json"

    def _load_counters(self) -> None:
        """Restore counters from stats.json; corrupt/missing starts at zero."""
        try:
            data = json.loads(self._stats_path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return

        def _valid(value) -> int:
            return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

        self._hits = _valid(data.get("hits"))
        self._misses = _valid(data.get("misses"))
        self._corrupts = _valid(data.get("corrupts"))

    def _save_locked(self) -> None:
        """Persist counters atomically. Caller must hold self._lock."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f"stats.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_text(json.dumps({"hits": self._hits, "misses": self._misses, "corrupts": self._corrupts}))
            os.replace(tmp, self._stats_path)
            self._dirty = 0
        except OSError:
            pass  # best-effort persistence; counters keep working in memory

    def flush(self) -> None:
        """Persist counters now (called on provider close / periodically)."""
        with self._lock:
            self._save_locked()

    def close(self) -> None:
        self.flush()

    def _maybe_flush_locked(self) -> None:
        if self._dirty >= self._STATS_FLUSH_EVERY:
            self._save_locked()

    def _path(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    def _count_miss(self, corrupt: bool = False) -> None:
        with self._lock:
            self._misses += 1
            if corrupt:
                self._corrupts += 1
            self._dirty += 1
            self._maybe_flush_locked()

    def get(self, key: str) -> dict | None:
        try:
            raw = self._path(key).read_text()
        except UnicodeDecodeError:
            # Invalid-UTF-8 bytes are a corrupt entry (ValueError, not OSError).
            self._count_miss(corrupt=True)
            return None
        except OSError:
            self._count_miss()
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            self._count_miss(corrupt=True)
            return None
        if not isinstance(data, dict) or not isinstance(data.get("value"), dict):
            self._count_miss(corrupt=True)
            return None
        try:
            expired = float(data.get("expires_at", 0)) <= self._clock()
        except (TypeError, ValueError):
            self._count_miss(corrupt=True)
            return None
        if expired:
            self._count_miss()
            return None
        with self._lock:
            self._hits += 1
            self._dirty += 1
            self._maybe_flush_locked()
        return data["value"]

    def stats(self) -> dict:
        """Thread-safe counters + on-disk entry/size snapshot (TTL unchanged)."""
        with self._lock:
            hits, misses, corrupts = self._hits, self._misses, self._corrupts
        entries = 0
        total_bytes = 0
        expired_entries = 0
        oldest_mtime: float | None = None
        now = self._clock()
        if self.dir.is_dir():
            for path in self.dir.glob("*.json"):
                if path.name == "stats.json":
                    continue  # counter file is not a cache entry
                try:
                    st = path.stat()
                    total_bytes += st.st_size
                    entries += 1
                    if oldest_mtime is None or st.st_mtime < oldest_mtime:
                        oldest_mtime = st.st_mtime
                except OSError:
                    continue
                try:
                    data = json.loads(path.read_text())
                    expires_at = float(data.get("expires_at", 0)) if isinstance(data, dict) else 0
                    if expires_at <= now:
                        expired_entries += 1
                except Exception:
                    expired_entries += 1  # unreadable/corrupt counts as expired (prune rule)
        return {
            "hits": hits,
            "misses": misses,
            "corrupts": corrupts,
            "entries": entries,
            "bytes": total_bytes,
            "oldest_entry_age_seconds": (
                max(0, int(now - oldest_mtime)) if oldest_mtime is not None else 0
            ),
            "expired_entries": expired_entries,
            "hit_rate": round(hits / (hits + misses), 4) if (hits + misses) else 0,
        }

    def prune_expired(self) -> int:
        """Delete expired (or unreadable) entries; return how many were removed.

        Same expiry rule as get()/eviction (expires_at <= now, corrupt
        counts as expired) but without touching hit/miss counters or any
        live entry. stats.json is never an entry. Each candidate is
        re-stat'ed before unlink so a concurrent replace with a fresh
        entry is not deleted by mistake.
        """
        if not self.dir.is_dir():
            return 0
        removed = 0
        with self._write_lock:
            now = self._clock()
            for path in self.dir.glob("*.json"):
                if path.name == "stats.json":
                    continue
                try:
                    before = path.stat()
                    data = json.loads(path.read_text())
                    expires_at = float(data.get("expires_at", 0)) if isinstance(data, dict) else 0
                    expired = expires_at <= now
                except Exception:
                    expired = True  # unreadable/corrupt entry: prunable
                    before = None
                if not expired:
                    continue
                try:
                    if before is not None:
                        after = path.stat()
                        if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
                            continue  # replaced since read: leave the fresh entry
                    path.unlink()
                    removed += 1
                except OSError:
                    continue
        return removed

    def clear(self) -> dict:
        """Delete every cache entry and reset all counters to zero.

        stats.json itself is kept and rewritten with zeroed counters.
        Returns {"removed": entries deleted, "bytes": total bytes freed}.
        Unlike prune_expired this ignores TTL: live entries go too.
        """
        removed = 0
        freed = 0
        with self._write_lock:
            if self.dir.is_dir():
                for path in self.dir.glob("*.json"):
                    if path.name == "stats.json":
                        continue
                    try:
                        size = path.stat().st_size
                    except OSError:
                        continue
                    try:
                        path.unlink()
                    except OSError:
                        continue
                    removed += 1
                    freed += size
            with self._lock:
                self._hits = self._misses = self._corrupts = 0
                self._save_locked()
        return {"removed": removed, "bytes": freed}

    def set(self, key: str, value: dict, ttl_seconds: int) -> None:
        with self._write_lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            entry = {"expires_at": self._clock() + ttl_seconds, "value": value}
            # Unique tmp per writer: a shared deterministic <key>.tmp races under
            # concurrent writers (replace errors / torn writes).
            tmp = self.dir / f"{key}.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_text(json.dumps(entry, ensure_ascii=False))
            os.replace(tmp, self._path(key))
            self._evict_to_limit(protected=key)

    def _evict_to_limit(self, *, protected: str) -> None:
        """Best-effort bound on total cache size (no-op when unbounded).

        Expired entries are swept first; then oldest entries (by mtime)
        are evicted until within max_bytes. The just-written entry is
        never evicted, even if it alone exceeds the limit. All failures
        are swallowed: eviction must never fail a good upstream response.
        """
        if self._max_bytes is None:
            return
        try:
            now = self._clock()
            files = []
            for path in self.dir.glob("*.json"):
                if path.name == "stats.json":
                    continue  # never evict/sweep the counters file itself
                try:
                    st = path.stat()
                except OSError:
                    continue
                files.append((path, st.st_mtime, st.st_size))
            # Sweep expired/corrupt entries first (frees space without
            # touching live entries), except the just-written one.
            survivors = []
            for path, mtime, size in files:
                if path.stem == protected:
                    survivors.append((path, mtime, size))
                    continue
                try:
                    expires_at = float(json.loads(path.read_text()).get("expires_at", 0))
                    expired = expires_at <= now
                except Exception:
                    expired = True  # unreadable entry: sweep it
                if expired:
                    try:
                        path.unlink()
                    except OSError:
                        survivors.append((path, mtime, size))
                else:
                    survivors.append((path, mtime, size))
            total = sum(size for _p, _m, size in survivors)
            for path, _mtime, size in sorted(survivors, key=lambda t: (t[1], t[0].name)):
                if total <= self._max_bytes:
                    break
                if path.stem == protected:
                    continue
                try:
                    path.unlink()
                    total -= size
                except OSError:
                    continue
        except Exception:
            pass  # best-effort only


def default_cache() -> DiskCache:
    # Strip like validate_config does; whitespace-only means unset.
    directory = os.environ.get("FREE_SOCIAL_CACHE_DIR", "").strip() or ".cache/free-social"
    raw_max = os.environ.get("FREE_SOCIAL_CACHE_MAX_BYTES", "").strip()
    try:
        max_bytes = int(raw_max) if raw_max else None
    except ValueError:
        max_bytes = None
    if max_bytes is not None and max_bytes <= 0:
        max_bytes = None  # invalid env values are surfaced by validate_config at startup
    return DiskCache(directory, max_bytes=max_bytes)


class CachedProvider:
    """Provider-protocol wrapper adding disk TTL caching around an inner provider."""

    def __init__(self, inner, cache: DiskCache, ttls: dict | None = None, *, bypass_reads: bool = False, negative_ttl: int | None = None):
        self._inner = inner
        self._cache = cache
        self._ttls = dict(DEFAULT_TTLS, **(ttls or {}))
        if negative_ttl is None:
            raw = os.environ.get("FREE_SOCIAL_NEGATIVE_TTL_SECONDS", "").strip()
            try:
                parsed = int(raw) if raw else 60
            except ValueError:
                parsed = 60
            negative_ttl = parsed if parsed > 0 else 60
        self._negative_ttl = negative_ttl
        # bypass_reads (--no-cache): skip serving hits, but still write the
        # fresh result so the cache record is refreshed, not left stale.
        self._bypass_reads = bypass_reads

    @property
    def name(self) -> str:
        return self._inner.name

    def close(self) -> None:
        try:
            self._cache.flush()  # persist counters before inner shutdown
        finally:
            close = getattr(self._inner, "close", None)
            if callable(close):
                close()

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

    def cache_stats(self) -> dict:
        # Fixed schema everywhere: hits/misses/corrupts/entries/bytes/
        # oldest_entry_age_seconds/expired_entries/hit_rate only.
        # (No directory disclosure: the endpoint is known-local but the
        # spec shape stays minimal and consistent across fallbacks.)
        return self._cache.stats()

    def bypass(self) -> "CachedProvider":
        """Same inner+cache, but reads are bypassed (writes still refresh)."""
        return CachedProvider(self._inner, self._cache, self._ttls, bypass_reads=True)

    def _cached(self, method: str, args: dict, produce):
        # The fixture seed changes generated payloads, so a set seed must
        # partition the cache namespace; unset keeps historical keys.
        seed_salt = os.environ.get("FREE_SOCIAL_FIXTURE_SEED", "").strip()
        provider_name = f"{self._inner.name}:{seed_salt}" if seed_salt else self._inner.name
        key = cache_key_for(provider_name, method, args)
        state = CACHE_STATE.get()
        if not self._bypass_reads:
            hit = self._cache.get(key)
            if hit is not None:
                if state is not None:
                    state["cache"] = "hit"
                if hit.get("__negative__") is True:
                    # Negative entry: replay the stored 404 without touching
                    # the inner provider (and without consuming rate quota).
                    err = hit.get("error") or {}
                    raise ApiError(
                        int(err.get("code", 404)),
                        str(err.get("message", "not found")),
                        str(err.get("error", "not_found")),
                    )
                return hit
        if state is not None:
            state["cache"] = "miss"
        try:
            result = produce()
        except ApiError as exc:
            if exc.status == 404:
                try:
                    self._cache.set(
                        key,
                        {"__negative__": True, "error": exc.body()},
                        self._negative_ttl,
                    )
                except OSError:
                    pass  # best-effort, like successful writes
            raise
        try:
            self._cache.set(key, result, self._ttls[method])
        except OSError:
            pass  # best-effort: a cache write must never fail a good response
        return result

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

        offset = validate_search_offset(offset)  # before keying/quota
        min_likes = validate_min_likes(min_likes)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        dedupe_authors = validate_dedupe_authors(dedupe_authors)
        validate_search_date_range(created_after, created_before)  # bounds keyed as given
        min_duration_ms = validate_min_duration_ms(min_duration_ms)
        max_likes = validate_max_likes(max_likes, min_likes)
        max_shares = validate_max_shares(max_shares)
        args = {"q": query, "publish_window": publish_window, "sort": sort, "limit": limit, "region": region, "offset": offset, "min_likes": min_likes, "exclude_authors": list(exclude_authors), "hashtag": hashtag, "dedupe_authors": dedupe_authors, "created_after": created_after, "created_before": created_before, "min_duration_ms": min_duration_ms, "max_likes": max_likes, "max_shares": max_shares}
        return self._cached("search", args, lambda: self._inner.search(query, publish_window=publish_window, sort=sort, limit=limit, region=region, offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares))

    def profile(self, username: str) -> dict:
        return self._cached("profile", {"username": username}, lambda: self._inner.profile(username))

    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        from app.provider import (
            validate_publish_window,
            validate_search_hashtag,
            validate_video_sort,
            validate_videos_duration_range,
        )

        sort = validate_video_sort(sort)  # before keying/quota
        publish_window = validate_publish_window(publish_window)
        min_duration_ms, max_duration_ms = validate_videos_duration_range(min_duration_ms, max_duration_ms)
        hashtag = validate_search_hashtag(hashtag)
        args = {"username": username, "limit": limit, "cursor": cursor, "sort": sort, "publish_window": publish_window, "min_duration_ms": min_duration_ms, "max_duration_ms": max_duration_ms, "hashtag": hashtag}
        return self._cached("videos", args, lambda: self._inner.videos(username, limit=limit, cursor=cursor, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag))

    def video(self, video_id: str, url: str | None) -> dict:
        args = {"id": video_id, "url": url}
        return self._cached("video", args, lambda: self._inner.video(video_id, url))

    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None) -> dict:
        from app.provider import (
            normalize_reply_to,
            validate_comment_sort,
            validate_exclude_authors,
            validate_max_likes,
            validate_min_replies,
            validate_search_hashtag,
        )

        reply_to = normalize_reply_to(reply_to)  # before keying: int/str ids share one entry
        sort = validate_comment_sort(sort)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        min_replies = validate_min_replies(min_replies)
        max_likes = validate_max_likes(max_likes)
        args = {"id": video_id, "url": url, "limit": limit, "cursor": cursor, "reply_to": reply_to, "sort": sort, "exclude_authors": list(exclude_authors), "hashtag": hashtag, "min_replies": min_replies, "max_likes": max_likes}
        return self._cached("comments", args, lambda: self._inner.comments(video_id, url, limit=limit, cursor=cursor, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes))

    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False) -> dict:
        # Normalize before keying/quota: EN/en/eng-US(en-us differs by design
        # as a tag, but case/whitespace variants share one entry) and invalid
        # tags fail here, before the rate limiter below consumes quota.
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

        language = validate_language(language)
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
        args = {"id": video_id, "url": url, "language": language, "format": format, "from_ms": from_ms, "to_ms": to_ms, "max_chars": max_chars, "whisper_model": whisper_model, "translate": translate, "word_timestamps": word_timestamps, "merge_gap_ms": merge_gap_ms, "vad_filter": vad_filter, "min_segment_chars": min_segment_chars, "dedupe_segments": dedupe_segments}
        return self._cached("transcript", args, lambda: self._inner.transcript(video_id, url, language=language, format=format, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments))
