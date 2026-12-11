#!/usr/bin/env python3
"""TikHub paid-equivalent evidence (public, no auth, no secrets).

Run: uv run --no-project python docs/spikes/check_tikhub.py
1) Monid public catalog (category=tiktok): does it list tikhub endpoints?
2) TikHub public OpenAPI: do the App V3 paths exist, with which parameters?
3) TikHub pricing page: does the $0.001-per-request claim appear in HTML?
Prints one compact JSON object.
"""
import json
import re
import urllib.request

UA = {"User-Agent": "research-spike/1"}


def fetch_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def main():
    out = {}

    status, data = fetch_json("https://api.monid.ai/public/v1/endpoints?category=tiktok&limit=100")
    items = data.get("items", [])
    out["monid_catalog"] = {
        "http_status": status,
        "total_items": len(items),
        "providers": sorted({str(i.get("provider")) for i in items}),
        "tikhub_items": [
            {
                "endpoint": i.get("endpoint"),
                "provider": i.get("provider"),
                "price": i.get("price"),
            }
            for i in items
            if "tikhub" in str(i.get("provider", "")).lower()
            or "tikhub" in str(i.get("endpoint", "")).lower()
        ],
    }

    status, spec = fetch_json("https://api.tikhub.io/openapi.json")
    paths = spec.get("paths", {})
    wanted = [
        "/api/v1/tiktok/app/v3/fetch_video_search_result",
        "/api/v1/tiktok/app/v3/handler_user_profile",
        "/api/v1/tiktok/app/v3/fetch_user_post_videos",
        "/api/v1/tiktok/app/v3/fetch_one_video",
        "/api/v1/tiktok/app/v3/fetch_video_comments",
    ]
    found = {}
    for p in wanted:
        node = paths.get(p)
        if node:
            params = []
            for verb in node.values():
                params = [q.get("name") for q in verb.get("parameters", []) if q.get("in") == "query"]
                break
            found[p] = {"present": True, "query_params": params}
        else:
            found[p] = {"present": False}
    out["tikhub_openapi"] = {"http_status": status, "paths": found}

    with urllib.request.urlopen(
        urllib.request.Request("https://tikhub.io/tiktok-api", headers=UA), timeout=30
    ) as r:
        html = r.read().decode("utf-8", "replace")
        out["tikhub_pricing_page"] = {
            "http_status": r.status,
            "mentions_0.001_per_request": bool(re.search(r"\$0\.001 per request", html)),
            "mentions_app_v3_recommended": "App V3 API (recommended)" in html,
        }

    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
