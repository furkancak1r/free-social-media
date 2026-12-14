"""FastAPI skeleton: upstream-compatible GET routes behind a provider protocol.

Routes (candidate contract):
  GET /free/tiktok/search? q=&publish_window=&sort=&limit=
  GET /free/tiktok/profile?username=
  GET /free/tiktok/videos? username=&limit=
  GET /free/tiktok/video?   url= | id=
  GET /free/tiktok/comments?url= | id=&limit=
  GET /free/tiktok/transcript?url= | id=
"""
import hashlib
import json
import logging
import os
import platform
import re
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode

from fastapi import Body, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware

from app.cache import CACHE_STATE, DEFAULT_TTLS
from app.config import validate_config
from app.errors import ApiError, bad_request, provider_unavailable
from app.provider import (
    COMMENTS_DEFAULT_MAX,
    SEARCH_MAX,
    VIDEOS_MAX,
    EnvTikTokProvider,
    TikTokProvider,
    clean_username,
    parse_video_ref,
    validate_language,
    validate_limit,
    validate_publish_window,
    validate_region,
    validate_sort,
)
from app.rate_limit import RATE_STATE
from app.schemas import (
    Comment,
    CommentsRequest,
    CommentsResponse,
    ProfileRequest,
    ProfileResponse,
    SearchRequest,
    SearchResponse,
    Segment,
    TranscriptRequest,
    TranscriptResponse,
    Video,
    VideoRequest,
    VideoResponse,
    VideosRequest,
    VideosResponse,
)

_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def _sanitize_request_id(value: str | None) -> str:
    """Echo a sane incoming x-request-id, otherwise mint a fresh one."""
    candidate = (value or "").strip()
    if candidate and _REQUEST_ID_RE.fullmatch(candidate):
        return candidate
    return uuid.uuid4().hex


MAX_BODY_BYTES = 64 * 1024  # POST/PUT/PATCH ceiling, counted from the stream

ROUTES = [
    "/free/tiktok/search",
    "/free/tiktok/profile",
    "/free/tiktok/videos",
    "/free/tiktok/video",
    "/free/tiktok/comments",
    "/free/tiktok/transcript",
    "/free/instagram/search",
    "/free/instagram/profile",
    "/free/instagram/videos",
    "/free/instagram/video",
    "/free/instagram/comments",
    "/free/instagram/transcript",
    "/free/x/search",
    "/free/x/profile",
    "/free/x/videos",
    "/free/x/video",
    "/free/x/comments",
    "/free/x/transcript",
    "/free/youtube/search",
    "/free/youtube/profile",
    "/free/youtube/videos",
    "/free/youtube/video",
    "/free/youtube/comments",
    "/free/youtube/transcript",
]


class _BodyLimitMiddleware:
    """Pure-ASGI stream-counted body ceiling (POST/PUT/PATCH).

    Content-Length is never trusted: chunks are counted as they arrive
    and the request aborts with a shaped 413 past MAX_BODY_BYTES, before
    downstream parsing. Within the limit the buffered body is replayed
    through a fresh receive callable. Pure ASGI (not BaseHTTPMiddleware)
    so the replacement receive actually reaches downstream handlers.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                return  # client disconnected mid-body; nothing to answer
            chunk = message.get("body", b"") or b""
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                err = ApiError(
                    413,
                    f"request body too large (max {MAX_BODY_BYTES} bytes)",
                    "request_too_large",
                )
                body = json.dumps(err.body()).encode()
                await send({
                    "type": "http.response.start",
                    "status": 413,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        return await self.app(scope, replay, send)


def _project_fields(result: dict, fields: str, *, top_fields=None, item_fields_allowed=None) -> dict:
    """Project a result dict to the requested ?fields= keys (GET only).

    Requested names may be top-level keys (kept whole, including nested
    author/music objects) or item keys inside a top-level ``items`` /
    ``segments`` list (each item dict is filtered to those keys).
    Unknown names and an empty list are a shaped 400. Callers return
    the projection via JSONResponse so response_model defaults do not
    re-add dropped keys.

    ``top_fields`` / ``item_fields_allowed`` are the endpoint's RESPONSE
    SCHEMA field sets: validation is schema-derived, never inferred
    from the current payload — so an empty items list (offset past the
    end) still accepts valid item fields and returns ``{"items": []}``.
    """
    requested = [f.strip() for f in fields.split(",") if f.strip()]
    if not requested:
        raise bad_request("fields must not be empty")
    list_keys = ("items", "segments")
    derived_item_keys = {
        k
        for key in list_keys
        if isinstance(result.get(key), list)
        for item in result[key]
        if isinstance(item, dict)
        for k in item
    }
    allowed_top = set(top_fields) if top_fields is not None else set(result.keys())
    allowed_item = set(item_fields_allowed) if item_fields_allowed is not None else derived_item_keys
    allowed = allowed_top | allowed_item
    unknown = [f for f in requested if f not in allowed]
    if unknown:
        raise bad_request(f"unknown fields: {', '.join(unknown)}")
    wanted = set(requested)
    item_fields = wanted & allowed_item
    out: dict = {}
    for key, value in result.items():
        if key in list_keys and isinstance(value, list):
            if item_fields:
                out[key] = [
                    {ik: iv for ik, iv in item.items() if ik in item_fields}
                    if isinstance(item, dict)
                    else item
                    for item in value
                ]
            elif key in wanted:
                out[key] = value
            continue
        if key in wanted:
            out[key] = value
    return out


def _accept_language(request: Request) -> str:
    """First Accept-Language tag, validated; garbage/missing -> "en".

    The header is a hint, never an error: an invalid first tag falls
    back to English rather than failing the request. Explicit
    ?language= always wins (resolved by the caller).
    """
    raw = request.headers.get("Accept-Language")
    if not raw:
        return "en"
    first = raw.split(",")[0].split(";")[0].strip()
    if not first or first == "*":
        return "en"
    try:
        return validate_language(first)
    except ApiError:
        return "en"


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Weak If-None-Match comparison: `*`, listed tags, W/ prefixes."""
    if not if_none_match:
        return False
    for token in if_none_match.split(","):
        token = token.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == etag:
            return True
    return False


