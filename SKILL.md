---
name: free-social-media
description: >-
  Local, cloud-free TikTok data tools for agents: search, profile, account
  videos, single video, comments and transcript over public TikTok data.
  No API key, no account, no cloud — everything runs on 127.0.0.1
  via CLI or a local MCP stdio server. This file carries a fixed catalog;
  there is no discover/inspect/run round-trip.
---

# free-social-media (local)

This is a local, independent implementation of the free TikTok-style
endpoints under `/free/tiktok/*`. There is no account or key, the catalog is
fixed in this file (no runtime discovery), and nothing leaves your machine
except requests to tiktok.com itself. Not affiliated with or endorsed by
TikTok, ByteDance or any other company; trademarks belong to their owners.

## Fixed catalog (the whole toolset)

| Tool (MCP) | CLI | HTTP (GET, 127.0.0.1 only) | Required input |
|---|---|---|---|
| `tiktok_search` | `search` | `/free/tiktok/search` | `q`; optional `publish_window` (`24h|7d|30d|90d|180d|all`), `sort` (`relevance|most_liked|most_viewed|newest|oldest`), `limit` ≤ 20 |
| `tiktok_profile` | `profile` | `/free/tiktok/profile` | `username` |
| `tiktok_videos` | `videos` | `/free/tiktok/videos` | `username`; optional `limit` ≤ 10, `publish_window`, `sort` (page-internal) |
| `tiktok_video` | `video` | `/free/tiktok/video` | `url` or numeric `id` |
| `tiktok_comments` | `comments` | `/free/tiktok/comments` | `url` or `id`; optional `limit` (local default 20, max 50) |
| `tiktok_transcript` | `transcript` | `/free/tiktok/transcript` | `url` or `id`; optional `language` (default `en`, or `auto`) |

The same 6 tools exist for Instagram as `instagram_*` (`ig-*` in the CLI,
`/free/instagram/*` over HTTP); its provider is selected with
`FREE_SOCIAL_INSTAGRAM_PROVIDER` and is fixture-only so far.

Normalized video object everywhere:
`id, url, author{username,nickname}, caption, likes, comments, shares, views, duration_ms, created_at, music{title,author}`.
Profile responses include `avatar_url`.

## Connect: MCP (preferred for agents)

Add to your MCP client config (stdio transport):

```json
{
  "mcpServers": {
    "free-social-media": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/free-social-media", "free-social-mcp"]
    }
  }
}
```

Or without install: `uv run --project <repo> python -m app.mcp`.
Then call `tools/list` (returns exactly the 6 tools above) and `tools/call`.
No OAuth, no key, no headers.

## Connect: CLI

```bash
uv run free-social search --q "claude code" --publish-window 30d --sort most_liked --limit 20 --json
uv run free-social profile --username duolingo --json
uv run free-social videos --username duolingo --limit 10 --json
uv run free-social video --url "https://www.tiktok.com/@user/video/123" --json
uv run free-social comments --id 7707108966790221087 --json
uv run free-social transcript --id 7707108966790221087 --json
```

Output is JSON on stdout. Errors are `{"code": <http>, "message": ..., "error": ...}`
on stderr (CLI exit 1; MCP `isError: true` with the same body as text).

## Provider state (honest defaults)

- Default provider is **`fixture`**: deterministic, networkless sample data,
  every payload marked `"provider": "fixture"`. Use it to wire/test agents.
- Real provider `tiktok` (`FREE_SOCIAL_PROVIDER=tiktok`, TikTokApi +
  Playwright, `MS_TOKEN` from env) implements profile/videos/video/comments
  plus transcript (yt-dlp English captions first, local Whisper fallback;
  result carries `source`: `tiktok-captions`|`whisper`) and video search
  via Playwright network capture (may require a fresh `MS_TOKEN` that has
  searched before; otherwise an honest 502, never substituted results).
  An unknown provider value returns 503, never a crash. Empty/bot-blocked
  TikTok responses retry once with a fresh session, then 502; private or
  deleted targets return 404.
- Public data only. Private/deleted targets are errors, not empty successes.
  Respect TikTok's terms and rate limits; keep request rates polite locally.

Setup details (uv sync, MS_TOKEN, examples, warnings): see `README.md` (Turkish).
Research evidence for the contract and stack choice: `docs/RESEARCH.md`.
