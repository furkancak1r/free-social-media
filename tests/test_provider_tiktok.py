"""TikTokApi provider tests: fixture replay + fake-session recovery.

Networkless: raw TikTokApi-shaped dicts live in tests/fixtures/tiktok/*.json
and are replayed through the pure normalization functions. Session/recovery
behavior uses fake api objects; no Playwright/browser and no network.
"""
import json
from pathlib import Path

import pytest

from app.errors import ApiError
from app.provider import get_provider
from app.tiktok_provider import (
    EmptyResponseException,
    InvalidResponseException,
    TikTokApiProvider,
    normalize_comment,
    normalize_profile,
    normalize_video,
)

FIXTURES = Path(__file__).parent / "fixtures" / "tiktok"


def load(name):
    return json.loads((FIXTURES / name).read_text())


# -- normalization replay ---------------------------------------------------

def test_normalize_profile_replay():
    out = normalize_profile(load("user_detail.json"), "duolingo")
    assert out["username"] == "duolingo"
    assert out["display_name"] == "Duolingo"
    assert out["avatar_url"] == "https://img.example/duolingo-avatar.jpg"
    no_avatar = load("user_detail.json")
    del no_avatar["userInfo"]["user"]["avatarLarger"]
    assert normalize_profile(no_avatar, "duolingo")["avatar_url"] == ""
    assert out["followers"] == 10_000_000
    assert out["likes"] == 200_000_000
    assert out["video_count"] == 500
    assert out["verified"] is True


def test_normalize_profile_empty_is_404():
    with pytest.raises(ApiError) as exc:
        normalize_profile({"userInfo": {"user": {}, "stats": {}, "shareMeta": {}}}, "duolingo")
    assert exc.value.status == 404
    assert exc.value.error == "not_found"


def test_normalize_video_from_user_videos_replay():
    raw = load("user_videos.json")[0]
    out = normalize_video(raw)
    assert out["id"] == "7712218992793881870"
    assert out["url"] == "https://www.tiktok.com/@duolingo/video/7712218992793881870"
    assert out["author"] == {"username": "duolingo", "nickname": "Duolingo"}
    assert out["music"] == {"title": "", "author": ""}  # fixture raw has no music -> empty, not missing
    assert out["likes"] == 1085364 and out["views"] == 4900000
    assert out["duration_ms"] == 14000
    assert out["created_at"] is not None and out["created_at"].endswith("Z")


def test_normalize_video_detail_replay():
    # Detail raws carry seconds (live-verified); caller supplies the unit.
    out = normalize_video(load("video_detail.json"), fallback_id="7707108966790221087", duration_unit="s")
    assert out["caption"] == "getting my ultra plan moneys worth"
    assert out["music"] == {"title": "ultra plan anthem", "author": "techbyrena"}
    assert out["comments"] == 717 and out["shares"] == 2953


def test_normalize_video_duration_units():
    # Source-aware conversion (no magnitude heuristic): detail raws use
    # seconds, item_list/search raws use milliseconds.
    raw_s = dict(load("video_detail.json"))  # duration 12 (seconds, live shape)
    assert normalize_video(raw_s, duration_unit="s")["duration_ms"] == 12000
    raw_ms = dict(load("user_videos.json")[0])  # duration 14000 (ms)
    assert normalize_video(raw_ms, duration_unit="ms")["duration_ms"] == 14000
    assert normalize_video(raw_ms)["duration_ms"] == 14000  # default is ms
    zero = dict(raw_ms)
    zero["video"] = {"duration": 0}
    assert normalize_video(zero, duration_unit="s")["duration_ms"] == 0
    with pytest.raises(ApiError) as exc:
        normalize_video(raw_ms, duration_unit="minutes")
    assert exc.value.status == 400


def test_normalize_video_hashtags_from_desc_replay():
    # Unmodified fixture raws carry no hashtags in their descs.
    assert normalize_video(load("video_detail.json"))["hashtags"] == []
    assert normalize_video(load("user_videos.json")[0])["hashtags"] == []
    # Modified copy of a fixture raw: extraction rules locked in.
    raw = dict(load("user_videos.json")[0])
    raw["desc"] = "POV #AI #ai #ClaudeCode! join us#nope #123 #café_time end"
    out = normalize_video(raw)
    assert out["caption"] == raw["desc"]
    assert out["hashtags"] == ["ai", "claudecode", "café_time"]
    # Fixture provider derives the same field from its captions.
    from app.fixture import FixtureProvider

    found = FixtureProvider().search(
        "#Python tips", publish_window="all", sort="relevance", limit=20
    )
    assert found["count"] >= 1
    assert all(v["hashtags"] == ["python"] for v in found["items"])


def test_normalize_video_empty_is_404():
    with pytest.raises(ApiError) as exc:
        normalize_video({})
    assert exc.value.status == 404


