"""Instagram layer tests (networkless, fixture provider)."""
import json

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.main import app, create_app

client = TestClient(app)
BASE = "/free/instagram"


def run_cli(capsys, *args):
    code = cli.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_instagram_search_is_deterministic_and_shaped():
    r1 = client.get(f"{BASE}/search", params={"q": "istanbul", "limit": 3})
    assert r1.status_code == 200
    body = r1.json()
    assert body["provider"] == "instagram-fixture"
    assert body["query"] == "istanbul"
    assert body["count"] == 3 == len(body["items"])
    for item in body["items"]:
        assert item["url"].startswith("https://www.instagram.com/p/")
        assert {"id", "author", "caption", "likes", "views", "created_at"} <= set(item)
    r2 = client.get(f"{BASE}/search", params={"q": "istanbul", "limit": 3})
    assert r2.json() == body  # deterministic seed


def test_instagram_search_requires_q_and_valid_limit():
    assert client.get(f"{BASE}/search").status_code == 400
    assert client.get(f"{BASE}/search", params={"q": "x", "limit": 21}).status_code == 400


def test_instagram_profile():
    body = client.get(f"{BASE}/profile", params={"username": "@istanbulclips"}).json()
    assert body["provider"] == "instagram-fixture"
    assert body["username"] == "istanbulclips"
    assert body["followers"] > 0
    projected = client.get(
        f"{BASE}/profile", params={"username": "istanbulclips", "fields": "username,followers"}
    ).json()
    assert set(projected) == {"username", "followers"}
    assert client.get(f"{BASE}/profile").status_code == 400


def test_instagram_videos_paginate_without_overlap():
    first = client.get(f"{BASE}/videos", params={"username": "istanbulclips", "limit": 5}).json()
    assert first["provider"] == "instagram-fixture"
    assert first["count"] == 5 and first["next_cursor"]
    second = client.get(
        f"{BASE}/videos",
        params={"username": "istanbulclips", "limit": 5, "cursor": first["next_cursor"]},
    ).json()
    first_ids = {item["id"] for item in first["items"]}
    second_ids = {item["id"] for item in second["items"]}
    assert first_ids and second_ids and not (first_ids & second_ids)


def test_instagram_video_by_url_and_id_agree():
    url = "https://www.instagram.com/p/Cabcdef1234/"
    by_url = client.get(f"{BASE}/video", params={"url": url}).json()
    assert by_url["provider"] == "instagram-fixture"
    assert by_url["id"] == "Cabcdef1234"
    by_id = client.get(f"{BASE}/video", params={"id": "Cabcdef1234"}).json()
    assert by_id == by_url
    reel = client.get(
        f"{BASE}/video", params={"url": "https://www.instagram.com/reel/CXyz987654/"}
    ).json()
    assert reel["id"] == "CXyz987654"
    assert client.get(f"{BASE}/video").status_code == 400


def test_instagram_comments():
    body = client.get(f"{BASE}/comments", params={"id": "Cabcdef1234", "limit": 4}).json()
    assert body["provider"] == "instagram-fixture"
    assert body["video_id"] == "Cabcdef1234"
    assert body["count"] == 4 == len(body["items"])
    assert body["total_comments"] >= 4
    assert body["next_cursor"]
    replies = client.get(
        f"{BASE}/comments", params={"id": "Cabcdef1234", "reply_to": "Cabcdef1234-c1"}
    ).json()
    assert replies["reply_to"] == "Cabcdef1234-c1"


def test_instagram_transcript_is_caption_sourced():
    body = client.get(f"{BASE}/transcript", params={"id": "Cabcdef1234"}).json()
    assert body["provider"] == "instagram-fixture"
    assert body["source"] == "caption"  # honest: captions, not audio transcription
    assert body["segments"]
    assert body["text"] == " ".join(s["text"] for s in body["segments"])
    assert body["segment_count"] == len(body["segments"])


