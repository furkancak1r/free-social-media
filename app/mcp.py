"""MCP stdio server (newline-delimited JSON-RPC 2.0), standard library only.

Exposes the same 6 operations as the HTTP/CLI layers as MCP tools:
  tiktok_search, tiktok_profile, tiktok_videos,
  tiktok_video, tiktok_comments, tiktok_transcript

No API key and no cloud: the fixed catalog below replaces the
discover/inspect/run flow. Logs go to stderr; stdin/stdout carry protocol
messages only.
"""
import json
import logging
import sys

from app.errors import ApiError, bad_request
from app.provider import (
    COMMENTS_DEFAULT_MAX,
    SEARCH_MAX,
    VIDEOS_MAX,
    clean_username,
    get_provider,
    parse_platform_ref,
    validate_limit,
    validate_publish_window,
    validate_sort,
)

SERVER_INFO = {"name": "free-social-media", "version": "0.2.0"}
PROTOCOL_VERSION = "2024-11-05"

# MCP log levels (RFC 5424 severities) mapped onto stdlib levels; the
# client negotiates via logging/setLevel, defaulting to INFO. All log
# output stays on stderr — stdout carries protocol messages only.
_LOG_LEVELS = {
    "emergency": logging.CRITICAL,
    "alert": logging.CRITICAL,
    "critical": logging.CRITICAL,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "notice": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
}
_logger = logging.getLogger("free_social.mcp")
if not _logger.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    _logger.addHandler(_handler)
_logger.propagate = False
_logger.setLevel(logging.INFO)

_VIDEO_KEYS_HINT = "Normalized video: id,url,author,caption,hashtags,likes,comments,shares,views,duration_ms,created_at"

