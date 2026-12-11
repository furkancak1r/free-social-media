"""Typed response models for the 6 TikTok endpoints (OpenAPI documentation).

These mirror the normalized provider outputs exactly: binding them as
FastAPI response_model values documents the contract in /docs without
changing any runtime payload (transcript routes additionally use
response_model_exclude_none so the default shape stays byte-identical).

Fields carry the same defaults normalize_* uses for missing raw values, so
partial dicts (e.g. seeded cache entries in tests) validate and serialize
with those defaults instead of failing response validation with a 500.
Real provider outputs always carry every field, so defaults never alter
real responses.
"""
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field


class Author(BaseModel):
    username: str = Field(default="unknown", examples=["duolingo"])
    nickname: str = ""


class Music(BaseModel):
    title: str = ""
    author: str = ""


class Video(BaseModel):
    id: str = Field(default="", examples=["7707108966790221087"])
    url: str = Field(
        default="",
        examples=["https://www.tiktok.com/@techbyrena/video/7707108966790221087"],
    )
    author: Author = Field(default_factory=Author)
    caption: str = ""
    hashtags: list[str] = Field(default_factory=list, examples=[["claudecode", "ai"]])
    likes: int = 0
    comments: int = 0
    shares: int = 0
    views: int = 0
    duration_ms: int = Field(default=0, examples=[14000])
    created_at: str | None = None
    music: Music = Field(default_factory=Music)


class VideoResponse(Video):
    provider: str = "unknown"


class SearchResponse(BaseModel):
    provider: str = "unknown"
    query: str = Field(default="", examples=["claude code"])
    publish_window: str = "30d"
    sort: str = "most_liked"
    region: str = "US"
    count: int = 0
    items: list[Video] = Field(default_factory=list)


class ProfileResponse(BaseModel):
    provider: str = "unknown"
    username: str = Field(default="", examples=["duolingo"])
    display_name: str = ""
    bio: str = ""
    avatar_url: str = ""
    followers: int = 0
    following: int = 0
    likes: int = 0
    video_count: int = 0
    verified: bool = False


class VideosResponse(BaseModel):
    provider: str = "unknown"
    username: str = Field(default="", examples=["duolingo"])
    count: int = 0
    next_cursor: str | None = None
    items: list[Video] = Field(default_factory=list)


class Comment(BaseModel):
    id: str = ""
    author: Author = Field(default_factory=Author)
    text: str = ""
    hashtags: list[str] = Field(default_factory=list, examples=[["claudecode"]])
    likes: int = 0
    replies: int = 0
    has_replies: bool = False
    created_at: str | None = None


class CommentsResponse(BaseModel):
    provider: str = "unknown"
    video_id: str = Field(default="", examples=["7707108966790221087"])
    reply_to: str | None = None
    total_comments: int | None = None
    count: int = 0
    next_cursor: str | None = None
    items: list[Comment] = Field(default_factory=list)


class WordSegment(BaseModel):
    word: str = Field(default="", examples=["Hello"])
    start_ms: int = Field(default=0, examples=[0])
    end_ms: int = Field(default=0, examples=[400])
    probability: float | None = None


class Segment(BaseModel):
    start_ms: int = Field(default=0, examples=[0])
    end_ms: int = Field(default=0, examples=[2400])
    text: str = Field(default="", examples=["Hello from captions"])
    words: list[WordSegment] | None = None


class TranscriptResponse(BaseModel):
    provider: str = "unknown"
    video_id: str = Field(default="", examples=["7707108966790221087"])
    source: str = Field(default="", examples=["tiktok-captions"])
    language: str = Field(default="", examples=["eng-US"])
    text: str = ""
    segments: list[Segment] = Field(default_factory=list)
    segment_count: int = Field(default=0, examples=[3])
    avg_segment_ms: int = Field(default=0, examples=[2400])
    median_segment_ms: int = Field(default=0, examples=[2400])
    max_segment_ms: int = Field(default=0, examples=[2400])
    segment_duration_range_ms: int = Field(default=0, examples=[0])
    avg_words_per_second: float = Field(default=0.0, examples=[2.5])
    avg_gap_ms: int = Field(default=0, examples=[200])
    gap_range_ms: int = Field(default=0, examples=[0])
    total_overlap_ms: int = Field(default=0, examples=[0])
    avg_overlap_ms: int = Field(default=0, examples=[0])
    min_overlap_ms: int = Field(default=0, examples=[0])
    format: str | None = None
    content: str | None = None


# ---------------------------------------------------------------------------
# POST request models. Validators mirror the HTTP layer's strict body
# coercion exactly (see app/main.py _int_field/_str_field/_flag): floats
# are never truncated, booleans are not ints, lists/dicts are not strings,
# and string flags parse like query booleans. Explicit null passes through
# as None for optional fields; handlers substitute documented defaults.
# ---------------------------------------------------------------------------

