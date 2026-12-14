"""YouTube layer tests (networkless, fixture provider)."""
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


def test_youtube_endpoints_listed():
    routes = client.get("/endpoints").json()["endpoints"]
    assert "/free/youtube/search" in routes and "/free/youtube/transcript" in routes


def test_youtube_unknown_provider_503(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_YOUTUBE_PROVIDER", "bogus")
    bogus = TestClient(create_app(), raise_server_exceptions=False)
    r = bogus.get(f"{BASE}/profile", params={"username": "x"})
    assert r.status_code == 503 and r.json()["error"] == "provider_unavailable"