TOOLS = [
    {
        "name": "tiktok_search",
        "description": f"Search TikTok videos by keyword (max 20). {_VIDEO_KEYS_HINT}",
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "keyword"},
                "publish_window": {"type": "string", "enum": ["24h", "7d", "30d", "90d", "180d", "all"], "default": "30d"},
                "sort": {"type": "string", "enum": ["relevance", "most_liked", "most_viewed", "newest", "oldest"], "default": "most_liked"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 20},
                "region": {"type": "string", "enum": ["US", "GB", "TR", "DE", "JP", "FR"], "default": "US"},
                "offset": {"type": "integer", "minimum": 0, "default": 0, "description": "skip this many results before returning the page"},
                "min_likes": {"type": "integer", "minimum": 0, "default": 0, "description": "only return results with at least this many likes"},
                "exclude_authors": {"type": "string", "description": "comma-separated author usernames to drop from results"},
                "hashtag": {"type": "string", "description": "only return results whose hashtags include this tag (with or without #)"},
                "dedupe_authors": {"type": "boolean", "default": False, "description": "keep only the first result per author"},
                "created_after": {"type": "string", "description": "only return results created on/after this ISO date (YYYY-MM-DD or datetime)"},
                "created_before": {"type": "string", "description": "only return results created before this ISO date/datetime (date-only covers the whole day)"},
                "min_duration_ms": {"type": "integer", "minimum": 0, "default": 0, "description": "only return results at least this long (ms)"},
                "max_likes": {"type": "integer", "minimum": 0, "description": "only return results with at most this many likes"},
                "max_shares": {"type": "integer", "minimum": 0, "description": "only return results with at most this many shares"},
            },
            "required": ["q"],
        },
    },
    {
        "name": "tiktok_profile",
        "description": "Public TikTok profile by username (followers, likes, video count, bio).",
        "inputSchema": {
            "type": "object",
            "properties": {"username": {"type": "string"}},
            "required": ["username"],
        },
    },
    {
        "name": "tiktok_videos",
        "description": f"Account's latest videos (max 10). {_VIDEO_KEYS_HINT}",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 10},
                "cursor": {"type": "string", "description": "opaque pagination cursor from a previous next_cursor"},
                "sort": {"type": "string", "enum": ["newest", "oldest", "most_liked", "least_liked", "most_viewed", "least_viewed", "most_commented", "least_commented", "most_shared", "least_shared"], "description": "page-internal ordering only: newest, oldest, most_liked, least_liked, most_viewed, least_viewed, most_commented, least_commented, most_shared or least_shared within the fetched page"},
                "publish_window": {"type": "string", "enum": ["24h", "7d", "30d", "90d", "180d", "all"], "default": "all", "description": "page-internal recency filter only"},
                "min_duration_ms": {"type": "integer", "minimum": 0, "description": "page-internal filter: keep videos at least this long (ms)"},
                "max_duration_ms": {"type": "integer", "minimum": 0, "description": "page-internal filter: keep videos at most this long (ms)"},
                "hashtag": {"type": "string", "description": "page-internal filter: keep videos whose hashtags include this tag (with or without #)"},
            },
            "required": ["username"],
        },
    },
    {
        "name": "tiktok_video",
        "description": f"Single video details by URL or numeric id. {_VIDEO_KEYS_HINT}",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "id": {"type": "string", "description": "numeric video id"},
            },
        },
    },
    {
        "name": "tiktok_comments",
        "description": "Video comments with likes and reply counts (local default limit 20, max 50).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "id": {"type": "string", "description": "numeric video id"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                "cursor": {"type": "string", "description": "opaque pagination cursor from a previous next_cursor"},
                "reply_to": {"type": "string", "description": "parent comment id; return its replies instead of top-level comments"},
                "sort": {"type": "string", "enum": ["top", "newest", "oldest", "most_replies", "least_replies"], "description": "page-internal ordering only: top = most likes first, newest = most recent first, oldest = earliest first, most_replies = most replies first, least_replies = fewest replies first within the fetched page"},
                "exclude_authors": {"type": "string", "description": "comma-separated author usernames to drop from results"},
                "hashtag": {"type": "string", "description": "only return comments whose hashtags include this tag (with or without #)"},
                "min_replies": {"type": "integer", "minimum": 0, "default": 0, "description": "only return comments with at least this many replies"},
                "max_likes": {"type": "integer", "minimum": 0, "description": "only return comments with at most this many likes"},
            },
        },
    },
    {
        "name": "tiktok_transcript",
        "description": "Video transcript as text with millisecond segments.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "id": {"type": "string", "description": "numeric video id"},
                "language": {"type": "string", "description": "subtitle/whisper language tag (default en, or auto)", "default": "en"},
                "format": {"type": "string", "enum": ["json", "srt", "vtt", "text"], "default": "json", "description": "output format; non-json adds format+content fields"},
                "from_ms": {"type": "integer", "minimum": 0, "description": "keep segments overlapping [from_ms, to_ms); omit for full transcript"},
                "to_ms": {"type": "integer", "minimum": 0, "description": "window end in milliseconds (see from_ms)"},
                "max_chars": {"type": "integer", "minimum": 0, "description": "cap total segment-text characters (default unlimited)"},
                "whisper_model": {"type": "string", "description": "per-request Whisper model override; default is WHISPER_MODEL env"},
                "translate": {"type": "string", "enum": ["en"], "description": "Whisper fallback only: translate speech to English (captions unchanged)"},
                "word_timestamps": {"type": "boolean", "default": False, "description": "Whisper fallback only: include per-word timestamps on segments"},
                "merge_gap_ms": {"type": "integer", "minimum": 0, "description": "merge segments whose gap is at most this many ms (applied after window slicing)"},
                "vad_filter": {"type": "boolean", "default": False, "description": "Whisper fallback only: drop likely-silence spans via voice activity detection"},
                "min_segment_chars": {"type": "integer", "minimum": 0, "description": "drop segments whose stripped text is shorter than this many characters (after window slicing/merging)"},
                "dedupe_segments": {"type": "boolean", "default": False, "description": "keep only the first segment per exact text (after slicing/merging/filtering)"},
            },
        },
    },
]

# Platform mirrors of the same 6 tools: identical schemas, platform wording.
for _prefix, _label in (("instagram", "Instagram"), ("x", "X"), ("youtube", "YouTube")):
    for _tiktok_tool in [t for t in TOOLS if t["name"].startswith("tiktok_")]:
        _mirror = json.loads(json.dumps(_tiktok_tool))
        _mirror["name"] = f"{_prefix}_" + _tiktok_tool["name"][len("tiktok_"):]
        _mirror["description"] = _mirror["description"].replace("TikTok", _label)
        _mirror_props = _mirror["inputSchema"]["properties"]
        if "url" in _mirror_props:
            _mirror_props["url"]["description"] = f"{_label} post URL"
        if "id" in _mirror_props:
            _mirror_props["id"]["description"] = f"{_label} post id (or pass url)"
        TOOLS.append(_mirror)

TOOL_NAMES = [t["name"] for t in TOOLS]

for _tool in TOOLS:
    _tool["inputSchema"]["properties"]["no_cache"] = {
        "type": "boolean",
        "description": "bypass disk cache reads for this call (fresh result still refreshes the cache)",
        "default": False,
    }
    # Every tool here is a pure read: no writes, safe to retry/repeat.
    # openWorldHint is True because the real provider talks to TikTok.
    _tool["annotations"] = {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    }

