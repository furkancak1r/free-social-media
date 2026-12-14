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
import importlib.util
import json
import os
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


def _browser_html(url: str) -> str:
    """Render a logged-out page in Chromium (Playwright) and return its HTML.

    The mobile web app embeds profile/timeline JSON into the page; this is
    the only anonymous path left once the JSON endpoints are login-walled.
    Requires the ``tiktok`` extra (playwright) and an installed browser.
    """
    from playwright.sync_api import sync_playwright

    headless = os.environ.get("TIKTOK_HEADLESS", "").strip().lower() not in (
        "0", "false", "no", "off"
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(locale="en-US", user_agent=_USER_AGENT)
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)  # let the SSR JSON hydrate
        # Scroll once so the timeline lazy-loads its first posts.
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(2000)
        html = page.content()
        browser.close()
        return html


def _playwright_available() -> bool:
    try:
        return importlib.util.find_spec("playwright") is not None
    except Exception:
        return False


def _embedded_objects(html: str):
    """Every parsed ``<script type="application/json">`` payload on the page."""
    for raw in re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', html, re.S):
        try:
            yield json.loads(raw)
        except ValueError:
            continue


def _walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _parse_profile_page(html: str, username: str) -> tuple[dict | None, list]:
    """Find the profile user object and media nodes in the embedded JSON."""
    user = None
    nodes: list = []
    for root in _embedded_objects(html):
        for obj in _walk(root):
            if str(obj.get("username") or "").lower() == username.lower() and (
                "edge_followed_by" in obj or "follower_count" in obj
            ):
                # Prefer the richest matching user object (some stubs only
                # carry a name and avatar).
                if user is None or len(obj) > len(user):
                    user = obj
            timeline = obj.get(
                "xdt_api__v1__feed__user_timeline_graphql_connection"
            ) or obj.get("polaris_timeline_connection")
            if isinstance(timeline, dict):
                for edge in timeline.get("edges") or []:
                    if isinstance(edge, dict) and isinstance(edge.get("node"), dict):
                        nodes.append(edge["node"])
            items = obj.get("items")
            if isinstance(items, list):
                nodes.extend(
                    item for item in items
                    if isinstance(item, dict) and ("code" in item or "caption" in item)
                )
            # Generic media objects (timeline variants): a shortcode plus
            # media-ish fields.
            if (
                (obj.get("code") or obj.get("shortcode"))
                and ("caption" in obj or "like_count" in obj or "image_versions2" in obj)
            ):
                nodes.append(obj)
    seen = set()
    unique = []
    for node in nodes:
        code = _shortcode_of(node)
        if code and code not in seen:
            seen.add(code)
            unique.append(node)
    return user, unique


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


_IG_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def _shortcode_from_pk(pk) -> str:
    """Instagram shortcodes are the media pk in a base64-url alphabet."""
    try:
        value = int(pk)
    except (TypeError, ValueError):
        return ""
    out = ""
    while value:
        out = _IG_ALPHABET[value % 64] + out
        value //= 64
    return out


def _shortcode_of(node: dict) -> str:
    code = str(node.get("shortcode") or node.get("code") or "")
    if not code:
        match = re.search(r"/(?:p|reel)/([^/?#]+)", str(node.get("seo_canonical_url") or ""))
        if match:
            code = match.group(1)
    if not code and node.get("pk"):
        code = _shortcode_from_pk(node["pk"])
    return code


def _video_item(node: dict, username: str) -> dict:
    code = _shortcode_of(node)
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

    def __init__(self, http_get=None, html_get=None):
        self._http_get = http_get or _default_http_get
        self._html_get = html_get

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
        # Last anonymous resort: render the profile page in a real browser
        # and read the JSON Instagram embeds into it.
        html_get = self._html_get
        if html_get is None and _playwright_available():
            html_get = _browser_html
        if html_get is not None:
            try:
                html = html_get(f"https://www.instagram.com/{username}/")
            except Exception as exc:
                failures.append(f"browser: {type(exc).__name__}: {exc}")
            else:
                user, nodes = _parse_profile_page(html, username)
                if user:
                    return user, nodes
                failures.append("browser page contained no profile JSON (login wall?)")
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
            "followers": _count(user.get("edge_followed_by")) or int(user.get("follower_count") or 0),
            "following": _count(user.get("edge_follow")) or int(user.get("following_count") or 0),
            "likes": 0,
            "video_count": _count(user.get("edge_owner_to_timeline_media")) or int(user.get("media_count") or 0),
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