def test_normalize_comments_replay():
    raws = load("comments.json")
    out = [normalize_comment(r, "7707108966790221087", i) for i, r in enumerate(raws)]
    assert out[0]["author"]["username"] == "terminalfan"
    assert out[0]["likes"] == 22643 and out[0]["replies"] == 312
    assert out[0]["created_at"] is not None
    # Canned texts carry no hashtags.
    assert all(c["hashtags"] == [] for c in out)
    # has_replies mirrors replies > 0 (first canned comment has 312 replies).
    assert out[0]["has_replies"] is True
    assert all(c["has_replies"] == (c["replies"] > 0) for c in out)
    zero = dict(raws[0])
    zero["reply_comment_total"] = 0
    assert normalize_comment(zero, "7707108966790221087", 0)["has_replies"] is False
    # Modified copy of a fixture raw: extraction rules locked in.
    tagged = dict(raws[0])
    tagged["text"] = "great tutorial #AI #ai tutorial! word#nope #123"
    tagged_out = normalize_comment(tagged, "7707108966790221087", 0)
    assert tagged_out["hashtags"] == ["ai"]
    # Fixture provider items carry the same additive field.
    from app.fixture import FixtureProvider

    fixture_out = FixtureProvider().comments("7707108966790221087", None, limit=5)
    assert fixture_out["count"] >= 1
    assert all(isinstance(c["hashtags"], list) for c in fixture_out["items"])
    assert all(c["has_replies"] == (c["replies"] > 0) for c in fixture_out["items"])
    fixture_replies = FixtureProvider().comments(
        "7707108966790221087", None, limit=2, reply_to="7707108966790221087-c1"
    )
    assert all(isinstance(c["hashtags"], list) for c in fixture_replies["items"])
    assert all(c["has_replies"] == (c["replies"] > 0) for c in fixture_replies["items"])


def test_video_schema_keys_exact():
    out = normalize_video(load("video_detail.json"))
    assert set(out) == {
        "id", "url", "author", "caption", "hashtags", "likes",
        "comments", "shares", "views", "duration_ms", "created_at", "music",
    }


# -- provider wiring / scope --------------------------------------------------

def test_get_provider_tiktok(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "tiktok")
    monkeypatch.setenv("FREE_SOCIAL_CACHE", "off")
    monkeypatch.setenv("FREE_SOCIAL_RATE_LIMIT", "off")
    prov = get_provider()
    assert isinstance(prov, TikTokApiProvider)
    assert prov.name == "tiktok"
    # Default wraps inner in rate limiter + disk cache (same public name).
    monkeypatch.delenv("FREE_SOCIAL_CACHE", raising=False)
    monkeypatch.delenv("FREE_SOCIAL_RATE_LIMIT", raising=False)
    cached = get_provider()
    assert cached.name == "tiktok"
    assert type(cached).__name__ == "CachedProvider"


def test_search_empty_capture_is_502():
    async def empty_capturer(_url, _limit=20, _region="US"):
        return []

    prov = TikTokApiProvider(api_factory=lambda: None, search_capturer=empty_capturer)
    with pytest.raises(ApiError) as exc:
        prov.search("duolingo", publish_window="30d", sort="most_liked", limit=5)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"


def test_upstream_timeout_env_parsing(monkeypatch):
    import app.tiktok_provider as tp

    monkeypatch.delenv("FREE_SOCIAL_TIMEOUT_SECONDS", raising=False)
    assert tp._upstream_timeout() is None  # unset = historical unbounded
    monkeypatch.setenv("FREE_SOCIAL_TIMEOUT_SECONDS", "5")
    assert tp._upstream_timeout() == 5.0
    for bad in ("bogus", "0", "-3", "1.5"):
        monkeypatch.setenv("FREE_SOCIAL_TIMEOUT_SECONDS", bad)
        assert tp._upstream_timeout() is None


def test_upstream_timeout_bounds_operation_then_shaped_502(monkeypatch):
    import asyncio as _asyncio
    import time

    import app.tiktok_provider as tp  # noqa: F401  (env read at call time)

    monkeypatch.delenv("MS_TOKEN", raising=False)
    monkeypatch.setenv("FREE_SOCIAL_TIMEOUT_SECONDS", "1")

    class SlowVideo(_FakeVideo):
        async def info(self):
            await _asyncio.sleep(3)
            return {}

    factory, calls = _factory_queue([
        _FakeApi(video=SlowVideo()),
        _FakeApi(video=SlowVideo()),
    ])
    prov = TikTokApiProvider(api_factory=factory)
    start = time.monotonic()
    with pytest.raises(ApiError) as exc:
        prov.video("7707108966790221087", "https://www.tiktok.com/@x/video/7707108966790221087")
    elapsed = time.monotonic() - start
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"
    assert elapsed < 5  # two bounded attempts, not the 3s sleeps
    assert calls["n"] == 2  # fresh-session recovery preserved, then exhausted


def test_capture_timeouts_derived_from_env_value():
    import asyncio

    import app.tiktok_provider as tp

    class FakePage:
        def __init__(self):
            self.goto_timeout = None
            self.waits = 0

        def on(self, _event, _cb):
            pass

        async def goto(self, _url, wait_until=None, timeout=None):
            self.goto_timeout = timeout

        async def evaluate(self, _script):
            return None

        async def wait_for_timeout(self, _ms):
            self.waits += 1

    page = FakePage()
    out = asyncio.run(tp._capture_payloads_from_page(page, "https://www.tiktok.com/search", limit=1, timeout_seconds=2))
    assert out == []
    assert page.goto_timeout == 2000
    assert page.waits == 2  # poll budget derived from the same seconds

    default_page = FakePage()
    asyncio.run(tp._capture_payloads_from_page(default_page, "https://www.tiktok.com/search", limit=1))
    assert default_page.goto_timeout == 60000  # historical default preserved
    assert default_page.waits == 30


