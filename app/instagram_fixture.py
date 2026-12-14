"""Networkless Instagram fixture provider.

Deterministic sample data for the Instagram endpoints, marked
``provider="instagram-fixture"`` (also the cache-key namespace) so fixture
data is never mistaken for live data. Real Instagram access is a later
stage: any FREE_SOCIAL_INSTAGRAM_PROVIDER value other than ``fixture``
returns a shaped 503 from get_provider.
"""
import hashlib
import os
import random
from datetime import datetime, timedelta, timezone

from app.errors import bad_request
from app.provider import (
    _extract_hashtags,
    dedupe_search_by_author,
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
    merge_adjacent_segments,
    normalize_reply_to,
    parse_cursor,
    slice_segments,
    sort_comment_items,
    sort_video_items,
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
    validate_sort,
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

NOW = datetime.now(timezone.utc)
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_UNIVERSE_SIZE = 25


def _rng(seed: str) -> random.Random:
    salt = os.environ.get("FREE_SOCIAL_FIXTURE_SEED", "")
    return random.Random(hashlib.sha256(f"{salt}:{seed}".encode()).hexdigest())


def _iso(days_ago: int) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


def _shortcode(rng: random.Random) -> str:
    return "C" + "".join(rng.choice(_ALPHABET) for _ in range(10))


def _username(value) -> str:
    text = str(value or "").strip().lstrip("@")
    if not text:
        raise bad_request("username is required")
    return text


def _parse_ref(url, item_id) -> str:
    """Accept a bare shortcode or a /p/ or /reel/ Instagram URL."""
    if item_id is not None and str(item_id).strip():
        return str(item_id).strip()
    text = str(url or "").strip()
    if not text:
        raise bad_request("url or id is required")
    marker = "/p/" if "/p/" in text else "/reel/" if "/reel/" in text else None
    if marker is None:
        raise bad_request("url must be an instagram /p/ or /reel/ link (or pass id)")
    code = text.split(marker, 1)[1].split("/", 1)[0].split("?", 1)[0]
    if not code:
        raise bad_request("could not parse shortcode from url")
    return code


def _post(username: str, rng: random.Random) -> dict:
    code = _shortcode(rng)
    caption = f"fixture post {rng.randrange(1, 999)} by @{username} #fixture #istanbul"
    return {
        "id": code,
        "url": f"https://www.instagram.com/p/{code}/",
        "author": {"username": username, "nickname": username},
        "caption": caption,
        "hashtags": _extract_hashtags(caption),
        "likes": rng.randrange(5, 50_000),
        "comments": rng.randrange(0, 400),
        "shares": 0,
        "views": rng.randrange(100, 400_000),
        "duration_ms": rng.randrange(3000, 60_000),
        "created_at": _iso(rng.randrange(0, 45)),
        "music": {"title": f"original audio - {username}", "author": username},
    }


class InstagramFixtureProvider:
    name = "instagram-fixture"

    def session_health(self) -> dict:
        # Fixture has no browser session; honest empty summary.
        return {
            "valid_sessions": 0,
            "total_sessions": 0,
            "invalid_sessions": 0,
            "has_browser": False,
            "started": False,
        }

    # -- search ---------------------------------------------------------
    def search(self, query: str, *, publish_window: str = "all", sort: str = "most_liked", limit: int = 20, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict:
        region = validate_region(region)
        offset = validate_search_offset(offset)
        min_likes = validate_min_likes(min_likes)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        dedupe_authors = validate_dedupe_authors(dedupe_authors)
        created_lo, created_hi = validate_search_date_range(created_after, created_before)
        min_duration_ms = validate_min_duration_ms(min_duration_ms)
        max_likes = validate_max_likes(max_likes, min_likes)
        max_shares = validate_max_shares(max_shares)
        publish_window = validate_publish_window(publish_window)
        sort = validate_sort(sort)
        rng = _rng(f"instagram:search:{str(query or '').lower()}")
        authors = ["instacreator", "demogram", "samplepix", "fixturefan", "istanbulclips"]
        items = [_post(rng.choice(authors), rng) for _ in range(20)]
        items = filter_by_publish_window(items, publish_window, now_epoch=NOW.timestamp())
        items = filter_search_by_created_range(items, created_lo, created_hi)
        items = sort_video_items(items, sort)
        if min_likes:
            items = [v for v in items if v["likes"] >= min_likes]
        items = filter_by_excluded_authors(items, exclude_authors)
        items = filter_search_by_hashtag(items, hashtag)
        items = filter_search_by_min_duration(items, min_duration_ms)
        items = filter_search_by_max_likes(items, max_likes)
        items = filter_search_by_max_shares(items, max_shares)
        items = dedupe_search_by_author(items, dedupe_authors)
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

    # -- profile --------------------------------------------------------
    def profile(self, username: str) -> dict:
        username = _username(username)
        rng = _rng(f"instagram:profile:{username}")
        return {
            "provider": self.name,
            "username": username,
            "display_name": username.title(),
            "bio": f"Fixture Instagram profile for @{username} (networkless fixture data)",
            "avatar_url": f"https://static.fixture.invalid/instagram/{username}.png",
            "followers": rng.randrange(100, 5_000_000),
            "following": rng.randrange(0, 3000),
            "likes": 0,
            "video_count": rng.randrange(10, 3000),
            "verified": False,
        }

    # -- posts (same protocol op as videos) ------------------------------
    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        username = _username(username)
        sort = validate_video_sort(sort)
        publish_window = validate_publish_window(publish_window)
        min_duration_ms, max_duration_ms = validate_videos_duration_range(min_duration_ms, max_duration_ms)
        hashtag = validate_search_hashtag(hashtag)
        offset = parse_cursor(cursor)
        universe = self._posts_universe(username)
        page = sort_video_items(
            filter_search_by_hashtag(
                filter_videos_by_duration(
                    filter_by_publish_window(
                        universe[offset:offset + limit], publish_window, now_epoch=NOW.timestamp()
                    ),
                    min_duration_ms,
                    max_duration_ms,
                ),
                hashtag,
            ),
            sort,
        )
        next_cursor = str(offset + limit) if offset + limit < len(universe) else None
        return {
            "provider": self.name,
            "username": username,
            "count": len(page),
            "next_cursor": next_cursor,
            "items": page,
        }

    def _posts_universe(self, username: str) -> list[dict]:
        rng = _rng(f"instagram:videos:{username}")
        return [_post(username, rng) for _ in range(_UNIVERSE_SIZE)]

    # -- single post ----------------------------------------------------
    def video(self, video_id: str, url: str | None) -> dict:
        code = _parse_ref(url, video_id)
        rng = _rng(f"instagram:video:{code}")
        item = _post("instacreator", rng)
        item["id"] = code
        item["url"] = f"https://www.instagram.com/p/{code}/"
        return {"provider": self.name, **item}

    # -- comments ---------------------------------------------------------
    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None) -> dict:
        code = _parse_ref(url, video_id)
        reply_to = normalize_reply_to(reply_to)
        sort = validate_comment_sort(sort)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        min_replies = validate_min_replies(min_replies)
        max_likes = validate_max_likes(max_likes)
        offset = parse_cursor(cursor)
        rng = _rng(f"instagram:comments:{code}:{reply_to or ''}")
        universe = []
        for i in range(_UNIVERSE_SIZE):
            replies = rng.randrange(0, 80)
            universe.append({
                "id": f"{code}-c{i + 1}",
                "author": {"username": f"igcommenter{i + 1}", "nickname": f"igcommenter{i + 1}"},
                "text": f"fixture instagram comment {i + 1}",
                "hashtags": [],
                "likes": rng.randrange(0, 5000),
                "replies": replies,
                "has_replies": replies > 0,
                "created_at": _iso(rng.randrange(0, 60)),
            })
        page = sort_comment_items(
            filter_comments_by_max_likes(
                filter_comments_by_min_replies(
                    filter_comments_by_hashtag(
                        filter_by_excluded_authors(universe[offset:offset + limit], exclude_authors),
                        hashtag,
                    ),
                    min_replies,
                ),
                max_likes,
            ),
            sort,
        )
        result = {
            "provider": self.name,
            "video_id": code,
            "total_comments": len(universe),
            "count": len(page),
            "next_cursor": str(offset + limit) if offset + limit < len(universe) else None,
            "items": page,
        }
        if reply_to is not None:
            result["reply_to"] = reply_to
        return result

    # -- transcript (caption-derived, honestly labelled) ------------------
    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms: int | None = None, to_ms: int | None = None, max_chars: int | None = None, whisper_model: str | None = None, translate=None, word_timestamps=False, merge_gap_ms: int | None = None, vad_filter=False, min_segment_chars: int | None = None, dedupe_segments=False) -> dict:
        code = _parse_ref(url, video_id)
        language = validate_language(language)
        format = validate_transcript_format(format)
        from_ms, to_ms = validate_transcript_window(from_ms, to_ms)
        max_chars = validate_transcript_max_chars(max_chars)
        validate_whisper_model(whisper_model)  # fixture: no Whisper path
        validate_transcript_translate(translate)
        validate_word_timestamps(word_timestamps)
        validate_vad_filter(vad_filter)
        merge_gap_ms = validate_merge_gap_ms(merge_gap_ms)
        min_segment_chars = validate_min_segment_chars(min_segment_chars)
        dedupe_segments = validate_dedupe_segments(dedupe_segments)
        rng = _rng(f"instagram:transcript:{code}")
        post = _post("instacreator", rng)
        lines = [post["caption"], f"Fixture caption text for {code}.", "No audio transcription in fixture mode."]
        segments = []
        start = 0
        for line in lines:
            end = start + rng.randrange(1200, 3000)
            segments.append({"start_ms": start, "end_ms": end, "text": line})
            start = end + rng.randrange(100, 400)
        segments = truncate_segments_by_chars(
            filter_segments_by_min_chars(
                merge_adjacent_segments(slice_segments(segments, from_ms, to_ms), merge_gap_ms),
                min_segment_chars,
            ),
            max_chars,
        )
        result = {
            "provider": self.name,
            "video_id": code,
            "source": "caption",
            "language": language,
            "text": " ".join(s["text"] for s in segments),
            "segments": segments,
            "segment_count": len(segments),
        }
        if format != "json":
            from app.tiktok_provider import serialize_transcript

            result["format"] = format
            result["content"] = serialize_transcript(segments, format)
        return result
