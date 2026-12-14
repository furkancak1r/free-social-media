"""Contract tests for the fixture skeleton (networkless).

Covers the 6 upstream-compatible GET routes:
  /free/tiktok/search /free/tiktok/profile /free/tiktok/videos
  /free/tiktok/video /free/tiktok/comments /free/tiktok/transcript
"""
from fastapi.testclient import TestClient

from app.fixture import FixtureProvider
from app.main import create_app

client = TestClient(create_app(FixtureProvider()))

VIDEO_KEYS = {
    "id", "url", "author", "caption", "hashtags", "likes",
    "comments", "shares", "views", "duration_ms", "created_at", "music",
}
KNOWN_URL = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"


def test_provider_protocol_conformance():
    prov = FixtureProvider()
    assert isinstance(prov, FixtureProvider)
    assert hasattr(prov, "name")
    for method in ("search", "profile", "videos", "video", "comments", "transcript"):
        assert callable(getattr(prov, method))


def test_short_link_is_honest_400_on_fixture():
    # Fixture is networkless: vt/vm share links cannot be resolved there,
    # so the shaped 400 stays (the real provider resolves them instead).
    for path in ("/free/tiktok/video", "/free/tiktok/comments", "/free/tiktok/transcript"):
        r = client.get(path, params={"url": "https://vt.tiktok.com/abc123/"})
        assert r.status_code == 400, path
        assert r.json()["code"] == 400 and r.json()["error"] == "bad_request"


def test_transcript_window_get_and_post():
    r = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "from_ms": 2600, "to_ms": 5000},
    )
    assert r.status_code == 200
    segs = r.json()["segments"]
    assert len(segs) == 1 and segs[0]["start_ms"] == 2600
    posted = client.post(
        "/free/tiktok/transcript",
        json={"id": "7707108966790221087", "from_ms": 5200, "format": "text"},
    )
    assert posted.status_code == 200
    body = posted.json()
    assert [s["start_ms"] for s in body["segments"]] == [5200]
    assert body["content"] == body["segments"][0]["text"]
    bad = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "from_ms": 9000, "to_ms": 100},
    )
    assert bad.status_code == 400 and bad.json()["error"] == "bad_request"


def test_openapi_schema_carries_field_examples():
    spec = client.get("/openapi.json").json()
    assert spec["servers"] == [{"url": "http://127.0.0.1:8000", "description": "Local server (default)"}]
    schemas = spec["components"]["schemas"]
    assert schemas["SearchRequest"]["properties"]["q"]["examples"] == ["claude code"]
    assert schemas["Video"]["properties"]["id"]["examples"] == ["7707108966790221087"]
    assert "https://www.tiktok.com/@techbyrena/video/7707108966790221087" in (
        schemas["Video"]["properties"]["url"]["examples"]
    )
    assert schemas["Segment"]["properties"]["text"]["examples"] == ["Hello from captions"]
    assert schemas["TranscriptRequest"]["properties"]["id"]["examples"] == ["7707108966790221087"]
    assert schemas["ProfileRequest"]["properties"]["username"]["examples"] == ["duolingo"]


def test_search_offset_paginates_fixture():
    full = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 3},
    ).json()
    page2 = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 1, "offset": 1},
    ).json()
    assert page2["count"] == 1
    assert page2["items"][0]["id"] == full["items"][1]["id"]
    assert page2["items"][0]["id"] != full["items"][0]["id"]
    far = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "limit": 5, "offset": 999},
    )
    assert far.status_code == 200 and far.json()["count"] == 0
    bad = client.get("/free/tiktok/search", params={"q": "x", "offset": -1})
    assert bad.status_code == 400


def test_transcript_max_chars_get_and_post():
    full = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087"}).json()
    budget = len(full["segments"][0]["text"]) + 5
    r = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "max_chars": budget},
    )
    assert r.status_code == 200
    segs = r.json()["segments"]
    assert sum(len(s["text"]) for s in segs) == budget
    assert segs[0]["text"] == full["segments"][0]["text"]
    assert segs[1]["text"] == full["segments"][1]["text"][:5]
    posted = client.post(
        "/free/tiktok/transcript",
        json={"id": "7707108966790221087", "max_chars": budget},
    )
    assert posted.status_code == 200
    assert sum(len(s["text"]) for s in posted.json()["segments"]) == budget
    bad = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087", "max_chars": -1})
    assert bad.status_code == 400 and bad.json()["error"] == "bad_request"


def test_transcript_merge_gap_ms_get_and_post():
    # Fixture segments are 2400ms long with 200ms gaps between them.
    full = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087"}).json()
    assert len(full["segments"]) == 3
    unmerged = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "merge_gap_ms": 199},
    ).json()
    assert len(unmerged["segments"]) == 3
    merged = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "merge_gap_ms": 200},
    )
    assert merged.status_code == 200
    segs = merged.json()["segments"]
    assert len(segs) == 1
    assert segs[0]["start_ms"] == 0 and segs[0]["end_ms"] == 7600
    assert segs[0]["text"] == full["text"]
    # Merge applies after window slicing: only the last two segments remain.
    windowed = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "from_ms": 2600, "merge_gap_ms": 200},
    ).json()
    assert len(windowed["segments"]) == 1
    assert windowed["segment_count"] == 1
    assert windowed["segments"][0]["start_ms"] == 2600
    # max_chars still caps the merged output.
    capped = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "merge_gap_ms": 200, "max_chars": 10},
    ).json()
    assert len(capped["segments"]) == 1
    assert len(capped["segments"][0]["text"]) == 10
    # SRT serialization runs over the merged segment set.
    srt = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "merge_gap_ms": 200, "format": "srt"},
    ).json()
    assert srt["content"].count("-->") == 1
    posted = client.post(
        "/free/tiktok/transcript",
        json={"id": "7707108966790221087", "merge_gap_ms": 200},
    )
    assert posted.status_code == 200
    assert len(posted.json()["segments"]) == 1
    bad = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087", "merge_gap_ms": -1})
    assert bad.status_code == 400 and bad.json()["error"] == "bad_request"


def test_transcript_min_segment_chars_get_and_post():
    full = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087"}).json()
    lengths = [len(s["text"].strip()) for s in full["segments"]]
    threshold = min(lengths) + 1  # drops only the shortest fixture segment
    filtered = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "min_segment_chars": threshold},
    )
    assert filtered.status_code == 200
    segs = filtered.json()["segments"]
    assert len(segs) == len(full["segments"]) - 1
    assert all(len(s["text"].strip()) >= threshold for s in segs)
    # Serialization runs over the filtered set too.
    srt = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "min_segment_chars": threshold, "format": "srt"},
    ).json()
    assert srt["content"].count("-->") == len(segs)
    # Threshold above every segment: honest empty result.
    none = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "min_segment_chars": max(lengths) + 1},
    ).json()
    assert none["segments"] == [] and none["text"] == ""
    posted = client.post(
        "/free/tiktok/transcript",
        json={"id": "7707108966790221087", "min_segment_chars": threshold},
    )
    assert posted.status_code == 200
    assert len(posted.json()["segments"]) == len(segs)
    bad = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087", "min_segment_chars": -1})
    assert bad.status_code == 400 and bad.json()["error"] == "bad_request"