# Instantaneous-state endpoints: responses must never be stored by any
# intermediary/browser cache (the ETag layer covers /free/tiktok/* only).
_HEALTH_NO_STORE_PATHS = frozenset({"/health", "/health/cache", "/readyz", "/version"})


class _ETagMiddleware:
    """ETag + TTL-aligned Cache-Control for GET /free/tiktok/* only.

    200 responses get a strong ETag over the exact bytes sent (post-gzip
    when compressed) and ``Cache-Control: private, max-age=<DiskCache
    TTL>``; a matching If-None-Match shortens the reply to an empty 304.
    POSTs and ?no_cache=true GETs get ``Cache-Control: no-store`` and no
    ETag. Everything else (errors, non-TikTok paths) streams untouched.
    Registered alongside the body-limit layer so the logging/security
    middleware still wrap 304s outbound.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not (scope.get("path") or "").startswith("/free/tiktok/"):
            return await self.app(scope, receive, send)
        headers_in = {k.lower(): v for k, v in scope.get("headers", [])}
        query = dict(parse_qsl((scope.get("query_string") or b"").decode("latin-1")))
        no_cache = query.get("no_cache", "").lower() in ("true", "1", "yes", "on")
        if scope.get("method") != "GET" or no_cache:

            async def send_no_store(message):
                if message.get("type") == "http.response.start":
                    hdrs = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                    hdrs.append((b"cache-control", b"no-store"))
                    message = {**message, "headers": hdrs}
                await send(message)

            return await self.app(scope, receive, send_no_store)

        endpoint = (scope.get("path") or "").rstrip("/").rsplit("/", 1)[-1]
        ttl = DEFAULT_TTLS.get(endpoint, 0)
        in_match = headers_in.get(b"if-none-match", b"").decode("latin-1") or None
        state: dict = {"start": None, "chunks": [], "passthrough": False}

        async def send_buffered(message):
            if state["passthrough"]:
                return await send(message)
            if message.get("type") == "http.response.start":
                if message.get("status") != 200:
                    state["passthrough"] = True
                    return await send(message)
                state["start"] = message
                return
            if message.get("type") == "http.response.body":
                state["chunks"].append(message.get("body", b"") or b"")
                if message.get("more_body", False):
                    return
                body = b"".join(state["chunks"])
                etag = '"' + hashlib.sha256(body).hexdigest() + '"'
                start = state["start"]
                hdrs = [
                    (k, v)
                    for k, v in start.get("headers", [])
                    if k.lower() not in (b"cache-control", b"etag")
                ]
                hdrs.append((b"etag", etag.encode()))
                hdrs.append((b"cache-control", f"private, max-age={ttl}".encode()))
                if _etag_matches(in_match, etag):
                    hdrs = [
                        (k, v)
                        for k, v in hdrs
                        if k.lower() not in (b"content-length", b"content-encoding")
                    ]
                    await send({"type": "http.response.start", "status": 304, "headers": hdrs})
                    await send({"type": "http.response.body", "body": b""})
                    return
                await send({**start, "headers": hdrs})
                await send({"type": "http.response.body", "body": body})
                return
            return await send(message)

        return await self.app(scope, receive, send_buffered)


def _declared_provider_name(provider) -> str:
    """Provider display name WITHOUT resolving the env provider.

    ``EnvTikTokProvider.name`` resolves (and memoizes) the real provider —
    including its disk cache — so side-effect-free surfaces (/readyz, the
    request logger) derive the name from FREE_SOCIAL_PROVIDER instead.
    Injected providers answer directly.
    """
    if isinstance(provider, EnvTikTokProvider):
        kind = os.environ.get("FREE_SOCIAL_PROVIDER", "fixture").strip().lower() or "fixture"
        return "tiktok" if kind in ("tiktok", "tiktokapi") else kind
    return provider.name


def create_app(provider: TikTokProvider | None = None) -> FastAPI:
    # Lazy env resolution: an unknown FREE_SOCIAL_PROVIDER must surface as a
    # 503 ApiError inside request handling, not crash at import time.
    prov = provider or EnvTikTokProvider()
    insta = EnvTikTokProvider(platform="instagram")
    xprov = EnvTikTokProvider(platform="x")
    yprov = EnvTikTokProvider(platform="youtube")
    _started_at = time.time()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Fail-fast env audit at startup: print every configuration problem
        # as a shaped JSON line now instead of surprising the first request.
        # Startup still proceeds (unknown-provider 503-per-request behavior
        # is preserved), but warmup is gated: it runs only for a valid
        # configuration, matching the comment/behavior exactly.
        problems = validate_config()
        for problem in problems:
            print(
                json.dumps({"code": 503, "message": problem, "error": "invalid_configuration"}),
                file=sys.stderr,
            )
        # Establish the single browser session once at startup (warmup), not
        # lazily on the first cache miss. A warmup failure (e.g. missing
        # browser) is logged and startup continues: requests then surface
        # the same shaped error per request.
        warmup = getattr(prov, "warmup", None)
        if callable(warmup) and not problems:
            try:
                warmup()
            except ApiError as exc:
                print(f"provider warmup skipped: {exc.message}", file=sys.stderr)
        try:
            yield
        finally:
            close = getattr(prov, "close", None)
            if callable(close):
                close()

    def eff(no_cache: bool = False):
        """Per-request provider: ?no_cache=true bypasses cache reads (but
        the fresh result still refreshes the stored entry)."""
        if no_cache and hasattr(prov, "bypass"):
            return prov.bypass()
        return prov

    def ieff(no_cache: bool = False):
        """Same bypass semantics for the Instagram provider."""
        if no_cache and hasattr(insta, "bypass"):
            return insta.bypass()
        return insta

    def xeff(no_cache: bool = False):
        """Same bypass semantics for the X provider."""
        if no_cache and hasattr(xprov, "bypass"):
            return xprov.bypass()
        return xprov

    def yeff(no_cache: bool = False):
        """Same bypass semantics for the YouTube provider."""
        if no_cache and hasattr(yprov, "bypass"):
            return yprov.bypass()
        return yprov

    app = FastAPI(
        title="free-social-media",
        version="0.1.0",
        lifespan=lifespan,
        # Swagger UI Try-it targets the loopback server instead of an
        # implied production root (this service is local-only).
        servers=[{"url": "http://127.0.0.1:8000", "description": "Local server (default)"}],
    )
    # Gzip for large text payloads (search/videos). Registered before the
    # logging middleware below, so request logging stays outermost and
    # status/duration/x-request-id semantics are unchanged. Responses
    # below the threshold and already-encoded bodies pass through untouched;
    # clients without Accept-Encoding: gzip get plain responses.
    if os.environ.get("FREE_SOCIAL_GZIP", "").strip().lower() not in ("off", "0", "false", "no"):
        app.add_middleware(GZipMiddleware, minimum_size=1024)
    # Registered before the log/security @app.middleware decorators below,
    # so those wrap this layer and 413s still get logged and headered.
    app.add_middleware(_BodyLimitMiddleware)
    app.add_middleware(_ETagMiddleware)

    @app.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError):
        headers = {}
        retry_after = getattr(exc, "retry_after", None)
        if retry_after is not None:
            headers["Retry-After"] = str(int(retry_after))
        return JSONResponse(status_code=exc.status, content=exc.body(), headers=headers)

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_: Request, exc: StarletteHTTPException):
        # Unknown routes/methods (404/405) use the upstream shape too, not
        # FastAPI's default {"detail": ...} body.
        error_name = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        message = exc.detail if isinstance(exc.detail, str) else error_name
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.status_code, "message": message, "error": error_name},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", ()))
        err = bad_request(f"{loc}: {first.get('msg', 'invalid input')}".strip(": "))
        return JSONResponse(status_code=err.status, content=err.body())

    # Structured logging: one JSON object per line on stderr via the
    # standard logging module (handler rebound per app so tests capture it).
    logger = logging.getLogger("free_social.http")
    logger.handlers.clear()
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.propagate = False
    logger.setLevel(logging.INFO)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        # Structured request log to stderr as one JSON line per request.
        # Never logs query strings, bodies, headers, or secrets. Every
        # response carries x-request-id for client/log correlation.
        request_id = _sanitize_request_id(request.headers.get("x-request-id"))
        cache_state: dict = {}
        rate_state: dict = {}
        CACHE_STATE.set(cache_state)
        RATE_STATE.set(rate_state)
        start = time.perf_counter()

        def _apply_server_timing(response) -> None:
            # Server-Timing breakdown from the same measurements as the
            # request log: total duration plus cache outcome when the
            # provider touched the cache. Values only — no secrets.
            dur_ms = (time.perf_counter() - start) * 1000
            parts = [f"total;dur={dur_ms:.1f}"]
            if cache_state.get("cache"):
                parts.append(f'cache;desc="{cache_state["cache"]}"')
            response.headers.setdefault("Server-Timing", ", ".join(parts))

        def _apply_rate_headers(response) -> None:
            # Quota consumed upstream this request: expose remaining/reset.
            # Cache hits never reach the limiter, so rate_state stays empty
            # and no headers are added. 429s get Retry-After (also set by
            # the ApiError handler; setdefault keeps one authoritative value).
            if response.status_code == 429 and rate_state.get("retry_after") is not None:
                response.headers.setdefault("Retry-After", str(int(rate_state["retry_after"])))
            elif rate_state.get("remaining") is not None:
                response.headers.setdefault("X-RateLimit-Remaining", str(int(rate_state["remaining"])))
                if rate_state.get("reset") is not None:
                    response.headers.setdefault("X-RateLimit-Reset", str(int(rate_state["reset"])))

        if os.environ.get("FREE_SOCIAL_LOG", "").strip().lower() in ("off", "0", "false", "no"):
            try:
                response = await call_next(request)
            except Exception:
                synthesized = JSONResponse(
                    status_code=500,
                    content={"code": 500, "message": "internal error", "error": "internal_error"},
                    headers={"x-request-id": request_id},
                )
                _apply_server_timing(synthesized)
                return synthesized
            response.headers["x-request-id"] = request_id
            _apply_rate_headers(response)
            _apply_server_timing(response)
            return response

        def _provider_name() -> str:
            try:
                return _declared_provider_name(prov)
            except Exception:
                return "unknown"

        def _log(status: int) -> None:
            entry = {
                "event": "request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": status,
                "duration_ms": round((time.perf_counter() - start) * 1000),
                "provider": _provider_name(),
                "cache": cache_state.get("cache"),
                "rate_limited": bool(rate_state.get("rate_limited") or status == 429),
            }
            logger.info(json.dumps(entry))

        try:
            response = await call_next(request)
        except Exception:
            # Unhandled downstream error: still log (status 500) and still
            # carry x-request-id on a shaped 500 response; the exception
            # message itself is never logged (it may contain secrets).
            _log(500)
            synthesized = JSONResponse(
                status_code=500,
                content={"code": 500, "message": "internal error", "error": "internal_error"},
                headers={"x-request-id": request_id},
            )
            _apply_server_timing(synthesized)
            return synthesized
        # Header first, on every path past this point (incl. error-level skip).
        response.headers["x-request-id"] = request_id
        _apply_rate_headers(response)
        _apply_server_timing(response)
        status = response.status_code
        level = os.environ.get("FREE_SOCIAL_LOG_LEVEL", "all").strip().lower()
        if level == "error" and status < 400:
            return response
        _log(status)
        return response

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # Defense-in-depth headers on every response. Existing upstream
        # values win (setdefault).
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        # Tight but /docs-safe: Swagger UI loads from cdn.jsdelivr.net
        # with inline bootstrap, everything else stays 'self'.
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
            "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
            "img-src 'self' data:",
        )
        if request.url.path in _HEALTH_NO_STORE_PATHS:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # Local-only CORS, registered LAST so it wraps everything (including
    # synthesized 500s from the logging layer): browser tools on
    # localhost/127.0.0.1 (any port) may call this server;
    # FREE_SOCIAL_CORS_ORIGINS (comma-separated) adds explicit origins.
    # No credentials, no wildcard (`*` entries are dropped here and
    # flagged by validate_config) — the `null` file:// origin is
    # deliberately not allowed.
    extra_origins = [
        o.strip()
        for o in os.environ.get("FREE_SOCIAL_CORS_ORIGINS", "").split(",")
        if o.strip() and o.strip() != "*"
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=extra_origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=False,
        allow_methods=["GET", "HEAD", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "If-None-Match", "X-Request-ID"],
        expose_headers=["ETag", "Link", "X-Request-ID", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After"],
    )

    @app.get("/")
    def root():
        return {"service": "free-social-media", "provider": prov.name, "endpoints": ROUTES}

    def _cache_stats() -> dict:
        stats_fn = getattr(prov, "cache_stats", None)
        if callable(stats_fn):
            return stats_fn()
        return {"hits": 0, "misses": 0, "corrupts": 0, "entries": 0, "bytes": 0, "oldest_entry_age_seconds": 0, "expired_entries": 0, "hit_rate": 0}

    @app.get("/health")
    def health():
        # prov.name first: unknown-provider resolution still surfaces 503.
        name = prov.name
        fn = getattr(prov, "session_health", None)
        try:
            session = fn() if callable(fn) else {
                "valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
                "has_browser": False, "started": False,
            }
        except ApiError:
            raise
        except Exception:
            session = {"valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
                       "has_browser": False, "started": False}
        return {
            "status": "ok",
            "provider": name,
            "session": session,
            "cache": _cache_stats(),
            "uptime_seconds": max(0, int(time.time() - _started_at)),
            "started_at": datetime.fromtimestamp(_started_at, tz=timezone.utc).isoformat(),
        }

    @app.get("/readyz")
    def readyz():
        # Shallow readiness: validate_config first (its provider check
        # also covers an unknown FREE_SOCIAL_PROVIDER), then a name that
        # never resolves the env provider. No warmup, no session_health,
        # no provider/cache construction — safe to poll as a startup gate.
        problems = validate_config()
        if problems:
            raise ApiError(503, "; ".join(problems), "invalid_configuration")
        try:
            name = _declared_provider_name(prov)
        except ApiError as exc:
            raise provider_unavailable(exc.message) from exc
        return {"status": "ready", "provider": name, "config_ok": not problems}

    @app.get("/version")
    def version():
        # Which build is running, without resolving the provider (same
        # no-initialization rule as /readyz).
        try:
            from importlib.metadata import version as _pkg_version

            pkg_version = _pkg_version("free-social-media")
        except Exception:
            pkg_version = "0.1.0"
        return {
            "service": "free-social-media",
            "version": pkg_version,
            "provider": _declared_provider_name(prov),
            "python_version": platform.python_version(),
            "started_at": datetime.fromtimestamp(_started_at, tz=timezone.utc).isoformat(),
            "uptime_seconds": max(0, int(time.time() - _started_at)),
        }

    @app.post("/session/reset")
    def session_reset():
        # Local-operator recovery: drop the persistent browser session so
        # the next request lazily builds a fresh one (new msToken cookies
        # from env). No provider resolution happens here — close() on the
        # env wrapper is a no-op until a session actually exists. This is
        # a trusted-local endpoint like the rest of the server (loopback
        # only); the request is logged like any other.
        close = getattr(prov, "close", None)
        if callable(close):
            close()
        return {"status": "reset", "provider": _declared_provider_name(prov)}

    @app.get("/health/cache")
    def health_cache():
        return _cache_stats()

    @app.get("/endpoints")
    def endpoints():
        return {"provider": prov.name, "endpoints": ROUTES}

    # Shared operation helpers: GET (query) and POST (JSON body, upstream
    # run-style) aliases funnel into exactly the same validation/provider
    # calls, so error shapes and semantics cannot drift between methods.
    def _do_search(q, publish_window, sort, limit, region, no_cache, offset=0, min_likes=0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None):
        if not q or not str(q).strip():
            raise bad_request("q is required")
        validate_publish_window(publish_window)
        validate_sort(sort)
        validate_limit(limit, maximum=SEARCH_MAX)
        return eff(no_cache).search(str(q).strip(), publish_window=publish_window, sort=sort, limit=limit, region=validate_region(region), offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares)

    def _do_profile(username, no_cache):
        return eff(no_cache).profile(clean_username(username))

    def _do_videos(username, limit, cursor, no_cache, sort=None, publish_window="all", min_duration_ms=None, max_duration_ms=None, hashtag=None):
        validate_limit(limit, maximum=VIDEOS_MAX)
        return eff(no_cache).videos(clean_username(username), limit=limit, cursor=cursor, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)

    def _do_video(url, id, no_cache):
        vid, canonical = parse_video_ref(url, id)
        return eff(no_cache).video(vid, canonical or url)

    def _do_comments(url, id, limit, cursor, no_cache, reply_to=None, sort=None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None):
        validate_limit(limit, maximum=COMMENTS_DEFAULT_MAX)
        vid, canonical = parse_video_ref(url, id)
        return eff(no_cache).comments(vid, canonical or url, limit=limit, cursor=cursor, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)

    def _do_transcript(url, id, language, format, no_cache, from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False):
        vid, canonical = parse_video_ref(url, id)
        return eff(no_cache).transcript(
            vid, canonical or url, language=language, format=format, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments
        )

    @app.get("/free/tiktok/search", response_model=SearchResponse)
    def search(q: str | None = None, publish_window: str = "30d", sort: str = "most_liked", limit: int = 20, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors: str | None = None, hashtag: str | None = None, dedupe_authors: bool = False, created_after: str | None = None, created_before: str | None = None, min_duration_ms: int = 0, max_likes: int | None = None, max_shares: int | None = None, fields: str | None = None, no_cache: bool = False):
        result = _do_search(q, publish_window, sort, limit, region, no_cache, offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares)
        # JSONResponse bypasses response_model defaults, which would
        # otherwise re-add projected-out fields.
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields,
                top_fields=SearchResponse.model_fields, item_fields_allowed=Video.model_fields,
            ))
        return result

    @app.post("/free/tiktok/search", response_model=SearchResponse)
    def search_post(payload: SearchRequest | None = Body(default=None)):
        p = payload or SearchRequest()
        return _do_search(
            p.q,
            p.publish_window or "30d",
            p.sort or "most_liked",
            p.limit if p.limit is not None else 20,
            p.region or "US",
            p.no_cache,
            offset=p.offset if p.offset is not None else 0,
            min_likes=p.min_likes if p.min_likes is not None else 0,
            exclude_authors=p.exclude_authors,
            hashtag=p.hashtag,
            dedupe_authors=p.dedupe_authors,
            created_after=p.created_after,
            created_before=p.created_before,
            min_duration_ms=p.min_duration_ms if p.min_duration_ms is not None else 0,
            max_likes=p.max_likes,
            max_shares=p.max_shares,
        )

    @app.get("/free/tiktok/profile", response_model=ProfileResponse)
    def profile(username: str | None = None, fields: str | None = None, no_cache: bool = False):
        result = _do_profile(username, no_cache)
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields, top_fields=ProfileResponse.model_fields, item_fields_allowed=set(),
            ))
        return result

    @app.post("/free/tiktok/profile", response_model=ProfileResponse)
    def profile_post(payload: ProfileRequest | None = Body(default=None)):
        p = payload or ProfileRequest()
        return _do_profile(p.username, p.no_cache)

    def _next_link(request: Request, result: dict) -> str | None:
        # RFC 5988 next-page link mirroring the body's next_cursor, only
        # when there IS a next page. Relative URL keeps current query
        # params (limit/sort/reply_to/...) with cursor replaced.
        cursor = result.get("next_cursor") if isinstance(result, dict) else None
        if not cursor:
            return None
        params = [(k, v) for k, v in request.query_params.multi_items() if k != "cursor"]
        params.append(("cursor", str(cursor)))
        return f'<{request.url.path}?{urlencode(params)}>; rel="next"'

    @app.get("/free/tiktok/videos", response_model=VideosResponse)
    def videos(request: Request, response: Response, username: str | None = None, limit: int = 10, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms: int | None = None, max_duration_ms: int | None = None, hashtag: str | None = None, fields: str | None = None, no_cache: bool = False):
        result = _do_videos(username, limit, cursor, no_cache, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)
        link = _next_link(request, result)
        if link:
            response.headers["Link"] = link
        if fields is not None:
            projected = JSONResponse(content=_project_fields(
                result, fields,
                top_fields=VideosResponse.model_fields, item_fields_allowed=Video.model_fields,
            ))
            if link:
                projected.headers["Link"] = link
            return projected
        return result

    @app.post("/free/tiktok/videos", response_model=VideosResponse)
    def videos_post(payload: VideosRequest | None = Body(default=None)):
        p = payload or VideosRequest()
        return _do_videos(
            p.username,
            p.limit if p.limit is not None else 10,
            p.cursor,
            p.no_cache,
            sort=p.sort,
            publish_window=p.publish_window or "all",
            min_duration_ms=p.min_duration_ms,
            max_duration_ms=p.max_duration_ms,
            hashtag=p.hashtag,
        )

    @app.get("/free/tiktok/video", response_model=VideoResponse)
    def video(url: str | None = None, id: str | None = None, fields: str | None = None, no_cache: bool = False):
        result = _do_video(url, id, no_cache)
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields, top_fields=VideoResponse.model_fields, item_fields_allowed=set(),
            ))
        return result

    @app.post("/free/tiktok/video", response_model=VideoResponse)
    def video_post(payload: VideoRequest | None = Body(default=None)):
        p = payload or VideoRequest()
        return _do_video(p.url, p.id, p.no_cache)

    @app.get("/free/tiktok/comments", response_model=CommentsResponse, response_model_exclude_none=True)
    def comments(request: Request, response: Response, url: str | None = None, id: str | None = None, limit: int = 20, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors: str | None = None, hashtag: str | None = None, min_replies: int = 0, max_likes: int | None = None, fields: str | None = None, no_cache: bool = False):
        result = _do_comments(url, id, limit, cursor, no_cache, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)
        link = _next_link(request, result)
        if link:
            response.headers["Link"] = link
        if fields is not None:
            projected = JSONResponse(content=_project_fields(
                result, fields,
                top_fields=CommentsResponse.model_fields, item_fields_allowed=Comment.model_fields,
            ))
            if link:
                projected.headers["Link"] = link
            return projected
        return result

    @app.post("/free/tiktok/comments", response_model=CommentsResponse, response_model_exclude_none=True)
    def comments_post(payload: CommentsRequest | None = Body(default=None)):
        p = payload or CommentsRequest()
        return _do_comments(
            p.url,
            p.id,
            p.limit if p.limit is not None else 20,
            p.cursor,
            p.no_cache,
            reply_to=p.reply_to,
            sort=p.sort,
            exclude_authors=p.exclude_authors,
            hashtag=p.hashtag,
            min_replies=p.min_replies if p.min_replies is not None else 0,
            max_likes=p.max_likes,
        )

    @app.get("/free/tiktok/transcript", response_model=TranscriptResponse, response_model_exclude_none=True)
    def transcript(request: Request, response: Response, url: str | None = None, id: str | None = None, language: str | None = None, format: str = "json", from_ms: int | None = None, to_ms: int | None = None, max_chars: int | None = None, whisper_model: str | None = None, translate: str | None = None, word_timestamps: bool = False, merge_gap_ms: int | None = None, vad_filter: bool = False, min_segment_chars: int | None = None, dedupe_segments: bool = False, fields: str | None = None, no_cache: bool = False):
        effective = language if language is not None else _accept_language(request)
        # The ETag layer serves this GET with a day-long private max-age;
        # without Vary, a cache could replay one language's body for a
        # different Accept-Language on the same URL.
        response.headers["Vary"] = "Accept-Language"
        result = _do_transcript(url, id, effective, format, no_cache, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments)
        if fields is not None:
            projected = JSONResponse(content=_project_fields(
                result, fields,
                top_fields=TranscriptResponse.model_fields, item_fields_allowed=Segment.model_fields,
            ))
            projected.headers["Vary"] = "Accept-Language"
            return projected
        return result

    @app.post("/free/tiktok/transcript", response_model=TranscriptResponse, response_model_exclude_none=True)
    def transcript_post(request: Request, payload: TranscriptRequest | None = Body(default=None)):
        p = payload or TranscriptRequest()
        effective = p.language or _accept_language(request)
        return _do_transcript(p.url, p.id, effective, p.format, p.no_cache, from_ms=p.from_ms, to_ms=p.to_ms, max_chars=p.max_chars, whisper_model=p.whisper_model, translate=p.translate, word_timestamps=p.word_timestamps, merge_gap_ms=p.merge_gap_ms, vad_filter=p.vad_filter, min_segment_chars=p.min_segment_chars, dedupe_segments=p.dedupe_segments)

    # -- Instagram (same 6 ops, platform-selected provider) --------------
    def _ido_search(q, publish_window, sort, limit, region, no_cache, offset=0, min_likes=0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None):
        if not q or not str(q).strip():
            raise bad_request("q is required")
        validate_publish_window(publish_window)
        validate_sort(sort)
        validate_limit(limit, maximum=SEARCH_MAX)
        return ieff(no_cache).search(str(q).strip(), publish_window=publish_window, sort=sort, limit=limit, region=validate_region(region), offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares)

    def _ido_profile(username, no_cache):
        if not username or not str(username).strip():
            raise bad_request("username is required")
        return ieff(no_cache).profile(str(username).strip())

    def _ido_videos(username, limit, cursor, no_cache, sort=None, publish_window="all", min_duration_ms=None, max_duration_ms=None, hashtag=None):
        validate_limit(limit, maximum=VIDEOS_MAX)
        if not username or not str(username).strip():
            raise bad_request("username is required")
        return ieff(no_cache).videos(str(username).strip(), limit=limit, cursor=cursor, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)

    def _ido_video(url, id, no_cache):
        if not url and not id:
            raise bad_request("url or id is required")
        return ieff(no_cache).video(str(id or ""), url)

    def _ido_comments(url, id, limit, cursor, no_cache, reply_to=None, sort=None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None):
        validate_limit(limit, maximum=COMMENTS_DEFAULT_MAX)
        if not url and not id:
            raise bad_request("url or id is required")
        return ieff(no_cache).comments(str(id or ""), url, limit=limit, cursor=cursor, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)

    def _ido_transcript(url, id, language, format, no_cache, from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False):
        if not url and not id:
            raise bad_request("url or id is required")
        return ieff(no_cache).transcript(str(id or ""), url, language=language or "en", format=format, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments)

    @app.get("/free/instagram/search", response_model=SearchResponse)
    def instagram_search(q: str | None = None, publish_window: str = "30d", sort: str = "most_liked", limit: int = 20, region: str = "US", offset: int = 0, min_likes: int = 0, exclude_authors: str | None = None, hashtag: str | None = None, dedupe_authors: bool = False, created_after: str | None = None, created_before: str | None = None, min_duration_ms: int = 0, max_likes: int | None = None, max_shares: int | None = None, fields: str | None = None, no_cache: bool = False):
        result = _ido_search(q, publish_window, sort, limit, region, no_cache, offset=offset, min_likes=min_likes, exclude_authors=exclude_authors, hashtag=hashtag, dedupe_authors=dedupe_authors, created_after=created_after, created_before=created_before, min_duration_ms=min_duration_ms, max_likes=max_likes, max_shares=max_shares)
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields,
                top_fields=SearchResponse.model_fields, item_fields_allowed=Video.model_fields,
            ))
        return result

    @app.get("/free/instagram/profile", response_model=ProfileResponse)
    def instagram_profile(username: str | None = None, fields: str | None = None, no_cache: bool = False):
        result = _ido_profile(username, no_cache)
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields, top_fields=ProfileResponse.model_fields, item_fields_allowed=set(),
            ))
        return result

    @app.get("/free/instagram/videos", response_model=VideosResponse)
    def instagram_videos(username: str | None = None, limit: int = 10, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms: int | None = None, max_duration_ms: int | None = None, hashtag: str | None = None, fields: str | None = None, no_cache: bool = False):
        result = _ido_videos(username, limit, cursor, no_cache, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields, top_fields=VideosResponse.model_fields, item_fields_allowed=Video.model_fields,
            ))
        return result

    @app.get("/free/instagram/video", response_model=VideoResponse)
    def instagram_video(url: str | None = None, id: str | None = None, fields: str | None = None, no_cache: bool = False):
        result = _ido_video(url, id, no_cache)
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields, top_fields=VideoResponse.model_fields, item_fields_allowed=set(),
            ))
        return result

    @app.get("/free/instagram/comments", response_model=CommentsResponse, response_model_exclude_none=True)
    def instagram_comments(url: str | None = None, id: str | None = None, limit: int = 20, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors: str | None = None, hashtag: str | None = None, min_replies: int = 0, max_likes: int | None = None, fields: str | None = None, no_cache: bool = False):
        result = _ido_comments(url, id, limit, cursor, no_cache, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)
        if fields is not None:
            return JSONResponse(content=_project_fields(
                result, fields, top_fields=CommentsResponse.model_fields, item_fields_allowed=Comment.model_fields,
            ))
        return result

    @app.post("/free/instagram/search", response_model=SearchResponse)
    def instagram_search_post(payload: SearchRequest | None = Body(default=None)):
        p = payload or SearchRequest()
        return _ido_search(
            p.q,
            p.publish_window or "all",
            p.sort or "most_liked",
            p.limit if p.limit is not None else 20,
            p.region or "US",
            p.no_cache,
            offset=p.offset if p.offset is not None else 0,
            min_likes=p.min_likes if p.min_likes is not None else 0,
            exclude_authors=p.exclude_authors,
            hashtag=p.hashtag,
            dedupe_authors=p.dedupe_authors,
            created_after=p.created_after,
            created_before=p.created_before,
            min_duration_ms=p.min_duration_ms if p.min_duration_ms is not None else 0,
            max_likes=p.max_likes,
            max_shares=p.max_shares,
        )

    @app.post("/free/instagram/profile", response_model=ProfileResponse)
    def instagram_profile_post(payload: ProfileRequest | None = Body(default=None)):
        p = payload or ProfileRequest()
        return _ido_profile(p.username, p.no_cache)

    @app.post("/free/instagram/videos", response_model=VideosResponse)
    def instagram_videos_post(payload: VideosRequest | None = Body(default=None)):
        p = payload or VideosRequest()
        return _ido_videos(
            p.username,
            p.limit if p.limit is not None else 10,
            p.cursor,
            p.no_cache,
            sort=p.sort,
            publish_window=p.publish_window or "all",
            min_duration_ms=p.min_duration_ms,
            max_duration_ms=p.max_duration_ms,
            hashtag=p.hashtag,
        )

    @app.post("/free/instagram/video", response_model=VideoResponse)
    def instagram_video_post(payload: VideoRequest | None = Body(default=None)):
        p = payload or VideoRequest()
        return _ido_video(p.url, p.id, p.no_cache)

    @app.post("/free/instagram/comments", response_model=CommentsResponse, response_model_exclude_none=True)
    def instagram_comments_post(payload: CommentsRequest | None = Body(default=None)):
        p = payload or CommentsRequest()
        return _ido_comments(
            p.url,
            p.id,
            p.limit if p.limit is not None else 20,
            p.cursor,
            p.no_cache,
            reply_to=p.reply_to,
            sort=p.sort,
            exclude_authors=p.exclude_authors,
            hashtag=p.hashtag,
            min_replies=p.min_replies if p.min_replies is not None else 0,
            max_likes=p.max_likes,
        )

    @app.post("/free/instagram/transcript", response_model=TranscriptResponse, response_model_exclude_none=True)
    def instagram_transcript_post(request: Request, payload: TranscriptRequest | None = Body(default=None)):
        p = payload or TranscriptRequest()
        effective = p.language or _accept_language(request)
        return _ido_transcript(
            p.url, p.id, effective, p.format, p.no_cache,
            from_ms=p.from_ms, to_ms=p.to_ms, max_chars=p.max_chars,
            whisper_model=p.whisper_model, translate=p.translate,
            word_timestamps=p.word_timestamps, merge_gap_ms=p.merge_gap_ms,
            vad_filter=p.vad_filter, min_segment_chars=p.min_segment_chars,
            dedupe_segments=p.dedupe_segments,
        )

    @app.get("/free/instagram/transcript", response_model=TranscriptResponse, response_model_exclude_none=True)
    def instagram_transcript(request: Request, response: Response, url: str | None = None, id: str | None = None, language: str | None = None, format: str = "json", from_ms: int | None = None, to_ms: int | None = None, max_chars: int | None = None, whisper_model: str | None = None, translate: str | None = None, word_timestamps: bool = False, merge_gap_ms: int | None = None, vad_filter: bool = False, min_segment_chars: int | None = None, dedupe_segments: bool = False, fields: str | None = None, no_cache: bool = False):
        effective = language if language is not None else _accept_language(request)
        response.headers["Vary"] = "Accept-Language"
        result = _ido_transcript(url, id, effective, format, no_cache, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments)
        if fields is not None:
            projected = JSONResponse(content=_project_fields(
                result, fields,
                top_fields=TranscriptResponse.model_fields, item_fields_allowed=Segment.model_fields,
            ))
            projected.headers["Vary"] = "Accept-Language"
            return projected
        return result

    # -- X (same 6 ops, platform-selected provider) -----------------------
    @app.get("/free/x/search", response_model=SearchResponse)
    def x_search(q: str | None = None, publish_window: str = "30d", sort: str = "most_liked", limit: int = 20, region: str = "US", fields: str | None = None, no_cache: bool = False):
        if not q or not str(q).strip():
            raise bad_request("q is required")
        validate_publish_window(publish_window)
        validate_sort(sort)
        validate_limit(limit, maximum=SEARCH_MAX)
        result = xeff(no_cache).search(str(q).strip(), publish_window=publish_window, sort=sort, limit=limit, region=validate_region(region))
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=SearchResponse.model_fields, item_fields_allowed=Video.model_fields))
        return result

    @app.get("/free/x/profile", response_model=ProfileResponse)
    def x_profile(username: str | None = None, fields: str | None = None, no_cache: bool = False):
        if not username or not str(username).strip():
            raise bad_request("username is required")
        result = xeff(no_cache).profile(str(username).strip())
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=ProfileResponse.model_fields, item_fields_allowed=set()))
        return result

    @app.get("/free/x/videos", response_model=VideosResponse)
    def x_videos(username: str | None = None, limit: int = 10, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms: int | None = None, max_duration_ms: int | None = None, hashtag: str | None = None, fields: str | None = None, no_cache: bool = False):
        validate_limit(limit, maximum=VIDEOS_MAX)
        if not username or not str(username).strip():
            raise bad_request("username is required")
        result = xeff(no_cache).videos(str(username).strip(), limit=limit, cursor=cursor, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=VideosResponse.model_fields, item_fields_allowed=Video.model_fields))
        return result

    @app.get("/free/x/video", response_model=VideoResponse)
    def x_video(url: str | None = None, id: str | None = None, fields: str | None = None, no_cache: bool = False):
        if not url and not id:
            raise bad_request("url or id is required")
        result = xeff(no_cache).video(str(id or ""), url)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=VideoResponse.model_fields, item_fields_allowed=set()))
        return result

    @app.get("/free/x/comments", response_model=CommentsResponse, response_model_exclude_none=True)
    def x_comments(url: str | None = None, id: str | None = None, limit: int = 20, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors: str | None = None, hashtag: str | None = None, min_replies: int = 0, max_likes: int | None = None, fields: str | None = None, no_cache: bool = False):
        validate_limit(limit, maximum=COMMENTS_DEFAULT_MAX)
        if not url and not id:
            raise bad_request("url or id is required")
        result = xeff(no_cache).comments(str(id or ""), url, limit=limit, cursor=cursor, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=CommentsResponse.model_fields, item_fields_allowed=Comment.model_fields))
        return result

    @app.get("/free/x/transcript", response_model=TranscriptResponse, response_model_exclude_none=True)
    def x_transcript(request: Request, response: Response, url: str | None = None, id: str | None = None, language: str | None = None, format: str = "json", from_ms: int | None = None, to_ms: int | None = None, max_chars: int | None = None, whisper_model: str | None = None, translate: str | None = None, word_timestamps: bool = False, merge_gap_ms: int | None = None, vad_filter: bool = False, min_segment_chars: int | None = None, dedupe_segments: bool = False, fields: str | None = None, no_cache: bool = False):
        if not url and not id:
            raise bad_request("url or id is required")
        effective = language if language is not None else _accept_language(request)
        response.headers["Vary"] = "Accept-Language"
        result = xeff(no_cache).transcript(str(id or ""), url, language=effective, format=format, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=TranscriptResponse.model_fields, item_fields_allowed=Segment.model_fields))
        return result

    # -- YouTube (same 6 ops, platform-selected provider) -----------------
    @app.get("/free/youtube/search", response_model=SearchResponse)
    def youtube_search(q: str | None = None, publish_window: str = "30d", sort: str = "most_liked", limit: int = 20, region: str = "US", fields: str | None = None, no_cache: bool = False):
        if not q or not str(q).strip():
            raise bad_request("q is required")
        validate_publish_window(publish_window)
        validate_sort(sort)
        validate_limit(limit, maximum=SEARCH_MAX)
        result = yeff(no_cache).search(str(q).strip(), publish_window=publish_window, sort=sort, limit=limit, region=validate_region(region))
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=SearchResponse.model_fields, item_fields_allowed=Video.model_fields))
        return result

    @app.get("/free/youtube/profile", response_model=ProfileResponse)
    def youtube_profile(username: str | None = None, fields: str | None = None, no_cache: bool = False):
        if not username or not str(username).strip():
            raise bad_request("username is required")
        result = yeff(no_cache).profile(str(username).strip())
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=ProfileResponse.model_fields, item_fields_allowed=set()))
        return result

    @app.get("/free/youtube/videos", response_model=VideosResponse)
    def youtube_videos(username: str | None = None, limit: int = 10, cursor: str | None = None, sort: str | None = None, publish_window: str = "all", min_duration_ms: int | None = None, max_duration_ms: int | None = None, hashtag: str | None = None, fields: str | None = None, no_cache: bool = False):
        validate_limit(limit, maximum=VIDEOS_MAX)
        if not username or not str(username).strip():
            raise bad_request("username is required")
        result = yeff(no_cache).videos(str(username).strip(), limit=limit, cursor=cursor, sort=sort, publish_window=publish_window, min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, hashtag=hashtag)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=VideosResponse.model_fields, item_fields_allowed=Video.model_fields))
        return result

    @app.get("/free/youtube/video", response_model=VideoResponse)
    def youtube_video(url: str | None = None, id: str | None = None, fields: str | None = None, no_cache: bool = False):
        if not url and not id:
            raise bad_request("url or id is required")
        result = yeff(no_cache).video(str(id or ""), url)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=VideoResponse.model_fields, item_fields_allowed=set()))
        return result

    @app.get("/free/youtube/comments", response_model=CommentsResponse, response_model_exclude_none=True)
    def youtube_comments(url: str | None = None, id: str | None = None, limit: int = 20, cursor: str | None = None, reply_to: str | None = None, sort: str | None = None, exclude_authors: str | None = None, hashtag: str | None = None, min_replies: int = 0, max_likes: int | None = None, fields: str | None = None, no_cache: bool = False):
        validate_limit(limit, maximum=COMMENTS_DEFAULT_MAX)
        if not url and not id:
            raise bad_request("url or id is required")
        result = yeff(no_cache).comments(str(id or ""), url, limit=limit, cursor=cursor, reply_to=reply_to, sort=sort, exclude_authors=exclude_authors, hashtag=hashtag, min_replies=min_replies, max_likes=max_likes)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=CommentsResponse.model_fields, item_fields_allowed=Comment.model_fields))
        return result

    @app.get("/free/youtube/transcript", response_model=TranscriptResponse, response_model_exclude_none=True)
    def youtube_transcript(request: Request, response: Response, url: str | None = None, id: str | None = None, language: str | None = None, format: str = "json", from_ms: int | None = None, to_ms: int | None = None, max_chars: int | None = None, whisper_model: str | None = None, translate: str | None = None, word_timestamps: bool = False, merge_gap_ms: int | None = None, vad_filter: bool = False, min_segment_chars: int | None = None, dedupe_segments: bool = False, fields: str | None = None, no_cache: bool = False):
        if not url and not id:
            raise bad_request("url or id is required")
        effective = language if language is not None else _accept_language(request)
        response.headers["Vary"] = "Accept-Language"
        result = yeff(no_cache).transcript(str(id or ""), url, language=effective, format=format, from_ms=from_ms, to_ms=to_ms, max_chars=max_chars, whisper_model=whisper_model, translate=translate, word_timestamps=word_timestamps, merge_gap_ms=merge_gap_ms, vad_filter=vad_filter, min_segment_chars=min_segment_chars, dedupe_segments=dedupe_segments)
        if fields is not None:
            return JSONResponse(content=_project_fields(result, fields, top_fields=TranscriptResponse.model_fields, item_fields_allowed=Segment.model_fields))
        return result

    return app


app = create_app()
