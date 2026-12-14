"""YouTube layer tests (networkless, fixture provider)."""
import pytest
from fastapi.testclient import TestClient

from app.main import app, create_app

client = TestClient(app)
BASE = "/free/youtube"


def test_youtube_fixture_routes():
    prof = client.get(f"{BASE}/profile", params={"username": "istanbulclips"}).json()
    assert prof["provider"] == "youtube-fixture" and prof["username"] == "istanbulclips"
    posts = client.get(f"{BASE}/videos", params={"username": "istanbulclips", "limit": 3}).json()
    assert posts["provider"] == "youtube-fixture" and posts["count"] == 3
    assert posts["items"][0]["url"].startswith("https://www.youtube.com/watch?v=")
    post = client.get(f"{BASE}/video", params={"url": "https://www.youtube.com/watch?v=Cabcdef1234"}).json()
    assert post["id"] == "Cabcdef1234"
    comments = client.get(f"{BASE}/comments", params={"id": "Cabcdef1234", "limit": 2}).json()
    assert comments["count"] == 2
    tr = client.get(f"{BASE}/transcript", params={"id": "Cabcdef1234"}).json()
    assert tr["source"] == "caption"
    search = client.get(f"{BASE}/search", params={"q": "istanbul", "limit": 2}).json()
    assert search["count"] == 2 and search["provider"] == "youtube-fixture"


def test_cli_youtube_commands(capsys):
    import json

    from app import cli

    code = cli.main(["yt-profile", "--username", "istanbulclips", "--json"])
    captured = capsys.readouterr()
    assert code == 0 and captured.err == ""
    body = json.loads(captured.out)
    assert body["provider"] == "youtube-fixture" and body["username"] == "istanbulclips"
    code = cli.main(["yt-video", "--url", "https://youtu.be/Cabcdef1234", "--json"])
    captured = capsys.readouterr()
    assert code == 0 and json.loads(captured.out)["id"] == "Cabcdef1234"


class _FakeYDL:
    def __init__(self, info):
        self.info = info
        self.targets = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, target, download=False):
        self.targets.append(target)
        if isinstance(self.info, Exception):
            raise self.info
        return self.info


def _provider(info):
    from app.youtube_provider import YouTubeProvider

    created = []

    def factory(options):
        ydl = _FakeYDL(info)
        created.append(ydl)
        return ydl

    return YouTubeProvider(ydl_factory=factory), created


def test_youtube_provider_video_and_transcript():
    info = {
        "id": "vid123", "title": "Harika video #test", "uploader": "Kanal",
        "uploader_id": "@kanal", "like_count": 5, "comment_count": 2,
        "view_count": 100, "duration": 12.5, "timestamp": 1765000000,
    }
    prov, created = _provider(info)
    post = prov.video("vid123", None)
    assert post["provider"] == "youtube" and post["id"] == "vid123"
    assert post["author"]["username"] == "kanal" and post["author"]["nickname"] == "Kanal"
    assert post["hashtags"] == ["test"] and post["duration_ms"] == 12500
    assert created[0].targets == ["https://www.youtube.com/watch?v=vid123"]
    tr = prov.transcript("vid123", None)
    assert tr["source"] == "caption" and tr["text"] == "Harika video #test"


def test_youtube_provider_lists_profile_comments_and_search():
    entries = [{"id": f"v{i}", "title": f"video {i}", "uploader": "Kanal"} for i in range(4)]
    prov, _ = _provider({"entries": entries, "channel": "Kanal", "channel_follower_count": 7})
    profile = prov.profile("kanal")
    assert profile["followers"] == 7 and profile["display_name"] == "Kanal"
    page1 = prov.videos("kanal", limit=2)
    assert [i["id"] for i in page1["items"]] == ["v0", "v1"]
    assert page1["next_cursor"] == "2"
    page2 = prov.videos("kanal", limit=2, cursor="2")
    assert [i["id"] for i in page2["items"]] == ["v2", "v3"]
    search = prov.search("test", limit=2)
    assert search["count"] == 2 and search["items"][0]["id"] == "v0"


def test_youtube_provider_comments_and_errors():
    from app.errors import ApiError

    info = {
        "id": "vid123", "title": "t", "uploader": "Kanal",
        "comment_count": 1,
        "comments": [{
            "id": "c1", "author": "Yorumcu", "author_id": "uid1",
            "text": "güzel #video", "like_count": 3, "reply_count": 1,
            "timestamp": 1765000000,
        }],
    }
    prov, _ = _provider(info)
    comments = prov.comments("vid123", None, limit=10)
    assert comments["count"] == 1 and comments["items"][0]["hashtags"] == ["video"]

    prov, _ = _provider(RuntimeError("blocked"))
    with pytest.raises(ApiError) as exc:
        prov.video("vid123", None)
    assert exc.value.status == 503


def test_youtube_endpoints_listed():
    routes = client.get("/endpoints").json()["endpoints"]
    assert "/free/youtube/search" in routes and "/free/youtube/transcript" in routes


def test_youtube_unknown_provider_503(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_YOUTUBE_PROVIDER", "bogus")
    bogus = TestClient(create_app(), raise_server_exceptions=False)
    r = bogus.get(f"{BASE}/profile", params={"username": "x"})
    assert r.status_code == 503 and r.json()["error"] == "provider_unavailable"