def test_video_id_only_is_clear_bad_request():
    prov = TikTokApiProvider(api_factory=lambda: None)
    with pytest.raises(ApiError) as exc:
        prov.video("7707108966790221087", None)
    assert exc.value.status == 400
    assert "url" in exc.value.message


# -- fake session recovery ------------------------------------------------------

class _FakeItem:
    def __init__(self, raw):
        self.as_dict = raw


class _FakeVideo:
    def __init__(self, comments=None, info_raw=None, comments_exc=None, info_exc=None):
        self._comments = comments or []
        self._info_raw = info_raw or {}
        self._comments_exc = comments_exc
        self._info_exc = info_exc

    async def info(self):
        if self._info_exc is not None:
            raise self._info_exc
        return self._info_raw

    def comments(self, count=20, cursor=0):
        self.last_cursor = cursor

        async def gen():
            if self._comments_exc is not None:
                raise self._comments_exc
            for raw in self._comments:
                yield _FakeItem(raw)

        return gen()


class _FakeUser:
    def __init__(self, info_raw=None, videos=None, info_exc=None, videos_exc=None):
        self._info_raw = info_raw or {}
        self._videos = videos or []
        self._info_exc = info_exc
        self._videos_exc = videos_exc

    async def info(self):
        if self._info_exc is not None:
            raise self._info_exc
        return self._info_raw

    def videos(self, count=10, cursor=0):
        self.last_cursor = cursor

        async def gen():
            if self._videos_exc is not None:
                raise self._videos_exc
            for raw in self._videos:
                yield _FakeItem(raw)

        return gen()


class _FakeApi:
    def __init__(self, *, user=None, video=None):
        self._user = user
        self._video = video
        self.sessions = []
        self.video_kwargs = None
        self.make_request_calls = []
        self.reply_resp = None

    async def make_request(self, url=None, params=None, **kwargs):
        self.make_request_calls.append({"url": url, "params": params})
        if getattr(self, "reply_resps", None):
            return self.reply_resps.pop(0)
        return self.reply_resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def create_sessions(self, **kwargs):
        self.sessions.append(kwargs)

    def get_resource_stats(self):
        n = len(self.sessions)
        return {"valid_sessions": n, "total_sessions": n, "invalid_sessions": 0, "has_browser": n > 0}

    def user(self, username=None, **kwargs):
        return self._user

    def video(self, url=None, id=None, **kwargs):
        self.video_kwargs = {"url": url} if url is not None else {"id": id}
        return self._video


def _empty_exc():
    try:
        return EmptyResponseException(None, "empty")
    except TypeError:  # fallback stub signature (library not installed)
        return EmptyResponseException("empty")


def _factory_queue(apis):
    calls = {"n": 0}

    def factory():
        api = apis[min(calls["n"], len(apis) - 1)]
        calls["n"] += 1
        return api

    return factory, calls


def test_comments_recovery_after_empty_response(monkeypatch):
    monkeypatch.setenv("MS_TOKEN", "test-token")
    raws = load("comments.json")
    fail = _FakeApi(video=_FakeVideo(comments_exc=_empty_exc()))
    ok = _FakeApi(video=_FakeVideo(comments=raws))
    factory, calls = _factory_queue([fail, ok])
    prov = TikTokApiProvider(api_factory=factory)
    result = prov.comments("7707108966790221087", "https://www.tiktok.com/@techbyrena/video/7707108966790221087", limit=2)
    assert calls["n"] == 2  # exactly one fresh-session recovery
    assert ok.sessions and ok.sessions[0]["ms_tokens"] == ["test-token"]
    assert ok.sessions[0]["num_sessions"] == 1
    assert result["provider"] == "tiktok"
    assert result["count"] == 2
    assert result["items"][0]["likes"] == 22643


