"""Anonymous X (Twitter) provider: no login, no API key, no cloud.

X gives logged-out clients very little. What is anonymously readable is a
single post through the public oEmbed endpoint (author + text); everything
else (profile timeline, search, replies) needs a login or an API key and
returns an honest shaped 503 instead of fabricated data.

The HTTP transport is injectable so tests run networkless.
"""
import html
import json
import re
import urllib.parse
import urllib.request

from app.errors import bad_request, provider_unavailable

_OEMBED_URL = "https://publish.twitter.com/oembed?url={}"
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def _default_http_get(url: str, headers: dict) -> str:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace")


def _status_id(item_id, url) -> str:
    if item_id is not None and str(item_id).strip():
        return str(item_id).strip()
    match = re.search(r"/status(?:es)?/(\d+)", str(url or ""))
    if match:
        return match.group(1)
    if url and str(url).strip().isdigit():
        return str(url).strip()
    raise bad_request("url must be an x.com/twitter.com status link (or pass id)")


def _strip_html(value: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", str(value or ""))
    text = re.sub(r"</p>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip().strip("—").strip()


class XProvider:
    """Logged-out X reads with honest degradation."""

    name = "x"

    def __init__(self, http_get=None):
        self._http_get = http_get or _default_http_get

    def session_health(self) -> dict:
        return {
            "valid_sessions": 0,
            "total_sessions": 0,
            "invalid_sessions": 0,
            "has_browser": False,
            "started": False,
        }

    def close(self) -> None:
        return None

    def video(self, video_id: str, url: str | None) -> dict:
        status_id = _status_id(video_id, url)
        target = urllib.parse.quote(f"https://twitter.com/i/status/{status_id}", safe="")
        try:
            raw = self._http_get(_OEMBED_URL.format(target), {"User-Agent": _USER_AGENT})
        except Exception as exc:
            raise provider_unavailable(
                f"X request failed ({type(exc).__name__}: {exc}); anonymous access may be rate-limited"
            ) from exc
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise provider_unavailable(
                "X returned a non-JSON response (login wall or bot check)"
            ) from exc
        author = str(data.get("author_name") or "unknown")
        handle = ""
        match = re.search(r"(?:twitter|x)\.com/([^/?#]+)", str(data.get("author_url") or ""))
        if match:
            handle = match.group(1)
        text = _strip_html(data.get("html", ""))
        return {
            "provider": self.name,
            "id": status_id,
            "url": f"https://x.com/i/status/{status_id}",
            "author": {"username": handle or author, "nickname": author},
            "caption": text,
            "hashtags": re.findall(r"#(\w+)", text),
            "likes": 0,
            "comments": 0,
            "shares": 0,
            "views": 0,
            "duration_ms": 0,
            "created_at": None,
            "music": {"title": "", "author": ""},
        }

    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", **kwargs) -> dict:
        post = self.video(video_id, url)
        segments = []
        start = 0
        for part in re.split(r"(?<=[.!?])\s+", post["caption"]) if post["caption"] else []:
            end = start + max(1000, len(part) * 60)
            segments.append({"start_ms": start, "end_ms": end, "text": part})
            start = end + 200
        return {
            "provider": self.name,
            "video_id": post["id"],
            "source": "caption",
            "language": language,
            "text": " ".join(s["text"] for s in segments),
            "segments": segments,
            "segment_count": len(segments),
        }

    def _login_required(self, what: str):
        raise provider_unavailable(
            f"X {what} requires a login or API key; anonymous mode supports video/transcript only"
        )

    def search(self, query: str, **_kwargs) -> dict:
        self._login_required("search")

    def profile(self, username: str) -> dict:
        self._login_required("profiles")

    def videos(self, username: str, **_kwargs) -> dict:
        self._login_required("timelines")

    def comments(self, video_id: str, url: str | None, **_kwargs) -> dict:
        self._login_required("replies")