ENDPOINTS_RESOURCE_URI = "free-social://endpoints"
HEALTH_RESOURCE_URI = "free-social://health"
CONFIG_RESOURCE_URI = "free-social://config"

RESOURCES = [
    {
        "uri": ENDPOINTS_RESOURCE_URI,
        "name": "endpoints",
        "description": "Local TikTok API endpoint catalog: the six tools with descriptions, "
        "annotations and input schemas, plus secret-free provider status.",
        "mimeType": "application/json",
    },
    {
        "uri": HEALTH_RESOURCE_URI,
        "name": "health",
        "description": "Secret-free provider/session/cache health summary "
        "(the MCP counterpart of GET /health and /health/cache).",
        "mimeType": "application/json",
    },
    {
        "uri": CONFIG_RESOURCE_URI,
        "name": "config",
        "description": "Secret-free effective settings resolved from env "
        "(the MCP counterpart of `free-social config`).",
        "mimeType": "application/json",
    },
]


PROMPTS = [
    {
        "name": "summarize-transcript",
        "title": "Summarize a TikTok transcript",
        "description": "Fetch a video transcript with tiktok_transcript and summarize it in a few sentences.",
        "arguments": [
            {"name": "url", "description": "TikTok video URL (or use id)", "required": False},
            {"name": "id", "description": "Numeric TikTok video id (or use url)", "required": False},
            {"name": "language", "description": "Transcript language tag (default en, or auto)", "required": False},
        ],
    },
    {
        "name": "search-and-shortlist",
        "title": "Search and shortlist videos",
        "description": "Search TikTok videos and shortlist the most relevant results with reasons.",
        "arguments": [
            {"name": "q", "description": "Search keyword", "required": True},
            {"name": "limit", "description": "Maximum results to consider (default 10)", "required": False},
        ],
    },
    {
        "name": "profile-digest",
        "title": "Summarize a TikTok creator",
        "description": "Combine tiktok_profile and tiktok_videos into a short creator digest.",
        "arguments": [
            {"name": "username", "description": "TikTok username (with or without @)", "required": True},
        ],
    },
    {
        "name": "triage-comments",
        "title": "Triage a video's comments",
        "description": "Fetch a video's comments with tiktok_comments and triage them: "
        "spam vs genuine, overall sentiment, and recurring questions.",
        "arguments": [
            {"name": "url", "description": "TikTok video URL (or use id)", "required": False},
            {"name": "id", "description": "Numeric TikTok video id (or use url)", "required": False},
            {"name": "limit", "description": "Maximum comments to consider (default 20)", "required": False},
            {"name": "sort", "description": "Comment ordering: top or newest (optional)", "required": False},
        ],
    },
    {
        "name": "compare-creators",
        "title": "Compare two TikTok creators",
        "description": "Combine tiktok_profile and tiktok_videos for two creators "
        "into a side-by-side comparison.",
        "arguments": [
            {"name": "creator_a", "description": "First TikTok username (with or without @)", "required": True},
            {"name": "creator_b", "description": "Second TikTok username (with or without @)", "required": True},
        ],
    },
    {
        "name": "track-creators",
        "title": "Track recent changes from TikTok creators",
        "description": "Fetch tiktok_profile and tiktok_videos for each tracked creator "
        "and summarize what is new since the last check.",
        "arguments": [
            {"name": "usernames", "description": "Comma-separated TikTok usernames to track (with or without @)", "required": True},
        ],
    },
    {
        "name": "research-topic",
        "title": "Research a topic from TikTok videos",
        "description": "Search a topic with tiktok_search, then quote key lines from the "
        "most relevant videos' transcripts (via tiktok_transcript) with timestamps.",
        "arguments": [
            {"name": "q", "description": "Search keyword / topic", "required": True},
            {"name": "region", "description": "Search region code (optional, default US)", "required": False},
            {"name": "limit", "description": "Maximum videos to quote transcripts from (default 3)", "required": False},
        ],
    },
    {
        "name": "find-duets",
        "title": "Find duets and stitches for a topic",
        "description": "Search a topic with tiktok_search, shortlist likely duet/stitch "
        "videos, and compare their transcripts (via tiktok_transcript).",
        "arguments": [
            {"name": "q", "description": "Topic or hashtag to search duets/stitches for", "required": True},
            {"name": "region", "description": "Search region code (optional, default US)", "required": False},
            {"name": "limit", "description": "Maximum candidate videos to inspect (default 5)", "required": False},
        ],
    },
    {
        "name": "translate-transcript",
        "title": "Translate a TikTok transcript to English",
        "description": "Fetch a video transcript with tiktok_transcript (translate=en) "
        "and present an English translation/summary of what was said.",
        "arguments": [
            {"name": "url", "description": "TikTok video URL (or use id)", "required": False},
            {"name": "id", "description": "Numeric TikTok video id (or use url)", "required": False},
            {"name": "language", "description": "Source language tag (default auto-detection via the tool)", "required": False},
        ],
    },
    {
        "name": "extract-quotes",
        "title": "Extract quotes from a TikTok transcript",
        "description": "Fetch a video transcript with tiktok_transcript and extract "
        "verbatim quotes with their segment start_ms timestamps.",
        "arguments": [
            {"name": "url", "description": "TikTok video URL (or use id)", "required": False},
            {"name": "id", "description": "Numeric TikTok video id (or use url)", "required": False},
            {"name": "language", "description": "Transcript language tag (default en, or auto)", "required": False},
            {"name": "max_quotes", "description": "Maximum quotes to extract (default 5)", "required": False},
        ],
    },
    {
        "name": "draft-reply",
        "title": "Draft a reply to a TikTok creator",
        "description": "Fetch tiktok_profile and tiktok_videos for context, then draft "
        "a polite reply to the creator (draft only; nothing is sent).",
        "arguments": [
            {"name": "username", "description": "Creator username (with or without @)", "required": True},
            {"name": "message", "description": "What you want to reply about (optional)", "required": False},
            {"name": "tone", "description": "Desired tone, e.g. friendly, brief, formal (optional)", "required": False},
        ],
    },
    {
        "name": "fact-check-video",
        "title": "Fact-check claims in a TikTok video",
        "description": "Fetch tiktok_transcript and tiktok_comments for a video, list "
        "its checkable claims, and mark each against quoted returned evidence "
        "only (no external verification is claimed).",
        "arguments": [
            {"name": "url", "description": "TikTok video URL (or use id)", "required": False},
            {"name": "id", "description": "Numeric TikTok video id (or use url)", "required": False},
            {"name": "language", "description": "Transcript language tag (default en, or auto)", "required": False},
            {"name": "limit", "description": "Comments limit (default 20)", "required": False},
        ],
    },
    {
        "name": "explain-video",
        "title": "Explain a TikTok video",
        "description": "Fetch tiktok_video, tiktok_transcript and tiktok_comments "
        "for a video, then explain what it is, its key claims/points, and how "
        "the audience reacted — from returned data only.",
        "arguments": [
            {"name": "url", "description": "TikTok video URL (or use id)", "required": False},
            {"name": "id", "description": "Numeric TikTok video id (or use url)", "required": False},
            {"name": "language", "description": "Transcript language tag (default en, or auto)", "required": False},
            {"name": "limit", "description": "Comments limit (default 20)", "required": False},
        ],
    },
    {
        "name": "compare-videos",
        "title": "Compare two TikTok videos",
        "description": "Fetch tiktok_video, tiktok_transcript and tiktok_comments "
        "for two videos, then compare their subject, key claims/points, and "
        "audience engagement — from returned data only.",
        "arguments": [
            {"name": "url_a", "description": "First video URL (or use id_a)", "required": False},
            {"name": "id_a", "description": "First numeric TikTok video id (or use url_a)", "required": False},
            {"name": "url_b", "description": "Second video URL (or use id_b)", "required": False},
            {"name": "id_b", "description": "Second numeric TikTok video id (or use url_b)", "required": False},
            {"name": "language", "description": "Transcript language tag (default en, or auto)", "required": False},
            {"name": "limit", "description": "Comments limit per video (default 20)", "required": False},
        ],
    },
    {
        "name": "trend-spotter",
        "title": "Spot rising themes in TikTok search results",
        "description": "Fetch tiktok_search for a topic, then identify rising "
        "themes, recurring hashtags and engagement patterns from the "
        "returned videos only.",
        "arguments": [
            {"name": "q", "description": "Search keyword or topic", "required": True},
            {"name": "region", "description": "Region code (optional)", "required": False},
            {"name": "limit", "description": "Search results limit (default 20)", "required": False},
        ],
    },
]