def test_second_empty_response_is_502(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    fail1 = _FakeApi(video=_FakeVideo(comments_exc=_empty_exc()))
    fail2 = _FakeApi(video=_FakeVideo(comments_exc=_empty_exc()))
    factory, calls = _factory_queue([fail1, fail2])
    prov = TikTokApiProvider(api_factory=factory)
    with pytest.raises(ApiError) as exc:
        prov.comments("7707108966790221087", "https://www.tiktok.com/@techbyrena/video/7707108966790221087", limit=2)
    assert exc.value.status == 502
    assert exc.value.error == "upstream_blocked"
    assert calls["n"] == 2  # one attempt + one recovery, no loop


def test_profile_and_videos_via_fake_session(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(
        user=_FakeUser(info_raw=load("user_detail.json"), videos=load("user_videos.json")),
        video=_FakeVideo(info_raw=load("video_detail.json")),
    )
    prov = TikTokApiProvider(api_factory=lambda: api)
    profile = prov.profile("duolingo")
    assert profile["provider"] == "tiktok" and profile["followers"] == 10_000_000
    videos = prov.videos("duolingo", limit=2)
    assert videos["count"] == 2 and videos["items"][0]["id"] == "7712218992793881870"
    video = prov.video("7707108966790221087", "https://www.tiktok.com/@techbyrena/video/7707108966790221087")
    assert video["likes"] == 101067 and video["duration_ms"] == 12000
    # tokenless sessions still pass ms_tokens=None, never a stored secret
    assert api.sessions and api.sessions[0]["ms_tokens"] is None


def test_profile_keyerror_recovers_then_succeeds(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    fail = _FakeApi(user=_FakeUser(info_exc=KeyError("id")))
    ok = _FakeApi(user=_FakeUser(info_raw=load("user_detail.json")))
    factory, calls = _factory_queue([fail, ok])
    prov = TikTokApiProvider(api_factory=factory)
    assert prov.profile("duolingo")["username"] == "duolingo"
    assert calls["n"] == 2


def test_profile_keyerror_twice_is_404_after_recovery(monkeypatch):
    # Persistent empty userInfo after one fresh-session recovery is treated
    # as deleted/private/nonexistent (404), per the candidate contract.
    monkeypatch.delenv("MS_TOKEN", raising=False)
    fail1 = _FakeApi(user=_FakeUser(info_exc=KeyError("id")))
    fail2 = _FakeApi(user=_FakeUser(info_exc=KeyError("id")))
    factory, calls = _factory_queue([fail1, fail2])
    prov = TikTokApiProvider(api_factory=factory)
    with pytest.raises(ApiError) as exc:
        prov.profile("duolingo")
    assert exc.value.status == 404 and exc.value.error == "not_found"
    assert calls["n"] == 2  # recovery happened before the terminal 404


def test_videos_keyerror_recovers(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    fail = _FakeApi(user=_FakeUser(videos_exc=KeyError("id")))
    ok = _FakeApi(user=_FakeUser(videos=load("user_videos.json")))
    factory, calls = _factory_queue([fail, ok])
    prov = TikTokApiProvider(api_factory=factory)
    assert prov.videos("duolingo", limit=2)["count"] == 2
    assert calls["n"] == 2


def _invalid_exc():
    try:
        return InvalidResponseException(None, "bad status")
    except TypeError:  # fallback stub signature (library not installed)
        return InvalidResponseException("bad status")


def test_video_keyerror_and_invalid_response_are_404():
    url = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"
    for exc_obj in (KeyError("7707108966790221087"), _invalid_exc()):
        api = _FakeApi(video=_FakeVideo(info_exc=exc_obj))
        prov = TikTokApiProvider(api_factory=lambda api=api: api)
        with pytest.raises(ApiError) as exc:
            prov.video("7707108966790221087", url)
        assert exc.value.status == 404 and exc.value.error == "not_found"


def test_comments_id_only_uses_id_form(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=load("comments.json")))
    prov = TikTokApiProvider(api_factory=lambda: api)
    result = prov.comments("7707108966790221087", None, limit=2)
    assert api.video_kwargs == {"id": "7707108966790221087"}
    assert result["count"] == 2


def test_comments_sort_top_sorts_page_by_likes(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=load("comments.json")))
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.comments("7707108966790221087", None, limit=3, sort="top")
    likes = [c["likes"] for c in out["items"]]
    assert likes == sorted(likes, reverse=True)
    oldest = prov.comments("7707108966790221087", None, limit=3, sort="oldest")
    stamps = [c["created_at"] for c in oldest["items"]]
    assert stamps == sorted(stamps)
    replied = prov.comments("7707108966790221087", None, limit=3, sort="most_replies")
    reply_counts = [c["replies"] for c in replied["items"]]
    assert reply_counts == sorted(reply_counts, reverse=True)
    least_replied = prov.comments("7707108966790221087", None, limit=3, sort="least_replies")
    least_counts = [c["replies"] for c in least_replied["items"]]
    assert least_counts == sorted(least_counts)
    assert least_counts[0] == reply_counts[-1]
    with pytest.raises(ApiError) as exc:
        prov.comments("7707108966790221087", None, limit=3, sort="hot")
    assert exc.value.status == 400


def test_comments_exclude_authors_filters_page_keeps_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=load("comments.json")))
    prov = TikTokApiProvider(api_factory=lambda: api)
    full = prov.comments("7707108966790221087", None, limit=2, sort="top")
    assert full["count"] == 2  # canned comments.json holds two items
    target = full["items"][0]["author"]["username"]
    filtered = prov.comments(
        "7707108966790221087", None, limit=2, sort="top",
        exclude_authors=f"@{target.upper()}",
    )
    # Cursor computed from the raw page before filtering: unchanged.
    assert filtered["next_cursor"] == full["next_cursor"]
    assert filtered["count"] < full["count"]
    assert all(
        c["author"]["username"].lower() != target.lower()
        for c in filtered["items"]
    )
    likes = [c["likes"] for c in filtered["items"]]
    assert likes == sorted(likes, reverse=True)
    with pytest.raises(ApiError) as exc:
        prov.comments(
            "7707108966790221087", None, limit=2, exclude_authors="bad name!"
        )
    assert exc.value.status == 400


