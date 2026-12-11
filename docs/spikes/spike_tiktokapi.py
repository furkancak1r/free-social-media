#!/usr/bin/env python3
"""TikTokApi + Playwright live spike (profile/videos/video/comments/search).

Run: uv run --no-project --with TikTokApi python docs/spikes/spike_tiktokapi.py
Optional env MS_TOKEN is read but NEVER printed. Each call is recorded
independently as OK/FAIL with seconds and sanitized error.
Also records which search methods the installed version exposes, to test
the claim that only user search is supported.
"""
import asyncio
import importlib.metadata
import inspect
import json
import os
import time

USERNAME = "duolingo"
VIDEO_URL = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"
VIDEO_ID = "7707108966790221087"


async def attempt(name, coro_fn):
    start = time.monotonic()
    try:
        out = await coro_fn()
        summary = out
        if isinstance(out, list):
            summary = {"count": len(out)}
        elif isinstance(out, dict):
            summary = {"keys_sample": sorted(out.keys())[:10]}
        else:
            summary = {"type": type(out).__name__}
        return {"call": name, "status": "OK", "seconds": round(time.monotonic() - start, 1), "result": summary}
    except Exception as e:  # noqa: BLE001 - spike records any failure as evidence
        return {
            "call": name,
            "status": "FAIL",
            "seconds": round(time.monotonic() - start, 1),
            "error_type": type(e).__name__,
            "error": str(e)[:300],
        }


async def attempt_gen(name, gen_fn, limit=3):
    """Consume an async generator (user.videos / video.comments / search.*)."""
    start = time.monotonic()
    count = 0
    first_keys = None
    try:
        async for item in gen_fn():
            count += 1
            if first_keys is None and isinstance(item, dict):
                first_keys = sorted(item.keys())[:10]
            if count >= limit:
                break
        return {
            "call": name,
            "status": "OK",
            "seconds": round(time.monotonic() - start, 1),
            "result": {"count": count, "first_keys_sample": first_keys},
        }
    except Exception as e:  # noqa: BLE001 - spike records any failure as evidence
        return {
            "call": name,
            "status": "FAIL",
            "seconds": round(time.monotonic() - start, 1),
            "error_type": type(e).__name__,
            "error": str(e)[:300],
            "result_before_failure": {"count": count},
        }


async def main() -> None:
    from TikTokApi import TikTokApi

    results = []
    search_methods = []
    session_seconds = None
    async with TikTokApi() as api:
        start = time.monotonic()
        ms_tokens = [os.environ["MS_TOKEN"]] if os.environ.get("MS_TOKEN") else None
        try:
            await api.create_sessions(
                num_sessions=1, sleep_after=3, ms_tokens=ms_tokens, browser="chromium"
            )
            session_seconds = round(time.monotonic() - start, 1)
        except Exception as e:  # noqa: BLE001
            results.append(
                {
                    "call": "create_sessions",
                    "status": "FAIL",
                    "seconds": round(time.monotonic() - start, 1),
                    "error_type": type(e).__name__,
                    "error": str(e)[:300],
                }
            )
            session_seconds = round(time.monotonic() - start, 1)

        try:
            search_methods = sorted(
                n
                for n, f in inspect.getmembers(api.search)
                if callable(f) and not n.startswith("_")
            )
        except Exception:  # noqa: BLE001
            search_methods = []

        user = api.user(username=USERNAME)
        results.append(await attempt("user_info", lambda: user.info()))
        results.append(await attempt_gen("user_videos", lambda: user.videos(count=3)))
        # url= is the documented form; id= is attempted too to record its actual error.
        results.append(await attempt("video_info_url", lambda: api.video(url=VIDEO_URL).info()))
        results.append(await attempt("video_info_id", lambda: api.video(id=VIDEO_ID).info()))
        video = api.video(url=VIDEO_URL)
        results.append(await attempt_gen("video_comments", lambda: video.comments(count=3)))
        results.append(await attempt_gen("search_users", lambda: api.search.users("duolingo", count=3)))
        results.append(
            await attempt_gen("search_type_item", lambda: api.search.search_type("duolingo", "item", count=3))
        )
        if "videos" in search_methods:
            results.append(await attempt_gen("search_videos", lambda: api.search.videos("duolingo", count=3)))

    print(
        json.dumps(
            {
                "tool": "TikTokApi",
                "version": importlib.metadata.version("TikTokApi"),
                "ms_token_env_present": bool(os.environ.get("MS_TOKEN")),
                "session_seconds": session_seconds,
                "search_methods_exposed": search_methods,
                "username": USERNAME,
                "video_url": VIDEO_URL,
                "results": results,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
