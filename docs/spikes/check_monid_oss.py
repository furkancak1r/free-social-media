#!/usr/bin/env python3
"""Check monid-ai/monid OSS tree for tikhub/sft/tiktok connectors (no auth).

Run: uv run --no-project python docs/spikes/check_monid_oss.py
Prints one JSON object with path counts per keyword and the tiktok paths.
"""
import json
import urllib.request

URL = "https://api.github.com/repos/monid-ai/monid/git/trees/main?recursive=1"
KEYWORDS = ("tikhub", "sft", "simple-free", "tiktok")


def main() -> None:
    req = urllib.request.Request(
        URL, headers={"User-Agent": "research-spike/1", "Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        status = resp.status
        data = json.loads(resp.read().decode("utf-8"))
    paths = [t.get("path", "") for t in data.get("tree", [])]
    counts = {k: sum(1 for p in paths if k in p.lower()) for k in KEYWORDS}
    print(
        json.dumps(
            {
                "url": URL,
                "http_status": status,
                "tree_sha": data.get("sha"),
                "truncated": data.get("truncated"),
                "total_paths": len(paths),
                "keyword_path_counts": counts,
                "tiktok_paths": [p for p in paths if "tiktok" in p.lower()],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
