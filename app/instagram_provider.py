"""Anonymous Instagram provider (no login, no API key, no cloud).

Reads only what Instagram serves to logged-out visitors:

  - profile/videos: the public ``web_profile_info`` JSON endpoint (the
    same path Instaloader uses anonymously, with the public web app id)
  - video/transcript: Open Graph tags of the public post page

Anything behind a login wall (comments, search) returns an honest shaped
503 instead of fabricated data. Datacenter IPs are usually served the
login wall; residential IPs work but are rate-limited (anonymously
verified by the Instaloader and 2scraper projects, 2026). No proxy, no
account rotation: a blocked request is reported, never bypassed.

The HTTP transport is injectable so tests run networkless.
"""
import html as _html
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from app.errors import ApiError, bad_request, not_found, provider_unavailable
from app.provider import _extract_hashtags, parse_cursor

_APP_ID = "936619743392459"
_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_PROFILE_URLS = (
    # Desktop web endpoint first, then the mobile feed endpoint Instaloader
    # falls back to for logged-out profile/post reads.
    "https://www.instagram.com/api/v1/users/web_profile_info/?username={}",
    "https://www.instagram.com/api/v1/feed/user/{}/username/",
)
_POST_URL = "https://www.instagram.com/p/{}/"


def _default_http_get(url: str, headers: dict) -> str:
    """GET a URL as text; curl_cffi when installed (browser TLS), else urllib."""
    try:
        from curl_cffi import requests as curl_requests
    except Exception:
        curl_requests = None
    if curl_requests is not None:
        return curl_requests.get(url, headers=headers, impersonate="chrome", timeout=30).text
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", "replace")


def _iso(ts) -> str | None:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _caption(node: dict) -> str:
    edges = ((node.get("edge_media_to_caption") or {}).get("edges")) or []
    if edges:
        return str(((edges[0] or {}).get("node") or {}).get("text") or "")
    caption = node.get("caption")
    if isinstance(caption, dict):
        return str(caption.get("text") or "")
    return str(caption or "")