def test_transcript_dedupe_segments_get_and_post():
    # Fixture segment texts are all distinct: dedupe is a no-op there,
    # but the flag is accepted on GET/POST and serialization follows.
    full = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087"}).json()
    assert full["segment_count"] == len(full["segments"]) == 3
    # Fixture segments are each 2400ms long.
    assert full["avg_segment_ms"] == 2400
    assert full["median_segment_ms"] == 2400
    assert full["max_segment_ms"] == 2400
    # All fixture segments are 2400ms long, so the duration range is 0.
    assert full["segment_duration_range_ms"] == 0
    # 26 words over 3 x 2400ms of speech (gaps excluded).
    assert full["avg_words_per_second"] == round(len(full["text"].split()) / 7.2, 4) == 3.6111
    # Fixture segments are separated by 200ms gaps.
    assert full["avg_gap_ms"] == 200
    assert full["gap_range_ms"] == 0
    # Fixture segments never overlap (200ms gaps).
    assert full["total_overlap_ms"] == 0
    assert full["avg_overlap_ms"] == 0
    assert full["min_overlap_ms"] == 0
    from app.provider import transcript_avg_words_per_second

    assert transcript_avg_words_per_second([]) == 0.0
    assert transcript_avg_words_per_second(
        [{"start_ms": 100, "end_ms": 100, "text": "hi there"}]
    ) == 0.0  # zero total duration
    from app.provider import transcript_median_segment_ms

    assert transcript_median_segment_ms([]) == 0
    assert transcript_median_segment_ms(
        [{"start_ms": 0, "end_ms": 300}, {"start_ms": 400, "end_ms": 500}]
    ) == 100  # even count: lower middle duration wins
    deduped = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "dedupe_segments": "true"},
    )
    assert deduped.status_code == 200
    assert deduped.json()["segments"] == full["segments"]
    assert deduped.json()["text"] == full["text"]
    srt = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "dedupe_segments": "true", "format": "srt"},
    ).json()
    assert srt["content"].count("-->") == len(full["segments"])
    posted = client.post(
        "/free/tiktok/transcript",
        json={"id": "7707108966790221087", "dedupe_segments": True},
    )
    assert posted.status_code == 200
    assert posted.json()["segments"] == full["segments"]


def test_transcript_accept_language_fallback():
    # No language param: first Accept-Language tag wins.
    r = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087"},
        headers={"Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8"},
    )
    assert r.status_code == 200 and r.json()["language"] == "tr-tr"
    # Cached (private, max-age=86400) per-language variants must not be
    # replayed across different Accept-Language values.
    # (CORS middleware appends its own Origin entry to Vary.)
    assert "accept-language" in r.headers.get("vary", "").lower()
    # Explicit param always wins over the header.
    explicit = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "language": "es"},
        headers={"Accept-Language": "tr"},
    )
    assert explicit.json()["language"] == "es"
    # Garbage header falls back to en instead of failing.
    garbage = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087"},
        headers={"Accept-Language": "!!!"},
    )
    assert garbage.status_code == 200 and garbage.json()["language"] == "en"
    # POST without a body language also honors the header.
    posted = client.post(
        "/free/tiktok/transcript",
        json={"id": "7707108966790221087"},
        headers={"Accept-Language": "de"},
    )
    assert posted.json()["language"] == "de"


def test_fields_projection_get_only():
    # Item-level fields filter each items[] entry; top level keeps only items.
    r = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "limit": 2, "fields": "id,url"},
    )
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"items"}
    assert all(set(item) == {"id", "url"} for item in body["items"])
    # Top-level fields keep whole values (nested author untouched).
    p = client.get(
        "/free/tiktok/profile",
        params={"username": "duolingo", "fields": "username,likes"},
    ).json()
    assert set(p) == {"username", "likes"}
    v = client.get(
        "/free/tiktok/video",
        params={"id": "7707108966790221087", "fields": "id,author"},
    ).json()
    assert set(v) == {"id", "author"} and set(v["author"]) == {"username", "nickname"}
    # Unknown/empty field lists are shaped 400s.
    for bad in ("bogusfield", ""):
        r = client.get("/free/tiktok/profile", params={"username": "duolingo", "fields": bad})
        assert r.status_code == 400 and r.json()["error"] == "bad_request"
    # Empty page: schema-valid fields still project instead of 400ing.
    empty = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "limit": 5, "offset": 999, "fields": "id,url"},
    )
    assert empty.status_code == 200 and empty.json() == {"items": []}
    # Projection preserves pagination Link / transcript Vary headers.
    linked = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 2, "fields": "id"},
    )
    assert linked.json()["items"][0].keys() == {"id"}
    assert linked.headers.get("link", "").endswith('; rel="next"')
    t = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "fields": "segments,text"},
        headers={"Accept-Language": "tr"},
    )
    assert set(t.json()) == {"segments", "text"}
    assert all(set(s) == {"text"} for s in t.json()["segments"])
    assert "accept-language" in t.headers.get("vary", "").lower()
    # POST ignores fields entirely (schema has no such field): full body.
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "claude code", "publish_window": "all", "limit": 1, "fields": "id"},
    )
    assert posted.status_code == 200
    assert "caption" in posted.json()["items"][0]


def test_search_min_likes_filter():
    full = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 3},
    ).json()
    threshold = max(v["likes"] for v in full["items"])
    filtered = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "relevance",
                "limit": 3, "min_likes": threshold},
    )
    assert filtered.status_code == 200
    body = filtered.json()
    assert body["count"] >= 1
    assert all(v["likes"] >= threshold for v in body["items"])
    assert body["count"] <= full["count"]
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "claude code", "publish_window": "all", "limit": 3, "min_likes": threshold},
    ).json()
    assert all(v["likes"] >= threshold for v in posted["items"])
    bad = client.get("/free/tiktok/search", params={"q": "x", "min_likes": -5})
    assert bad.status_code == 400


