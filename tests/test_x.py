"""X (Twitter) layer tests (networkless, fixture provider)."""
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app, create_app

client = TestClient(app)
BASE = "/free/x"


def test_x_fixture_routes():
    prof = client.get(f"{BASE}/profile", params={"username": "istanbulclips"}).json()
    assert prof["provider"] == "x-fixture" and prof["username"] == "istanbulclips"
    posts = client.get(f"{BASE}/videos", params={"username": "istanbulclips", "limit": 3}).json()
    assert posts["provider"] == "x-fixture" and posts["count"] == 3
    assert posts["items"][0]["url"].startswith("https://x.com/i/status/")
    post = client.get(f"{BASE}/video", params={"url": "https://x.com/i/status/Cabcdef1234"}).json()
    assert post["id"] == "Cabcdef1234"
    comments = client.get(f"{BASE}/comments", params={"id": "Cabcdef1234", "limit": 2}).json()
    assert comments["count"] == 2
    tr = client.get(f"{BASE}/transcript", params={"id": "Cabcdef1234"}).json()
    assert tr["source"] == "caption"
    search = client.get(f"{BASE}/search", params={"q": "istanbul", "limit": 2}).json()
    assert search["count"] == 2 and search["provider"] == "x-fixture"


def test_cli_x_commands(capsys):
    import json

    from app import cli

    code = cli.main(["x-profile", "--username", "istanbulclips", "--json"])
    captured = capsys.readouterr()
    assert code == 0 and captured.err == ""
    body = json.loads(captured.out)
    assert body["provider"] == "x-fixture" and body["username"] == "istanbulclips"
    code = cli.main(["x-video", "--url", "https://x.com/i/status/Cabcdef1234", "--json"])
    captured = capsys.readouterr()
    assert code == 0 and json.loads(captured.out)["id"] == "Cabcdef1234"


def test_x_endpoints_listed():
    routes = client.get("/endpoints").json()["endpoints"]
    assert "/free/x/search" in routes and "/free/x/transcript" in routes


def test_x_provider_oembed_video_and_transcript():
    from app.x_provider import XProvider

    calls = []

    def http_get(url, headers):
        calls.append(url)
        return json.dumps({
            "author_name": "Furkan Çakır",
            "author_url": "https://twitter.com/furkancakir",
            "html": '<blockquote class="twitter-tweet"><p lang="tr">Merhaba dünya! #test</p>&mdash;</blockquote>',
        })

    prov = XProvider(http_get=http_get)
    post = prov.video("12345", None)
    assert post["id"] == "12345" and post["author"]["username"] == "furkancakir"
    assert post["caption"] == "Merhaba dünya! #test"
    assert post["hashtags"] == ["test"]
    assert "oembed" in calls[0]
    tr = prov.transcript("12345", None)
    assert tr["source"] == "caption" and tr["text"] == "Merhaba dünya! #test"


def test_x_provider_login_walled_ops_and_errors():
    from app.errors import ApiError
    from app.x_provider import XProvider

    prov = XProvider(http_get=lambda url, headers: "<html>login</html>")
    with pytest.raises(ApiError) as exc:
        prov.video("12345", None)
    assert exc.value.status == 503

    prov = XProvider(http_get=lambda url, headers: json.dumps({"author_name": "a", "html": "<p>x</p>"}))
    for call in (
        lambda: prov.profile("someone"),
        lambda: prov.search("q", publish_window="all", sort="most_liked", limit=5),
        lambda: prov.videos("someone", limit=5),
        lambda: prov.comments("12345", None, limit=5),
    ):
        with pytest.raises(ApiError) as exc:
            call()
        assert exc.value.status == 503


def test_x_unknown_provider_503(monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_X_PROVIDER", "bogus")
    bogus = TestClient(create_app(), raise_server_exceptions=False)
    r = bogus.get(f"{BASE}/profile", params={"username": "x"})
    assert r.status_code == 503 and r.json()["error"] == "provider_unavailable"