def _prompt_messages(name: str, arguments: dict) -> list[dict] | None:
    """Render a prompt template to MCP messages; None = unknown prompt."""
    def _text(**parts):
        return "\n".join(f"{k}: {v}" for k, v in parts.items() if v)

    if name == "summarize-transcript":
        ref = str(arguments.get("url") or arguments.get("id") or "<video url or id>")
        lang = str(arguments.get("language") or "en")
        text = (
            "Use the tiktok_transcript tool to fetch the transcript for this video, "
            f"then summarize it in a few sentences.\n{_text(video=ref, language=lang)}\n"
            "Keep the summary faithful to the transcript; note the main claim and any takeaway."
        )
    elif name == "search-and-shortlist":
        q = str(arguments.get("q") or "<keyword>")
        limit = arguments.get("limit") or 10
        text = (
            "Use the tiktok_search tool for this query, then shortlist the most "
            f"relevant videos with a one-line reason for each.\n{_text(q=q, limit=limit)}"
        )
    elif name == "profile-digest":
        username = str(arguments.get("username") or "<username>")
        text = (
            "Use tiktok_profile and tiktok_videos to build a short digest of this "
            f"creator: niche, audience signals, and recent-video themes.\n{_text(username=username)}"
        )
    elif name == "triage-comments":
        ref = str(arguments.get("url") or arguments.get("id") or "<video url or id>")
        limit = arguments.get("limit") or 20
        sort = str(arguments.get("sort") or "")
        text = (
            "Use the tiktok_comments tool to fetch comments for this video, then "
            "triage them: separate likely spam/bot comments from genuine ones, "
            "summarize the overall sentiment, and list recurring questions or "
            f"requests.\n{_text(video=ref, limit=limit, sort=sort)}\n"
            "Do not invent comments that were not returned; quote usernames "
            "exactly when flagging spam."
        )
    elif name == "compare-creators":
        creator_a = str(arguments.get("creator_a") or "<creator A>")
        creator_b = str(arguments.get("creator_b") or "<creator B>")
        text = (
            "Use tiktok_profile and tiktok_videos for both creators, then compare "
            "them side by side: niche, audience size and engagement, posting "
            f"cadence, and recent-video themes.\n{_text(creator_a=creator_a, creator_b=creator_b)}\n"
            "Base every figure on returned data only; call out where one creator "
            "clearly leads and where the data is too thin to tell."
        )
    elif name == "track-creators":
        usernames = str(arguments.get("usernames") or "<usernames>")
        text = (
            "Use tiktok_profile and tiktok_videos for each tracked creator, then "
            "summarize what is new: recent-video themes, posting cadence, and any "
            "notable audience or engagement shifts since the last check.\n"
            f"{_text(usernames=usernames)}\n"
            "Base every figure on returned data only; say plainly when a creator "
            "has posted nothing new or the returned data is too thin to tell."
        )
    elif name == "research-topic":
        q = str(arguments.get("q") or "<topic>")
        region = str(arguments.get("region") or "")
        limit = arguments.get("limit") or 3
        text = (
            "Use the tiktok_search tool to find videos about this topic, pick the "
            "most relevant ones, then fetch their transcripts with tiktok_transcript "
            "and quote the key lines (with segment start_ms timestamps) in a short "
            f"research brief.\n{_text(q=q, region=region, limit=limit)}\n"
            "Quote only lines that actually appear in returned transcripts; "
            "attribute each quote to its video."
        )
    elif name == "find-duets":
        q = str(arguments.get("q") or "<topic or hashtag>")
        region = str(arguments.get("region") or "")
        limit = arguments.get("limit") or 5
        text = (
            "Use the tiktok_search tool to find candidate duet/stitch videos for "
            "this topic, then fetch transcripts of the most likely ones with "
            "tiktok_transcript and compare their opening hooks and key lines.\n"
            f"{_text(q=q, region=region, limit=limit)}\n"
            "Only call a video a duet or stitch when returned data supports it "
            "(shared music, caption or format cues); otherwise say the "
            "relationship is unknown. Quote only returned transcript lines."
        )
    elif name == "translate-transcript":
        ref = str(arguments.get("url") or arguments.get("id") or "<video url or id>")
        # Default to "auto" (not ""): the tool call defaults a missing
        # language to "en", which would restrict captions to English
        # and hint Whisper "en" — defeating translation of non-English
        # videos. Rendered explicitly so the caller passes it through.
        lang = str(arguments.get("language") or "auto")
        text = (
            "Use the tiktok_transcript tool with translate=en to fetch this "
            "video's transcript, then present what was said in English: a faithful "
            f"translation/summary.\n{_text(video=ref, language=lang, translate='en')}\n"
            "If the returned source is tiktok-captions in another language, "
            "translate that returned text yourself. Do not invent lines that "
            "were not returned."
        )
    elif name == "extract-quotes":
        ref = str(arguments.get("url") or arguments.get("id") or "<video url or id>")
        lang = str(arguments.get("language") or "en")
        max_quotes = arguments.get("max_quotes") or 5
        text = (
            "Use the tiktok_transcript tool to fetch this video's transcript, "
            "then extract the most quotable lines verbatim, each with its "
            f"segment start_ms timestamp.\n{_text(video=ref, language=lang, max_quotes=max_quotes)}\n"
            "Quote only lines that actually appear in the returned segments; "
            "never paraphrase inside quotes."
        )
    elif name == "draft-reply":
        username = str(arguments.get("username") or "<username>")
        message = str(arguments.get("message") or "")
        tone = str(arguments.get("tone") or "")
        text = (
            "Use tiktok_profile and tiktok_videos to learn this creator's niche "
            "and recent themes, then draft a short, polite reply I could send "
            f"them.\n{_text(username=username, message=message, tone=tone)}\n"
            "Draft only — do not claim anything was sent. Ground the reply in "
            "returned data; do not invent facts about the creator."
        )
    elif name == "fact-check-video":
        ref = str(arguments.get("url") or arguments.get("id") or "<video url or id>")
        lang = str(arguments.get("language") or "en")
        limit = arguments.get("limit") or 20
        text = (
            "Use tiktok_transcript and tiktok_comments to fetch this video's "
            "transcript and comments, then list the checkable claims made in "
            "the video and mark each one against the returned evidence only: "
            "supported, contradicted, or not addressed by the returned "
            f"transcript/comments.\n{_text(video=ref, language=lang, limit=limit)}\n"
            "Quote the supporting evidence for every verdict (transcript "
            "segment start_ms timestamps and comment usernames/text exactly "
            "as returned). This is not external verification: never claim a "
            "fact was checked against outside sources, and say plainly when "
            "the returned data does not address a claim."
        )
    elif name == "explain-video":
        ref = str(arguments.get("url") or arguments.get("id") or "<video url or id>")
        lang = str(arguments.get("language") or "en")
        limit = arguments.get("limit") or 20
        text = (
            "Use tiktok_video, tiktok_transcript and tiktok_comments to fetch "
            "this video's metadata, transcript and comments, then explain it: "
            "what the video is about, its key claims or points, and how the "
            "audience reacted in the returned comments.\n"
            f"{_text(video=ref, language=lang, limit=limit)}\n"
            "Ground every statement in the returned video/transcript/comments "
            "data only; do not invent facts beyond what was returned. When "
            "you quote spoken lines, cite their segment start_ms timestamps; "
            "say plainly when the returned data is missing or too thin to "
            "explain part of the video or the audience reaction."
        )
    elif name == "compare-videos":
        ref_a = str(arguments.get("url_a") or arguments.get("id_a") or "<video A url or id>")
        ref_b = str(arguments.get("url_b") or arguments.get("id_b") or "<video B url or id>")
        lang = str(arguments.get("language") or "en")
        limit = arguments.get("limit") or 20
        text = (
            "Use tiktok_video, tiktok_transcript and tiktok_comments for BOTH "
            "videos, then compare them side by side: subject, key claims or "
            "points, and audience engagement in the returned comments.\n"
            f"{_text(video_a=ref_a, video_b=ref_b, language=lang, limit=limit)}\n"
            "Base every figure and claim on returned data only; do not "
            "invent facts beyond what was returned. When you quote spoken "
            "lines, attribute them to their video and cite segment start_ms "
            "timestamps; say plainly where the returned data is too thin "
            "to tell."
        )
    elif name == "trend-spotter":
        q = str(arguments.get("q") or "<topic>")
        region = str(arguments.get("region") or "")
        limit = arguments.get("limit") or 20
        text = (
            "Use the tiktok_search tool to find videos about this topic, "
            "then spot rising themes: recurring subjects and hashtags, and "
            "how publication dates and engagement (likes/views/comments/"
            f"shares) pattern across the returned videos.\n{_text(q=q, region=region, limit=limit)}\n"
            "Base every claim on the returned videos only; do not invent "
            "videos, figures or platform-wide trends beyond this sample. "
            "Say plainly where the returned data is too thin to call a trend."
        )
    else:
        return None
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _provider_status() -> tuple[str, dict, dict]:
    """Secret-free (name, session, cache) summary; never raises.

    Provider resolution failure (e.g. unknown FREE_SOCIAL_PROVIDER)
    yields an ``unknown`` name with empty session/cache summaries, so
    resources/read can never crash the stdio server.
    """
    empty_session = {
        "valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
        "has_browser": False, "started": False,
    }
    empty_cache = {"hits": 0, "misses": 0, "corrupts": 0, "entries": 0, "bytes": 0, "oldest_entry_age_seconds": 0, "expired_entries": 0, "hit_rate": 0}
    try:
        prov = _get_provider()
    except Exception:
        return "unknown", empty_session, empty_cache
    try:
        name = prov.name
    except Exception:
        name = "unknown"
    try:
        session = prov.session_health()
        if not isinstance(session, dict):
            session = empty_session
    except Exception:
        session = empty_session
    try:
        stats_fn = getattr(prov, "cache_stats", None)
        cache = stats_fn() if callable(stats_fn) else empty_cache
        if not isinstance(cache, dict):
            cache = empty_cache
    except Exception:
        cache = empty_cache
    return name, session, cache