def test_search_exclude_authors_filter():
    full = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 20},
    ).json()
    target = full["items"][0]["author"]["username"]
    # '@' prefix and upper case normalize away; unknown names are harmless.
    filtered = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "relevance",
                "limit": 20, "exclude_authors": f"@{target.upper()},nonexistentuser"},
    )
    assert filtered.status_code == 200
    usernames = [v["author"]["username"].lower() for v in filtered.json()["items"]]
    assert target.lower() not in usernames
    assert filtered.json()["count"] <= full["count"]
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "claude code", "publish_window": "all", "limit": 20,
              "exclude_authors": target},
    ).json()
    assert all(v["author"]["username"].lower() != target.lower() for v in posted["items"])
    bad = client.get(
        "/free/tiktok/search", params={"q": "x", "exclude_authors": "bad name!"}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_search_hashtag_filter():
    # Generated fixture captions embed the query, so "#Python tips" items
    # carry hashtags == ["python"].
    matched = client.get(
        "/free/tiktok/search",
        params={"q": "#Python tips", "publish_window": "all", "hashtag": "#PYTHON"},
    )
    assert matched.status_code == 200
    body = matched.json()
    assert body["count"] >= 1
    assert all(v["hashtags"] == ["python"] for v in body["items"])
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "#Python tips", "publish_window": "all", "hashtag": "python"},
    ).json()
    assert posted["count"] == body["count"]
    # No matches: honest empty page, never fabricated results.
    none = client.get(
        "/free/tiktok/search",
        params={"q": "#Python tips", "publish_window": "all", "hashtag": "java"},
    )
    assert none.status_code == 200
    assert none.json()["count"] == 0 and none.json()["items"] == []
    for bad_tag in ("123", "#", "a b"):
        bad = client.get(
            "/free/tiktok/search", params={"q": "x", "hashtag": bad_tag}
        )
        assert bad.status_code == 400 and bad.json()["code"] == 400, bad_tag


def test_search_dedupe_authors():
    # Generated fixture search draws authors from a small pool, so the
    # unfiltered page repeats authors; dedupe keeps the first per author.
    params = {"q": "dedupe probe", "publish_window": "all", "limit": 20}
    full = client.get("/free/tiktok/search", params=params).json()
    full_authors = [v["author"]["username"] for v in full["items"]]
    assert len(full_authors) > len(set(full_authors))  # repeats exist to dedupe
    deduped = client.get(
        "/free/tiktok/search", params={**params, "dedupe_authors": "true"}
    )
    assert deduped.status_code == 200
    authors = [v["author"]["username"] for v in deduped.json()["items"]]
    assert len(authors) == len(set(authors))
    assert deduped.json()["count"] == len(set(full_authors))
    # First occurrence wins: kept ids are the first-seen id per author.
    first_ids = {}
    for v in full["items"]:
        first_ids.setdefault(v["author"]["username"], v["id"])
    assert {v["author"]["username"]: v["id"] for v in deduped.json()["items"]} == first_ids
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "dedupe probe", "publish_window": "all", "limit": 20,
              "dedupe_authors": True},
    ).json()
    assert posted["count"] == deduped.json()["count"]
    # Default off: repeats remain.
    plain = client.get("/free/tiktok/search", params=params).json()
    assert plain["count"] == full["count"]


def test_search_created_after_before_range():
    from datetime import datetime, timedelta

    base = {"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 20}
    full = client.get("/free/tiktok/search", params=base).json()
    stamps = sorted(v["created_at"] for v in full["items"])
    first_day = stamps[0][:10]
    last_day = stamps[-1][:10]
    # Date-only after = start of that day (inclusive): drops earlier items.
    after = client.get(
        "/free/tiktok/search", params={**base, "created_after": last_day}
    )
    assert after.status_code == 200
    assert after.json()["count"] >= 1
    assert all(v["created_at"] >= f"{last_day}T00:00:00" for v in after.json()["items"])
    assert after.json()["count"] <= full["count"]
    # Date-only before covers the whole named day (exclusive next midnight).
    before = client.get(
        "/free/tiktok/search", params={**base, "created_before": first_day}
    ).json()
    assert before["count"] >= 1
    hi = (datetime.fromisoformat(first_day) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    assert all(v["created_at"] < hi for v in before["items"])
    # Single-day window via both bounds.
    windowed = client.get(
        "/free/tiktok/search",
        params={**base, "created_after": first_day, "created_before": first_day},
    ).json()
    assert windowed["count"] >= 1
    assert all(v["created_at"].startswith(first_day) for v in windowed["items"])
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "claude code", "publish_window": "all", "limit": 20,
              "created_after": last_day},
    ).json()
    assert posted["count"] == after.json()["count"]
    # Inverted range and invalid dates are shaped 400s.
    inverted = client.get(
        "/free/tiktok/search",
        params={**base, "created_after": last_day, "created_before": first_day},
    )
    assert inverted.status_code == 400 and inverted.json()["code"] == 400
    bad = client.get(
        "/free/tiktok/search", params={**base, "created_after": "2026-13-40"}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_search_min_duration_ms_filter():
    base = {"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 20}
    full = client.get("/free/tiktok/search", params=base).json()
    durations = [v["duration_ms"] for v in full["items"]]
    threshold = max(durations)
    filtered = client.get(
        "/free/tiktok/search", params={**base, "min_duration_ms": threshold}
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] >= 1
    assert all(v["duration_ms"] >= threshold for v in filtered.json()["items"])
    assert filtered.json()["count"] <= full["count"]
    none = client.get(
        "/free/tiktok/search", params={**base, "min_duration_ms": threshold + 1}
    ).json()
    assert none["count"] == 0 and none["items"] == []  # honest empty page
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "claude code", "publish_window": "all", "limit": 20,
              "min_duration_ms": threshold},
    ).json()
    assert posted["count"] == filtered.json()["count"]
    bad = client.get(
        "/free/tiktok/search", params={**base, "min_duration_ms": -1}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_search_max_likes_filter():
    base = {"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 20}
    full = client.get("/free/tiktok/search", params=base).json()
    ceiling = min(v["likes"] for v in full["items"])
    filtered = client.get(
        "/free/tiktok/search", params={**base, "max_likes": ceiling}
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] >= 1
    assert all(v["likes"] <= ceiling for v in filtered.json()["items"])
    assert filtered.json()["count"] <= full["count"]
    none = client.get(
        "/free/tiktok/search",
        params={**base, "min_likes": ceiling + 1, "max_likes": ceiling},
    )
    assert none.status_code == 400 and none.json()["code"] == 400  # inverted range
    below = client.get(
        "/free/tiktok/search", params={**base, "max_likes": ceiling - 1}
    ).json()
    assert below["count"] == 0 and below["items"] == []  # honest empty page
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "claude code", "publish_window": "all", "limit": 20,
              "max_likes": ceiling},
    ).json()
    assert posted["count"] == filtered.json()["count"]
    bad = client.get("/free/tiktok/search", params={**base, "max_likes": -1})
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_search_max_shares_filter():
    base = {"q": "claude code", "publish_window": "all", "sort": "relevance", "limit": 20}
    full = client.get("/free/tiktok/search", params=base).json()
    ceiling = min(v["shares"] for v in full["items"])
    filtered = client.get(
        "/free/tiktok/search", params={**base, "max_shares": ceiling}
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] >= 1
    assert all(v["shares"] <= ceiling for v in filtered.json()["items"])
    assert filtered.json()["count"] <= full["count"]
    below = client.get(
        "/free/tiktok/search", params={**base, "max_shares": ceiling - 1}
    ).json()
    assert below["count"] == 0 and below["items"] == []  # honest empty page
    posted = client.post(
        "/free/tiktok/search",
        json={"q": "claude code", "publish_window": "all", "limit": 20,
              "max_shares": ceiling},
    ).json()
    assert posted["count"] == filtered.json()["count"]
    bad = client.get("/free/tiktok/search", params={**base, "max_shares": -1})
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_fixture_seed_changes_dataset_deterministically(monkeypatch):
    from app.fixture import FixtureProvider

    kwargs = dict(publish_window="all", sort="most_liked", limit=3)
    monkeypatch.delenv("FREE_SOCIAL_FIXTURE_SEED", raising=False)
    default = FixtureProvider().search("seeded demo", **kwargs)
    monkeypatch.setenv("FREE_SOCIAL_FIXTURE_SEED", "demo42")
    seeded_a = FixtureProvider().search("seeded demo", **kwargs)
    seeded_b = FixtureProvider().search("seeded demo", **kwargs)
    assert seeded_a == seeded_b  # deterministic per seed
    default_ids = {v["id"] for v in default["items"]}
    seeded_ids = {v["id"] for v in seeded_a["items"]}
    assert seeded_ids != default_ids  # different generated dataset
    assert seeded_a["count"] == default["count"]  # same shape/size contract


