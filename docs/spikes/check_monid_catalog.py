#!/usr/bin/env python3
"""Monid public catalog check (no auth): provider=sft endpoints.

Run: uv run --no-project python docs/spikes/check_monid_catalog.py
Prints one JSON object: total sft endpoints, the TikTok subset, and the
shared free-tier limit text. No secrets involved (public endpoint).
"""
import json
import urllib.request

URL = "https://api.monid.ai/public/v1/endpoints?provider=sft&limit=100"


def main() -> None:
    req = urllib.request.Request(URL, headers={"User-Agent": "research-spike/1"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        status = resp.status
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("items", [])
    tiktok = [
        {
            "endpoint": i.get("endpoint"),
            "provider": i.get("provider"),
            "providerDisplayName": i.get("providerDisplayName"),
            "price": i.get("price"),
            "displayDescription": i.get("displayDescription"),
        }
        for i in items
        if str(i.get("endpoint", "")).startswith("/free/tiktok/")
    ]
    limits = items[0].get("offer", {}).get("limits") if items else None
    print(
        json.dumps(
            {
                "url": URL,
                "http_status": status,
                "total_reported": data.get("total"),
                "total_items": len(items),
                "tiktok_count": len(tiktok),
                "tiktok_endpoints": sorted(tiktok, key=lambda x: x["endpoint"] or ""),
                "other_platform_count": len(items) - len(tiktok),
                "free_tier_limits": limits,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
