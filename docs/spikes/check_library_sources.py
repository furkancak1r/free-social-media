#!/usr/bin/env python3
"""Record which TikTok endpoints the installed libraries actually call.

Run: uv run --no-project --with yt-dlp --with TikTokApi \
       python docs/spikes/check_library_sources.py
Greps the installed package sources for endpoint path patterns and
prints one JSON object (pattern -> matching files, count of matches).
"""
import importlib.metadata
import json
import pathlib


def grep(pkg_files, patterns):
    out = {}
    for pat in patterns:
        hits = []
        total = 0
        for f in pkg_files:
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            n = text.count(pat)
            if n:
                total += n
                hits.append(f.name)
        out[pat] = {"matches": total, "files": sorted(set(hits))}
    return out


def main() -> None:
    import TikTokApi  # noqa: F401
    import yt_dlp

    tt_root = pathlib.Path(TikTokApi.__file__).resolve().parent
    yt_root = pathlib.Path(yt_dlp.__file__).resolve().parent
    print(
        json.dumps(
            {
                "TikTokApi_version": importlib.metadata.version("TikTokApi"),
                "yt-dlp_version": importlib.metadata.version("yt-dlp"),
                "TikTokApi_source": grep(
                    list(tt_root.rglob("*.py")),
                    [
                        "/api/user/detail/",
                        "/api/post/item_list/",
                        "/api/comment/list/",
                        "/api/search/",
                        "SIGI_STATE",
                        "msToken",
                    ],
                ),
                "yt-dlp_tiktok_extractor": grep(
                    [yt_root / "extractor" / "tiktok.py"],
                    [
                        "/aweme/v1/web/aweme/detail/",
                        "auto_video_caption_info",
                        "cla_info",
                        "caption_infos",
                        "subtitleInfos",
                    ],
                ),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