def test_transcript_whisper_model_param_validated():
    ok = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "whisper_model": "tiny"},
    )
    assert ok.status_code == 200  # fixture validates shape, ignores value
    bad = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "whisper_model": "bad model!"},
    )
    assert bad.status_code == 400
    posted = client.post(
        "/free/tiktok/transcript",
        json={"id": "7707108966790221087", "whisper_model": "mlx-community/whisper-small-mlx"},
    )
    assert posted.status_code == 200


def test_search_sort_oldest_ascending():
    r = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "oldest", "limit": 3},
    )
    assert r.status_code == 200
    stamps = [v["created_at"] for v in r.json()["items"]]
    assert stamps == sorted(stamps)
    # Newest on the same settled set is descending by the same key.
    n = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all", "sort": "newest", "limit": 3},
    ).json()
    nstamps = [v["created_at"] for v in n["items"]]
    assert nstamps == sorted(nstamps, reverse=True)


def test_transcript_translate_param_validated():
    ok = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "translate": "en"},
    )
    assert ok.status_code == 200  # fixture validates shape; no Whisper path
    bad = client.get(
        "/free/tiktok/transcript",
        params={"id": "7707108966790221087", "translate": "fr"},
    )
    assert bad.status_code == 400


def test_health_and_catalog():
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok" and health.json()["provider"] == "fixture"
    assert health.json()["session"] == {
        "valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
        "has_browser": False, "started": False,
    }
    # Additive cache summary mirrors /health/cache (same helper).
    assert health.json()["cache"] == client.get("/health/cache").json()
    assert set(health.json()["cache"]) == {
        "hits", "misses", "corrupts", "entries", "bytes", "oldest_entry_age_seconds", "expired_entries", "hit_rate",
    }
    uptime = health.json()["uptime_seconds"]
    assert isinstance(uptime, int) and uptime >= 0
    again = client.get("/health").json()["uptime_seconds"]
    assert again >= uptime  # monotonic within one app/process lifetime
    # started_at is the same instant as the uptime origin (UTC ISO-8601).
    import time
    from datetime import datetime

    started = datetime.fromisoformat(health.json()["started_at"])
    assert started.tzinfo is not None
    assert abs((time.time() - started.timestamp()) - uptime) <= 1
    paths = client.get("/endpoints").json()["endpoints"]
    for route in (
        "/free/tiktok/search",
        "/free/tiktok/profile",
        "/free/tiktok/videos",
        "/free/tiktok/video",
        "/free/tiktok/comments",
        "/free/tiktok/transcript",
    ):
        assert route in paths


def test_search_claude_code_fixture():
    r = client.get("/free/tiktok/search", params={"q": "claude code"})
    assert r.status_code == 200
    body = r.json()
    assert body["provider"] == "fixture"
    assert body["count"] == len(body["items"]) == 5
    first = body["items"][0]
    assert set(first) == VIDEO_KEYS
    assert first["id"] == "7707108966790221087"
    assert first["author"]["username"] == "techbyrena"
    assert first["likes"] == 101067


def test_search_limit_and_window_and_sort_validation():
    assert client.get("/free/tiktok/search", params={"q": "x", "limit": 21}).status_code == 400
    assert client.get("/free/tiktok/search", params={"q": "x", "limit": 0}).status_code == 400
    assert client.get("/free/tiktok/search", params={"q": "x", "sort": "bogus"}).status_code == 400
    assert client.get("/free/tiktok/search", params={"q": "x", "publish_window": "3d"}).status_code == 400
    assert client.get("/free/tiktok/search").status_code == 400
    body = client.get("/free/tiktok/search", params={"q": "x", "limit": 20}).json()
    err = client.get("/free/tiktok/search", params={"limit": 21}).json()
    assert err["code"] == 400 and "message" in err
    assert body["count"] <= 20


def test_search_window_filters_old_items():
    old = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "all"},
    ).json()
    week = client.get(
        "/free/tiktok/search",
        params={"q": "claude code", "publish_window": "30d"},
    ).json()
    assert old["count"] == 5
    assert week["count"] == 5  # all canned items are within 30d of fixture NOW


def test_profile():
    r = client.get("/free/tiktok/profile", params={"username": "@duolingo"})
    assert r.status_code == 200
    body = r.json()
    assert body["username"] == "duolingo"
    assert body["display_name"] == "Duolingo"
    assert {"bio", "avatar_url", "followers", "following", "likes", "video_count", "verified"} <= set(body)
    assert body["avatar_url"] == "https://static.fixture.invalid/avatars/duolingo.png"
    assert client.get("/free/tiktok/profile").status_code == 400


def test_videos_default_10_and_max_10():
    r = client.get("/free/tiktok/videos", params={"username": "duolingo"})
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 10
    assert body["items"][0]["author"]["username"] == "duolingo"
    assert set(body["items"][0]) == VIDEO_KEYS
    assert client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 11}).status_code == 400
    assert client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 3}).json()["count"] == 3


