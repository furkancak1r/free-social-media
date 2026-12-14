"""Video search tests: network capture replayed through fakes (networkless).

The real path opens tiktok.com/search in Chromium and captures the signed
/api/search/item/full/ response; here payloads are injected via the
search_capturer seam and normalized exactly as live responses would be.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.errors import ApiError
from app.tiktok_provider import (
    TikTokApiProvider,
    _capture_payloads_from_page,
    _headless_from_env,
    _state_file_path,
    extract_search_items,
)

FIXED_NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)

FIXTURES = Path(__file__).parent / "fixtures" / "tiktok"


def load(name):
    return json.loads((FIXTURES / name).read_text())


def make_provider(payloads=None, capturer=None):
    seen = {}

    async def fake_capturer(url, limit=20, region="US"):
        seen["url"] = url
        seen["limit"] = limit
        seen["region"] = region
        if capturer is not None:
            return await capturer(url, limit, region)
        return payloads if payloads is not None else [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=fake_capturer, clock=lambda: FIXED_NOW)
    return prov, seen


def test_extract_search_items_aweme_info_shape():
    items = extract_search_items([load("search_response.json")])
    assert len(items) == 2
    assert items[0]["aweme_id"] == "7707108966790221087"


def test_extract_search_items_item_list_shape():
    payload = {"item_list": [{"id": "123", "desc": "direct aweme", "author": {"uniqueId": "directuser"},
                               "stats": {"diggCount": 5, "playCount": 50}, "video": {"duration": 9000}}]}
    items = extract_search_items([payload])
    assert len(items) == 1 and items[0]["desc"] == "direct aweme"


def test_extract_search_items_data_nested_and_bare_list_shapes():
    nested = {"data": {"item_list": [{"aweme_info": {"aweme_id": "42", "desc": "nested"}}]}}
    assert extract_search_items([nested])[0]["aweme_id"] == "42"
    bare = [{"aweme_id": "43", "desc": "bare list aweme"}]
    assert extract_search_items([bare])[0]["aweme_id"] == "43"


def test_extract_search_items_skips_empty_payloads():
    assert extract_search_items([{}, {"search_item_list": []}, "junk", None]) == []


def test_search_maps_publish_and_sort_params_and_normalizes():
    prov, seen = make_provider()
    out = prov.search("claude code", publish_window="30d", sort="most_liked", limit=20)
    assert "q=claude+code" in seen["url"]
    assert "t=30" in seen["url"]
    assert "sort_type=1" in seen["url"]  # most_liked -> TikHub sort_type 1
    assert out["provider"] == "tiktok"
    # 30d window filters the 2023 fixture item out locally as well.
    assert out["count"] == 1
    item = out["items"][0]
    assert item["id"] == "7707108966790221087"
    assert item["author"]["username"] == "techbyrena"
    assert item["views"] == 726886 and item["likes"] == 101067
    assert item["comments"] == 717 and item["shares"] == 2953
    assert item["duration_ms"] == 12000


def test_search_all_window_keeps_old_items():
    prov, seen = make_provider()
    out = prov.search("claude code", publish_window="all", sort="relevance", limit=20)
    assert "t=0" in seen["url"] and "sort_type=0" in seen["url"]
    assert out["count"] == 2


def test_search_most_viewed_resorts_locally():
    prov, _seen = make_provider()
    out = prov.search("claude code", publish_window="all", sort="most_viewed", limit=20)
    assert [v["id"] for v in out["items"]] == ["7600000000000000001", "7707108966790221087"]


def test_search_limit_caps_items():
    prov, _seen = make_provider()
    out = prov.search("claude code", publish_window="all", sort="relevance", limit=1)
    assert out["count"] == 1


def test_search_empty_capture_is_honest_502():
    prov, _seen = make_provider(payloads=[])
    with pytest.raises(ApiError) as exc:
        prov.search("claude code", publish_window="30d", sort="most_liked", limit=5)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"


def test_extract_accumulates_and_dedupes_across_payloads():
    p1 = load("search_response.json")
    p2 = {"search_item_list": [p1["search_item_list"][0],
                                {"aweme_info": {"aweme_id": "7600000000000000099", "desc": "page two"}}]}
    items = extract_search_items([p1, p2])
    assert [i["aweme_id"] for i in items] == [
        "7707108966790221087", "7600000000000000001", "7600000000000000099",
    ]


def test_search_most_liked_resorts_locally():
    # Page order has the older high-like item second; most_liked must win
    # locally even if the page ignored sort_type.
    prov, _seen = make_provider()
    out = prov.search("claude code", publish_window="all", sort="most_liked", limit=20)
    assert [v["id"] for v in out["items"]] == ["7600000000000000001", "7707108966790221087"]
    assert out["items"][0]["likes"] == 500000


def test_search_capturer_receives_target_count():
    prov, seen = make_provider()
    prov.search("claude code", publish_window="30d", sort="most_liked", limit=2)
    assert seen["limit"] == 6  # windowed search accumulates 3x to refill after filtering


def test_capture_from_page_listener_and_resp_json_flow():
    import asyncio

    payload1 = load("search_response.json")
    payload2 = {"search_item_list": [{"aweme_info": {"aweme_id": "7600000000000000099", "desc": "page two"}}]}

    class FakeResp:
        def __init__(self, url, payload):
            self.url = url
            self._payload = payload

        async def json(self):
            return self._payload

    class FakePage:
        def __init__(self):
            self.handler = None
            self.goto_url = None
            self.registered_before_goto = False

        def on(self, event, handler):
            assert event == "response"
            self.handler = handler

        async def goto(self, url, wait_until=None, timeout=None):
            self.goto_url = url
            self.registered_before_goto = self.handler is not None
            self.handler(FakeResp("https://www.tiktok.com/api/search/item/full/?aid=1", payload1))
            self.handler(FakeResp("https://www.tiktok.com/api/search/item/full/?aid=2", payload2))
            self.handler(FakeResp("https://www.tiktok.com/api/search/general/full/?aid=3",
                                  {"data": [{"type": 1, "item": {"aweme_id": "7600000000000000100", "desc": "general card"}}]}))
            self.handler(FakeResp("https://www.tiktok.com/api/other", {"ignored": True}))

        async def evaluate(self, script):
            return None

        async def wait_for_timeout(self, ms):
            return None

    page = FakePage()
    payloads = asyncio.run(_capture_payloads_from_page(page, "https://www.tiktok.com/search?q=x", limit=3))
    assert page.registered_before_goto is True
    assert page.goto_url.startswith("https://www.tiktok.com/search")
    assert payloads[0] == payload1 and payloads[1] == payload2  # unrelated response not captured
    assert len(payloads) == 3  # general/full captured too
    assert len(extract_search_items(payloads)) == 4  # 2 + 1 + 1 general-card item, deduped


def test_search_all_malformed_entries_is_502_not_empty_success():
    payload = {"item_list": [{"author": {"uniqueId": "noiduser"}}]}  # no id -> unusable
    prov, _seen = make_provider(payloads=[payload])
    with pytest.raises(ApiError) as exc:
        prov.search("claude code", publish_window="all", sort="relevance", limit=5)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"


def test_search_window_excludes_unknown_dates_but_all_keeps_them():
    no_date = {"aweme_id": "7600000000000000007", "desc": "dateless",
               "author": {"unique_id": "nodate", "nickname": "No Date"},
               "statistics": {"play_count": 10, "digg_count": 5, "comment_count": 1, "share_count": 0},
               "video": {"duration": 5000}}
    prov, _seen = make_provider(payloads=[{"item_list": [no_date]}])
    windowed = prov.search("claude code", publish_window="30d", sort="relevance", limit=5)
    assert windowed["count"] == 0  # cannot prove window membership -> excluded
    everything = prov.search("claude code", publish_window="all", sort="relevance", limit=5)
    assert everything["count"] == 1


def test_search_region_passed_and_validated():
    prov, seen = make_provider()
    out = prov.search("claude code", publish_window="all", sort="relevance", limit=5, region="GB")
    assert seen["region"] == "GB" and out["region"] == "GB"
    with pytest.raises(ApiError) as exc:
        prov.search("claude code", publish_window="all", sort="relevance", limit=5, region="XX")
    assert exc.value.status == 400


def test_headless_and_state_file_env_parsing(monkeypatch, tmp_path):
    monkeypatch.delenv("TIKTOK_HEADLESS", raising=False)
    assert _headless_from_env() is True
    for value in ("0", "false", "no", "off"):
        monkeypatch.setenv("TIKTOK_HEADLESS", value)
        assert _headless_from_env() is False
    monkeypatch.setenv("TIKTOK_HEADLESS", "1")
    assert _headless_from_env() is True

    monkeypatch.delenv("FREE_SOCIAL_STATE_FILE", raising=False)
    assert _state_file_path() is None  # unset -> no state
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(tmp_path / "missing.json"))
    with pytest.raises(ApiError) as exc:  # set-but-missing -> loud 503, not silent fallback
        _state_file_path()
    assert exc.value.status == 503 and "FREE_SOCIAL_STATE_FILE" in exc.value.message
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("not json{{")
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(corrupt))
    with pytest.raises(ApiError) as exc2:
        _state_file_path()
    assert exc2.value.status == 503 and "FREE_SOCIAL_STATE_FILE" in exc2.value.message
    state = tmp_path / "state.json"
    state.write_text('{"cookies": [], "origins": []}')
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(state))
    assert _state_file_path() == str(state)


class _FakeResp:
    def __init__(self, url, payload):
        self.url = url
        self._payload = payload

    async def json(self):
        return self._payload


class _FakePage:
    def __init__(self, resps, goto_exc=None):
        self._resps = resps
        self._handler = None
        self._goto_exc = goto_exc

    def on(self, event, handler):
        self._handler = handler

    async def goto(self, url, wait_until=None, timeout=None):
        if self._goto_exc is not None:
            raise self._goto_exc
        for resp in self._resps:
            self._handler(resp)

    async def evaluate(self, script):
        return None

    async def wait_for_timeout(self, ms):
        return None

    async def close(self):
        self.closed = getattr(self, "closed", 0) + 1


class _FakeSessionContext:
    def __init__(self, pages, browser=None):
        self._pages = pages
        self.browser = browser
        self.new_page_calls = 0

    async def new_page(self):
        self.new_page_calls += 1
        return self._pages.pop(0)

    async def cookies(self):
        return [{"name": "msToken", "value": "secret-cookie", "domain": ".tiktok.com"}]


class _FakeLocaleContext:
    def __init__(self, pages):
        self._pages = pages
        self.new_page_calls = 0
        self.close_calls = 0
        self.added_cookies = []

    async def new_page(self):
        self.new_page_calls += 1
        return self._pages.pop(0)

    async def add_cookies(self, cookies):
        self.added_cookies.extend(cookies)

    async def close(self):
        self.close_calls += 1


class _FakeBrowser:
    def __init__(self, context):
        self._context = context
        self.new_context_calls = []

    async def new_context(self, locale=None, storage_state=None):
        self.new_context_calls.append({"locale": locale, "storage_state": storage_state})
        return self._context


class _FakeSessionApi:
    """Fake TikTokApi whose session exposes a browser context (one browser)."""

    def __init__(self, pages):
        self.context = _FakeSessionContext(pages)
        self.sessions = [type("S", (), {"context": self.context})()]
        self.create_kwargs = None
        self.exited = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.exited += 1
        return False

    async def create_sessions(self, **kwargs):
        self.create_kwargs = kwargs


def _session_provider(apis):
    queue = iter(apis)
    return TikTokApiProvider(api_factory=lambda: next(queue))


def test_search_offset_captures_more_and_slices_after_sort():
    seen = {}

    async def capturer(url, limit, region):
        seen["limit"] = limit
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    out = prov.search("claude code", publish_window="all", sort="relevance", limit=1, offset=1)
    assert seen["limit"] == 2  # capture target grows with offset+limit
    assert out["count"] == 1
    assert out["items"][0]["id"] == "7600000000000000001"  # second raw item
    with pytest.raises(ApiError) as exc:
        prov.search("claude code", publish_window="all", sort="relevance", limit=1, offset=-1)
    assert exc.value.status == 400


def test_search_sort_oldest_ascending_real_provider():
    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    out = prov.search("claude code", publish_window="all", sort="oldest", limit=2)
    stamps = [v["created_at"] for v in out["items"]]
    assert stamps == sorted(stamps)


def test_search_min_likes_filters_captured_items():
    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    out = prov.search("claude code", publish_window="all", sort="relevance", limit=2, min_likes=1)
    assert out["count"] == 2 and all(v["likes"] >= 1 for v in out["items"])
    none = prov.search("claude code", publish_window="all", sort="relevance", limit=2, min_likes=10**12)
    assert none["count"] == 0 and none["items"] == []  # honest empty page, not 502
    with pytest.raises(ApiError) as exc:
        prov.search("claude code", publish_window="all", sort="relevance", limit=2, min_likes=-1)
    assert exc.value.status == 400


def test_search_exclude_authors_filters_captured_items():
    from app.provider import validate_exclude_authors

    # Normalization: '@'/case stripped, de-duplicated, sorted; blank = none.
    assert validate_exclude_authors("@Foo, bar ,foo") == ("bar", "foo")
    assert validate_exclude_authors(None) == ()
    assert validate_exclude_authors("") == ()

    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    full = prov.search("claude code", publish_window="all", sort="relevance", limit=20)
    target = full["items"][0]["author"]["username"]
    out = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=20,
        exclude_authors=f"@{target.upper()}",
    )
    assert all(v["author"]["username"].lower() != target.lower() for v in out["items"])
    assert out["count"] == full["count"] - sum(
        1 for v in full["items"] if v["author"]["username"].lower() == target.lower()
    )
    with pytest.raises(ApiError) as exc:
        prov.search(
            "claude code", publish_window="all", sort="relevance", limit=2,
            exclude_authors="bad name!",
        )
    assert exc.value.status == 400


def test_search_hashtag_filters_captured_items():
    from app.provider import validate_search_hashtag

    assert validate_search_hashtag(None) is None
    assert validate_search_hashtag("#ClaudeCode") == "claudecode"
    assert validate_search_hashtag(" café_time ") == "café_time"
    for bad in ("123", "#", "", "a b", 42):
        with pytest.raises(ApiError) as exc:
            validate_search_hashtag(bad)
        assert exc.value.status == 400, bad

    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    # Canned descs carry no hashtags: a tag filter yields an honest empty
    # page (not a 502), and invalid tags 400 before any capture.
    none = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=2,
        hashtag="claudecode",
    )
    assert none["count"] == 0 and none["items"] == []
    with pytest.raises(ApiError) as exc:
        prov.search(
            "claude code", publish_window="all", sort="relevance", limit=2,
            hashtag="bad tag",
        )
    assert exc.value.status == 400


def test_search_dedupe_authors_filters_captured_items():
    from app.provider import validate_dedupe_authors

    assert validate_dedupe_authors(None) is False
    assert validate_dedupe_authors("yes") is True
    assert validate_dedupe_authors(0) is False
    with pytest.raises(ApiError) as exc:
        validate_dedupe_authors("maybe")
    assert exc.value.status == 400

    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    full = prov.search("claude code", publish_window="all", sort="relevance", limit=20)
    out = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=20,
        dedupe_authors=True,
    )
    authors = [v["author"]["username"] for v in out["items"]]
    assert len(authors) == len(set(authors))
    assert out["count"] <= full["count"]
    with pytest.raises(ApiError) as exc:
        prov.search(
            "claude code", publish_window="all", sort="relevance", limit=2,
            dedupe_authors="maybe",
        )
    assert exc.value.status == 400


def test_search_dedupe_after_sort_keeps_top_item_per_author():
    # Same author twice in capture order: low-likes first, high-likes
    # second. With sort=most_liked + dedupe, the kept item must be the
    # high-likes one (dedupe runs after sorting, as in the fixture) —
    # dedupe-before-sort would wrongly keep the low-likes first capture.
    import copy

    payload = load("search_response.json")
    first = payload["search_item_list"][0]["aweme_info"]
    high = copy.deepcopy(first)
    high["aweme_id"] = "7707108966790221999"
    high["statistics"] = {**first["statistics"], "digg_count": 999999}
    payload = {
        **payload,
        "search_item_list": [
            {"aweme_info": first},
            {"aweme_info": high},
        ],
    }

    async def capturer(url, limit, region):
        return [payload]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    out = prov.search(
        "claude code", publish_window="all", sort="most_liked", limit=20,
        dedupe_authors=True,
    )
    assert out["count"] == 1
    assert out["items"][0]["id"] == "7707108966790221999"
    assert out["items"][0]["likes"] == 999999
    # Control: without dedupe both items survive, sorted high-first.
    both = prov.search(
        "claude code", publish_window="all", sort="most_liked", limit=20,
    )
    assert [v["id"] for v in both["items"]] == [
        "7707108966790221999", "7707108966790221087",
    ]


def test_search_created_range_filters_captured_items():
    from app.provider import filter_search_by_created_range, validate_search_date_range

    # Validator: date-only bounds, half-open semantics, shaped 400s.
    lo, hi = validate_search_date_range(None, None)
    assert (lo, hi) == (None, None)
    lo, hi = validate_search_date_range("2026-01-15", "2026-01-15")
    from datetime import datetime, timezone

    assert lo == datetime(2026, 1, 15, tzinfo=timezone.utc).timestamp()
    assert hi == datetime(2026, 1, 16, tzinfo=timezone.utc).timestamp()  # whole day
    # Max date-only upper bound clamps to an open bound instead of overflowing.
    _lo, hi_max = validate_search_date_range(None, "9999-12-31")
    assert hi_max == float("inf")
    for after, before in (
        ("2026-01-02", "2026-01-01"), ("2026-13-01", None), ("not-a-date", None), ("", None),
    ):
        with pytest.raises(ApiError) as exc:
            validate_search_date_range(after, before)
        assert exc.value.status == 400, (after, before)

    items = [
        {"created_at": "2026-01-14T23:59:59Z", "id": "before"},
        {"created_at": "2026-01-15T00:00:00Z", "id": "start"},
        {"created_at": "2026-01-15T23:59:59+00:00", "id": "end"},
        {"created_at": "2026-01-16T00:00:00Z", "id": "after"},
        {"created_at": "bogus", "id": "unparseable"},
    ]
    kept = filter_search_by_created_range(items, lo, hi)
    assert [v["id"] for v in kept] == ["start", "end"]

    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    out = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=20,
        created_after="2999-01-01",
    )
    assert out["count"] == 0 and out["items"] == []  # honest empty page, not 502
    with pytest.raises(ApiError) as exc:
        prov.search(
            "claude code", publish_window="all", sort="relevance", limit=2,
            created_after="2026-01-02", created_before="2026-01-01",
        )
    assert exc.value.status == 400


def test_search_min_duration_filters_captured_items():
    from app.provider import validate_min_duration_ms

    assert validate_min_duration_ms(None) == 0
    assert validate_min_duration_ms("30000") == 30000
    with pytest.raises(ApiError) as exc:
        validate_min_duration_ms(-1)
    assert exc.value.status == 400

    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    full = prov.search("claude code", publish_window="all", sort="relevance", limit=20)
    threshold = max(v["duration_ms"] for v in full["items"])
    out = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=20,
        min_duration_ms=threshold,
    )
    assert out["count"] >= 1
    assert all(v["duration_ms"] >= threshold for v in out["items"])
    assert out["count"] <= full["count"]
    none = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=20,
        min_duration_ms=threshold + 1,
    )
    assert none["count"] == 0 and none["items"] == []  # honest empty page, not 502
    with pytest.raises(ApiError) as exc:
        prov.search(
            "claude code", publish_window="all", sort="relevance", limit=2,
            min_duration_ms=-5,
        )
    assert exc.value.status == 400


def test_search_max_likes_filters_captured_items():
    from app.provider import validate_max_likes

    assert validate_max_likes(None) is None
    assert validate_max_likes("1000", min_likes=5) == 1000
    with pytest.raises(ApiError) as exc:
        validate_max_likes(-1)
    assert exc.value.status == 400
    with pytest.raises(ApiError) as exc:
        validate_max_likes(5, min_likes=10)  # ceiling below floor
    assert exc.value.status == 400

    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    full = prov.search("claude code", publish_window="all", sort="relevance", limit=20)
    ceiling = min(v["likes"] for v in full["items"])
    out = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=20,
        max_likes=ceiling,
    )
    assert out["count"] >= 1
    assert all(v["likes"] <= ceiling for v in out["items"])
    with pytest.raises(ApiError) as exc:
        prov.search(
            "claude code", publish_window="all", sort="relevance", limit=2,
            min_likes=ceiling + 1, max_likes=ceiling,
        )
    assert exc.value.status == 400


def test_search_max_shares_filters_captured_items():
    from app.provider import validate_max_shares

    assert validate_max_shares(None) is None
    assert validate_max_shares("1000") == 1000
    with pytest.raises(ApiError) as exc:
        validate_max_shares(-1)
    assert exc.value.status == 400

    async def capturer(url, limit, region):
        return [load("search_response.json")]

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=capturer)
    full = prov.search("claude code", publish_window="all", sort="relevance", limit=20)
    ceiling = min(v["shares"] for v in full["items"])
    out = prov.search(
        "claude code", publish_window="all", sort="relevance", limit=20,
        max_shares=ceiling,
    )
    assert out["count"] >= 1
    assert all(v["shares"] <= ceiling for v in out["items"])
    with pytest.raises(ApiError) as exc:
        prov.search(
            "claude code", publish_window="all", sort="relevance", limit=2,
            max_shares=-1,
        )
    assert exc.value.status == 400


def test_search_uses_session_context_page_and_state(monkeypatch, tmp_path):
    state = tmp_path / "state.json"
    state.write_text('{"cookies": [], "origins": []}')
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(state))
    monkeypatch.delenv("TIKTOK_HEADLESS", raising=False)
    monkeypatch.delenv("MS_TOKEN", raising=False)
    item_resp = _FakeResp("https://www.tiktok.com/api/search/item/full/?aid=1",
                          load("search_response.json"))
    page = _FakePage([item_resp])
    api = _FakeSessionApi([page])
    prov = _session_provider([api])
    try:
        out = prov.search("claude code", publish_window="all", sort="relevance", limit=1)
    finally:
        prov.close()
    assert out["count"] == 1 and out["items"][0]["id"] == "7707108966790221087"
    # One persistent browser session; storage_state + locale ride its context options.
    assert api.create_kwargs["context_options"]["storage_state"] == str(state)
    assert api.create_kwargs["context_options"]["locale"] == "en-US"
    assert api.create_kwargs["headless"] is True
    assert api.context.new_page_calls == 1
    assert page.closed == 1  # owned search page closed, session browser untouched by search


def test_search_region_opens_locale_context_on_same_browser(monkeypatch, tmp_path):
    state = tmp_path / "state.json"
    state.write_text('{"cookies": [], "origins": []}')
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(state))
    monkeypatch.delenv("MS_TOKEN", raising=False)
    item_resp = _FakeResp("https://www.tiktok.com/api/search/item/full/?aid=1",
                          load("search_response.json"))
    page = _FakePage([item_resp])
    locale_ctx = _FakeLocaleContext([page])
    browser = _FakeBrowser(locale_ctx)
    session_ctx = _FakeSessionContext([], browser=browser)
    api = _FakeSessionApi([])
    api.context = session_ctx
    api.sessions = [type("S", (), {"context": session_ctx})()]
    prov = _session_provider([api])
    try:
        out = prov.search("claude code", publish_window="all", sort="relevance", limit=1, region="TR")
    finally:
        prov.close()
    assert out["count"] == 1 and out["region"] == "TR"
    # Per-region locale context on the SAME browser; session context untouched.
    # Identity carries over: storage_state file + session cookies transferred.
    assert browser.new_context_calls == [{"locale": "tr-TR", "storage_state": str(state)}]
    assert locale_ctx.added_cookies == [
        {"name": "msToken", "value": "secret-cookie", "domain": ".tiktok.com"}
    ]
    assert locale_ctx.new_page_calls == 1
    assert session_ctx.new_page_calls == 0
    assert page.closed == 1
    assert locale_ctx.close_calls == 1  # capture context closed afterwards


def test_search_region_without_browser_handle_fails_shaped(monkeypatch):
    # Locale differs from the session's and no new_context handle exists:
    # fail shaped (503) instead of searching in the wrong locale while
    # echoing the requested region.
    monkeypatch.delenv("FREE_SOCIAL_STATE_FILE", raising=False)
    monkeypatch.delenv("MS_TOKEN", raising=False)
    monkeypatch.delenv("TIKTOK_REGION", raising=False)  # session locale: en-US
    item_resp = _FakeResp("https://www.tiktok.com/api/search/item/full/?aid=1",
                          load("search_response.json"))
    api = _FakeSessionApi([_FakePage([item_resp])])  # context.browser is None
    prov = _session_provider([api, api])  # second entry for the headed retry
    try:
        with pytest.raises(ApiError) as exc:
            prov.search("claude code", publish_window="all", sort="relevance", limit=1, region="TR")
    finally:
        prov.close()
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"
    assert api.context.new_page_calls == 0  # wrong-locale page never opened


def test_search_headed_recovery_recreates_session_headed(monkeypatch):
    monkeypatch.delenv("FREE_SOCIAL_STATE_FILE", raising=False)
    monkeypatch.delenv("TIKTOK_HEADLESS", raising=False)
    monkeypatch.setenv("TIKTOK_HIDDEN_WINDOW", "1")
    monkeypatch.delenv("MS_TOKEN", raising=False)
    item_resp = _FakeResp("https://www.tiktok.com/api/search/general/full/?aid=1",
                          {"data": [{"type": 1, "item": {"aweme_id": "42", "desc": "headed"}}]})
    api1 = _FakeSessionApi([_FakePage([])])
    api2 = _FakeSessionApi([_FakePage([item_resp])])
    prov = _session_provider([api1, api2])
    try:
        out = prov.search("x", publish_window="all", sort="relevance", limit=1)
    finally:
        prov.close()
    assert out["items"][0]["id"] == "42"
    assert api1.create_kwargs["headless"] is True
    assert api2.create_kwargs["headless"] is False  # one headed recovery session
    # Hidden-window mode parks the headed window off-screen; headless has no window args.
    assert api1.create_kwargs["override_browser_args"] is None
    assert api2.create_kwargs["override_browser_args"] == [
        "--window-position=-32000,-32000",
        "--window-size=1280,800",
    ]
    assert api1.exited == 1  # first session closed before headed retry


def test_search_headed_env_skips_recovery(monkeypatch):
    monkeypatch.delenv("FREE_SOCIAL_STATE_FILE", raising=False)
    monkeypatch.setenv("TIKTOK_HEADLESS", "0")
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeSessionApi([_FakePage([])])
    created = []

    def factory():
        created.append(api)
        return api

    prov = TikTokApiProvider(api_factory=factory)
    try:
        with pytest.raises(ApiError) as exc:
            prov.search("x", publish_window="all", sort="relevance", limit=1)
    finally:
        prov.close()
    assert exc.value.status == 502
    assert len(created) == 1  # already headed: no second session attempt
    assert api.create_kwargs["headless"] is False


def test_search_headed_fallback_disabled_env(monkeypatch):
    monkeypatch.delenv("FREE_SOCIAL_STATE_FILE", raising=False)
    monkeypatch.delenv("TIKTOK_HEADLESS", raising=False)
    monkeypatch.setenv("TIKTOK_HEADED_FALLBACK", "0")
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeSessionApi([_FakePage([])])
    created = []

    def factory():
        created.append(api)
        return api

    prov = TikTokApiProvider(api_factory=factory)
    try:
        with pytest.raises(ApiError) as exc:
            prov.search("x", publish_window="all", sort="relevance", limit=1)
    finally:
        prov.close()
    assert exc.value.status == 502
    assert len(created) == 1  # fallback off: no headed second session/window
    assert api.create_kwargs["headless"] is True


def test_search_exception_recovers_via_fresh_session(monkeypatch):
    monkeypatch.delenv("FREE_SOCIAL_STATE_FILE", raising=False)
    monkeypatch.delenv("TIKTOK_HEADLESS", raising=False)
    monkeypatch.delenv("MS_TOKEN", raising=False)
    item_resp = _FakeResp("https://www.tiktok.com/api/search/item/full/?aid=1",
                          {"item_list": [{"aweme_id": "42", "desc": "recovered"}]})
    api1 = _FakeSessionApi([_FakePage([], goto_exc=RuntimeError("goto timeout"))])
    api2 = _FakeSessionApi([_FakePage([item_resp])])
    prov = _session_provider([api1, api2])
    try:
        out = prov.search("x", publish_window="all", sort="relevance", limit=1)
    finally:
        prov.close()
    assert out["items"][0]["id"] == "42"
    # _run's own fresh-session recovery handles the exception (still headless);
    # headed retry is reserved for successful-but-empty captures.
    assert api2.create_kwargs["headless"] is True
    assert api1.exited == 1


def test_search_missing_state_file_is_clear_503(monkeypatch, tmp_path):
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", str(tmp_path / "nope.json"))
    api = _FakeSessionApi([_FakePage([])])
    prov = TikTokApiProvider(api_factory=lambda: api)
    with pytest.raises(ApiError) as exc:
        prov.search("x", publish_window="all", sort="relevance", limit=1)
    assert exc.value.status == 503 and "FREE_SOCIAL_STATE_FILE" in exc.value.message
    assert api.create_kwargs is None  # validated before any session/browser work
    prov.close()


def test_search_capturer_failure_is_502():
    async def boom(url, limit=20, region="US"):
        raise RuntimeError("net::ERR_CONNECTION_RESET")

    prov, _seen = make_provider(capturer=boom)
    with pytest.raises(ApiError) as exc:
        prov.search("claude code", publish_window="30d", sort="most_liked", limit=5)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"
    assert "login" in exc.value.message or "bot" in exc.value.message
