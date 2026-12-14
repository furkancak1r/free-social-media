"""Networkless fixture provider.

Data is deterministic (seeded by inputs) and, where the reference landing
page showed real examples (claude-code search, @duolingo videos, one comment
thread), mirrors those public examples. Every response is marked
``provider="fixture"`` so fixture data is never mistaken for live data.
"""
import hashlib
import os
import random
from datetime import datetime, timedelta, timezone

from app.errors import bad_request
from app.provider import (
    PUBLISH_WINDOWS,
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

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


def _rng(seed_text: str) -> random.Random:
    # FREE_SOCIAL_FIXTURE_SEED salts every fixture stream; unset/empty
    # keeps the historical byte-identical outputs, set produces a
    # different but still deterministic dataset in the same shapes.
    salt = os.environ.get("FREE_SOCIAL_FIXTURE_SEED", "").strip()
    material = f"{salt}:{seed_text}" if salt else seed_text
    digest = hashlib.sha256(material.encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def _iso(days_ago: int) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reject_short_link(video_id: str, url: str | None) -> None:
    # Fixture is networkless and cannot follow redirects: a short share
    # link with no numeric id is an honest 400, never a fabricated video.
    if not video_id and is_short_tiktok_url(url):
        raise bad_request(
            "short TikTok links (vt/vm.tiktok.com) need redirect resolution; "
            "pass a numeric id or use the tiktok provider"
        )


def _video(*, vid, username, caption, likes, comments, shares, views, duration_ms, days_ago):
    return {
        "id": str(vid),
        "url": f"https://www.tiktok.com/@{username}/video/{vid}",
        "author": {"username": username, "nickname": username},
        "caption": caption,
        "hashtags": _extract_hashtags(caption),
        "likes": likes,
        "comments": comments,
        "shares": shares,
        "views": views,
        "duration_ms": duration_ms,
        "created_at": _iso(days_ago),
        "music": {"title": f"original sound by {username}", "author": username},
    }


# Public examples from the reference free API landing page (2026-12-10 fetch).
_CLAUDE_CODE = [
    _video(vid="7707108966790221087", username="techbyrena", caption="getting my ultra plan moneys worth",
           likes=101067, comments=717, shares=2953, views=726886, duration_ms=12000, days_ago=28),
    _video(vid="7708555536966470925", username="idontvibecode", caption="my second brain.",
           likes=65734, comments=292, shares=1800, views=454271, duration_ms=21000, days_ago=26),
    _video(vid="7711287225094327566", username="themarketinginternss", caption="Intern said Claude was bugging",
           likes=50503, comments=277, shares=1400, views=448807, duration_ms=18000, days_ago=22),
    _video(vid="7714791817685847310", username="chase_ai_", caption="Become a top 1% Claude User in 10 Minutes",
           likes=41069, comments=132, shares=2100, views=385182, duration_ms=60000, days_ago=18),
    _video(vid="7716683221764787470", username="wakemorrow", caption="DONT GET LEFT BEHIND.",
           likes=32999, comments=504, shares=900, views=171356, duration_ms=15000, days_ago=12),
]

_DUOLINGO_VIDEOS = [
    _video(vid="7712218992793881870", username="duolingo", caption="btw i taught them how to say “iced tea”",
           likes=1085364, comments=5200, shares=31000, views=4900000, duration_ms=14000, days_ago=15),
    _video(vid="7715188932283059486", username="duolingo", caption="chuss chuss chuss",
           likes=732754, comments=3900, shares=18000, views=3400000, duration_ms=11000, days_ago=7),
    _video(vid="7714415587679930925", username="duolingo", caption="“procrastinate” actually means do ur lesson rn",
           likes=373017, comments=2100, shares=9200, views=1900000, duration_ms=16000, days_ago=9),
    _video(vid="7514320905909194030", username="duolingo", caption="Rook-ies welcome! Chess lessons are here on iOS!",
           likes=187072, comments=1400, shares=6100, views=4200000, duration_ms=20000, days_ago=183),
]

_KNOWN_COMMENTS = {
    "7707108966790221087": (
        717,
        [
            ("terminalfan", "eight terminals open like shes defusing a bomb in a movie", 22643, 312),
            ("calmdev", "the illusion of productivity", 7371, 204),
            ("curious99", "Can someone explain what needs this much ai??", 967, 58),
            ("claudetok", "keep me on claudetok", 186, 9),
        ],
    )
}

_DISPLAY_NAMES = {"duolingo": "Duolingo", "techbyrena": "Rena"}


class FixtureProvider:
    name = "fixture"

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
    def search(self, query: str, *, publish_window: str, sort: str, limit: int, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None) -> dict:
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
        window_days = PUBLISH_WINDOWS[publish_window]
        if "claude" in query.lower():
            items = [dict(v) for v in _CLAUDE_CODE]
        else:
            items = self._generated_search(query)
        if window_days is not None:
            cutoff = NOW - timedelta(days=window_days)
            items = [v for v in items if datetime.fromisoformat(v["created_at"].replace("Z", "+00:00")) >= cutoff]
        items = filter_search_by_created_range(items, created_lo, created_hi)
        if sort == "most_liked":
            items.sort(key=lambda v: v["likes"], reverse=True)
        elif sort == "most_viewed":
            items.sort(key=lambda v: v["views"], reverse=True)
        elif sort == "newest":
            items.sort(key=lambda v: v["created_at"], reverse=True)
        elif sort == "oldest":
            items.sort(key=lambda v: v["created_at"])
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

    def _generated_search(self, query: str) -> list[dict]:
        rng = _rng(f"search:{query.lower()}")
        pool = ["creatorone", "demouser", "sampletok", "fixturefan", "tokenthusiast"]
        items = []
        for i in range(20):
            vid = 7600000000000000000 + rng.randrange(0, 999_999_999_999_999_999)
            items.append(_video(
                vid=vid,
                username=rng.choice(pool),
                caption=f"{query} — fixture result {i + 1}",
                likes=rng.randrange(100, 900_000),
                comments=rng.randrange(0, 9000),
                shares=rng.randrange(0, 40000),
                views=rng.randrange(1000, 5_000_000),
                duration_ms=rng.randrange(5000, 90000),
                days_ago=rng.randrange(0, 120),
            ))
        return items

    # -- profile / videos ----------------------------------------------
    def profile(self, username: str) -> dict:
        rng = _rng(f"profile:{username}")
        return {
            "provider": self.name,
            "username": username,
            "display_name": _DISPLAY_NAMES.get(username, username),
            "bio": f"Fixture profile for @{username} (networkless fixture data)",
            "avatar_url": f"https://static.fixture.invalid/avatars/{username}.png",
            "followers": rng.randrange(1000, 50_000_000),
            "following": rng.randrange(0, 5000),
            "likes": rng.randrange(10000, 900_000_000),
            "video_count": rng.randrange(10, 5000),
            "verified": username in _DISPLAY_NAMES or rng.random() < 0.3,
        }

    _UNIVERSE_SIZE = 25

    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        sort = validate_video_sort(sort)
        publish_window = validate_publish_window(publish_window)
        min_duration_ms, max_duration_ms = validate_videos_duration_range(min_duration_ms, max_duration_ms)
        hashtag = validate_search_hashtag(hashtag)
        offset = parse_cursor(cursor)
        universe = self._videos_universe(username)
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

    def _videos_universe(self, username: str) -> list[dict]:
        # Fixed-size deterministic universe; pages slice it by cursor offset.
        rng = _rng(f"videos:{username}")
        if username == "duolingo":
            items = [dict(v) for v in _DUOLINGO_VIDEOS]
            while len(items) < self._UNIVERSE_SIZE:
                idx = len(items) + 1
                items.append(_video(
                    vid=7700000000000000000 + rng.randrange(0, 999_999_999_999_999_999),
                    username=username,
                    caption=f"fixture duolingo video {idx}",
                    likes=rng.randrange(1000, 800_000),
                    comments=rng.randrange(0, 6000),
                    shares=rng.randrange(0, 20000),
                    views=rng.randrange(10000, 4_000_000),
                    duration_ms=rng.randrange(5000, 60000),
                    days_ago=rng.randrange(0, 300),
                ))
            return items
        return [
            _video(
                vid=7700000000000000000 + rng.randrange(0, 999_999_999_999_999_999),
                username=username,
                caption=f"fixture video {i + 1} by @{username}",
                likes=rng.randrange(100, 900_000),
                comments=rng.randrange(0, 9000),
                shares=rng.randrange(0, 30000),
                views=rng.randrange(1000, 5_000_000),
                duration_ms=rng.randrange(5000, 90000),
                days_ago=rng.randrange(0, 200),
            )
            for i in range(self._UNIVERSE_SIZE)
        ]

    # -- single video ----------------------------------------------------
    def video(self, video_id: str, url: str | None) -> dict:
        _reject_short_link(video_id, url)
        for item in _CLAUDE_CODE + _DUOLINGO_VIDEOS:
            if item["id"] == video_id:
                return {"provider": self.name, **item}
        username = "fixtureuser"
        if url and "/@" in url:
            username = url.split("/@", 1)[1].split("/")[0]
        rng = _rng(f"video:{video_id}")
        item = _video(
            vid=video_id,
            username=username,
            caption="fixture video",
            likes=rng.randrange(100, 900_000),
            comments=rng.randrange(0, 9000),
            shares=rng.randrange(0, 30000),
            views=rng.randrange(1000, 5_000_000),
            duration_ms=rng.randrange(5000, 90000),
            days_ago=rng.randrange(0, 200),
        )
        return {"provider": self.name, **item}

    # -- comments ---------------------------------------------------------
    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None) -> dict:
        _reject_short_link(video_id, url)
        reply_to = normalize_reply_to(reply_to)
        sort = validate_comment_sort(sort)
        exclude_authors = validate_exclude_authors(exclude_authors)
        hashtag = validate_search_hashtag(hashtag)
        min_replies = validate_min_replies(min_replies)
        max_likes = validate_max_likes(max_likes)
        offset = parse_cursor(cursor)
        if reply_to is not None:
            universe = self._replies_universe(video_id, reply_to)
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
            return {
                "provider": self.name,
                "video_id": video_id,
                "reply_to": reply_to,
                "total_comments": len(universe),
                "count": len(page),
                "next_cursor": str(offset + limit) if offset + limit < len(universe) else None,
                "items": page,
            }
        total, canned = _KNOWN_COMMENTS.get(video_id, (None, []))
        universe = [
            {
                "id": f"{video_id}-c{i + 1}",
                "author": {"username": author, "nickname": author},
                "text": text,
                "hashtags": _extract_hashtags(text),
                "likes": likes,
                "replies": replies,
                "has_replies": replies > 0,
                "created_at": _iso(20 - i),
            }
            for i, (author, text, likes, replies) in enumerate(canned)
        ]
        # Total comes from an independent seed, fixed before generating items,
        # so the same video reports the same total for every limit/page.
        total_value = total if total is not None else _rng(f"comments-total:{video_id}").randrange(0, 10000)
        rng = _rng(f"comments:{video_id}")
        while len(universe) < self._UNIVERSE_SIZE:
            i = len(universe) + 1
            universe.append({
                "id": f"{video_id}-c{i}",
                "author": {"username": f"commenter{i}", "nickname": f"commenter{i}"},
                "text": f"fixture comment {i}",
                "hashtags": _extract_hashtags(f"fixture comment {i}"),
                "likes": rng.randrange(0, 5000),
                "replies": rng.randrange(0, 200),
                "has_replies": False,  # derived below, after generation
                "created_at": _iso(rng.randrange(0, 60)),
            })
        for _item in universe:  # derive without consuming rng draws
            _item["has_replies"] = _item["replies"] > 0
        items = sort_comment_items(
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
        next_cursor = str(offset + limit) if offset + limit < len(universe) else None
        return {
            "provider": self.name,
            "video_id": video_id,
            "total_comments": total_value,
            "count": len(items),
            "next_cursor": next_cursor,
            "items": items,
        }

    def _replies_universe(self, video_id: str, reply_to: str) -> list[dict]:
        rng = _rng(f"replies:{video_id}:{reply_to}")
        items = [
            {
                "id": f"{reply_to}-r{i + 1}",
                "author": {"username": f"replier{i + 1}", "nickname": f"replier{i + 1}"},
                "text": f"fixture reply {i + 1} to {reply_to}",
                "hashtags": _extract_hashtags(f"fixture reply {i + 1} to {reply_to}"),
                "likes": rng.randrange(0, 1000),
                "replies": rng.randrange(0, 50),
                "has_replies": False,  # derived below, after generation
                "created_at": _iso(rng.randrange(0, 30)),
            }
            for i in range(self._UNIVERSE_SIZE)
        ]
        for _item in items:  # derive without consuming rng draws
            _item["has_replies"] = _item["replies"] > 0
        return items

    # -- transcript ---------------------------------------------------------
    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False) -> dict:
        _reject_short_link(video_id, url)
        language = validate_language(language)
        format = validate_transcript_format(format)
        from_ms, to_ms = validate_transcript_window(from_ms, to_ms)
        max_chars = validate_transcript_max_chars(max_chars)
        merge_gap_ms = validate_merge_gap_ms(merge_gap_ms)
        min_segment_chars = validate_min_segment_chars(min_segment_chars)
        dedupe_segments = validate_dedupe_segments(dedupe_segments)
        validate_whisper_model(whisper_model)  # fixture ignores the value; shape still validated
        validate_transcript_translate(translate)  # likewise: no Whisper path in fixture
        validate_word_timestamps(word_timestamps)
        validate_vad_filter(vad_filter)
        lines = [
            "This is fixture transcript text.",
            "It stands in for a real transcript until a provider is wired in.",
            "Segments carry millisecond timings like the real contract.",
        ]
        segments = []
        start = 0
        for line in lines:
            end = start + 2400
            segments.append({"start_ms": start, "end_ms": end, "text": line})
            start = end + 200
        segments = truncate_segments_by_chars(
            dedupe_transcript_segments(
                filter_segments_by_min_chars(
                    merge_adjacent_segments(slice_segments(segments, from_ms, to_ms), merge_gap_ms),
                    min_segment_chars,
                ),
                dedupe_segments,
            ),
            max_chars,
        )
        result = {
            "provider": self.name,
            "video_id": video_id,
            "source": "fixture",
            "language": language,
            "text": " ".join(s["text"] for s in segments),
            "segments": segments,
            "segment_count": len(segments),
            "avg_segment_ms": (
                sum(max(0, s["end_ms"] - s["start_ms"]) for s in segments) // len(segments)
                if segments else 0
            ),
            "median_segment_ms": transcript_median_segment_ms(segments),
            "max_segment_ms": max(
                (max(0, s["end_ms"] - s["start_ms"]) for s in segments), default=0
            ),
            "segment_duration_range_ms": (
                max(durations) - min(durations) if len(durations := [
                    max(0, s["end_ms"] - s["start_ms"]) for s in segments
                ]) > 1 else 0
            ),
            "avg_words_per_second": transcript_avg_words_per_second(segments),
            "avg_gap_ms": (
                sum(
                    max(0, segments[i + 1]["start_ms"] - segments[i]["end_ms"])
                    for i in range(len(segments) - 1)
                ) // (len(segments) - 1)
                if len(segments) > 1 else 0
            ),
            "gap_range_ms": (
                max(gaps) - min(gaps) if len(gaps := [
                    max(0, segments[i + 1]["start_ms"] - segments[i]["end_ms"])
                    for i in range(len(segments) - 1)
                ]) > 1 else 0
            ),
            "total_overlap_ms": sum(
                max(0, segments[i]["end_ms"] - segments[i + 1]["start_ms"])
                for i in range(len(segments) - 1)
            ),
            "avg_overlap_ms": (
                sum(overlaps) // len(overlaps) if len(overlaps := [
                    ov for ov in (
                        max(0, segments[i]["end_ms"] - segments[i + 1]["start_ms"])
                        for i in range(len(segments) - 1)
                    ) if ov > 0
                ]) else 0
            ),
            "min_overlap_ms": min(
                (
                    max(0, segments[i]["end_ms"] - segments[i + 1]["start_ms"])
                    for i in range(len(segments) - 1)
                    if segments[i]["end_ms"] > segments[i + 1]["start_ms"]
                ),
                default=0,
            ),
        }
        if format != "json":
            from app.tiktok_provider import serialize_transcript

            result["format"] = format
            result["content"] = serialize_transcript(segments, format)
        return result