def test_video_by_url_and_id():
    by_url = client.get("/free/tiktok/video", params={"url": KNOWN_URL}).json()
    assert set(by_url) == VIDEO_KEYS | {"provider"}
    assert by_url["id"] == "7707108966790221087"
    assert by_url["url"] == KNOWN_URL
    by_id = client.get("/free/tiktok/video", params={"id": "7707108966790221087"}).json()
    assert by_id["id"] == by_url["id"]
    assert client.get("/free/tiktok/video").status_code == 400
    assert client.get("/free/tiktok/video", params={"url": "https://example.com/nope"}).status_code == 400
    assert client.get("/free/tiktok/video", params={"id": "abc"}).status_code == 400


def test_comments_known_video():
    r = client.get("/free/tiktok/comments", params={"url": KNOWN_URL, "limit": 4})
    assert r.status_code == 200
    body = r.json()
    assert body["video_id"] == "7707108966790221087"
    assert body["total_comments"] == 717
    assert body["items"][0]["text"].startswith("eight terminals")
    assert body["items"][0]["likes"] == 22643
    assert {"id", "author", "text", "likes", "replies", "created_at"} <= set(body["items"][0])


def test_transcript_segments():
    r = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087"})
    assert r.status_code == 200
    body = r.json()
    assert body["video_id"] == "7707108966790221087"
    assert body["segments"]
    assert all(set(s) == {"start_ms", "end_ms", "text"} for s in body["segments"])
    assert body["text"] == " ".join(s["text"] for s in body["segments"])
    es = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087", "language": "es"}).json()
    assert es["language"] == "es"
    srt = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087", "format": "srt"}).json()
    assert srt["format"] == "srt" and "-->" in srt["content"] and srt["segments"]
    assert client.get("/free/tiktok/transcript", params={"id": "7707108966790221087", "language": "!!"}).status_code == 400


def test_unknown_provider_returns_503_shape(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider")
    # create_app() itself must not raise; the 503 surfaces per request.
    bogus_client = TestClient(create_app(), raise_server_exceptions=False)
    r = bogus_client.get("/free/tiktok/profile", params={"username": "duolingo"})
    assert r.status_code == 503
    body = r.json()
    assert body["code"] == 503
    assert body["error"] == "provider_unavailable"
    assert bogus_client.get("/health").status_code == 503


def test_unknown_route_and_method_use_upstream_shape():
    r = client.get("/definitely-not-a-route")
    assert r.status_code == 404
    body = r.json()
    assert body["code"] == 404 and body["error"] == "not_found" and body["message"]
    assert "detail" not in body
    r405 = client.delete("/free/tiktok/search")
    assert r405.status_code == 405
    body405 = r405.json()
    assert body405["code"] == 405 and body405["error"] == "method_not_allowed"
    assert "detail" not in body405


def test_videos_cursor_roundtrip():
    page1 = client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 10}).json()
    assert page1["next_cursor"] == "10"
    page2 = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 10, "cursor": page1["next_cursor"]},
    ).json()
    ids1 = {v["id"] for v in page1["items"]}
    ids2 = {v["id"] for v in page2["items"]}
    assert page2["count"] == 10 and not (ids1 & ids2)
    page3 = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 10, "cursor": page2["next_cursor"]},
    ).json()
    assert page3["count"] == 5 and page3["next_cursor"] is None
    assert client.get("/free/tiktok/videos", params={"username": "duolingo", "cursor": "bogus"}).status_code == 400


def test_comments_cursor_roundtrip():
    vid = "7707108966790221087"
    page1 = client.get("/free/tiktok/comments", params={"id": vid, "limit": 2}).json()
    assert page1["items"][0]["text"].startswith("eight terminals")
    assert page1["next_cursor"] == "2"
    page2 = client.get("/free/tiktok/comments", params={"id": vid, "limit": 2, "cursor": "2"}).json()
    assert page2["items"][0]["text"].startswith("Can someone")
    assert not ({c["id"] for c in page1["items"]} & {c["id"] for c in page2["items"]})
    assert page1["total_comments"] == page2["total_comments"] == 717


def test_post_aliases_match_get_responses():
    get_search = client.get("/free/tiktok/search", params={"q": "claude code", "limit": 2}).json()
    post_search = client.post("/free/tiktok/search", json={"q": "claude code", "limit": 2}).json()
    assert post_search == get_search

    get_profile = client.get("/free/tiktok/profile", params={"username": "duolingo"}).json()
    post_profile = client.post("/free/tiktok/profile", json={"username": "@duolingo"}).json()
    assert post_profile == get_profile

    page1 = client.post("/free/tiktok/videos", json={"username": "duolingo", "limit": 2}).json()
    assert page1["next_cursor"] == "2"
    page2 = client.post(
        "/free/tiktok/videos",
        json={"username": "duolingo", "limit": 2, "cursor": page1["next_cursor"]},
    ).json()
    assert page2["items"][0]["id"] not in {v["id"] for v in page1["items"]}

    video = client.post("/free/tiktok/video", json={"id": "7707108966790221087"}).json()
    assert video["id"] == "7707108966790221087"
    comments = client.post("/free/tiktok/comments", json={"id": "7707108966790221087", "limit": 2}).json()
    assert comments["items"][0]["text"].startswith("eight terminals")
    transcript = client.post(
        "/free/tiktok/transcript", json={"id": "7707108966790221087", "language": "es"}
    ).json()
    assert transcript["language"] == "es" and transcript["segments"]


def test_post_aliases_validation_and_empty_body():
    # Empty/missing body behaves like missing query params: shaped 400, not 422.
    r = client.post("/free/tiktok/search", json={})
    assert r.status_code == 400 and r.json()["error"] == "bad_request"
    assert client.post("/free/tiktok/search").status_code == 400
    assert client.post("/free/tiktok/search", json={"q": "x", "limit": 21}).status_code == 400
    assert client.post("/free/tiktok/search", json={"q": "x", "limit": "many"}).status_code == 400
    assert client.post("/free/tiktok/videos", json={"username": "duolingo", "limit": 11}).status_code == 400
    assert client.post("/free/tiktok/profile", json={}).status_code == 400


def test_post_explicit_nulls_use_documented_defaults():
    # Explicit null/"" for defaulted fields falls back to the documented
    # defaults (publish_window 30d, sort most_liked, region US, language en)
    # instead of failing validation.
    r = client.post("/free/tiktok/search", json={
        "q": "claude code", "publish_window": None, "sort": "", "region": None, "limit": None,
    })
    assert r.status_code == 200
    assert r.json()["publish_window"] == "30d"
    assert r.json()["sort"] == "most_liked"
    assert r.json()["region"] == "US"
    t = client.post("/free/tiktok/transcript", json={"id": "7707108966790221087", "language": None})
    assert t.status_code == 200 and t.json()["language"] == "en"
    t2 = client.post("/free/tiktok/transcript", json={"id": "7707108966790221087", "language": ""})
    assert t2.status_code == 200 and t2.json()["language"] == "en"