def test_comments_hashtag_filter_keeps_cursor(monkeypatch):
    import copy

    monkeypatch.delenv("MS_TOKEN", raising=False)
    raws = copy.deepcopy(load("comments.json"))
    raws[0]["text"] = "great tutorial #AI #learn"
    if len(raws) > 1:
        raws[1]["text"] = "plain comment without tags"
    api = _FakeApi(video=_FakeVideo(comments=raws))
    prov = TikTokApiProvider(api_factory=lambda: api)
    full = prov.comments("7707108966790221087", None, limit=2)
    filtered = prov.comments(
        "7707108966790221087", None, limit=2, hashtag="#AI"
    )
    assert filtered["next_cursor"] == full["next_cursor"]  # raw page cursor preserved
    assert filtered["count"] == 1
    assert filtered["items"][0]["id"] == full["items"][0]["id"]
    assert "ai" in filtered["items"][0]["hashtags"]
    none = prov.comments("7707108966790221087", None, limit=2, hashtag="java")
    assert none["count"] == 0 and none["items"] == []  # honest empty, not 404
    assert none["next_cursor"] == full["next_cursor"]
    with pytest.raises(ApiError) as exc:
        prov.comments("7707108966790221087", None, limit=2, hashtag="a b")
    assert exc.value.status == 400


def test_comments_min_replies_filters_page_keeps_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=load("comments.json")))
    prov = TikTokApiProvider(api_factory=lambda: api)
    full = prov.comments("7707108966790221087", None, limit=2)
    assert full["count"] == 2
    threshold = max(c["replies"] for c in full["items"])
    filtered = prov.comments(
        "7707108966790221087", None, limit=2, min_replies=threshold
    )
    assert filtered["next_cursor"] == full["next_cursor"]  # raw page cursor preserved
    assert 1 <= filtered["count"] < full["count"]
    assert all(c["replies"] >= threshold for c in filtered["items"])
    with pytest.raises(ApiError) as exc:
        prov.comments("7707108966790221087", None, limit=2, min_replies=-1)
    assert exc.value.status == 400


def test_comments_max_likes_filters_page_keeps_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=load("comments.json")))
    prov = TikTokApiProvider(api_factory=lambda: api)
    full = prov.comments("7707108966790221087", None, limit=2)
    assert full["count"] == 2
    ceiling = min(c["likes"] for c in full["items"])
    filtered = prov.comments(
        "7707108966790221087", None, limit=2, max_likes=ceiling
    )
    assert filtered["next_cursor"] == full["next_cursor"]  # raw page cursor preserved
    assert 1 <= filtered["count"] <= full["count"]
    assert all(c["likes"] <= ceiling for c in filtered["items"])
    with pytest.raises(ApiError) as exc:
        prov.comments("7707108966790221087", None, limit=2, max_likes=-1)
    assert exc.value.status == 400


def test_comments_empty_list_is_empty_result(monkeypatch):
    # Zero/disabled comments on a public video is an empty list, not 404.
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=[]))
    prov = TikTokApiProvider(api_factory=lambda: api)
    result = prov.comments("7707108966790221087", None, limit=2)
    assert result["count"] == 0 and result["items"] == []