def _coerce_int(value):
    if value is None or isinstance(value, bool):
        if value is not None:
            raise ValueError("must be an integer")
        return None
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise ValueError("must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("must be an integer")


def _coerce_str(value):
    if value is None:
        return None
    if isinstance(value, (bool, list, dict, set)):
        raise ValueError("must be a string")
    return str(value)


def _coerce_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off", ""):
            return False
        raise ValueError("must be a boolean")
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError("must be a boolean")


StrictInt = Annotated[int, BeforeValidator(_coerce_int)]
OptInt = Annotated[int | None, BeforeValidator(_coerce_int)]
StrictStr = Annotated[str, BeforeValidator(_coerce_str)]
OptStr = Annotated[str | None, BeforeValidator(_coerce_str)]
StrictBool = Annotated[bool, BeforeValidator(_coerce_bool)]


class SearchRequest(BaseModel):
    q: OptStr = Field(default=None, examples=["claude code"])
    publish_window: OptStr = "30d"
    sort: OptStr = "most_liked"
    limit: OptInt = Field(default=None, examples=[20])
    region: OptStr = "US"
    offset: OptInt = Field(default=None, examples=[20])
    min_likes: OptInt = Field(default=None, examples=[10000])
    exclude_authors: OptStr = Field(default=None, examples=["spamaccount,bottest"])
    hashtag: OptStr = Field(default=None, examples=["claudecode"])
    dedupe_authors: StrictBool = False
    created_after: OptStr = Field(default=None, examples=["2026-01-01"])
    created_before: OptStr = Field(default=None, examples=["2026-12-31"])
    min_duration_ms: OptInt = Field(default=None, examples=[30000])
    max_likes: OptInt = Field(default=None, examples=[100000])
    max_shares: OptInt = Field(default=None, examples=[1000])
    no_cache: StrictBool = False


class ProfileRequest(BaseModel):
    username: OptStr = Field(default=None, examples=["duolingo"])
    no_cache: StrictBool = False


class VideosRequest(BaseModel):
    username: OptStr = Field(default=None, examples=["duolingo"])
    limit: OptInt = None
    cursor: OptStr = None
    sort: OptStr = Field(default=None, examples=["most_liked"])
    publish_window: OptStr = Field(default=None, examples=["30d"])
    min_duration_ms: OptInt = Field(default=None, examples=[10000])
    max_duration_ms: OptInt = Field(default=None, examples=[60000])
    hashtag: OptStr = Field(default=None, examples=["chess"])
    no_cache: StrictBool = False


class VideoRequest(BaseModel):
    url: OptStr = Field(
        default=None,
        examples=["https://www.tiktok.com/@techbyrena/video/7707108966790221087"],
    )
    id: OptStr = Field(default=None, examples=["7707108966790221087"])
    no_cache: StrictBool = False


class CommentsRequest(BaseModel):
    url: OptStr = Field(
        default=None,
        examples=["https://www.tiktok.com/@techbyrena/video/7707108966790221087"],
    )
    id: OptStr = Field(default=None, examples=["7707108966790221087"])
    limit: OptInt = None
    cursor: OptStr = None
    reply_to: OptStr = Field(default=None, examples=["7311111111111111111"])
    sort: OptStr = Field(default=None, examples=["top"])
    exclude_authors: OptStr = Field(default=None, examples=["spamaccount"])
    hashtag: OptStr = Field(default=None, examples=["claudecode"])
    min_replies: OptInt = Field(default=None, examples=[5])
    max_likes: OptInt = Field(default=None, examples=[10])
    no_cache: StrictBool = False


class TranscriptRequest(BaseModel):
    url: OptStr = Field(
        default=None,
        examples=["https://www.tiktok.com/@techbyrena/video/7707108966790221087"],
    )
    id: OptStr = Field(default=None, examples=["7707108966790221087"])
    language: OptStr = Field(default=None, examples=["en"])
    format: OptStr = "json"
    from_ms: OptInt = Field(default=None, examples=[0])
    to_ms: OptInt = Field(default=None, examples=[30000])
    max_chars: OptInt = Field(default=None, examples=[500])
    whisper_model: OptStr = Field(default=None, examples=["tiny"])
    translate: OptStr = Field(default=None, examples=["en"])
    word_timestamps: StrictBool = False
    merge_gap_ms: OptInt = Field(default=None, examples=[500])
    vad_filter: StrictBool = False
    min_segment_chars: OptInt = Field(default=None, examples=[10])
    dedupe_segments: StrictBool = False
    no_cache: StrictBool = False