def test_post_aliases_reject_loose_types():
    # Floats are never truncated and Infinity never overflows into a 500.
    assert client.post("/free/tiktok/search", json={"q": "x", "limit": 2.9}).status_code == 400
    r_inf = client.post(
        "/free/tiktok/search",
        content=b'{"q": "x", "limit": Infinity}',
        headers={"Content-Type": "application/json"},
    )
    assert r_inf.status_code == 400
    assert client.post("/free/tiktok/search", json={"q": "x", "limit": 2.0}).status_code == 200
    # String booleans parse like GET (bool("false") must not enable no_cache).
    assert client.post("/free/tiktok/profile", json={"username": "duolingo", "no_cache": "false"}).status_code == 200
    assert client.post("/free/tiktok/profile", json={"username": "duolingo", "no_cache": "banana"}).status_code == 400
    # Lists/dicts for string fields are shaped 400s, never stringified onward.
    assert client.post("/free/tiktok/profile", json={"username": ["duolingo"]}).status_code == 400
    assert client.post("/free/tiktok/search", json={"q": {"nested": 1}}).status_code == 400


def test_openapi_schemas_document_response_models():
    spec = client.get("/openapi.json").json()
    schemas = spec["components"]["schemas"]
    for name in ("Video", "SearchResponse", "ProfileResponse", "VideosResponse",
                 "VideoResponse", "Comment", "CommentsResponse", "Segment", "TranscriptResponse"):
        assert name in schemas, name
    assert "avatar_url" in schemas["ProfileResponse"]["properties"]
    assert "music" in schemas["Video"]["properties"]
    assert "next_cursor" in schemas["VideosResponse"]["properties"]
    # Every TikTok route references its typed response on GET.
    for route in ("/free/tiktok/search", "/free/tiktok/profile", "/free/tiktok/videos",
                  "/free/tiktok/video", "/free/tiktok/comments", "/free/tiktok/transcript"):
        ref = spec["paths"][route]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert ref["$ref"].startswith("#/components/schemas/")
    # Default transcript output stays byte-compatible: no format/content keys.
    body = client.get("/free/tiktok/transcript", params={"id": "7707108966790221087"}).json()
    assert "format" not in body and "content" not in body
    # POST routes document typed request bodies.
    for route, model in (
        ("/free/tiktok/search", "SearchRequest"),
        ("/free/tiktok/profile", "ProfileRequest"),
        ("/free/tiktok/videos", "VideosRequest"),
        ("/free/tiktok/video", "VideoRequest"),
        ("/free/tiktok/comments", "CommentsRequest"),
        ("/free/tiktok/transcript", "TranscriptRequest"),
    ):
        assert model in schemas, model
        schema = spec["paths"][route]["post"]["requestBody"]["content"]["application/json"]["schema"]
        refs = [schema.get("$ref")] + [s.get("$ref") for s in schema.get("anyOf", [])]
        assert f"#/components/schemas/{model}" in refs  # optional body -> anyOf wrapper


def test_comments_reply_to_roundtrip():
    vid = "7707108966790221087"
    parent = f"{vid}-c1"
    page1 = client.get("/free/tiktok/comments", params={"id": vid, "reply_to": parent, "limit": 2}).json()
    assert page1["reply_to"] == parent
    assert page1["items"][0]["id"] == f"{parent}-r1"
    assert page1["next_cursor"] == "2"
    page2 = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "reply_to": parent, "limit": 2, "cursor": page1["next_cursor"]},
    ).json()
    assert page2["items"][0]["id"] == f"{parent}-r3"
    assert not ({c["id"] for c in page1["items"]} & {c["id"] for c in page2["items"]})
    # Top-level responses carry no reply_to key (exclude_none keeps shape).
    top = client.get("/free/tiktok/comments", params={"id": vid, "limit": 1}).json()
    assert "reply_to" not in top
    # Empty reply_to is a shaped 400 everywhere, never a silent top-level list.
    assert client.get("/free/tiktok/comments", params={"id": vid, "reply_to": ""}).status_code == 400


def test_comments_sort_top_and_newest():
    top = client.get(
        "/free/tiktok/comments",
        params={"id": "7707108966790221087", "limit": 5, "sort": "top"},
    ).json()
    likes = [c["likes"] for c in top["items"]]
    assert likes == sorted(likes, reverse=True)
    newest = client.get(
        "/free/tiktok/comments",
        params={"id": "7707108966790221087", "limit": 5, "sort": "newest"},
    ).json()
    stamps = [c["created_at"] for c in newest["items"]]
    assert stamps == sorted(stamps, reverse=True)
    oldest = client.get(
        "/free/tiktok/comments",
        params={"id": "7707108966790221087", "limit": 5, "sort": "oldest"},
    ).json()
    oldest_stamps = [c["created_at"] for c in oldest["items"]]
    assert oldest_stamps == sorted(oldest_stamps)
    assert oldest_stamps[0] == stamps[-1]  # ascending mirror of newest on this page
    replied = client.get(
        "/free/tiktok/comments",
        params={"id": "7707108966790221087", "limit": 5, "sort": "most_replies"},
    ).json()
    reply_counts = [c["replies"] for c in replied["items"]]
    assert reply_counts == sorted(reply_counts, reverse=True)
    assert {c["id"] for c in replied["items"]} == {c["id"] for c in top["items"]}
    least_replied = client.get(
        "/free/tiktok/comments",
        params={"id": "7707108966790221087", "limit": 5, "sort": "least_replies"},
    ).json()
    least_counts = [c["replies"] for c in least_replied["items"]]
    assert least_counts == sorted(least_counts)
    assert {c["id"] for c in least_replied["items"]} == {c["id"] for c in top["items"]}
    assert least_counts[0] == reply_counts[-1]  # ascending mirror of most_replies on this page
    posted = client.post(
        "/free/tiktok/comments",
        json={"id": "7707108966790221087", "limit": 5, "sort": "top"},
    ).json()
    assert [c["likes"] for c in posted["items"]] == likes
    assert client.get(
        "/free/tiktok/comments",
        params={"id": "7707108966790221087", "sort": "hot"},
    ).status_code == 400


