#!/usr/bin/env python3
"""yt-dlp live spike for TikTok video / user videos / search / subtitles.

Run: uv run --no-project --with yt-dlp python docs/spikes/spike_ytdlp.py
Prints one JSON object; each call recorded as OK/FAIL with seconds and a
sanitized error (exception class + first 300 chars). Downloads nothing.
"""
import importlib.metadata
import json
import time
import urllib.request

VIDEO_URL = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"
USER_URL = "https://www.tiktok.com/@duolingo"
SEARCH_URL = "https://www.tiktok.com/search?q=duolingo"


def attempt(name, fn):
    start = time.monotonic()
    try:
        out = fn()
        return {"call": name, "status": "OK", "seconds": round(time.monotonic() - start, 1), **out}
    except Exception as e:  # noqa: BLE001 - spike records any failure as evidence
        return {
            "call": name,
            "status": "FAIL",
            "seconds": round(time.monotonic() - start, 1),
            "error_type": type(e).__name__,
            "error": str(e)[:300],
        }


def main() -> None:
    import yt_dlp

    def opts(**extra):
        base = {"quiet": True, "no_warnings": True, "skip_download": True}
        base.update(extra)
        return base

    def video():
        with yt_dlp.YoutubeDL(opts(writesubtitles=True, writeautomaticsub=True)) as ydl:
            info = ydl.extract_info(VIDEO_URL, download=False)
        subs = info.get("subtitles") or {}
        auto = info.get("automatic_captions") or {}
        return {
            "id": info.get("id"),
            "extractor": info.get("extractor"),
            "like_count": info.get("like_count"),
            "view_count": info.get("view_count"),
            "comment_count": info.get("comment_count"),
            "duration": info.get("duration"),
            "subtitle_langs": sorted(subs.keys()),
            "automatic_caption_langs_sample": sorted(auto.keys())[:5],
        }

    def user():
        with yt_dlp.YoutubeDL(opts(extract_flat=True, playlistend=3)) as ydl:
            info = ydl.extract_info(USER_URL, download=False)
        entries = info.get("entries") or []
        return {
            "_type": info.get("_type"),
            "extractor": info.get("extractor"),
            "entry_count": len(entries),
            "first_ids": [e.get("id") for e in entries[:3]],
        }

    def search():
        with yt_dlp.YoutubeDL(opts(extract_flat=True, playlistend=3)) as ydl:
            info = ydl.extract_info(SEARCH_URL, download=False)
        return {"_type": info.get("_type"), "extractor": info.get("extractor")}

    def user_profile_nonflat():
        with yt_dlp.YoutubeDL(opts()) as ydl:
            info = ydl.extract_info(USER_URL, download=False)
        return {
            "_type": info.get("_type"),
            "extractor": info.get("extractor"),
            "has_follower_count": "follower_count" in info,
            "has_description": "description" in info,
            "entry_count": len(info.get("entries") or []),
        }

    def comments():
        with yt_dlp.YoutubeDL(opts(write_comments=True)) as ydl:
            info = ydl.extract_info(VIDEO_URL, download=False)
        return {
            "n_comments": len(info.get("comments") or []),
            "comment_count_field": info.get("comment_count"),
        }

    def subtitle_content():
        with yt_dlp.YoutubeDL(
            opts(writesubtitles=True, writeautomaticsub=True, sub_langs=["eng-US"], sub_format="vtt/best")
        ) as ydl:
            info = ydl.extract_info(VIDEO_URL, download=False)
        req = (info.get("requested_subtitles") or {}).get("eng-US") or {}
        url = req.get("url")
        if not url:
            return {"subtitle_url_present": False}
        req2 = urllib.request.Request(url, headers={"User-Agent": "research-spike/1"})
        with urllib.request.urlopen(req2, timeout=30) as resp:
            body = resp.read(200_000).decode("utf-8", "replace")
            return {
                "subtitle_url_present": True,
                "http_status": resp.status,
                "bytes_read_capped": len(body.encode("utf-8")),
                "starts_with_webvtt": body.lstrip().startswith("WEBVTT"),
                "line_count_capped": body.count("\n") + 1,
            }

    results = [
        attempt("video", video),
        attempt("user_videos", user),
        attempt("user_profile_nonflat", user_profile_nonflat),
        attempt("comments", comments),
        attempt("subtitle_content", subtitle_content),
        attempt("search", search),
    ]
    print(
        json.dumps(
            {
                "tool": "yt-dlp",
                "version": importlib.metadata.version("yt-dlp"),
                "video_url": VIDEO_URL,
                "user_url": USER_URL,
                "search_url": SEARCH_URL,
                "results": results,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