def _config_summary_payload() -> dict:
    """Config payload for the free-social://config resource.

    Reuses the CLI config summary verbatim (one source for env-resolved
    effective settings); imported lazily to avoid a module cycle with
    the CLI's own lazy `app.mcp` import.
    """
    from app.cli import _config_summary

    return _config_summary()


def _health_summary() -> dict:
    """Health payload for the free-social://health resource (secret-free)."""
    name, session, cache = _provider_status()
    return {
        "server": SERVER_INFO,
        "provider": {"name": name, "session": session},
        "cache": cache,
    }


def _endpoints_catalog() -> dict:
    """Catalog payload for resources/read, derived from TOOLS (one source)."""
    name, session, _cache = _provider_status()
    return {
        "server": SERVER_INFO,
        "provider": {"name": name, "session": session},
        "endpoints": [
            "/free/{}/{}".format(*t["name"].split("_", 1)) for t in TOOLS
        ],
        "tools": [
            {
                "name": t["name"],
                "description": t["description"],
                "annotations": t.get("annotations", {}),
                "inputSchema": t["inputSchema"],
            }
            for t in TOOLS
        ],
    }


_PROVIDER = None
_INSTAGRAM_PROVIDER = None
_X_PROVIDER = None
_YOUTUBE_PROVIDER = None