def test_comments_exclude_authors_filter():
    vid = "7707108966790221087"
    full = client.get(
        "/free/tiktok/comments", params={"id": vid, "limit": 5}
    ).json()
    target = full["items"][0]["author"]["username"]
    # '@' prefix and case normalize away, like search exclude_authors.
    filtered = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "limit": 5, "exclude_authors": f"@{target.upper()}"},
    )
    assert filtered.status_code == 200
    usernames = [c["author"]["username"].lower() for c in filtered.json()["items"]]
    assert target.lower() not in usernames
    assert filtered.json()["count"] <= full["count"]
    # Cursor comes from the raw page, unaffected by the filter.
    assert filtered.json()["next_cursor"] == full["next_cursor"]
    # Combined with sort=top the remaining items stay likes-descending.
    topped = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "limit": 5, "sort": "top", "exclude_authors": target},
    ).json()
    likes = [c["likes"] for c in topped["items"]]
    assert likes == sorted(likes, reverse=True)
    assert all(c["author"]["username"].lower() != target.lower() for c in topped["items"])
    posted = client.post(
        "/free/tiktok/comments",
        json={"id": vid, "limit": 5, "exclude_authors": target},
    ).json()
    assert all(c["author"]["username"].lower() != target.lower() for c in posted["items"])
    # Replies are filtered too.
    parent = f"{vid}-c1"
    replies = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "reply_to": parent, "limit": 2, "exclude_authors": "replier1"},
    ).json()
    assert replies["reply_to"] == parent
    assert [c["author"]["username"] for c in replies["items"]] == ["replier2"]
    assert replies["next_cursor"] == "2"  # raw envelope offset preserved
    bad = client.get(
        "/free/tiktok/comments", params={"id": vid, "exclude_authors": "bad name!"}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_comments_hashtag_filter():
    # Fixture comment texts carry no hashtags: honest empty page, but
    # next_cursor still comes from the raw page.
    vid = "7707108966790221087"
    full = client.get("/free/tiktok/comments", params={"id": vid, "limit": 5}).json()
    filtered = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "limit": 5, "hashtag": "#AI"},
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] == 0 and filtered.json()["items"] == []
    assert filtered.json()["next_cursor"] == full["next_cursor"]
    posted = client.post(
        "/free/tiktok/comments",
        json={"id": vid, "limit": 5, "hashtag": "ai"},
    ).json()
    assert posted["count"] == 0 and posted["next_cursor"] == full["next_cursor"]
    # Replies are filtered too (fixture reply texts carry no tags).
    parent = f"{vid}-c1"
    replies = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "reply_to": parent, "limit": 2, "hashtag": "ai"},
    ).json()
    assert replies["count"] == 0 and replies["next_cursor"] == "2"
    bad = client.get(
        "/free/tiktok/comments", params={"id": vid, "hashtag": "123"}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_comments_min_replies_filter():
    vid = "7707108966790221087"
    full = client.get("/free/tiktok/comments", params={"id": vid, "limit": 20}).json()
    counts = [c["replies"] for c in full["items"]]
    threshold = max(counts)  # only the most-discussed comment(s) survive
    filtered = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "limit": 20, "min_replies": threshold},
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] >= 1
    assert all(c["replies"] >= threshold for c in filtered.json()["items"])
    assert filtered.json()["count"] <= full["count"]
    # Cursor comes from the raw page, unaffected by the filter.
    assert filtered.json()["next_cursor"] == full["next_cursor"]
    posted = client.post(
        "/free/tiktok/comments",
        json={"id": vid, "limit": 20, "min_replies": threshold},
    ).json()
    assert posted["count"] == filtered.json()["count"]
    # Replies are filtered too; threshold above all replies -> honest empty.
    parent = f"{vid}-c1"
    replies = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "reply_to": parent, "limit": 2, "min_replies": 10**9},
    ).json()
    assert replies["count"] == 0 and replies["next_cursor"] == "2"
    bad = client.get(
        "/free/tiktok/comments", params={"id": vid, "min_replies": -1}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_comments_max_likes_filter():
    vid = "7707108966790221087"
    full = client.get("/free/tiktok/comments", params={"id": vid, "limit": 20}).json()
    ceiling = min(c["likes"] for c in full["items"])
    filtered = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "limit": 20, "max_likes": ceiling},
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] >= 1
    assert all(c["likes"] <= ceiling for c in filtered.json()["items"])
    assert filtered.json()["count"] <= full["count"]
    # Cursor comes from the raw page, unaffected by the filter.
    assert filtered.json()["next_cursor"] == full["next_cursor"]
    # Filter runs before sorting: top order on the filtered page only.
    topped = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "limit": 20, "max_likes": ceiling, "sort": "top"},
    ).json()
    topped_likes = [c["likes"] for c in topped["items"]]
    assert topped_likes == sorted(topped_likes, reverse=True)
    posted = client.post(
        "/free/tiktok/comments",
        json={"id": vid, "limit": 20, "max_likes": ceiling},
    ).json()
    assert posted["count"] == filtered.json()["count"]
    # Replies are filtered too; ceiling below all replies -> honest empty.
    parent = f"{vid}-c1"
    replies_full = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "reply_to": parent, "limit": 2},
    ).json()
    reply_ceiling = min(c["likes"] for c in replies_full["items"])
    replies = client.get(
        "/free/tiktok/comments",
        params={"id": vid, "reply_to": parent, "limit": 2, "max_likes": reply_ceiling - 1},
    ).json()
    assert replies["count"] == 0 and replies["next_cursor"] == replies_full["next_cursor"]
    bad = client.get(
        "/free/tiktok/comments", params={"id": vid, "max_likes": -1}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_videos_sort_top_and_newest():
    liked = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "most_liked"}
    ).json()
    likes = [v["likes"] for v in liked["items"]]
    assert likes == sorted(likes, reverse=True)
    least_liked = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "least_liked"}
    ).json()
    least_likes = [v["likes"] for v in least_liked["items"]]
    assert least_likes == sorted(least_likes)
    assert {v["id"] for v in least_liked["items"]} == {v["id"] for v in liked["items"]}
    assert least_likes[0] == likes[-1]  # ascending mirror of most_liked on this page
    newest = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "newest"}
    ).json()
    stamps = [v["created_at"] for v in newest["items"]]
    assert stamps == sorted(stamps, reverse=True)
    oldest = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "oldest"}
    ).json()
    oldest_stamps = [v["created_at"] for v in oldest["items"]]
    assert oldest_stamps == sorted(oldest_stamps)
    assert {v["id"] for v in oldest["items"]} == {v["id"] for v in liked["items"]}
    viewed = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "most_viewed"}
    ).json()
    views = [v["views"] for v in viewed["items"]]
    assert views == sorted(views, reverse=True)
    least = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "least_viewed"}
    ).json()
    least_views = [v["views"] for v in least["items"]]
    assert least_views == sorted(least_views)
    assert {v["id"] for v in least["items"]} == {v["id"] for v in liked["items"]}
    assert least_views[0] == views[-1]  # ascending mirror of most_viewed on this page
    commented = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "most_commented"}
    ).json()
    counts = [v["comments"] for v in commented["items"]]
    assert counts == sorted(counts, reverse=True)
    assert {v["id"] for v in commented["items"]} == {v["id"] for v in liked["items"]}
    least_commented = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "least_commented"}
    ).json()
    least_counts = [v["comments"] for v in least_commented["items"]]
    assert least_counts == sorted(least_counts)
    assert {v["id"] for v in least_commented["items"]} == {v["id"] for v in liked["items"]}
    assert least_counts[0] == counts[-1]  # ascending mirror of most_commented on this page
    shared = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "most_shared"}
    ).json()
    shares = [v["shares"] for v in shared["items"]]
    assert shares == sorted(shares, reverse=True)
    assert {v["id"] for v in shared["items"]} == {v["id"] for v in liked["items"]}
    least_shared = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "limit": 5, "sort": "least_shared"}
    ).json()
    least_shares = [v["shares"] for v in least_shared["items"]]
    assert least_shares == sorted(least_shares)
    assert {v["id"] for v in least_shared["items"]} == {v["id"] for v in liked["items"]}
    assert least_shares[0] == shares[-1]  # ascending mirror of most_shared on this page
    # Same page set as the unfiltered/sorted variants: sorting never
    # changes which items the page carries or where the cursor points.
    assert {v["id"] for v in viewed["items"]} == {v["id"] for v in liked["items"]}
    posted = client.post(
        "/free/tiktok/videos", json={"username": "duolingo", "limit": 5, "sort": "most_liked"}
    ).json()
    assert [v["likes"] for v in posted["items"]] == likes
    assert client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "sort": "hot"}
    ).status_code == 400