def test_comments_reply_to_uses_reply_endpoint(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi()
    api.reply_resp = {"comments": load("comments.json"), "cursor": 2, "has_more": True}
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.comments("7707108966790221087", None, limit=2, reply_to="7311111111111111111")
    assert len(api.make_request_calls) == 1
    call = api.make_request_calls[0]
    assert call["url"] == "https://www.tiktok.com/api/comment/list/reply/"
    assert call["params"] == {"count": 20, "cursor": 0, "item_id": "7707108966790221087",
                              "comment_id": "7311111111111111111"}
    assert out["reply_to"] == "7311111111111111111"
    assert out["count"] == 2 and out["items"][0]["likes"] == 22643
    assert out["next_cursor"] == "2"  # offset semantics for reply lists


def test_comments_replies_paginate_by_envelope_until_limit(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    raws = load("comments.json")
    api = _FakeApi()
    api.reply_resps = [
        {"comments": raws, "cursor": 2, "has_more": True},
        {"comments": [raws[0]], "cursor": 3, "has_more": False},
    ]
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.comments("7707108966790221087", None, limit=3, reply_to="7311111111111111111")
    assert out["count"] == 3
    assert [c["params"]["cursor"] for c in api.make_request_calls] == [0, 2]
    assert out["next_cursor"] is None  # final page has_more=False: no fabricated cursor


def test_comments_replies_truncated_page_next_cursor_is_offset(monkeypatch):
    # Regression: upstream page (20) larger than limit (2) must resume at
    # offset 2, not at envelope cursor 20 (which would skip replies 3-20).
    monkeypatch.delenv("MS_TOKEN", raising=False)
    base = load("comments.json")
    five = [
        {**base[i % len(base)], "cid": f"reply-{i}", "text": f"reply text {i}"}
        for i in range(5)
    ]
    api = _FakeApi()
    api.reply_resp = {"comments": five, "cursor": 20, "has_more": True}
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.comments("7707108966790221087", None, limit=2, reply_to="7311111111111111111")
    assert out["count"] == 2
    assert out["next_cursor"] == "2"
    assert len(api.make_request_calls) == 1


def test_comments_replies_full_page_without_more_has_no_next_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi()
    api.reply_resp = {"comments": load("comments.json"), "cursor": 2, "has_more": False}
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.comments("7707108966790221087", None, limit=2, reply_to="7311111111111111111")
    assert out["count"] == 2 and out["next_cursor"] is None


def test_comments_empty_reply_to_is_400_before_upstream(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi()
    prov = TikTokApiProvider(api_factory=lambda: api)
    with pytest.raises(ApiError) as exc:
        prov.comments("7707108966790221087", None, limit=2, reply_to="  ")
    assert exc.value.status == 400
    assert api.make_request_calls == []


def test_comments_url_input_still_uses_id_form(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=load("comments.json")))
    prov = TikTokApiProvider(api_factory=lambda: api)
    prov.comments("7707108966790221087", "https://www.tiktok.com/@techbyrena/video/7707108966790221087", limit=2)
    assert api.video_kwargs == {"id": "7707108966790221087"}


def test_video_invalid_response_recovers_then_succeeds(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    fail = _FakeApi(video=_FakeVideo(info_exc=_invalid_exc()))
    ok = _FakeApi(video=_FakeVideo(info_raw=load("video_detail.json")))
    factory, calls = _factory_queue([fail, ok])
    prov = TikTokApiProvider(api_factory=factory)
    out = prov.video("7707108966790221087", "https://www.tiktok.com/@techbyrena/video/7707108966790221087")
    assert out["likes"] == 101067
    assert calls["n"] == 2


def test_videos_sort_most_liked_keeps_raw_next_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    user = _FakeUser(videos=load("user_videos.json"))
    api = _FakeApi(user=user)
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="most_liked")
    likes = [v["likes"] for v in out["items"]]
    assert likes == sorted(likes, reverse=True)
    # Cursor still derived from the raw upstream page, not the sorted one.
    assert out["next_cursor"] == "1796500000000"
    least = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="least_liked")
    least_likes = [v["likes"] for v in least["items"]]
    assert least_likes == sorted(least_likes)
    assert least["next_cursor"] == "1796500000000"
    viewed = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="most_viewed")
    views = [v["views"] for v in viewed["items"]]
    assert views == sorted(views, reverse=True)
    assert viewed["next_cursor"] == "1796500000000"
    least = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="least_viewed")
    least_views = [v["views"] for v in least["items"]]
    assert least_views == sorted(least_views)
    assert least["next_cursor"] == "1796500000000"
    commented = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="most_commented")
    counts = [v["comments"] for v in commented["items"]]
    assert counts == sorted(counts, reverse=True)
    assert commented["next_cursor"] == "1796500000000"
    least_commented = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="least_commented")
    least_counts = [v["comments"] for v in least_commented["items"]]
    assert least_counts == sorted(least_counts)
    assert least_commented["next_cursor"] == "1796500000000"
    shared = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="most_shared")
    shares = [v["shares"] for v in shared["items"]]
    assert shares == sorted(shares, reverse=True)
    assert shared["next_cursor"] == "1796500000000"
    least_shared = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="least_shared")
    least_shares = [v["shares"] for v in least_shared["items"]]
    assert least_shares == sorted(least_shares)
    assert least_shared["next_cursor"] == "1796500000000"
    oldest = prov.videos("duolingo", limit=2, cursor="1796000000000", sort="oldest")
    stamps = [v["created_at"] for v in oldest["items"]]
    assert stamps == sorted(stamps)
    assert oldest["next_cursor"] == "1796500000000"
    with pytest.raises(ApiError) as exc:
        prov.videos("duolingo", limit=2, sort="hot")
    assert exc.value.status == 400


def test_videos_publish_window_filters_page_keeps_cursor(monkeypatch):
    from datetime import datetime, timezone

    monkeypatch.delenv("MS_TOKEN", raising=False)
    user = _FakeUser(videos=load("user_videos.json"))
    api = _FakeApi(user=user)
    prov = TikTokApiProvider(
        api_factory=lambda: api,
        clock=lambda: datetime(2026, 12, 20, tzinfo=timezone.utc),
    )
    windowed = prov.videos("duolingo", limit=2, cursor="1796000000000", publish_window="7d")
    assert windowed["next_cursor"] == "1796500000000"  # raw page cursor preserved
    full = prov.videos("duolingo", limit=2, cursor="1796000000000", publish_window="all")
    assert full["count"] == 2
    assert windowed["count"] <= full["count"]
    with pytest.raises(ApiError) as exc:
        prov.videos("duolingo", limit=2, publish_window="5y")
    assert exc.value.status == 400


def test_videos_duration_filter_keeps_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    user = _FakeUser(videos=load("user_videos.json"))
    api = _FakeApi(user=user)
    prov = TikTokApiProvider(api_factory=lambda: api)
    full = prov.videos("duolingo", limit=2, cursor="1796000000000")
    assert full["count"] == 2
    only = full["items"][0]["duration_ms"]
    filtered = prov.videos(
        "duolingo", limit=2, cursor="1796000000000",
        min_duration_ms=only, max_duration_ms=only,
    )
    assert filtered["next_cursor"] == full["next_cursor"]  # raw page cursor preserved
    assert filtered["count"] <= full["count"]
    assert all(v["duration_ms"] == only for v in filtered["items"])
    with pytest.raises(ApiError) as exc:
        prov.videos("duolingo", limit=2, min_duration_ms=only + 1, max_duration_ms=only)
    assert exc.value.status == 400
    with pytest.raises(ApiError) as exc:
        prov.videos("duolingo", limit=2, max_duration_ms=-1)
    assert exc.value.status == 400