def _get_provider(platform: str = "tiktok"):
    # One provider (disk cache + single browser session) per platform per
    # server process.
    global _PROVIDER, _INSTAGRAM_PROVIDER, _X_PROVIDER, _YOUTUBE_PROVIDER
    if platform == "youtube":
        if _YOUTUBE_PROVIDER is None:
            _YOUTUBE_PROVIDER = get_provider(platform="youtube")
        return _YOUTUBE_PROVIDER
    if platform == "x":
        if _X_PROVIDER is None:
            _X_PROVIDER = get_provider(platform="x")
        return _X_PROVIDER
    if platform == "instagram":
        if _INSTAGRAM_PROVIDER is None:
            _INSTAGRAM_PROVIDER = get_provider(platform="instagram")
        return _INSTAGRAM_PROVIDER
    if _PROVIDER is None:
        _PROVIDER = get_provider()
    return _PROVIDER


def _call_tool(name: str, arguments: dict) -> dict:
    platform, _, op = name.partition("_")
    if platform not in ("tiktok", "instagram", "x", "youtube"):
        raise bad_request(f"unknown tool: {name}")
    prov = _get_provider(platform)
    if arguments.pop("no_cache", False) and hasattr(prov, "bypass"):
        prov = prov.bypass()
    if op == "search":
        q = arguments.get("q")
        if not q or not str(q).strip():
            raise bad_request("q is required")
        publish_window = str(arguments.get("publish_window", "30d"))
        sort = str(arguments.get("sort", "most_liked"))
        limit = int(arguments.get("limit", 20))
        validate_publish_window(publish_window)
        validate_sort(sort)
        validate_limit(limit, maximum=SEARCH_MAX)
        return prov.search(str(q).strip(), publish_window=publish_window, sort=sort, limit=limit, region=str(arguments.get("region", "US")), offset=arguments.get("offset", 0), min_likes=arguments.get("min_likes", 0), exclude_authors=arguments.get("exclude_authors"), hashtag=arguments.get("hashtag"), dedupe_authors=arguments.get("dedupe_authors", False), created_after=arguments.get("created_after"), created_before=arguments.get("created_before"), min_duration_ms=arguments.get("min_duration_ms", 0), max_likes=arguments.get("max_likes"), max_shares=arguments.get("max_shares"))
    if op == "profile":
        return prov.profile(clean_username(arguments.get("username")))
    if op == "videos":
        validate_limit(int(arguments.get("limit", 10)), maximum=VIDEOS_MAX)
        return prov.videos(clean_username(arguments.get("username")), limit=int(arguments.get("limit", 10)), cursor=arguments.get("cursor"), sort=arguments.get("sort"), publish_window=str(arguments.get("publish_window") or "all"), min_duration_ms=arguments.get("min_duration_ms"), max_duration_ms=arguments.get("max_duration_ms"), hashtag=arguments.get("hashtag"))
    if op == "video":
        vid, canonical = parse_platform_ref(platform, arguments.get("url"), arguments.get("id"))
        return prov.video(vid, canonical or arguments.get("url"))
    if op == "comments":
        validate_limit(int(arguments.get("limit", 20)), maximum=COMMENTS_DEFAULT_MAX)
        vid, canonical = parse_platform_ref(platform, arguments.get("url"), arguments.get("id"))
        return prov.comments(vid, canonical or arguments.get("url"), limit=int(arguments.get("limit", 20)), cursor=arguments.get("cursor"), reply_to=arguments.get("reply_to"), sort=arguments.get("sort"), exclude_authors=arguments.get("exclude_authors"), hashtag=arguments.get("hashtag"), min_replies=arguments.get("min_replies", 0), max_likes=arguments.get("max_likes"))
    if op == "transcript":
        vid, canonical = parse_platform_ref(platform, arguments.get("url"), arguments.get("id"))
        return prov.transcript(
            vid, canonical or arguments.get("url"),
            language=str(arguments.get("language") or "en"), format=str(arguments.get("format") or "json"),
            from_ms=arguments.get("from_ms"), to_ms=arguments.get("to_ms"), max_chars=arguments.get("max_chars"), whisper_model=arguments.get("whisper_model"), translate=arguments.get("translate"), word_timestamps=arguments.get("word_timestamps", False), merge_gap_ms=arguments.get("merge_gap_ms"), vad_filter=arguments.get("vad_filter", False), min_segment_chars=arguments.get("min_segment_chars"), dedupe_segments=arguments.get("dedupe_segments", False),
        )
    raise bad_request(f"unknown tool: {name}")


