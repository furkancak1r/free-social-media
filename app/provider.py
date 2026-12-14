"""Provider protocol + shared input normalization.

Providers behind this protocol: the networkless fixture provider and the
real TikTokApi provider (see app/tiktok_provider.py). Resolution is lazy
and thread-safe; see EnvTikTokProvider.
"""
import os
import re
import threading
from datetime import datetime
from typing import Protocol
from urllib.parse import urlparse

from app.errors import bad_request, provider_unavailable

PUBLISH_WINDOWS = {"24h": 1, "7d": 7, "30d": 30, "90d": 90, "180d": 180, "all": None}
SORTS = {"relevance", "most_liked", "most_viewed", "newest", "oldest"}
SUPPORTED_REGIONS = {"US", "GB", "TR", "DE", "JP", "FR"}
SEARCH_MAX = 20
VIDEOS_MAX = 10
COMMENTS_DEFAULT_MAX = 50  # local choice only; not an upstream claim (see RESEARCH.md)


class TikTokProvider(Protocol):
    name: str

    def search(self, query: str, *, publish_window: str, sort: str, limit: int, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict: ...
    def profile(self, username: str) -> dict: ...
    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict: ...
    def video(self, video_id: str, url: str | None) -> dict: ...
    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None) -> dict: ...
    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False) -> dict: ...


def clean_username(raw: str | None) -> str:
    if not raw or not str(raw).strip():
        raise bad_request("username is required")
    value = str(raw).strip()
    m = re.search(r"tiktok\.com/@([^/?#]+)", value)
    if m:
        value = m.group(1)
    value = value.lstrip("@").strip("/").split("/")[0]
    if not value:
        raise bad_request("username is required")
    return value


SHORT_LINK_HOSTS = {"vt.tiktok.com", "vm.tiktok.com"}


def is_short_tiktok_url(url: str | None) -> bool:
    """True for vt/vm.tiktok.com share links (no /video/<id> in the path)."""
    if not url:
        return False
    return (urlparse(str(url)).hostname or "").lower() in SHORT_LINK_HOSTS


def parse_video_ref(url: str | None, video_id: str | None) -> tuple[str, str | None]:
    """Return (video_id, canonical_url_or_None) from url and/or id input.

    Short share links (vt/vm.tiktok.com) carry no id to parse: they pass
    through with an empty id and the original url. The real provider
    resolves them via redirects; the fixture provider rejects them with a
    shaped 400 instead of fabricating an id.
    """
    if video_id:
        vid = str(video_id).strip()
        if not vid.isdigit():
            raise bad_request("id must be numeric")
        return vid, None
    if url:
        if is_short_tiktok_url(url):
            return "", url
        m = re.search(r"/video/(\d+)", url)
        if m:
            return m.group(1), url
        raise bad_request("could not parse a video id from url")
    raise bad_request("either url or id is required")


def filter_by_publish_window(items: list[dict], publish_window: str, *, now_epoch: float) -> list[dict]:
    """Keep items created within the window (page-internal filter).

    ``all`` keeps everything. Items with missing/unparseable created_at
    cannot prove window membership and are excluded (mirrors search).
    Caller validates publish_window first and computes any cursor from
    the unfiltered page before applying this filter.
    """
    window_days = PUBLISH_WINDOWS[publish_window]
    if window_days is None:
        return list(items)
    cutoff = now_epoch - window_days * 86400
    kept = []
    for item in items:
        try:
            ts = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")).timestamp()
        except Exception:
            continue
        if ts >= cutoff:
            kept.append(item)
    return kept


def validate_publish_window(value: str) -> str:
    if value not in PUBLISH_WINDOWS:
        raise bad_request(f"publish_window must be one of {sorted(PUBLISH_WINDOWS)}")
    return value


def validate_language(value: str | None) -> str:
    """Normalize a transcript language request: 'en' default, 'auto' allowed.

    Accepts BCP-style tags (en, eng-US, pt-BR, zh-Hans); matching is done by
    base subtag downstream (eng ~= en). Anything else is a shaped 400.
    """
    import re as _re

    lang = str(value or "").strip().lower()
    if not lang:
        raise bad_request("language must not be empty (use 'en' or 'auto')")
    if lang == "auto":
        return lang
    if not _re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,8})*", lang):
        raise bad_request(f"language must be a language tag like 'en', 'eng-US' or 'auto', got {value!r}")
    return lang


def validate_transcript_format(value: str | None) -> str:
    fmt = str(value or "json").strip().lower()
    if fmt not in ("json", "srt", "vtt", "text"):
        raise bad_request(f"format must be one of ['json', 'srt', 'text', 'vtt'], got {value!r}")
    return fmt


def validate_transcript_window(from_ms=None, to_ms=None) -> tuple[int | None, int | None]:
    """Normalize an optional segment window; invalid windows are shaped 400.

    Accepts ints and integer-valued strings/floats (HTTP/CLI/MCP surfaces
    differ); rejects bools, non-integers, negatives, and from_ms > to_ms.
    """

    def _one(value, name):
        if value is None:
            return None
        if isinstance(value, bool):
            raise bad_request(f"{name} must be a non-negative integer (milliseconds)")
        if isinstance(value, float):
            if not value.is_integer():
                raise bad_request(f"{name} must be a non-negative integer (milliseconds)")
            value = int(value)
        elif isinstance(value, str):
            try:
                value = int(value.strip())
            except ValueError:
                raise bad_request(f"{name} must be a non-negative integer (milliseconds)") from None
        elif not isinstance(value, int):
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise bad_request(f"{name} must be a non-negative integer (milliseconds)") from None
        if value < 0:
            raise bad_request(f"{name} must be >= 0 (milliseconds)")
        return value

    start = _one(from_ms, "from_ms")
    end = _one(to_ms, "to_ms")
    if start is not None and end is not None and start > end:
        raise bad_request("from_ms must be <= to_ms")
    return start, end