def test_videos_hashtag_filter_keeps_cursor(monkeypatch):
    import copy

    monkeypatch.delenv("MS_TOKEN", raising=False)
    raws = copy.deepcopy(load("user_videos.json"))
    raws[0]["desc"] = "Chess lessons here #Chess #learn"
    if len(raws) > 1:
        raws[1]["desc"] = "no tags on this one"
    user = _FakeUser(videos=raws)
    api = _FakeApi(user=user)
    prov = TikTokApiProvider(api_factory=lambda: api)
    full = prov.videos("duolingo", limit=2, cursor="1796000000000")
    filtered = prov.videos(
        "duolingo", limit=2, cursor="1796000000000", hashtag="#CHESS"
    )
    assert filtered["next_cursor"] == full["next_cursor"]  # raw page cursor preserved
    assert filtered["count"] == 1
    assert filtered["items"][0]["id"] == full["items"][0]["id"]
    assert "chess" in filtered["items"][0]["hashtags"]
    none = prov.videos(
        "duolingo", limit=2, cursor="1796000000000", hashtag="java"
    )
    assert none["count"] == 0 and none["items"] == []  # honest empty, not 502
    assert none["next_cursor"] == full["next_cursor"]
    with pytest.raises(ApiError) as exc:
        prov.videos("duolingo", limit=2, hashtag="a b")
    assert exc.value.status == 400


def test_short_link_video_resolved_via_injected_resolver(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    canonical = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"
    seen = []
    api = _FakeApi(video=_FakeVideo(info_raw=load("video_detail.json")))
    prov = TikTokApiProvider(
        api_factory=lambda: api,
        short_link_resolver=lambda url: seen.append(url) or canonical,
    )
    out = prov.video("", "https://vt.tiktok.com/abc123/")
    assert seen == ["https://vt.tiktok.com/abc123/"]
    assert api.video_kwargs == {"url": canonical}
    assert out["id"] == "7707108966790221087" and out["likes"] == 101067


def test_short_link_comments_resolved_to_id(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(comments=load("comments.json")))
    prov = TikTokApiProvider(
        api_factory=lambda: api,
        short_link_resolver=lambda url: "https://www.tiktok.com/@techbyrena/video/7707108966790221087",
    )
    result = prov.comments("", "https://vm.tiktok.com/ZMabc/", limit=2)
    assert api.video_kwargs == {"id": "7707108966790221087"}
    assert result["video_id"] == "7707108966790221087" and result["count"] == 2


def test_short_link_resolution_failure_is_502(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)

    def boom(url):
        raise RuntimeError("connection reset")

    api = _FakeApi(video=_FakeVideo(info_raw=load("video_detail.json")))
    prov = TikTokApiProvider(api_factory=lambda: api, short_link_resolver=boom)
    with pytest.raises(ApiError) as exc:
        prov.video("", "https://vt.tiktok.com/abc123/")
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"
    assert api.video_kwargs is None  # upstream never touched


def test_short_link_redirect_without_video_id_is_502(monkeypatch):
    # Redirect to a profile/login page: no /video/<id> anywhere. That is an
    # upstream failure (502), not parse_video_ref's client-facing 400.
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(info_raw=load("video_detail.json")))
    prov = TikTokApiProvider(
        api_factory=lambda: api,
        short_link_resolver=lambda url: "https://www.tiktok.com/@duolingo",
    )
    with pytest.raises(ApiError) as exc:
        prov.video("", "https://vt.tiktok.com/abc123/")
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"
    assert api.video_kwargs is None


def test_short_link_redirect_to_non_tiktok_host_is_502(monkeypatch):
    # A look-alike host carrying /video/<digits> must not be trusted.
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(video=_FakeVideo(info_raw=load("video_detail.json")))
    prov = TikTokApiProvider(
        api_factory=lambda: api,
        short_link_resolver=lambda url: "https://evil.example/@x/video/7707108966790221087",
    )
    with pytest.raises(ApiError) as exc:
        prov.video("", "https://vt.tiktok.com/abc123/")
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"
    assert api.video_kwargs is None