def test_videos_publish_window_filter():
    full = client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 10}).json()
    day = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 10, "publish_window": "24h"},
    )
    assert day.status_code == 200
    cutoff = "2026-12-09T00:00:00Z"  # fixture NOW (2026-12-10) minus 1 day
    assert all(v["created_at"] >= cutoff for v in day.json()["items"])
    assert day.json()["count"] <= full["count"]
    # next_cursor still comes from the raw page, so pagination continues.
    assert day.json()["next_cursor"] == full["next_cursor"]
    posted = client.post(
        "/free/tiktok/videos",
        json={"username": "duolingo", "limit": 10, "publish_window": "24h"},
    ).json()
    assert posted["count"] == day.json()["count"]
    assert client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "publish_window": "5y"}
    ).status_code == 400


def test_videos_duration_filter():
    full = client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 10}).json()
    durations = [v["duration_ms"] for v in full["items"]]
    lo, hi = min(durations), max(durations)
    ranged = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 10, "min_duration_ms": lo, "max_duration_ms": hi},
    )
    assert ranged.status_code == 200
    assert ranged.json()["count"] == full["count"]  # inclusive bounds keep the page
    narrow = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 10, "min_duration_ms": hi},
    )
    assert narrow.status_code == 200
    assert all(v["duration_ms"] >= hi for v in narrow.json()["items"])
    assert narrow.json()["count"] <= full["count"]
    # next_cursor still comes from the raw page, so pagination continues.
    assert narrow.json()["next_cursor"] == full["next_cursor"]
    posted = client.post(
        "/free/tiktok/videos",
        json={"username": "duolingo", "limit": 10, "min_duration_ms": hi},
    ).json()
    assert posted["count"] == narrow.json()["count"]
    inverted = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "min_duration_ms": hi, "max_duration_ms": lo - 1},
    )
    assert inverted.status_code == 400 and inverted.json()["code"] == 400
    negative = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "min_duration_ms": -1}
    )
    assert negative.status_code == 400 and negative.json()["code"] == 400


def test_videos_hashtag_filter():
    # Fixture duolingo captions carry no hashtags: the filter yields an
    # honest empty page while next_cursor still comes from the raw page.
    full = client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 10}).json()
    assert full["count"] == 10
    filtered = client.get(
        "/free/tiktok/videos",
        params={"username": "duolingo", "limit": 10, "hashtag": "#Chess"},
    )
    assert filtered.status_code == 200
    assert filtered.json()["count"] == 0 and filtered.json()["items"] == []
    assert filtered.json()["next_cursor"] == full["next_cursor"]
    posted = client.post(
        "/free/tiktok/videos",
        json={"username": "duolingo", "limit": 10, "hashtag": "chess"},
    ).json()
    assert posted["count"] == 0 and posted["next_cursor"] == full["next_cursor"]
    bad = client.get(
        "/free/tiktok/videos", params={"username": "duolingo", "hashtag": "123"}
    )
    assert bad.status_code == 400 and bad.json()["code"] == 400


def test_pagination_link_header_on_get_only():
    videos = client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 2})
    assert videos.status_code == 200
    nxt = videos.json()["next_cursor"]
    assert nxt
    link = videos.headers.get("link")
    assert link == f'</free/tiktok/videos?username=duolingo&limit=2&cursor={nxt}>; rel="next"'
    # Following the link's cursor yields the next page (no overlap).
    page2 = client.get("/free/tiktok/videos", params={"username": "duolingo", "limit": 2, "cursor": nxt})
    assert not ({v["id"] for v in videos.json()["items"]} & {v["id"] for v in page2.json()["items"]})

    comments = client.get("/free/tiktok/comments", params={"id": "7707108966790221087", "limit": 2})
    cnxt = comments.json()["next_cursor"]
    assert cnxt
    assert comments.headers.get("link") == (
        f'</free/tiktok/comments?id=7707108966790221087&limit=2&cursor={cnxt}>; rel="next"'
    )
    # Last page: no next_cursor, no Link header.
    last = client.get("/free/tiktok/comments", params={"id": "7707108966790221087", "limit": 2, "cursor": "24"})
    assert last.json().get("next_cursor") is None  # exclude_none drops the key
    assert "link" not in last.headers
    # POST keeps the body cursor but never gets a Link header.
    posted = client.post("/free/tiktok/videos", json={"username": "duolingo", "limit": 2})
    assert posted.json()["next_cursor"]
    assert "link" not in posted.headers


def test_comments_total_stable_across_limits():
    vid = "1234567890123456789"
    a = client.get("/free/tiktok/comments", params={"id": vid, "limit": 2}).json()
    b = client.get("/free/tiktok/comments", params={"id": vid, "limit": 5}).json()
    assert a["total_comments"] == b["total_comments"]
    assert a["count"] == 2 and b["count"] == 5


def test_fixture_is_deterministic():
    a = client.get("/free/tiktok/search", params={"q": "deterministic"}).json()
    b = client.get("/free/tiktok/search", params={"q": "deterministic"}).json()
    assert a == b
    c = client.get("/free/tiktok/profile", params={"username": "someone"}).json()
    d = client.get("/free/tiktok/profile", params={"username": "someone"}).json()
    assert c == d