def slice_segments(segments, from_ms: int | None = None, to_ms: int | None = None) -> list:
    """Keep segments with non-empty overlap with [from_ms, to_ms).

    Strict intersection test max(start, from) < min(end, to): a segment
    merely touching a boundary is excluded, an empty window
    (from_ms == to_ms) keeps nothing, and zero-length segments never
    survive a bounded window. None means unbounded on that side.
    """
    if from_ms is None and to_ms is None:
        return list(segments)

    def _overlaps(s) -> bool:
        lo = s["start_ms"] if from_ms is None else max(s["start_ms"], from_ms)
        hi = s["end_ms"] if to_ms is None else min(s["end_ms"], to_ms)
        return lo < hi

    return [s for s in segments if _overlaps(s)]


def transcript_median_segment_ms(segments) -> int:
    """Median segment duration in ms (0 when there are no segments).

    Additive response field only: durations are clamped at >= 0 per
    segment and the median of an even count is the lower middle value,
    so the result is always an int taken from an actual segment.
    """
    durations = sorted(max(0, s["end_ms"] - s["start_ms"]) for s in segments)
    if not durations:
        return 0
    return durations[(len(durations) - 1) // 2]


def transcript_avg_words_per_second(segments) -> float:
    """Words per second of segment speech (0 when total duration is 0).

    Additive response field only: durations are clamped at >= 0 per
    segment, gaps between segments are excluded, and the result is
    rounded to 4 decimals.
    """
    speech_ms = sum(max(0, s["end_ms"] - s["start_ms"]) for s in segments)
    if not speech_ms:
        return 0.0
    words = sum(len(s["text"].split()) for s in segments)
    return round(words / (speech_ms / 1000), 4)


def validate_region(value: str) -> str:
    region = str(value or "").strip().upper()
    if region not in SUPPORTED_REGIONS:
        raise bad_request(f"region must be one of {sorted(SUPPORTED_REGIONS)}")
    return region


def validate_whisper_model(value) -> str | None:
    """Normalize a per-request Whisper model override (None = env/default).

    Model ids are HF-style names (``tiny``, ``mlx-community/whisper-small-mlx``):
    stripped, non-empty, word/path characters only — anything else is a
    shaped 400 instead of being handed to a backend.
    """
    if value is None:
        return None
    if isinstance(value, (bool, list, dict)):
        raise bad_request("whisper_model must be a model name string")
    text = str(value).strip()
    if not text:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-/]*", text):
        raise bad_request(f"whisper_model must be a plain model name/id, got {value!r}")
    return text


def validate_transcript_translate(value) -> str | None:
    """Normalize the Whisper translate option: None or "en" only.

    Whisper's translate task always targets English; any other target
    is a shaped 400 rather than a silently ignored request. The option
    only affects the Whisper fallback path (captions stay as-is).
    """
    if value is None:
        return None
    if isinstance(value, (bool, list, dict)):
        raise bad_request("translate must be a language code string")
    text = str(value).strip().lower()
    if not text:
        return None
    if text != "en":
        raise bad_request("only translate=en is supported (Whisper translate targets English)")
    return "en"


def validate_word_timestamps(value) -> bool:
    """Normalize the word_timestamps flag (Whisper fallback only).

    Accepts bools, 0/1 ints and the usual string spellings (surfaces
    differ); anything else is a shaped 400. Default False keeps the
    historical segment shape byte-identical.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in (0, 1):
            return bool(value)
        raise bad_request("word_timestamps must be a boolean")
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off", ""):
            return False
    raise bad_request("word_timestamps must be a boolean")


def validate_vad_filter(value) -> bool:
    """Normalize the vad_filter flag (Whisper fallback only).

    Accepts bools, 0/1 ints and the usual string spellings (surfaces
    differ); anything else is a shaped 400. Default False keeps the
    historical behavior byte-identical.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in (0, 1):
            return bool(value)
        raise bad_request("vad_filter must be a boolean")
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off", ""):
            return False
    raise bad_request("vad_filter must be a boolean")