def test_instagram_post_aliases_match_get():
    cases = [
        ("search", {"q": "istanbul", "limit": 3}, {"q": "istanbul", "limit": 3}),
        ("profile", {"username": "istanbulclips"}, {"username": "istanbulclips"}),
        ("videos", {"username": "istanbulclips", "limit": 4}, {"username": "istanbulclips", "limit": 4}),
        ("video", {"id": "Cabcdef1234"}, {"id": "Cabcdef1234"}),
        ("comments", {"id": "Cabcdef1234", "limit": 3}, {"id": "Cabcdef1234", "limit": 3}),
        ("transcript", {"id": "Cabcdef1234"}, {"id": "Cabcdef1234"}),
    ]
    for op, payload, params in cases:
        get_body = client.get(f"{BASE}/{op}", params=params).json()
        post_body = client.post(f"{BASE}/{op}", json=payload).json()
        assert post_body == get_body, op


def test_instagram_post_invalid_body_is_shaped_400():
    r = client.post(f"{BASE}/profile", json={"username": ""})
    assert r.status_code == 400
    assert r.json()["error"] == "bad_request"
    r = client.post(f"{BASE}/search", json={"q": ""})
    assert r.status_code == 400


def test_instagram_routes_listed_in_endpoints():
    routes = client.get("/endpoints").json()["endpoints"]
    for op in ("search", "profile", "videos", "video", "comments", "transcript"):
        assert f"{BASE}/{op}" in routes


def test_cli_instagram_commands(capsys):
    code, out, err = run_cli(capsys, "ig-profile", "--username", "istanbulclips", "--json")
    assert code == 0 and err == ""
    body = json.loads(out)
    assert body["provider"] == "instagram-fixture" and body["username"] == "istanbulclips"

    code, out, err = run_cli(capsys, "ig-search", "--q", "istanbul", "--limit", "2", "--json")
    assert code == 0 and err == ""
    assert json.loads(out)["count"] == 2

    code, out, err = run_cli(capsys, "ig-videos", "--username", "istanbulclips", "--limit", "3", "--json")
    assert code == 0 and err == ""
    assert json.loads(out)["count"] == 3

    code, out, err = run_cli(capsys, "ig-video", "--url", "https://www.instagram.com/p/Cabcdef1234/", "--json")
    assert code == 0 and err == ""
    assert json.loads(out)["id"] == "Cabcdef1234"

    code, out, err = run_cli(capsys, "ig-comments", "--id", "Cabcdef1234", "--limit", "2", "--json")
    assert code == 0 and err == ""
    assert json.loads(out)["count"] == 2

    code, out, err = run_cli(capsys, "ig-transcript", "--id", "Cabcdef1234", "--json")
    assert code == 0 and err == ""
    assert json.loads(out)["source"] == "caption"


def test_cli_instagram_ref_required_is_shaped_400(capsys):
    code, out, err = run_cli(capsys, "ig-video")
    assert code == 1 and out == ""
    body = json.loads(err)
    assert body["code"] == 400 and body["error"] == "bad_request"


def test_mcp_instagram_tools_are_callable(monkeypatch):
    from app import mcp

    monkeypatch.setenv("FREE_SOCIAL_INSTAGRAM_PROVIDER", "fixture")
    monkeypatch.setattr(mcp, "_INSTAGRAM_PROVIDER", None)
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "instagram_profile", "arguments": {"username": "istanbulclips"}},
    })
    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["provider"] == "instagram-fixture"
    assert payload["username"] == "istanbulclips"
    # The lenient Instagram ref parser accepts a bare shortcode over MCP too.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "instagram_video", "arguments": {"id": "Cabcdef1234"}},
    })
    assert json.loads(resp["result"]["content"][0]["text"])["id"] == "Cabcdef1234"