def handle(message: dict) -> dict | None:
    """Handle one JSON-RPC message; return a response dict or None (notification)."""
    method = message.get("method", "")
    msg_id = message.get("id")
    params = message.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}, "logging": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "logging/setLevel":
        level = str(params.get("level", "")).strip().lower()
        if level not in _LOG_LEVELS:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": f"unknown log level: {params.get('level')!r}"},
            }
        _logger.setLevel(_LOG_LEVELS[level])
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": PROMPTS}}
    if method == "prompts/get":
        prompt_name = str(params.get("name", ""))
        messages = _prompt_messages(prompt_name, params.get("arguments") or {})
        if messages is None:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": f"unknown prompt: {prompt_name}"},
            }
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"messages": messages}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": RESOURCES}}
    if method == "resources/read":
        uri = str(params.get("uri", ""))
        if uri == ENDPOINTS_RESOURCE_URI:
            build = _endpoints_catalog
        elif uri == HEALTH_RESOURCE_URI:
            build = _health_summary
        elif uri == CONFIG_RESOURCE_URI:
            build = _config_summary_payload
        else:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32002, "message": f"resource not found: {uri}"},
            }
        try:
            payload_text = json.dumps(build(), ensure_ascii=False)
        except Exception as exc:  # payload must never crash the stdio loop
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": f"internal error reading resource: {exc}"},
            }
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": payload_text,
                    }
                ]
            },
        }
    if method == "tools/call":
        name = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        try:
            result = _call_tool(name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except ApiError as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(exc.body(), ensure_ascii=False)}],
                    "isError": True,
                },
            }
        except (TypeError, ValueError) as exc:
            err = bad_request(f"invalid arguments: {exc}")
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err.body(), ensure_ascii=False)}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main() -> int:
    # Rebind to the CURRENT sys.stderr (import-time binding would miss a
    # redirected stream in embedding/test contexts).
    for _h in _logger.handlers:
        _h.setStream(sys.stderr)
    _logger.info("free-social-media MCP stdio server ready")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            _logger.error("invalid JSON input: %s", exc)
            continue
        response = handle(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    for _prov in (_PROVIDER, _INSTAGRAM_PROVIDER, _X_PROVIDER, _YOUTUBE_PROVIDER):
        if _prov is not None and hasattr(_prov, "close"):
            _prov.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