def validate_transcript_max_chars(value) -> int | None:
    """Normalize max_chars: None = unlimited, else a non-negative int.

    Same coercion family as validate_search_offset (ints and
    integer-valued strings/floats; bools/non-integers/negatives 400).
    Zero is valid and yields an empty segment list.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise bad_request("max_chars must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("max_chars must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("max_chars must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("max_chars must be a non-negative integer") from None
    if value < 0:
        raise bad_request("max_chars must be >= 0")
    return value


def validate_merge_gap_ms(value) -> int | None:
    """Normalize merge_gap_ms: None = off, else a non-negative int.

    Same coercion family as validate_transcript_max_chars (ints and
    integer-valued strings/floats; bools/non-integers/negatives 400).
    Zero merges only touching/overlapping segments.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise bad_request("merge_gap_ms must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("merge_gap_ms must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("merge_gap_ms must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("merge_gap_ms must be a non-negative integer") from None
    if value < 0:
        raise bad_request("merge_gap_ms must be >= 0")
    return value


def merge_adjacent_segments(segments, merge_gap_ms: int | None) -> list[dict]:
    """Merge consecutive segments whose gap is <= merge_gap_ms.

    None (off) returns shallow copies unchanged. Merged segments join
    texts with a single space, span first-start to max-end, and keep a
    concatenated ``words`` list when any part carries words. Inputs are
    never mutated. Callers apply this after window slicing and before
    max_chars truncation/serialization.
    """
    if merge_gap_ms is None:
        return [dict(s) for s in segments]
    out: list[dict] = []
    for seg in segments:
        current = dict(seg)
        if isinstance(seg.get("words"), list):
            current["words"] = [dict(w) for w in seg["words"] if isinstance(w, dict)]
        if out and seg.get("start_ms", 0) - out[-1].get("end_ms", 0) <= merge_gap_ms:
            prev = out[-1]
            prev["end_ms"] = max(prev.get("end_ms", 0), seg.get("end_ms", 0))
            texts = [t for t in (prev.get("text", ""), seg.get("text", "")) if t]
            prev["text"] = " ".join(texts)
            if "words" in prev or "words" in current:
                prev["words"] = prev.get("words", []) + current.get("words", [])
            continue
        out.append(current)
    return out


def validate_min_segment_chars(value) -> int:
    """Normalize min_segment_chars: None = 0 (no filtering), else >= 0 int.

    Same coercion family as validate_merge_gap_ms (ints and
    integer-valued strings/floats; bools/non-integers/negatives 400).
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        raise bad_request("min_segment_chars must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("min_segment_chars must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("min_segment_chars must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("min_segment_chars must be a non-negative integer") from None
    if value < 0:
        raise bad_request("min_segment_chars must be >= 0")
    return value


def filter_segments_by_min_chars(segments, min_segment_chars: int = 0) -> list[dict]:
    """Drop segments whose stripped text is shorter than the threshold.

    0 (default) keeps everything. Applied after window slicing and
    segment merging, before max_chars truncation/serialization, so
    merged blocks are measured as the units they will be returned as.
    """
    if not min_segment_chars:
        return list(segments)
    return [
        seg for seg in segments
        if len(str(seg.get("text", "")).strip()) >= min_segment_chars
    ]


def validate_dedupe_segments(value) -> bool:
    """Normalize the dedupe_segments flag (default False = off).

    Accepts bools, 0/1 ints and the usual string spellings (surfaces
    differ); anything else is a shaped 400.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in (0, 1):
            return bool(value)
        raise bad_request("dedupe_segments must be a boolean")
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off", ""):
            return False
    raise bad_request("dedupe_segments must be a boolean")


def dedupe_transcript_segments(segments, dedupe: bool = False) -> list[dict]:
    """Keep only the first segment per exact text when dedupe is on.

    Applied after window slicing, merging and min-segment filtering,
    before max_chars truncation/serialization. Matching is on the
    exact segment text (no case/whitespace normalization), so only
    verbatim repeats collapse; order of first occurrences is kept.
    """
    if not dedupe:
        return list(segments)
    seen: set[str] = set()
    kept = []
    for seg in segments:
        text = str(seg.get("text", ""))
        if text in seen:
            continue
        seen.add(text)
        kept.append(seg)
    return kept


def truncate_segments_by_chars(segments, max_chars: int | None) -> list[dict]:
    """Cap total segment-text characters at max_chars (None = unchanged).

    Whole segments are kept while they fit; the first segment that does
    not fit is included truncated to the remaining budget with its
    end_ms scaled proportionally, then iteration stops. Copies are
    returned; inputs are never mutated.
    """
    if max_chars is None:
        return list(segments)
    out: list[dict] = []
    remaining = max_chars
    for seg in segments:
        if remaining <= 0:
            break
        text = seg.get("text", "")
        if len(text) <= remaining:
            out.append(dict(seg))
            remaining -= len(text)
            continue
        truncated = dict(seg)
        truncated["text"] = text[:remaining]
        span = seg.get("end_ms", 0) - seg.get("start_ms", 0)
        if text and span > 0:
            truncated["end_ms"] = seg["start_ms"] + round(span * remaining / len(text))
        if isinstance(seg.get("words"), list):
            # Words must not outlive the truncated text/end: keep the
            # ones fitting the remaining budget (last one cut to the
            # budget with its end clamped to the new segment end).
            kept_words = []
            used = 0
            for word in seg["words"]:
                if not isinstance(word, dict):
                    continue
                wtext = str(word.get("word", ""))
                if not wtext:
                    continue
                # Budget counts segment-text characters incl. the single
                # spaces between words; only whole words that fit stay.
                cost = len(wtext) + (1 if used else 0)
                if used + cost > remaining:
                    break
                kept = dict(word)
                if kept.get("end_ms", 0) > truncated["end_ms"]:
                    kept["end_ms"] = truncated["end_ms"]
                kept_words.append(kept)
                used += cost
            truncated["words"] = kept_words
        out.append(truncated)
        remaining = 0
    return out


def validate_search_offset(value) -> int:
    """Normalize search offset: non-negative int (None = 0).

    Accepts ints and integer-valued strings/floats (surfaces differ);
    bools, non-integers and negatives are a shaped 400.
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        raise bad_request("offset must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("offset must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("offset must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("offset must be a non-negative integer") from None
    if value < 0:
        raise bad_request("offset must be >= 0")
    return value


def validate_video_sort(value) -> str | None:
    """Normalize videos sort: None (upstream order) | newest | oldest | most_liked | least_liked | most_viewed | least_viewed | most_commented | least_commented | most_shared | least_shared.

    TikTokApi's user.videos has no sort parameter, so this is a
    page-internal client-side ordering of the fetched page only (see
    validate_video_sort's sibling sort_comment_items semantics on the
    comments endpoint). Invalid values are a shaped 400.
    """
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized not in ("newest", "oldest", "most_liked", "least_liked", "most_viewed", "least_viewed", "most_commented", "least_commented", "most_shared", "least_shared"):
        raise bad_request(
            f"sort must be 'newest', 'oldest', 'most_liked', 'least_liked', 'most_viewed', 'least_viewed', 'most_commented', 'least_commented', 'most_shared' or 'least_shared', got {value!r}"
        )
    return normalized


def sort_video_items(items: list[dict], sort: str | None) -> list[dict]:
    """Order one fetched videos page (see validate_video_sort).

    None preserves upstream order; ties keep upstream order (stable).
    Callers compute next_cursor from the unsorted page first.
    """
    if sort == "most_liked":
        return sorted(items, key=lambda v: (v.get("likes", 0), v.get("created_at") or ""), reverse=True)
    if sort == "least_liked":
        return sorted(items, key=lambda v: (v.get("likes", 0), v.get("created_at") or ""))
    if sort == "most_viewed":
        return sorted(items, key=lambda v: (v.get("views", 0), v.get("likes", 0)), reverse=True)
    if sort == "least_viewed":
        return sorted(items, key=lambda v: (v.get("views", 0), v.get("likes", 0)))
    if sort == "most_commented":
        return sorted(items, key=lambda v: (v.get("comments", 0), v.get("likes", 0)), reverse=True)
    if sort == "least_commented":
        return sorted(items, key=lambda v: (v.get("comments", 0), v.get("likes", 0)))
    if sort == "most_shared":
        return sorted(items, key=lambda v: (v.get("shares", 0), v.get("likes", 0)), reverse=True)
    if sort == "least_shared":
        return sorted(items, key=lambda v: (v.get("shares", 0), v.get("likes", 0)))
    if sort == "newest":
        return sorted(items, key=lambda v: (v.get("created_at") or "", v.get("likes", 0)), reverse=True)
    if sort == "oldest":
        return sorted(items, key=lambda v: (v.get("created_at") or "", v.get("likes", 0)))
    return list(items)


def validate_min_likes(value) -> int:
    """Normalize search min_likes: non-negative int (None = 0 = no filter).

    Same coercion family as validate_search_offset; bools, non-integers
    and negatives are a shaped 400. The filter itself is client-side
    over captured items (no upstream likes threshold exists).
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        raise bad_request("min_likes must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("min_likes must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("min_likes must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("min_likes must be a non-negative integer") from None
    if value < 0:
        raise bad_request("min_likes must be >= 0")
    return value


def _validate_duration_bound(value, field: str) -> int | None:
    """One videos duration bound: None = unbounded, else non-negative int."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise bad_request(f"{field} must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request(f"{field} must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request(f"{field} must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request(f"{field} must be a non-negative integer") from None
    if value < 0:
        raise bad_request(f"{field} must be >= 0")
    return value


def validate_videos_duration_range(min_duration_ms=None, max_duration_ms=None) -> tuple[int | None, int | None]:
    """Normalize the videos duration filter bounds (None = unbounded).

    Page-internal client-side filter over the fetched page (no upstream
    duration threshold exists); inverted ranges are a shaped 400.
    """
    min_duration_ms = _validate_duration_bound(min_duration_ms, "min_duration_ms")
    max_duration_ms = _validate_duration_bound(max_duration_ms, "max_duration_ms")
    if (
        min_duration_ms is not None
        and max_duration_ms is not None
        and min_duration_ms > max_duration_ms
    ):
        raise bad_request("min_duration_ms must be <= max_duration_ms")
    return min_duration_ms, max_duration_ms


def filter_videos_by_duration(items: list[dict], min_duration_ms=None, max_duration_ms=None) -> list[dict]:
    """Keep items whose duration_ms lies within the inclusive bounds.

    Page-internal only (see validate_videos_duration_range); items with
    missing/unparseable duration_ms cannot prove membership and are
    excluded when any bound is set. Caller computes next_cursor from
    the unfiltered page before applying this filter.
    """
    if min_duration_ms is None and max_duration_ms is None:
        return list(items)
    kept = []
    for item in items:
        try:
            duration = int(item["duration_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        if min_duration_ms is not None and duration < min_duration_ms:
            continue
        if max_duration_ms is not None and duration > max_duration_ms:
            continue
        kept.append(item)
    return kept


def validate_exclude_authors(value) -> tuple[str, ...]:
    """Normalize search exclude_authors: comma list of usernames.

    Accepts a comma-separated string or a sequence of names (surfaces
    differ); each name is stripped of a leading '@' and lowercased.
    None/blank = no exclusion. Invalid usernames are a shaped 400.
    Returns a sorted, de-duplicated tuple so equivalent lists key alike.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        if not value.strip():
            return ()
        parts = value.split(",")
    elif isinstance(value, (list, tuple, set, frozenset)):
        parts = list(value)
    else:
        raise bad_request("exclude_authors must be a comma-separated list of usernames")
    names = []
    for part in parts:
        if not isinstance(part, str):
            raise bad_request("exclude_authors must be a comma-separated list of usernames")
        name = part.strip().lstrip("@").strip().lower()
        if not re.fullmatch(r"[a-z0-9._]{1,24}", name):
            raise bad_request(f"exclude_authors contains an invalid username: {part!r}")
        names.append(name)
    return tuple(sorted(set(names)))


def filter_by_excluded_authors(items: list[dict], excluded) -> list[dict]:
    """Drop items whose author username is in the exclusion tuple.

    Client-side over captured items, applied before offset/limit
    slicing. Items with missing/unparseable author are kept (they are
    not proven to be an excluded author). Accepts the normalized tuple
    from validate_exclude_authors or any iterable of names.
    """
    excluded_set = {str(name).strip().lstrip("@").lower() for name in (excluded or ())}
    if not excluded_set:
        return list(items)
    kept = []
    for item in items:
        author = item.get("author")
        if isinstance(author, dict):
            username = str(author.get("username") or "")
        elif isinstance(author, str):
            username = author
        else:
            username = ""
        if username.strip().lstrip("@").lower() not in excluded_set:
            kept.append(item)
    return kept


def validate_search_hashtag(value) -> str | None:
    """Normalize the search hashtag filter: None = no filter.

    A leading '#' is stripped and the tag lowercased; the remainder
    must look like a tag _extract_hashtags would produce (starts with
    a letter, then word chars). Anything else is a shaped 400.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise bad_request("hashtag must be a string tag like 'claudecode'")
    tag = value.strip()
    if tag.startswith("#"):
        tag = tag[1:]
    tag = tag.lower()
    if not re.fullmatch(r"[^\W\d_][\w]{0,99}", tag):
        raise bad_request(f"hashtag must be a tag like 'claudecode', got {value!r}")
    return tag


def filter_search_by_hashtag(items: list[dict], hashtag: str | None) -> list[dict]:
    """Keep items whose normalized hashtags list contains the tag.

    Client-side over captured items, applied before offset/limit
    slicing. Items without a hashtags list cannot prove membership
    and are excluded when a tag is set; no matches yield an honest
    empty page (never fabricated results).
    """
    if hashtag is None:
        return list(items)
    kept = []
    for item in items:
        tags = item.get("hashtags")
        if isinstance(tags, list) and hashtag in {str(t).lower() for t in tags}:
            kept.append(item)
    return kept


def validate_dedupe_authors(value) -> bool:
    """Normalize the search dedupe_authors flag (default False = off).

    Accepts bools, 0/1 ints and the usual string spellings (surfaces
    differ); anything else is a shaped 400.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in (0, 1):
            return bool(value)
        raise bad_request("dedupe_authors must be a boolean")
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off", ""):
            return False
    raise bad_request("dedupe_authors must be a boolean")


def dedupe_search_by_author(items: list[dict], dedupe: bool = False) -> list[dict]:
    """Keep only the first item per author username (page-internal).

    Applied after the other client-side filters and before
    offset/limit slicing. Items with missing/unparseable author are
    kept as-is (they cannot be proven duplicates of anything).
    """
    if not dedupe:
        return list(items)
    seen: set[str] = set()
    kept = []
    for item in items:
        author = item.get("author")
        if isinstance(author, dict):
            username = str(author.get("username") or "")
        elif isinstance(author, str):
            username = author
        else:
            username = ""
        normalized = username.strip().lstrip("@").lower()
        if normalized:
            if normalized in seen:
                continue
            seen.add(normalized)
        kept.append(item)
    return kept


def validate_min_replies(value) -> int:
    """Normalize comments min_replies: non-negative int (None = 0 = no filter).

    Same coercion family as validate_min_likes; bools, non-integers and
    negatives are a shaped 400. The filter itself is client-side over
    the fetched page (no upstream replies threshold exists).
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        raise bad_request("min_replies must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("min_replies must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("min_replies must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("min_replies must be a non-negative integer") from None
    if value < 0:
        raise bad_request("min_replies must be >= 0")
    return value


def filter_comments_by_min_replies(items: list[dict], min_replies: int = 0) -> list[dict]:
    """Keep comments whose replies count is at least min_replies.

    Page-internal only (see validate_min_replies); applied before
    sorting, and callers compute next_cursor from the unfiltered page
    first. Items with missing/unparseable replies count as 0.
    """
    if not min_replies:
        return list(items)
    kept = []
    for item in items:
        try:
            replies = int(item.get("replies", 0))
        except (TypeError, ValueError):
            replies = 0
        if replies >= min_replies:
            kept.append(item)
    return kept


def filter_comments_by_max_likes(items: list[dict], max_likes: int | None = None) -> list[dict]:
    """Keep comments whose likes are at most max_likes (None = unlimited).

    Page-internal only (see validate_max_likes); applied before sorting,
    and callers compute next_cursor from the unfiltered page first.
    Items with missing/unparseable likes count as 0.
    """
    if max_likes is None:
        return list(items)
    kept = []
    for item in items:
        try:
            likes = int(item.get("likes", 0))
        except (TypeError, ValueError):
            likes = 0
        if likes <= max_likes:
            kept.append(item)
    return kept


def validate_search_date_range(created_after=None, created_before=None) -> tuple[float | None, float | None]:
    """Normalize the absolute search date range to epoch bounds.

    Half-open [after, before): a date-only bound means midnight UTC at
    the start of that day (for `before`, the exclusive bound is the
    NEXT midnight, so the whole named day is included); datetimes may
    carry an offset or 'Z' (naive values are read as UTC). None = open
    side. Invalid dates and empty/inverted ranges are a shaped 400.
    """
    from datetime import datetime, timedelta, timezone

    def _bound(value, *, upper: bool) -> float | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise bad_request("created_after/created_before must be ISO dates like '2026-01-31'")
        text = value.strip()
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if upper:
                    try:
                        dt = dt + timedelta(days=1)
                    except OverflowError:
                        return float("inf")  # 9999-12-31 + 1 day: open upper bound
            else:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
        except ValueError:
            raise bad_request(f"created_after/created_before must be ISO dates, got {value!r}") from None
        return dt.timestamp()

    lo = _bound(created_after, upper=False)
    hi = _bound(created_before, upper=True)
    if lo is not None and hi is not None and lo >= hi:
        raise bad_request("created_after must be before created_before")
    return lo, hi


def filter_search_by_created_range(items: list[dict], lo: float | None, hi: float | None) -> list[dict]:
    """Keep items whose created_at lies in [lo, hi) (page-internal).

    Items with missing/unparseable created_at cannot prove range
    membership and are excluded when any bound is set (mirrors the
    publish_window filter). Applied before offset/limit slicing.
    """
    if lo is None and hi is None:
        return list(items)
    from datetime import datetime, timezone

    kept = []
    for item in items:
        try:
            dt = datetime.fromisoformat(str(item["created_at"]).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ts = dt.timestamp()
        except Exception:
            continue
        if lo is not None and ts < lo:
            continue
        if hi is not None and ts >= hi:
            continue
        kept.append(item)
    return kept


def validate_min_duration_ms(value) -> int:
    """Normalize search min_duration_ms: non-negative int (None = 0 = no filter).

    Same coercion family as validate_min_likes; bools, non-integers and
    negatives are a shaped 400. The filter itself is client-side over
    captured items (no upstream duration floor exists).
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        raise bad_request("min_duration_ms must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("min_duration_ms must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("min_duration_ms must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("min_duration_ms must be a non-negative integer") from None
    if value < 0:
        raise bad_request("min_duration_ms must be >= 0")
    return value


def filter_search_by_min_duration(items: list[dict], min_duration_ms: int = 0) -> list[dict]:
    """Keep items whose duration_ms is at least the threshold.

    Client-side over captured items, applied before offset/limit
    slicing. Items with missing/unparseable duration_ms count as 0
    (mirrors the videos duration filter's membership rule).
    """
    if not min_duration_ms:
        return list(items)
    kept = []
    for item in items:
        try:
            duration = int(item.get("duration_ms", 0))
        except (TypeError, ValueError):
            duration = 0
        if duration >= min_duration_ms:
            kept.append(item)
    return kept


def validate_max_likes(value, min_likes: int = 0) -> int | None:
    """Normalize search max_likes: None = unlimited, else a non-negative int.

    Same coercion family as validate_min_likes; a ceiling below the
    (already validated) min_likes floor is a shaped 400.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise bad_request("max_likes must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("max_likes must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("max_likes must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("max_likes must be a non-negative integer") from None
    if value < 0:
        raise bad_request("max_likes must be >= 0")
    if value < min_likes:
        raise bad_request("max_likes must be >= min_likes")
    return value


def filter_search_by_max_likes(items: list[dict], max_likes: int | None = None) -> list[dict]:
    """Keep items whose likes are at most max_likes (None = unlimited).

    Client-side over captured items, applied before offset/limit
    slicing. Items with missing/unparseable likes count as 0.
    """
    if max_likes is None:
        return list(items)
    kept = []
    for item in items:
        try:
            likes = int(item.get("likes", 0))
        except (TypeError, ValueError):
            likes = 0
        if likes <= max_likes:
            kept.append(item)
    return kept


def validate_max_shares(value) -> int | None:
    """Normalize search max_shares: None = unlimited, else a non-negative int.

    Same coercion family as validate_max_likes (without a min_shares
    floor: search has no min_shares parameter).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise bad_request("max_shares must be a non-negative integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise bad_request("max_shares must be a non-negative integer")
        value = int(value)
    elif isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise bad_request("max_shares must be a non-negative integer") from None
    elif not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise bad_request("max_shares must be a non-negative integer") from None
    if value < 0:
        raise bad_request("max_shares must be >= 0")
    return value


def filter_search_by_max_shares(items: list[dict], max_shares: int | None = None) -> list[dict]:
    """Keep items whose shares are at most max_shares (None = unlimited).

    Client-side over captured items, applied before offset/limit
    slicing. Items with missing/unparseable shares count as 0.
    """
    if max_shares is None:
        return list(items)
    kept = []
    for item in items:
        try:
            shares = int(item.get("shares", 0))
        except (TypeError, ValueError):
            shares = 0
        if shares <= max_shares:
            kept.append(item)
    return kept


def filter_comments_by_hashtag(items: list[dict], hashtag: str | None) -> list[dict]:
    """Keep comments whose normalized hashtags list contains the tag.

    Same semantics as filter_search_by_hashtag (exact tag membership
    after lowercasing; items without a hashtags list cannot prove
    membership and are excluded when a tag is set), named for the
    comments endpoint. Applied before sorting; callers compute
    next_cursor from the unfiltered page first.
    """
    return filter_search_by_hashtag(items, hashtag)


def _extract_hashtags(text) -> list[str]:
    """Extract hashtags from a caption (additive normalized field).

    A hashtag must start at the text start or after whitespace (so
    word-internal '#' and URL fragments do not count) and begin with a
    letter; trailing punctuation is excluded. Tags are lowercased and
    de-duplicated in first-seen order.
    """
    if not text:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for match in re.finditer(r"(?:^|\s)#([^\W\d_][\w]*)", str(text)):
        tag = match.group(1).lower()
        if tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


def validate_comment_sort(value) -> str | None:
    """Normalize comments sort: None (upstream order) | top | newest | oldest | most_replies | least_replies.

    TikTokApi's comments flow has no sort parameter, so this is a
    page-internal client-side ordering of the fetched page only —
    callers must not read it as a global ranking. Invalid values 400.
    """
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized not in ("top", "newest", "oldest", "most_replies", "least_replies"):
        raise bad_request(f"sort must be 'top', 'newest', 'oldest', 'most_replies' or 'least_replies', got {value!r}")
    return normalized


def sort_comment_items(items: list[dict], sort: str | None) -> list[dict]:
    """Order one fetched page by likes (top), recency (newest/oldest) or replies (most_replies/least_replies).

    Page-internal only (see validate_comment_sort); None preserves the
    upstream page order. Ties keep upstream order (stable sort).
    """
    if sort == "top":
        return sorted(items, key=lambda c: (c.get("likes", 0), c.get("created_at") or ""), reverse=True)
    if sort == "newest":
        return sorted(items, key=lambda c: (c.get("created_at") or "", c.get("likes", 0)), reverse=True)
    if sort == "oldest":
        return sorted(items, key=lambda c: (c.get("created_at") or "", c.get("likes", 0)))
    if sort == "most_replies":
        return sorted(items, key=lambda c: (c.get("replies", 0), c.get("likes", 0)), reverse=True)
    if sort == "least_replies":
        return sorted(items, key=lambda c: (c.get("replies", 0), c.get("likes", 0)))
    return list(items)


def validate_sort(value: str) -> str:
    if value not in SORTS:
        raise bad_request(f"sort must be one of {sorted(SORTS)}")
    return value


def parse_cursor(value: str | int | None) -> int:
    """Parse an opaque cursor string to the non-negative int providers use.

    Semantics are provider/endpoint-specific and opaque to clients (echo
    next_cursor back verbatim): comments use offset/index cursors in both
    providers; videos use epoch-ms max_cursor in the real provider and
    plain offsets in the fixture.
    """
    if value is None:
        return 0
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        raise bad_request("cursor must be a non-negative integer string")
    if parsed < 0:
        raise bad_request("cursor must be a non-negative integer string")
    return parsed


def normalize_reply_to(value) -> str | None:
    """Normalize an optional parent-comment id across all surfaces.

    None (absent) stays None; scalars stringify+strip (so MCP numeric ids
    and HTTP string ids share one cache key); empty/whitespace and
    list/dict/bool values are a shaped 400 — never silently forwarded.
    """
    if value is None:
        return None
    if isinstance(value, (bool, list, dict)):
        raise bad_request("reply_to must be a comment id string")
    text = str(value).strip()
    if not text:
        raise bad_request("reply_to must not be empty")
    return text


def parse_platform_ref(platform: str, url, item_id):
    """Resolve (id, canonical_url) per platform.

    TikTok refs go through the strict parse_video_ref (numeric ids,
    tiktok.com URLs, short links); Instagram and X accept a bare post id
    or their own URL and let the provider validate further.
    """
    if platform in ("instagram", "x", "youtube"):
        if not url and not item_id:
            raise bad_request("url or id is required")
        return str(item_id or ""), url
    return parse_video_ref(url, item_id)


def validate_limit(value: int, *, maximum: int, field: str = "limit") -> int:
    if value < 1 or value > maximum:
        raise bad_request(f"{field} must be between 1 and {maximum}")
    return value


def get_provider(*, use_cache: bool = True, platform: str = "tiktok") -> TikTokProvider:
    """Resolve the configured provider, optionally wrapped in the disk TTL cache.

    FREE_SOCIAL_CACHE=off disables caching (same effect as CLI --no-cache).
    ``platform`` selects the provider namespace: tiktok (default) reads
    FREE_SOCIAL_PROVIDER, instagram reads FREE_SOCIAL_INSTAGRAM_PROVIDER.
    """
    from app.fixture import FixtureProvider

    if platform == "youtube":
        kind = os.environ.get("FREE_SOCIAL_YOUTUBE_PROVIDER", "fixture").strip().lower() or "fixture"
        if kind == "fixture":
            from app.youtube_fixture import YouTubeFixtureProvider

            inner: TikTokProvider = YouTubeFixtureProvider()
        elif kind == "youtube":
            from app.youtube_provider import YouTubeProvider

            inner = YouTubeProvider()
        else:
            raise provider_unavailable(
                f"provider '{kind}' is not implemented for youtube yet; available: fixture, youtube"
            )
    elif platform == "x":
        kind = os.environ.get("FREE_SOCIAL_X_PROVIDER", "fixture").strip().lower() or "fixture"
        if kind == "fixture":
            from app.x_fixture import XFixtureProvider

            inner: TikTokProvider = XFixtureProvider()
        elif kind in ("x", "twitter"):
            from app.x_provider import XProvider

            inner = XProvider()
        else:
            raise provider_unavailable(
                f"provider '{kind}' is not implemented for x yet; available: fixture, x"
            )
    elif platform == "instagram":
        kind = os.environ.get("FREE_SOCIAL_INSTAGRAM_PROVIDER", "fixture").strip().lower() or "fixture"
        if kind == "fixture":
            from app.instagram_fixture import InstagramFixtureProvider

            inner: TikTokProvider = InstagramFixtureProvider()
        elif kind in ("instagram", "instaloader"):
            from app.instagram_provider import InstagramProvider

            inner = InstagramProvider()
        else:
            raise provider_unavailable(
                f"provider '{kind}' is not implemented for instagram yet; "
                "available: fixture, instagram"
            )
    else:
        kind = os.environ.get("FREE_SOCIAL_PROVIDER", "fixture").strip().lower()
        if kind == "fixture":
            inner = FixtureProvider()
        elif kind in ("tiktok", "tiktokapi"):
            from app.tiktok_provider import TikTokApiProvider

            inner = TikTokApiProvider()
        else:
            raise provider_unavailable(
                f"provider '{kind}' is not implemented yet; available: fixture, tiktok"
            )
    # Rate limiting sits inside the cache: cache hits never consume quota.
    from app.rate_limit import RateLimitedProvider, limiter_from_env

    limiter = limiter_from_env()
    provider: TikTokProvider = RateLimitedProvider(inner, limiter) if limiter is not None else inner
    # Cache-off values mirror validate_config's bool set: validation accepts
    # off/0/false/no, so runtime must honor exactly those (after strip+lower).
    if os.environ.get("FREE_SOCIAL_CACHE", "").strip().lower() not in ("off", "0", "false", "no"):
        from app.cache import CachedProvider, default_cache

        # use_cache=False (--no-cache) bypasses reads but still refreshes
        # the stored entry with the fresh result.
        return CachedProvider(provider, default_cache(), bypass_reads=not use_cache)
    return provider


class EnvTikTokProvider:
    """Lazily resolves FREE_SOCIAL_PROVIDER once, then reuses the instance.

    Resolving at import/create_app time would raise ApiError before any
    exception handler exists (crash instead of the documented 503 shape),
    so resolution stays lazy — but the resolved instance (with its disk
    cache and, for tiktok, its single persistent browser session) is
    memoized for the life of this wrapper. Resolution failures are not
    cached: each call re-raises provider_unavailable inside request
    handling, where the upstream-style handler can render it.
    """

    def __init__(self, platform: str = "tiktok"):
        self._platform = platform
        self._instance = None
        self._resolve_lock = threading.Lock()

    def _resolve(self):
        # Double-checked locking: concurrent first requests must create
        # exactly one provider (and thus one browser session), never leak
        # a second unused instance by overwriting _instance.
        if self._instance is None:
            with self._resolve_lock:
                if self._instance is None:
                    self._instance = get_provider(platform=self._platform)
        return self._instance

    def warmup(self) -> None:
        warmup = getattr(self._resolve(), "warmup", None)
        if callable(warmup):
            warmup()

    def session_health(self) -> dict:
        fn = getattr(self._resolve(), "session_health", None)
        if callable(fn):
            return fn()
        return {"valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
                "has_browser": False, "started": False}

    def cache_stats(self) -> dict:
        stats_fn = getattr(self._resolve(), "cache_stats", None)
        if callable(stats_fn):
            return stats_fn()
        return {"hits": 0, "misses": 0, "corrupts": 0, "entries": 0, "bytes": 0, "oldest_entry_age_seconds": 0, "expired_entries": 0, "hit_rate": 0}

    def bypass(self):
        resolved = self._resolve()
        bypass = getattr(resolved, "bypass", None)
        return bypass() if callable(bypass) else resolved

    def close(self) -> None:
        with self._resolve_lock:
            instance, self._instance = self._instance, None
        if instance is not None:
            close = getattr(instance, "close", None)
            if callable(close):
                close()

    @property
    def name(self) -> str:
        return self._resolve().name

    def search(self, query: str, *, publish_window: str, sort: str, limit: int, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict:
        return self._resolve().search(query, publish_window=publish_window, sort=sort, limit=limit, region=region, offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares)

    def profile(self, username: str) -> dict:
        return self._resolve().profile(username)

    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        return self._resolve().videos(username, limit=limit, cursor=cursor, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)

    def video(self, video_id: str, url: str | None) -> dict:
        return self._resolve().video(video_id, url)

    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None) -> dict:
        return self._resolve().comments(video_id, url, limit=limit, cursor=cursor, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)

    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False) -> dict:
        return self._resolve().transcript(video_id, url, language=language, format=format, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments)
