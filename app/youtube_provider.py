"""Anonymous YouTube provider backed by yt-dlp (no login, no API key).

yt-dlp is already a project dependency (the ``tiktok``/``transcript``
extras). Reads public pages only: channel videos, single video details,
search results, comments (``getcomments``) and caption-derived transcripts.
A blocked/empty upstream yields the shaped error model, never fake data.

The yt-dlp factory is injectable so tests run networkless.
"""
import re
import urllib.parse
from datetime import datetime, timezone

from app.errors import bad_request, not_found, provider_unavailable

_WATCH = "https://www.youtube.com/watch?v={}"


def _iso(ts) -> str | None:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _thumb(info: dict) -> str:
    thumbs = info.get("thumbnails") or []
    if thumbs and isinstance(thumbs[-1], dict):
        return str(thumbs[-1].get("url") or "")
    return str(info.get("thumbnail") or "")


def _video_item(info: dict) -> dict:
    vid = str(info.get("id") or "")
    title = str(info.get("title") or "")
    uploader = str(info.get("uploader") or info.get("channel") or "unknown")
    return {
        "id": vid,
        "url": info.get("webpage_url") or _WATCH.format(vid),
        "author": {"username": str(info.get("uploader_id") or uploader).lstrip("@"), "nickname": uploader},
        "caption": title,
        "hashtags": re.findall(r"#(\w+)", title),
        "likes": int(info.get("like_count") or 0),
        "comments": int(info.get("comment_count") or 0),
        "shares": 0,
        "views": int(info.get("view_count") or 0),
        "duration_ms": int(float(info.get("duration") or 0) * 1000),
        "created_at": _iso(info.get("timestamp") or info.get("release_timestamp")),
        "music": {"title": "", "author": ""},
    }


def _ref_id(video_id, url) -> str:
    if video_id is not None and str(video_id).strip():
        return str(video_id).strip()
    text = str(url or "")
    if "v=" in text:
        return text.split("v=", 1)[1].split("&")[0]
    match = re.search(r"(?:youtu\.be/|/shorts/|/embed/)([\w-]+)", text)
    if match:
        return match.group(1)
    raise bad_request("url must be a youtube.com/youtu.be video link (or pass id)")


class YouTubeProvider:
    """Public YouTube reads through yt-dlp."""

    name = "youtube"

    def __init__(self, ydl_factory=None):
        self._ydl_factory = ydl_factory or self._default_factory

    @staticmethod
    def _default_factory(options=None, **extra):
        import yt_dlp

        return yt_dlp.YoutubeDL({**(options or {}), **extra})

    def session_health(self) -> dict:
        return {
            "valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
            "has_browser": False, "started": False,
        }

    def close(self) -> None:
        return None

    def _extract(self, target: str, **options) -> dict:
        info = None
        try:
            with self._ydl_factory(
                {"quiet": True, "no_warnings": True, "skip_download": True,
                 "extract_flat": False, "noplaylist": True, **options}
            ) as ydl:
                info = ydl.extract_info(target, download=False)
        except Exception as exc:
            raise provider_unavailable(
                f"YouTube request failed ({type(exc).__name__}: {exc}); "
                "the video/channel may be unavailable or rate-limited"
            ) from exc
        if not isinstance(info, dict):
            raise not_found("YouTube returned no data for this target")
        return info

    def profile(self, username: str) -> dict:
        handle = str(username or "").strip().lstrip("@")
        if not handle:
            raise bad_request("username is required")
        info = self._extract(f"https://www.youtube.com/@{handle}")
        channel = str(info.get("channel") or info.get("uploader") or handle)
        return {
            "provider": self.name,
            "username": handle,
            "display_name": channel,
            "bio": str(info.get("description") or ""),
            "avatar_url": _thumb(info),
            "followers": int(info.get("channel_follower_count") or 0),
            "following": 0,
            "likes": 0,
            "video_count": int(info.get("playlist_count") or info.get("channel_video_count") or 0),
            "verified": False,
        }

    def videos(self, username: str, *, limit: int, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms=None, max_duration_ms=None, hashtag=None) -> dict:
        handle = str(username or "").strip().lstrip("@")
        if not handle:
            raise bad_request("username is required")
        offset = 0
        if cursor:
            try:
                offset = int(cursor)
            except ValueError:
                raise bad_request("cursor must be a next_cursor value from a previous page")
        info = self._extract(
            f"https://www.youtube.com/@{handle}/videos",
            extract_flat=True, playlistend=offset + limit,
        )
        entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        page = [_video_item(e) for e in entries[offset:offset + limit]]
        return {
            "provider": self.name,
            "username": handle,
            "count": len(page),
            "next_cursor": str(offset + limit) if len(entries) >= offset + limit else None,
            "items": page,
        }

    def search(self, query: str, *, publish_window: str = "all", sort: str = "most_liked", limit: int = 20, region: str = "US", **kwargs) -> dict:
        if not query or not str(query).strip():
            raise bad_request("q is required")
        info = self._extract(f"ytsearch{limit}:{str(query).strip()}", extract_flat=True)
        entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        items = [_video_item(e) for e in entries[:limit]]
        return {
            "provider": self.name,
            "query": query,
            "publish_window": publish_window,
            "sort": sort,
            "region": region,
            "count": len(items),
            "items": items,
        }

    def video(self, video_id: str, url: str | None) -> dict:
        vid = _ref_id(video_id, url)
        info = self._extract(_WATCH.format(urllib.parse.quote(vid)))
        return {"provider": self.name, **_video_item(info)}

    def comments(self, video_id: str, url: str | None, *, limit: int, cursor: str | None = None, **kwargs) -> dict:
        vid = _ref_id(video_id, url)
        info = self._extract(_WATCH.format(urllib.parse.quote(vid)), getcomments=True)
        raw = [c for c in (info.get("comments") or []) if isinstance(c, dict)]
        offset = int(cursor) if cursor and str(cursor).isdigit() else 0
        page = raw[offset:offset + limit]
        items = [
            {
                "id": str(c.get("id") or ""),
                "author": {
                    "username": str(c.get("author_id") or c.get("author") or "unknown"),
                    "nickname": str(c.get("author") or ""),
                },
                "text": str(c.get("text") or ""),
                "hashtags": re.findall(r"#(\w+)", str(c.get("text") or "")),
                "likes": int(c.get("like_count") or 0),
                "replies": int(c.get("reply_count") or 0),
                "has_replies": bool(c.get("reply_count") or c.get("parent") == "root"),
                "created_at": _iso(c.get("timestamp")),
            }
            for c in page
        ]
        return {
            "provider": self.name,
            "video_id": vid,
            "total_comments": int(info.get("comment_count") or len(raw)),
            "count": len(items),
            "next_cursor": str(offset + limit) if offset + limit < len(raw) else None,
            "items": items,
        }

    def transcript(self, video_id: str, url: str | None, *, language: str = "en", format: str = "json", **kwargs) -> dict:
        post = self.video(video_id, url)
        text = post["caption"]
        segments = []
        start = 0
        for part in re.split(r"(?<=[.!?])\s+", text) if text else []:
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
