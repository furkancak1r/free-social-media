<div align="center">

# free-social-media

**A local, cloud-free, open-source social media data API**

6 endpoints · HTTP + CLI + MCP · networkless `fixture` provider by default

[🇹🇷 Türkçe](README.md) · [🇬🇧 **English**](README.en.md)

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![6 endpoints](https://img.shields.io/badge/endpoints-6-ff0050)
![MCP stdio](https://img.shields.io/badge/MCP-stdio-8a2be2)
![No cloud](https://img.shields.io/badge/cloud-none-brightgreen)

</div>

---

An open-source, local social media data API that collects TikTok's public
data on your own machine: 6 operations under `/free/tiktok/*` (search,
profile, videos, video, comments, transcript). Research evidence and the
stack decision live in `docs/RESEARCH.md` (live spike logs:
`docs/spikes/outputs/`).

> **Independent project:** This project is not affiliated with or endorsed by
> TikTok, ByteDance or any other company. All trademarks belong to their
> owners; names are used for identification only.

An **HTTP server**, a **CLI** and an **MCP stdio server** expose the same 6
operations, all backed by the same provider protocol. The default provider is
`fixture`: deterministic sample data with no network, and every response is
tagged `"provider": "fixture"`. The real provider
(`FREE_SOCIAL_PROVIDER=tiktok`, TikTokApi+Playwright) handles
profile/videos/video/comments; transcript uses yt-dlp captions with a local
Whisper fallback (`source` field: `tiktok-captions` or `whisper`).
`FREE_SOCIAL_WHISPER_PRELOAD=1` loads the selected Whisper model at startup
(faster first caption-less transcript; startup still proceeds if the model is
missing). Search works through page network capture; a fresh `MS_TOKEN` (one
that has searched before) may be required, otherwise it returns 502. An
unknown provider value also returns 503 instead of crashing the app.

The same 6 tools everywhere:

| MCP tool | CLI command | HTTP (GET) |
|---|---|---|
| `tiktok_search` | `search` | `/free/tiktok/search` |
| `tiktok_profile` | `profile` | `/free/tiktok/profile` |
| `tiktok_videos` | `videos` | `/free/tiktok/videos` |
| `tiktok_video` | `video` | `/free/tiktok/video` |
| `tiktok_comments` | `comments` | `/free/tiktok/comments` |
| `tiktok_transcript` | `transcript` | `/free/tiktok/transcript` |

Normalized video schema:
`id, url, author{username,nickname}, caption, likes, comments, shares, views, duration_ms, created_at`.
The error body is identical across interfaces: `{"code": <http>, "message": ..., "error": ...}`.

### Instagram (stage 1: fixture)

The same 6 operations are also served under `/free/instagram/*`: `search`,
`profile`, `videos`, `video`, `comments`, `transcript` (GET + POST with the
same fields; e.g. `GET /free/instagram/profile?username=istanbulclips`). Only the networkless
`fixture` provider is supported so far (`FREE_SOCIAL_INSTAGRAM_PROVIDER=fixture`,
the default): responses are tagged `"provider": "instagram-fixture"` and
transcript returns `source: "caption"` (honest label: captions, not audio
transcription). `FREE_SOCIAL_INSTAGRAM_PROVIDER=instagram` selects the real
anonymous provider: only logged-out-readable data (profile, videos, video,
transcript). Comments and search require an Instagram login, so they return
a shaped 503; other values also return 503. Datacenter IPs usually hit the
login wall, a residential IP is recommended, and anonymous access is
rate-limited.

CLI mirrors: `uv run free-social ig-search --q "istanbul"`,
`ig-profile --username istanbulclips`, `ig-videos`, `ig-video`,
`ig-comments`, `ig-transcript` (same flags as the TikTok commands).
MCP mirrors: `instagram_search`, `instagram_profile`, `instagram_videos`,
`instagram_video`, `instagram_comments`, `instagram_transcript`.

### X (stage 1: fixture)

The same 6 operations are served under `/free/x/*`: `search`, `profile`,
`videos`, `video`, `comments`, `transcript` (GET; e.g.
`GET /free/x/profile?username=...`). Only the networkless `fixture` provider is
supported so far (`FREE_SOCIAL_X_PROVIDER=fixture`, the default): responses are
tagged `"provider": "x-fixture"` and post URLs use `x.com/i/status/...`. Real X
access comes in a later stage; other values return a shaped 503.

### YouTube (stage 1: fixture)

The same 6 operations are served under `/free/youtube/*`: `search`, `profile`,
`videos`, `video`, `comments`, `transcript` (GET; e.g.
`GET /free/youtube/profile?username=...`). Only the networkless `fixture`
provider is supported so far (`FREE_SOCIAL_YOUTUBE_PROVIDER=fixture`, the
default): responses are tagged `"provider": "youtube-fixture"` and video URLs
use `youtube.com/watch?v=...`. Real YouTube access comes in a later stage;
other values return a shaped 503.

## Table of contents

- [Installation](#installation)
- [Usage](#usage)
- [Environment variables](#environment-variables)
- [Tests](#tests)
- [Warnings: public data, ToS and rate limits](#warnings-public-data-tos-and-rate-limits)
- [Provider selection](#provider-selection)

## Installation

```bash
uv sync --extra dev --python 3.12
```

This creates `.venv` and `uv.lock` and installs the `free-social` and
`free-social-mcp` commands. (System Python 3.14 also works, but 3.12 is
recommended.)

For the real provider (not needed for the fixture skeleton):

```bash
uv run playwright install chromium
```

### Login: `free-social login` (recommended)

The app opens a headed Chromium, waits while you log in to TikTok, then saves
the session details it needs:

```bash
uv sync --extra tiktok
uv run playwright install chromium
uv run free-social login
```

- Once login is detected, `.free-social-state.json` (Playwright `storage_state`, gitignored) is written; if the `msToken` cookie is present, `MS_TOKEN` in `.env` is updated (the token value is never printed).
- Wait limit `--timeout` (default 300s); use `--state-file` / `--env-file` for different files; `--no-env` skips the `.env` write.
- Then use it: `FREE_SOCIAL_STATE_FILE=.free-social-state.json uv run free-social search --q "claude code"`

### Getting MS_TOKEN (manual alternative)

1. Log in to `tiktok.com` in your browser and **perform a search first**
   (TikTokApi wants a token that has searched before).
2. DevTools → **Application → Cookies → tiktok.com**, copy the `msToken` value.
3. Write it to a local `.env` in the repo root: `MS_TOKEN=...`
   (`.env` is gitignored; do not commit it, share it, or log it. The cookie
   stays on your machine only.)

### Logged-in browser profile (optional, for search)

If search hits a login wall, you can save your own login as a local
Playwright `storage_state` file (the file stays local, is gitignored, and no
token/cookie enters the repo):

```bash
uv run python -c "
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(headless=False)
    ctx = b.new_context()
    page = ctx.new_page()
    page.goto('https://www.tiktok.com/login')
    input('Log in and press Enter...')
    ctx.storage_state(path='.free-social-state.json')
    b.close()
"
FREE_SOCIAL_STATE_FILE=.free-social-state.json uv run free-social search --q "claude code"
```

The initial mode is chosen with `TIKTOK_HEADLESS` (default: headless). If the
headless attempt yields nothing, search retries once in headed mode; if that
also fails it returns an honest 502. To never open a window, set
`TIKTOK_HEADED_FALLBACK=0` (unattended/background runs). To keep the headed
session's advantage without a visible window, use `TIKTOK_HIDDEN_WINDOW=1`
(the window is positioned off-screen; on macOS the Dock icon may flash
briefly).

## Usage

### CLI

```bash
uv run free-social search --q "claude code" --publish-window 30d --sort most_liked --limit 20 --json
uv run free-social profile --username duolingo --json
uv run free-social videos --username duolingo --limit 10 --json
uv run free-social video --url "https://www.tiktok.com/@user/video/7707108966790221087" --json
uv run free-social comments --id 7707108966790221087 --limit 20 --json
uv run free-social transcript --id 7707108966790221087 --json
```

Output is JSON on stdout; errors use the same JSON body on stderr with exit
code 1.

### MCP (stdio)

Add to your MCP client configuration:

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

`tools/list` returns exactly 6 tools; no key/OAuth needed. Agent setup
instructions: `SKILL.md` (fixed catalog; no discover/inspect/run).

### HTTP

```bash
uv run python -m app --host 127.0.0.1 --port 8000
curl "http://127.0.0.1:8000/free/tiktok/search?q=claude%20code&limit=5"
curl "http://127.0.0.1:8000/health"
curl "http://127.0.0.1:8000/health/cache"   # hit/miss/corrupt counters + entries/size
```

The same endpoints also accept POST (JSON body; fields are identical to the
query parameters).

Listen on `127.0.0.1` only; this server is not meant to be exposed to the
internet.

## Environment variables

Every variable the code reads, in one table (values come only from your local
environment; no secret enters the repo or the logs):

| Variable | Default | Effect |
|---|---|---|
| `FREE_SOCIAL_INSTAGRAM_PROVIDER` | `fixture` | Instagram provider: `fixture` or `instagram` (anonymous, no login); an unknown value returns a shaped 503 per request |
| `FREE_SOCIAL_PROVIDER` | `fixture` | `fixture` (networkless sample data) or `tiktok`/`tiktokapi` (real Playwright provider); an unknown value is flagged at startup and requests return a shaped 503 |
| `FREE_SOCIAL_CACHE` | on | `off`/`0`/`false`/`no` disables the disk cache entirely |
| `FREE_SOCIAL_CACHE_DIR` | `.cache/free-social` | Cache directory; a path pointing at a file is flagged at startup |
| `FREE_SOCIAL_CACHE_MAX_BYTES` | unlimited | Positive integer; oldest entries are evicted when a write exceeds it |
| `FREE_SOCIAL_CORS_ORIGINS` | (localhost only) | Comma-separated extra origins for CORS; localhost/127.0.0.1 are always allowed, credentials off |
| `FREE_SOCIAL_NEGATIVE_TTL_SECONDS` | `60` | Negative cache TTL for 404 results (seconds, positive integer) |
| `FREE_SOCIAL_RATE_LIMIT` | on | `off`/`0`/`false`/`no` disables the local rate limiter |
| `FREE_SOCIAL_RATE_PER_HOUR` | `50` | Hourly upstream call quota (positive integer) |
| `FREE_SOCIAL_RATE_PER_DAY` | `200` | Daily upstream call quota (positive integer) |
| `FREE_SOCIAL_TIMEOUT_SECONDS` | unset | When set, every upstream attempt is bounded by this timeout (positive integer seconds); when unset, operations are unbounded and the search goto gate is 60s |
| `FREE_SOCIAL_STATE_FILE` | unset | Path to a Playwright `storage_state` JSON file (logged-in profile); missing/corrupt yields a shaped 503 when the session starts |
| `FREE_SOCIAL_WHISPER_PRELOAD` | off | `1`/`true`/`yes`/`on` loads the selected Whisper model at startup |
| `FREE_SOCIAL_GZIP` | on | `off`/`0`/`false`/`no` disables response compression |
| `FREE_SOCIAL_FIXTURE_SEED` | unset | Adds salt to fixture data seeds; unset keeps default outputs byte-identical |
| `FREE_SOCIAL_LOG` | on | `off`/`0`/`false`/`no` disables structured request logs |
| `FREE_SOCIAL_LOG_LEVEL` | `all` | `error` logs only 4xx/5xx requests |
| `MS_TOKEN` | unset | TikTok session key (fresh token that has searched); unset means tokenless mode |
| `TIKTOK_MS_TOKEN` | unset | Alternative name for `MS_TOKEN` (tokenless when both are absent) |
| `TIKTOK_REGION` | `US` | Browser session locale: `US`, `GB`, `TR`, `DE`, `JP`, `FR` |
| `TIKTOK_BROWSER` | `chromium` | Playwright browser: `chromium`, `firefox`, `webkit` |
| `TIKTOK_HEADLESS` | headless | `0`/`false`/`no`/`off` headed mode; any other value headless |
| `TIKTOK_HEADED_FALLBACK` | on | `0`/`false`/`no`/`off` disables the headed retry after an empty headless capture (no window opens) |
| `TIKTOK_HIDDEN_WINDOW` | off | `1`/`true`/`yes`/`on` positions the headed window off-screen (invisible session) |
| `WHISPER_BACKEND` | `auto` | `auto` (mlx on Apple Silicon, else faster), `mlx` or `faster` |
| `WHISPER_MODEL` | platform-dependent | `mlx-community/whisper-small-mlx` for mlx, `small` for faster |

Invalid values are checked in one pass at server startup
(`invalid_configuration`); for variables read at runtime, invalid values fall
back to the safe default.

### Docker (local, slim image)

```bash
docker compose up --build -d
curl http://127.0.0.1:8000/readyz
docker compose down        # the cache volume is kept
```

The image installs only core runtime dependencies and runs with the default
`fixture` provider; the port binds to `127.0.0.1` only, the disk cache lives
in the `free-social-cache` volume, and the healthcheck uses `/readyz`.
`MS_TOKEN` is supplied only via environment variables (never baked into the
image). The real TikTok provider (Playwright/Whisper extras) is not part of
this slim image; run it locally with the uv setup above.

## Tests

```bash
uv run python -m pytest -q
```

Contract tests (`tests/test_server.py`, `tests/test_cli_mcp.py`) are
networkless.

The same run also happens in GitHub Actions CI (`.github/workflows/ci.yml`:
Python 3.12, `uv sync --locked --extra dev`, full pytest). Dependencies are
pinned with `uv.lock`; run `uv lock` to refresh. CI does not install the heavy
`tiktok`/`transcript` extras — the tests use fake sessions/fixtures and don't
need them. CI also builds the wheel/sdist and verifies it with `twine check`.

## Warnings: public data, ToS and rate limits

- **Public data only:** Private, deleted or unreachable targets return an
  error; no fabricated/empty success is produced.
- **Respect TikTok's terms (ToS):** Automated access is subject to the
  platform's terms; this project is not meant to bypass them. Do not send
  heavy/greedy requests; keep the local defaults (search ≤20, videos ≤10,
  comments default 20).
- **Respect rate limits:** The free-tier limits are applied locally
  (50/hour, 200/day; shaped 429 on excess). Cache hits do not count
  against the quota. Adjust with `FREE_SOCIAL_RATE_PER_HOUR` /
  `FREE_SOCIAL_RATE_PER_DAY`, disable with `FREE_SOCIAL_RATE_LIMIT=off`.
  Platform-side bot blocking imposes practically the same limit; do not
  resort to proxies or multiple accounts to evade it.
- **Cookie privacy:** `MS_TOKEN` is a session key. Do not commit `.env`,
  share it, or log it. Renew the token when in doubt.
- **No cloud:** No hosting or paid upstream; outbound traffic goes only to
  tiktok.com itself, from your own machine.

## Provider selection

Environment variable `FREE_SOCIAL_PROVIDER` (default: `fixture`). Unknown
values return 503 `provider_unavailable` on every interface.

For the real provider:

```bash
uv sync --extra tiktok --extra transcript --python 3.12
uv run playwright install chromium
MS_TOKEN=... uv run free-social video --url "https://www.tiktok.com/@user/video/123"
```

`MS_TOKEN` is read from the environment (or `TIKTOK_MS_TOKEN`) and never
logged. The session locale is chosen with `TIKTOK_REGION` (default `US`); the
`region` parameter of search also sets the capture page locale (the session
context when it matches the session locale, otherwise a sibling context on the
same browser with identity cookies transferred). The browser type is changed
with `TIKTOK_BROWSER` (default `chromium`). If TikTok returns an empty/bot
response, the provider tries one fresh-session recovery; if that also fails it
returns 502 `upstream_blocked`. Private/deleted targets return 404
`not_found`.

**Session and cache:** In the HTTP/MCP servers a single Playwright session is
reused for the life of the process (no per-request `create_sessions`).
Normalized responses are written to a disk TTL cache under
`.cache/free-social/` (video/profile 1 hour, videos 5 min, search/comments
2 min, transcript 1 day); a cache hit never starts the browser. For fresh
data: `--no-cache` in the CLI, `?no_cache=true` over HTTP, the `no_cache`
argument in MCP (bypass skips the read but still writes the fresh result to
the cache); `FREE_SOCIAL_CACHE=off` disables the cache entirely. The directory
changes with `FREE_SOCIAL_CACHE_DIR`. The size limit is set with
`FREE_SOCIAL_CACHE_MAX_BYTES`; on write, expired entries are removed first,
then the oldest entries, best-effort (the just-written entry is protected).
Hit/miss/corrupt counters are written to `stats.json` periodically (every 100
events) and on shutdown; they survive restarts, and a corrupt stats file
silently starts from zero. 404 results are stored with a 60-second negative
TTL (`FREE_SOCIAL_NEGATIVE_TTL_SECONDS`); negative hits don't count against
the rate-limit quota. For videos, the `publish_window` filter, the
`min_duration_ms`/`max_duration_ms` range, the `hashtag` filter and
`sort=newest|oldest|most_liked|least_liked|most_viewed|least_viewed|most_commented|least_commented|most_shared|least_shared`;
for comments, `sort=top|newest|oldest|most_replies|least_replies`,
`exclude_authors`, the `hashtag` filter, the `min_replies` threshold and the
`max_likes` ceiling only sort/filter within the fetched page (not global
ordering). The videos/comments endpoints paginate with the `cursor` parameter
and a `next_cursor` in the response (the cursor is an opaque string; send the
previous page's `next_cursor` back verbatim). In search, `offset` (skip
results), `min_likes` (like threshold), `exclude_authors` (comma-separated
author exclusion), `hashtag` (tag present in the normalized `hashtags` list),
`dedupe_authors` (first item per author), `created_after`/`created_before`
(absolute ISO date range, half-open [after, before)), `min_duration_ms`
(duration threshold), `max_likes` (like ceiling) and `max_shares` (share
ceiling) are applied client-side over the captured set; all of them enter the
cache key. Environment values are validated once at server startup; problems
are printed to stderr as shaped JSON (`invalid_configuration`) and requests
reflect that state with shaped errors too. HTTP requests are logged to stderr
as JSON lines (path/status/duration/provider/cache/rate-limit; query values
and secrets are never logged); `FREE_SOCIAL_LOG=off` disables it and
`FREE_SOCIAL_LOG_LEVEL=error` prints only errors.