def test_instagram_unknown_provider_returns_503(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_INSTAGRAM_PROVIDER", "bogus")
    # create_app() itself must not raise; the 503 surfaces per request.
    bogus_client = TestClient(create_app(), raise_server_exceptions=False)
    r = bogus_client.get(f"{BASE}/profile", params={"username": "istanbulclips"})
    assert r.status_code == 503
    body = r.json()
    assert body["code"] == 503 and body["error"] == "provider_unavailable"
    assert "instagram" in body["message"]


_PROFILE_JSON = {
    "data": {
        "user": {
            "username": "istanbulclips",
            "full_name": "İstanbul Clips",
            "biography": "fixture bio",
            "profile_pic_url_hd": "https://example.invalid/avatar.jpg",
            "edge_followed_by": {"count": 1234},
            "edge_follow": {"count": 42},
            "is_verified": True,
            "edge_owner_to_timeline_media": {
                "count": 2,
                "edges": [
                    {"node": {
                        "shortcode": "Cabc1",
                        "edge_media_to_caption": {"edges": [{"node": {"text": "ilk gönderi #istanbul"}}]},
                        "edge_liked_by": {"count": 10},
                        "edge_media_to_comment": {"count": 1},
                        "video_view_count": 100,
                        "video_duration": 5.5,
                        "taken_at_timestamp": 1765000000,
                    }},
                    {"node": {"shortcode": "Cabc2"}},
                ],
            },
        },
    },
}

_POST_HTML = (
    '<meta property="og:title" content="istanbulclips on Instagram: &quot;Selam dünya!&quot;">'
    '<meta property="og:description" content="1,234 likes, 5 comments - istanbulclips on December 1, 2026">'
)


def _provider(http_get=None):
    from app.instagram_provider import InstagramProvider

    return InstagramProvider(http_get=http_get)


def _fake_http(profile_json=None, page_html="", fail=None):
    calls = []

    def http_get(url, headers):
        calls.append(url)
        if fail is not None:
            raise fail
        if "/p/" in url:
            return page_html
        return json.dumps(profile_json)

    return http_get, calls


def test_anonymous_provider_profile_and_videos():
    http_get, calls = _fake_http(_PROFILE_JSON)
    prov = _provider(http_get)
    prof = prov.profile("istanbulclips")
    assert prof["provider"] == "instagram"
    assert prof["username"] == "istanbulclips" and prof["followers"] == 1234
    assert prof["following"] == 42 and prof["video_count"] == 2 and prof["verified"] is True
    assert "web_profile_info" in calls[0] and "username=istanbulclips" in calls[0]

    page = prov.videos("istanbulclips", limit=1)
    assert page["count"] == 1 and page["next_cursor"] == "1"
    first = page["items"][0]
    assert first["id"] == "Cabc1"
    assert first["url"] == "https://www.instagram.com/p/Cabc1/"
    assert first["hashtags"] == ["istanbul"] and first["likes"] == 10
    assert first["views"] == 100 and first["duration_ms"] == 5500
    second = prov.videos("istanbulclips", limit=1, cursor=page["next_cursor"])
    assert second["items"][0]["id"] == "Cabc2" and second["next_cursor"] is None


_FEED_JSON = {
    "user": {
        "username": "istanbulclips",
        "full_name": "İstanbul Clips",
        "edge_followed_by": {"count": 7},
    },
    "items": [{
        "code": "Cfeed1",
        "caption": {"text": "feed caption #tag"},
        "like_count": 3,
        "comment_count": 2,
        "view_count": 9,
        "video_duration": 4.0,
        "taken_at": 1765000000,
    }],
}


def test_anonymous_provider_falls_back_to_feed_endpoint():
    # The desktop web_profile_info endpoint is login-walled; the mobile feed
    # endpoint (Instaloader's anonymous fallback) still answers.
    def http_get(url, headers):
        if "web_profile_info" in url:
            return "<html>login wall</html>"
        return json.dumps(_FEED_JSON)

    prov = _provider(http_get)
    prof = prov.profile("istanbulclips")
    assert prof["followers"] == 7 and prof["display_name"] == "İstanbul Clips"
    page = prov.videos("istanbulclips", limit=10)
    item = page["items"][0]
    assert item["id"] == "Cfeed1"
    assert item["likes"] == 3 and item["comments"] == 2 and item["views"] == 9
    assert item["hashtags"] == ["tag"] and item["duration_ms"] == 4000


_BROWSER_HTML = (
    '<script type="application/json">'
    + json.dumps({"require": [{"props": {
        "user": {
            "username": "istanbulclips", "full_name": "İstanbul Clips",
            "follower_count": 99, "following_count": 5, "media_count": 1,
            "biography": "browser bio",
        },
        "xdt_api__v1__feed__user_timeline_graphql_connection": {
            "edges": [{"node": {
                "code": "Cbrowse1", "caption": {"text": "browser caption #b"},
                "like_count": 4, "comment_count": 1, "play_count": 12,
                "video_duration": 2.0, "taken_at": 1765000000,
            }}],
        },
    }}]})
    + "</script>"
)


def test_anonymous_provider_browser_fallback():
    from app.instagram_provider import InstagramProvider

    prov = InstagramProvider(
        http_get=lambda url, headers: "<html>login wall</html>",
        html_get=lambda url: _BROWSER_HTML,
    )
    prof = prov.profile("istanbulclips")
    assert prof["followers"] == 99 and prof["video_count"] == 1
    assert prof["bio"] == "browser bio"
    page = prov.videos("istanbulclips", limit=5)
    item = page["items"][0]
    assert item["id"] == "Cbrowse1"
    assert item["likes"] == 4 and item["comments"] == 1 and item["views"] == 12
    assert item["hashtags"] == ["b"]


def test_anonymous_provider_browser_login_wall():
    from app.errors import ApiError
    from app.instagram_provider import InstagramProvider

    prov = InstagramProvider(
        http_get=lambda url, headers: "<html>login wall</html>",
        html_get=lambda url: "<html>login</html>",
    )
    with pytest.raises(ApiError) as exc:
        prov.profile("istanbulclips")
    assert exc.value.status == 503


def test_anonymous_provider_video_and_transcript():
    http_get, _ = _fake_http(page_html=_POST_HTML)
    prov = _provider(http_get)
    post = prov.video("Cabc1", None)
    assert post["id"] == "Cabc1" and post["author"]["username"] == "istanbulclips"
    assert post["caption"] == "Selam dünya!" and post["likes"] == 1234
    tr = prov.transcript("Cabc1", None)
    assert tr["source"] == "caption"
    assert tr["text"] == "Selam dünya!"


def test_anonymous_provider_login_wall_and_errors(monkeypatch):
    from app import instagram_provider as igp
    from app.errors import ApiError

    # Keep this test networkless: no real browser fallback.
    monkeypatch.setattr(igp, "_playwright_available", lambda: False)

    prov = _provider(_fake_http(page_html="<html>login</html>")[0])
    with pytest.raises(ApiError) as exc:
        prov.video("Cabc1", None)
    assert exc.value.status == 503

    prov = _provider(_fake_http(profile_json={"data": {"user": None}})[0])
    with pytest.raises(ApiError) as exc:
        prov.profile("nobody")
    assert exc.value.status == 404

    prov = _provider(lambda url, headers: "<html>login</html>")
    with pytest.raises(ApiError) as exc:
        prov.profile("istanbulclips")
    assert exc.value.status == 503

    prov = _provider(_fake_http(fail=RuntimeError("boom"))[0])
    with pytest.raises(ApiError) as exc:
        prov.profile("istanbulclips")
    assert exc.value.status == 503

    prov = _provider(_fake_http(_PROFILE_JSON)[0])
    for call in (
        lambda: prov.search("istanbul", publish_window="all", sort="most_liked", limit=5),
        lambda: prov.comments("Cabc1", None, limit=5),
    ):
        with pytest.raises(ApiError) as exc:
            call()
        assert exc.value.status == 503 and "login" in exc.value.message


def test_get_provider_instagram_kind(monkeypatch):
    from app.provider import get_provider

    monkeypatch.setenv("FREE_SOCIAL_INSTAGRAM_PROVIDER", "instagram")
    monkeypatch.setenv("FREE_SOCIAL_CACHE", "off")
    monkeypatch.setenv("FREE_SOCIAL_RATE_LIMIT", "off")
    prov = get_provider(platform="instagram")
    assert prov.name == "instagram"