def _count(container) -> int:
    if isinstance(container, dict):
        try:
            return int(container.get("count") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def _video_item(node: dict, username: str) -> dict:
    code = str(node.get("shortcode") or node.get("code") or "")
    caption = _caption(node)
    likes = max(
        _count(node.get("edge_liked_by")),
        _count(node.get("edge_media_preview_like")),
        int(node.get("like_count") or 0),
    )
    duration = node.get("video_duration")
    views = node.get("video_view_count") or node.get("play_count") or node.get("view_count") or 0
    return {
        "id": code,
        "url": _POST_URL.format(code),
        "author": {"username": username, "nickname": username},
        "caption": caption,
        "hashtags": _extract_hashtags(caption),
        "likes": likes,
        "comments": max(_count(node.get("edge_media_to_comment")), int(node.get("comment_count") or 0)),
        "shares": 0,
        "views": int(views or 0),
        "duration_ms": int(float(duration) * 1000) if duration else 0,
        "created_at": _iso(node.get("taken_at_timestamp") or node.get("taken_at")),
        "music": {"title": "", "author": ""},
    }


class InstagramProvider:
    """Logged-out Instagram reads with honest degradation."""

    name = "instagram"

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

    # -- transport -------------------------------------------------------
    def _get_text(self, url: str, headers: dict) -> str:
        try:
            return self._http_get(url, headers)
        except Exception as exc:
            raise provider_unavailable(
                f"Instagram request failed ({type(exc).__name__}: {exc}); "
                "anonymous access may be rate-limited"
            ) from exc

    def _get_json(self, url: str) -> dict:
        text = self._get_text(url, {"X-IG-App-ID": _APP_ID, "User-Agent": _USER_AGENT})
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise provider_unavailable(
                "Instagram returned a non-JSON response (login wall or bot check); "
                "a residential IP or a logged-in profile may be required"
            ) from exc
        if not isinstance(data, dict):
            raise provider_unavailable("Instagram returned an unexpected payload")
        return data

    @staticmethod
    def _username(value) -> str:
        username = str(value or "").strip().lstrip("@")
        if not username:
            raise bad_request("username is required")
        return username

    @staticmethod
    def _shortcode(item_id, url) -> str:
        if item_id is not None and str(item_id).strip():
            return str(item_id).strip()
        text = str(url or "").strip()
        marker = "/p/" if "/p/" in text else "/reel/" if "/reel/" in text else None
        if marker is None:
            raise bad_request("url must be an instagram /p/ or /reel/ link (or pass id)")
        code = text.split(marker, 1)[1].split("/", 1)[0].split("?", 1)[0]
        if not code:
            raise bad_request("could not parse shortcode from url")
        return code

    # -- profile / videos ------------------------------------------------
    def _fetch(self, username) -> tuple[dict, list]:
        """Profile user dict plus media nodes from the first source that answers."""
        username = self._username(username)
        quoted = urllib.parse.quote(username)
        failures = []
        saw_json = False
        for url in _PROFILE_URLS:
            try:
                data = self._get_json(url.format(quoted))
            except ApiError as exc:
                failures.append(exc.message)
                continue
            saw_json = True
            user = data.get("user")
            if not isinstance(user, dict) and isinstance(data.get("data"), dict):
                user = data["data"].get("user")
            if not isinstance(user, dict) or not user.get("username"):
                continue
            items = data.get("items")
            if isinstance(items, list):
                return user, [i for i in items if isinstance(i, dict)]
            edges = ((user.get("edge_owner_to_timeline_media") or {}).get("edges")) or []
            return user, [e.get("node") or {} for e in edges if isinstance(e, dict)]
        if saw_json:
            raise not_found(f"Instagram profile not found: {username}")
        raise provider_unavailable(
            "Instagram blocked anonymous access on every endpoint "
            f"({'; '.join(failures)}); a logged-in profile may be required"
        )

    def profile(self, username: str) -> dict:
        user, _nodes = self._fetch(username)
        return {
            "provider": self.name,
            "username": str(user.get("username") or ""),
            "display_name": str(user.get("full_name") or ""),
            "bio": str(user.get("biography") or ""),
            "avatar_url": str(user.get("profile_pic_url_hd") or user.get("profile_pic_url") or ""),
            "followers": _count(user.get("edge_followed_by")),
            "following": _count(user.get("edge_follow")),
            "likes": 0,
            "video_count": _count(user.get("edge_owner_to_timeline_media")),
            "verified": bool(user.get("is_verified")),
        }

    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        user, nodes = self._fetch(username)
        username = str(user.get("username") or "")
        universe = [_video_item(node, username) for node in nodes]
        offset = parse_cursor(cursor)
        page = universe[offset:offset + limit]
        next_cursor = str(offset + limit) if offset + limit < len(universe) else None
        return {
            "provider": self.name,
            "username": username,
            "count": len(page),
            "next_cursor": next_cursor,
            "items": page,
        }

    # -- single post -----------------------------------------------------
    def video(self, video_id: str, url: str | None) -> dict:
        code = self._shortcode(video_id, url)
        page = self._get_text(_POST_URL.format(code), {"User-Agent": _USER_AGENT})
        meta = {
            key: _html.unescape(value)
            for key, value in re.findall(r'<meta property="(og:[a-z:]+)" content="([^"]*)"', page)
        }
        title = meta.get("og:title", "")
        if not title or "login" in title.lower():
            raise provider_unavailable(
                "Instagram served the login wall for this post; "
                "anonymous access may be rate-limited from this IP"
            )
        author = title.split(" on Instagram", 1)[0].strip() or "unknown"
        caption = ""
        match = re.search(r'on Instagram: "?(.*?)"?$', title, re.S)
        if match:
            caption = match.group(1)
        description = meta.get("og:description", "")
        likes = 0
        like_match = re.search(r"([\d.,]+[KMB]?) likes", description, re.I)
        if like_match:
            likes = _human_number(like_match.group(1))
        return {
            "provider": self.name,
            "id": code,
            "url": _POST_URL.format(code),
            "author": {"username": author, "nickname": author},
            "caption": caption,
            "hashtags": _extract_hashtags(caption),
            "likes": likes,
            "comments": 0,
            "shares": 0,
            "views": 0,
            "duration_ms": 0,
            "created_at": None,
            "music": {"title": "", "author": ""},
        }

    # -- transcript ------------------------------------------------------
    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", from_ms: int | None = None, to_ms: int | None = None, max_chars: int | None = None, whisper_model: str | None = None, translate=None, word_timestamps=False, merge_gap_ms: int | None = None, vad_filter=False, min_segment_chars: int | None = None, dedupe_segments=False) -> dict:
        post = self.video(video_id, url)
        text = post["caption"]
        segments = []
        start = 0
        for part in re.split(r"(?<=[.!?])\s+", text.strip()) if text.strip() else []:
            end = start + max(1000, len(part) * 60)
            segments.append({"start_ms": start, "end_ms": end, "text": part})
            start = end + 200
        result = {
            "provider": self.name,
            "video_id": post["id"],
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

    # -- login-walled operations ------------------------------------------
    def search(self, query: str, **_kwargs) -> dict:
        raise provider_unavailable(
            "Instagram search requires a login; anonymous mode supports "
            "profile/videos/video/transcript only"
        )

    def comments(self, video_id: str, url: str | None, **_kwargs) -> dict:
        raise provider_unavailable(
            "Instagram comments require a login; anonymous mode supports "
            "profile/videos/video/transcript only"
        )


def _human_number(raw: str) -> int:
    """'1.2K'/'3,4M' -> int (best effort, 0 on nonsense)."""
    text = str(raw or "").strip().upper().replace(",", "")
    try:
        if text.endswith("K"):
            return int(float(text[:-1]) * 1_000)
        if text.endswith("M"):
            return int(float(text[:-1]) * 1_000_000)
        if text.endswith("B"):
            return int(float(text[:-1]) * 1_000_000_000)
        return int(float(text))
    except ValueError:
        return 0