def test_short_link_transcript_uses_resolved_canonical(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    canonical = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"
    seen = []
    srt = "1\n00:00:01,000 --> 00:00:02,000\nhello short link\n"

    def info(url, language="en"):
        seen.append(url)
        return {"subtitles": {"eng-US": [{"ext": "srt", "data": srt}]}, "automatic_captions": {}}

    prov = TikTokApiProvider(
        api_factory=lambda: None,
        subtitle_info=info,
        short_link_resolver=lambda url: canonical,
    )
    out = prov.transcript("", "https://vm.tiktok.com/ZMabc/")
    assert seen == [canonical]
    assert out["video_id"] == "7707108966790221087"
    assert out["source"] == "tiktok-captions"
    assert out["segments"] == [{"start_ms": 1000, "end_ms": 2000, "text": "hello short link"}]


def test_default_short_link_resolver_follows_redirect(monkeypatch):
    import app.tiktok_provider as tp

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def geturl(self):
            return "https://www.tiktok.com/@techbyrena/video/7707108966790221087?lang=en"

    seen = {}

    class FakeOpener:
        def open(self, req, timeout=None):
            seen["url"] = req.full_url
            seen["timeout"] = timeout
            return FakeResp()

    def fake_build_opener(*handlers):
        seen["handlers"] = handlers
        return FakeOpener()

    monkeypatch.setattr(tp.urllib.request, "build_opener", fake_build_opener)
    out = tp._default_resolve_short_link("https://vt.tiktok.com/abc123/")
    assert out.startswith("https://www.tiktok.com/@techbyrena/video/7707108966790221087")
    assert seen["url"] == "https://vt.tiktok.com/abc123/" and seen["timeout"] == 15
    assert isinstance(seen["handlers"][0], tp._ShortLinkRedirectHandler)


def test_short_link_redirect_handler_restricts_hosts():
    import app.tiktok_provider as tp

    handler = tp._ShortLinkRedirectHandler()
    req = tp.urllib.request.Request("https://vt.tiktok.com/abc123/")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/video/123") is None
    assert handler.redirect_request(req, None, 302, "Found", {}, "file:///etc/passwd") is None
    allowed = handler.redirect_request(
        req, None, 302, "Found", {}, "https://www.tiktok.com/@x/video/7707108966790221087"
    )
    assert allowed is not None and allowed.full_url.startswith("https://www.tiktok.com/")


def test_short_link_explicit_id_wins_no_resolution(monkeypatch):
    # parse_video_ref id precedence: a valid id + dead short link must not
    # resolve (or fail) — the id is authoritative, as in the fixture guard.
    monkeypatch.delenv("MS_TOKEN", raising=False)

    def boom(url):
        raise AssertionError("resolver must not run when an id is supplied")

    api = _FakeApi(video=_FakeVideo(info_raw=load("video_detail.json")))
    prov = TikTokApiProvider(api_factory=lambda: api, short_link_resolver=boom)
    out = prov.video("7707108966790221087", "https://vt.tiktok.com/dead/")
    assert out["id"] == "7707108966790221087"
    assert api.video_kwargs == {"url": "https://vt.tiktok.com/dead/"}


def test_profile_invalid_and_generic_errors_are_shaped_502(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    for exc_obj in (_invalid_exc(), RuntimeError("boom")):
        fail1 = _FakeApi(user=_FakeUser(info_exc=exc_obj))
        fail2 = _FakeApi(user=_FakeUser(info_exc=exc_obj))
        factory, calls = _factory_queue([fail1, fail2])
        prov = TikTokApiProvider(api_factory=factory)
        with pytest.raises(ApiError) as exc:
            prov.profile("duolingo")
        assert exc.value.status == 502 and exc.value.error == "upstream_blocked"
        assert calls["n"] == 2


def test_videos_cursor_passed_and_next_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    user = _FakeUser(videos=load("user_videos.json"))
    api = _FakeApi(user=user)
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.videos("duolingo", limit=2, cursor="1796000000000")
    assert user.last_cursor == 1796000000000
    # Full page -> next_cursor is last item create_time as epoch-ms string.
    assert out["next_cursor"] == "1796500000000"
    short = prov.videos("duolingo", limit=5)
    assert short["next_cursor"] is None  # short page exhausts the list


def test_comments_cursor_passed_and_next_cursor(monkeypatch):
    # Comment cursors are offsets/indexes (upstream resp.cursor), not timestamps:
    # a timestamp cursor would make page 2 request a huge offset and return empty.
    monkeypatch.delenv("MS_TOKEN", raising=False)
    video = _FakeVideo(comments=load("comments.json"))
    api = _FakeApi(video=video)
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.comments("7707108966790221087", None, limit=2, cursor="0")
    assert video.last_cursor == 0
    assert out["next_cursor"] == "2"  # start + len(items)
    out2 = prov.comments("7707108966790221087", None, limit=2, cursor=out["next_cursor"])
    assert video.last_cursor == 2  # second page requests offset 2, not an epoch-ms value
    assert out2["next_cursor"] == "4"


def test_session_health_before_and_after_start(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    api = _FakeApi(user=_FakeUser(info_raw=load("user_detail.json")))
    created = []

    def factory():
        created.append(1)
        return api

    prov = TikTokApiProvider(api_factory=factory)
    before = prov.session_health()
    assert before == {"valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
                      "has_browser": False, "started": False}
    assert created == []  # health snapshot must not start a browser session
    prov.profile("duolingo")
    after = prov.session_health()
    assert after["started"] is True and after["valid_sessions"] == 1 and after["has_browser"] is True
    prov.close()
    assert prov.session_health()["started"] is False


def test_videos_next_cursor_carries_raw_max_cursor(monkeypatch):
    monkeypatch.delenv("MS_TOKEN", raising=False)
    raws = load("user_videos.json")
    raws[-1] = {**raws[-1], "max_cursor": 1796599999999}
    api = _FakeApi(user=_FakeUser(videos=raws))
    prov = TikTokApiProvider(api_factory=lambda: api)
    out = prov.videos("duolingo", limit=2)
    assert out["next_cursor"] == "1796599999999"  # raw upstream cursor wins over timestamp fallback
