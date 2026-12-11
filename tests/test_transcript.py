"""Transcript tests: VTT/SRT replay, language-guard, subtitle-first, Whisper fallback.

Networkless: yt-dlp info/fetch/audio/Whisper are injected fakes.
"""
import json
from pathlib import Path

import pytest

from app.errors import ApiError
from app.tiktok_provider import (
    TikTokApiProvider,
    parse_subtitles,
    pick_subtitle_lang,
    segments_from_whisper,
    subtitle_candidates,
)

FIXTURES = Path(__file__).parent / "fixtures" / "tiktok"
VIDEO_ID = "7707108966790221087"


def test_parse_vtt_replay_matches_json_fixture():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    expected = json.loads((FIXTURES / "transcript_segments.json").read_text())
    assert parse_subtitles(vtt) == expected


def test_parse_srt():
    srt = "1\n00:00:01,000 --> 00:00:03,500\nhello srt\n\n2\n00:00:04,000 --> 00:00:05,000\nworld\n"
    assert parse_subtitles(srt) == [
        {"start_ms": 1000, "end_ms": 3500, "text": "hello srt"},
        {"start_ms": 4000, "end_ms": 5000, "text": "world"},
    ]


def test_pick_subtitle_lang_prefers_english_manual_over_others():
    subs = {
        "es": [{"ext": "vtt", "url": "https://example.invalid/es.vtt"}],
        "eng-US": [{"ext": "srt", "url": "https://example.invalid/en.srt"},
                   {"ext": "vtt", "url": "https://example.invalid/en.vtt"}],
        "de": [{"ext": "vtt", "url": "https://example.invalid/de.vtt"}],
    }
    picked = pick_subtitle_lang(subs, None)
    assert picked == {"language": "eng-US", "url": "https://example.invalid/en.vtt", "ext": "vtt"}


def test_pick_subtitle_lang_never_takes_wrong_language():
    subs = {"es": [{"ext": "vtt", "url": "https://example.invalid/es.vtt"}]}
    assert pick_subtitle_lang(subs, {"fr": [{"ext": "vtt", "url": "https://example.invalid/fr.vtt"}]}) is None


def test_pick_subtitle_lang_falls_back_to_automatic_english():
    picked = pick_subtitle_lang({}, {"en": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]})
    assert picked["language"] == "en"


def test_segments_from_whisper_dicts_and_objects():
    class Seg:
        start, end, text = 1.5, 3.0, "  spaced  out "

    out = segments_from_whisper([{"start": 0.0, "end": 1.25, "text": "hi"}, Seg()])
    assert out == [
        {"start_ms": 0, "end_ms": 1250, "text": "hi"},
        {"start_ms": 1500, "end_ms": 3000, "text": "spaced out"},
    ]


def _provider(**kwargs):
    def never_transcribe(_path, _language=None):
        raise AssertionError("whisper must not run when subtitles exist")

    defaults = dict(
        subtitle_info=lambda url, language="en": {},
        subtitle_fetcher=lambda url, language="en": "",
        audio_downloader=lambda url, dest: f"{dest}/audio.mp3",
        whisper_transcriber=never_transcribe,
    )
    defaults.update(kwargs)
    return TikTokApiProvider(api_factory=lambda: None, **defaults)


def test_transcript_uses_tiktok_captions_source():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]},
            "automatic_captions": {},
        },
        subtitle_fetcher=lambda url, language="en": vtt,
    )
    out = prov.transcript(VIDEO_ID, None)
    assert out["provider"] == "tiktok"
    assert out["source"] == "tiktok-captions"
    assert out["language"] == "eng-US"
    assert out["segments"] == json.loads((FIXTURES / "transcript_segments.json").read_text())
    assert out["text"].startswith("Hello from captions")


def test_transcript_whisper_fallback_when_no_english_captions():
    calls = {}

    def fake_download(url, dest):
        calls["download_url"] = url
        return f"{dest}/audio.mp3"

    def fake_transcribe(path, language=None):
        calls["transcribed"] = path
        calls["language_hint"] = language
        return ([{"start": 0.0, "end": 1.5, "text": "hello"}, {"start": 1.5, "end": 3.0, "text": "world"}], "en")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {"es": [{"ext": "vtt", "url": "https://example.invalid/es.vtt"}]}},
        audio_downloader=fake_download,
        whisper_transcriber=fake_transcribe,
    )
    out = prov.transcript(VIDEO_ID, "https://www.tiktok.com/@techbyrena/video/7707108966790221087")
    assert out["source"] == "whisper"
    assert out["language"] == "en"
    assert out["segments"] == [
        {"start_ms": 0, "end_ms": 1500, "text": "hello"},
        {"start_ms": 1500, "end_ms": 3000, "text": "world"},
    ]
    assert calls["download_url"].endswith(f"/video/{VIDEO_ID}")


def test_transcript_id_only_uses_unknown_handle_url():
    seen = {}

    def info(url, language="en"):
        seen["url"] = url
        return {"subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}}

    prov = _provider(subtitle_info=info, subtitle_fetcher=lambda url, language="en": (FIXTURES / "transcript.vtt").read_text())
    prov.transcript(VIDEO_ID, None)
    assert seen["url"] == f"https://www.tiktok.com/@unknown/video/{VIDEO_ID}"


def test_transcript_unavailable_video_is_404():
    def boom(url, language="en"):
        raise RuntimeError("ERROR: Video not available")

    prov = _provider(subtitle_info=boom)
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 404


def test_transcript_missing_ytdlp_503_is_not_remapped_to_502():
    from app.errors import provider_unavailable

    def boom(url, language="en"):
        raise provider_unavailable("yt-dlp is not installed")

    prov = _provider(subtitle_info=boom)
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"


def test_transcript_audio_download_failure_is_shaped_502():
    def boom_download(url, dest):
        raise RuntimeError("ffmpeg not found")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        audio_downloader=boom_download,
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"


def test_transcript_whisper_failure_is_shaped_502():
    def boom_transcribe(path, language=None):
        raise RuntimeError("model load failed")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=boom_transcribe,
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"


def test_transcript_missing_whisper_backend_503_preserved():
    from app.errors import provider_unavailable

    def no_backend(path, language=None):
        raise provider_unavailable("no local Whisper backend is installed")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=no_backend,
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"


def test_transcript_subtitle_info_transient_error_retried_once(monkeypatch):
    import urllib.error

    import app.tiktok_provider as tp

    sleeps = []
    monkeypatch.setattr(tp.time, "sleep", lambda s: sleeps.append(s))
    vtt = (FIXTURES / "transcript.vtt").read_text()
    calls = {"n": 0}

    def flaky_info(url, language="en"):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("connection reset by peer")
        return {"subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}}

    prov = _provider(subtitle_info=flaky_info, subtitle_fetcher=lambda url: vtt)
    out = prov.transcript(VIDEO_ID, None)
    assert out["source"] == "tiktok-captions"
    assert calls["n"] == 2 and sleeps == [0.5]


def test_transcript_subtitle_fetch_transient_error_retried_once(monkeypatch):
    import urllib.error

    import app.tiktok_provider as tp

    monkeypatch.setattr(tp.time, "sleep", lambda s: None)
    vtt = (FIXTURES / "transcript.vtt").read_text()
    calls = {"n": 0}

    def flaky_fetch(url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("timed out")
        return vtt

    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}
        },
        subtitle_fetcher=flaky_fetch,
    )
    out = prov.transcript(VIDEO_ID, None)
    assert out["source"] == "tiktok-captions" and calls["n"] == 2


def test_transcript_permanent_info_error_not_retried(monkeypatch):
    import app.tiktok_provider as tp

    monkeypatch.setattr(tp.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("no sleep/retry")))
    calls = {"n": 0}

    def gone(url, language="en"):
        calls["n"] += 1
        raise RuntimeError("ERROR: Video not available")

    prov = _provider(subtitle_info=gone)
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 404 and calls["n"] == 1


def test_transcript_transient_twice_maps_to_shaped_502(monkeypatch):
    import urllib.error

    import app.tiktok_provider as tp

    monkeypatch.setattr(tp.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def always_down(url, language="en"):
        calls["n"] += 1
        raise urllib.error.URLError("connection reset")

    prov = _provider(subtitle_info=always_down)
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"
    assert calls["n"] == 2  # exactly one retry, then existing mapping


def test_pick_subtitle_lang_accepts_embedded_data_track():
    # yt-dlp TikTok auto_video_caption_info path: SRT in url-less `data`.
    srt = "1\n00:00:00,000 --> 00:00:01,000\nembedded hello\n"
    picked = pick_subtitle_lang({"eng-US": [{"ext": "srt", "data": srt}]}, None)
    assert picked == {"language": "eng-US", "ext": "srt", "data": srt}


def test_pick_subtitle_lang_skips_unparsable_json_ext():
    subs = {
        "en": [{"ext": "json", "url": "https://example.invalid/en.json"}],
        "eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}],
    }
    picked = pick_subtitle_lang(subs, None)
    assert picked["language"] == "eng-US" and picked["ext"] == "vtt"
    assert all(c["ext"] in ("vtt", "srt") for c in subtitle_candidates(subs, None))


def test_transcript_embedded_data_track_needs_no_fetch():
    srt = "1\n00:00:00,000 --> 00:00:01,500\nembedded hello\n"

    def fail_fetch(url):
        raise AssertionError("embedded data track must not be fetched")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {"en": [{"ext": "srt", "data": srt}]}},
        subtitle_fetcher=fail_fetch,
    )
    out = prov.transcript(VIDEO_ID, None)
    assert out["source"] == "tiktok-captions"
    assert out["segments"] == [{"start_ms": 0, "end_ms": 1500, "text": "embedded hello"}]


def test_transcript_tries_next_english_lang_when_first_yields_nothing():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    fetched = []

    def fetcher(url):
        fetched.append(url)
        return "not a subtitle file" if url.endswith("en.vtt") else vtt

    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {
                "en": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}],
                "eng-US": [{"ext": "vtt", "url": "https://example.invalid/eng-us.vtt"}],
            }
        },
        subtitle_fetcher=fetcher,
    )
    out = prov.transcript(VIDEO_ID, None)
    assert out["language"] == "eng-US"
    assert fetched == ["https://example.invalid/en.vtt", "https://example.invalid/eng-us.vtt"]


def test_transcript_whisper_empty_segments_is_502():
    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=lambda path, language=None: ([], "en"),
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"


@pytest.mark.skipif(
    __import__("sys").platform != "darwin"
    or __import__("platform").machine() != "arm64",
    reason="live Whisper smoke is Apple-Silicon/mlx only",
)
def test_default_transcribe_live_tiny_model(tmp_path, monkeypatch):
    """Live check: locally generated speech -> mlx-whisper tiny -> segments.

    Skips explicitly when say/ffmpeg/mlx-whisper are unavailable. The tiny
    model downloads once into the local HF cache; no cloud transcription.
    """
    import shutil
    import subprocess

    if not shutil.which("say") or not shutil.which("ffmpeg"):
        pytest.skip("say/ffmpeg not available for local speech generation")
    try:
        import mlx_whisper  # noqa: F401
    except ImportError:
        pytest.skip("mlx-whisper not installed (install the '.[transcript]' extra)")

    from app.tiktok_provider import _default_transcribe

    monkeypatch.setenv("WHISPER_MODEL", "mlx-community/whisper-tiny-mlx")
    aiff = tmp_path / "speech.aiff"
    say_proc = subprocess.run(
        [shutil.which("say"), "-v", "Samantha", "-r", "130", "-o", str(aiff),
         "Hello from local whisper smoke test. This is a short English sentence."],
        capture_output=True, timeout=60,
    )
    if say_proc.returncode != 0:
        # e.g. Samantha voice unavailable in this locale: skip, don't fail.
        pytest.skip(f"say voice unavailable in this locale: {say_proc.stderr.decode('utf-8', 'replace')[:200]}")
    wav = tmp_path / "speech.wav"
    subprocess.run(
        [shutil.which("ffmpeg"), "-y", "-i", str(aiff), "-ar", "16000", "-ac", "1", str(wav)],
        check=True, capture_output=True, timeout=60,
    )
    try:
        raw_segments, language = _default_transcribe(str(wav))
    except Exception as exc:
        # Model not cached and no network/HF reachable: skip explicitly
        # instead of failing the offline suite (library-missing skip above
        # covers the no-mlx-whisper case; this covers the no-model case).
        message = str(exc).lower()
        if any(token in message for token in ("download", "connection", "network", "offline", "resolve", "hf hub", "huggingface")):
            pytest.skip(f"tiny model unavailable offline: {exc}")
        raise
    segments = segments_from_whisper(raw_segments)
    assert segments, "live tiny model returned no segments for generated speech"
    assert all(s["end_ms"] > s["start_ms"] >= 0 for s in segments)
    assert language in ("en", None)
    text = " ".join(s["text"] for s in segments).lower()
    assert "hello" in text


def test_serialize_srt_vtt_roundtrip_fixture_segments():
    from app.tiktok_provider import serialize_srt, serialize_vtt

    segments = json.loads((FIXTURES / "transcript_segments.json").read_text())
    assert parse_subtitles(serialize_srt(segments)) == segments
    vtt = serialize_vtt(segments)
    assert vtt.startswith("WEBVTT")
    assert parse_subtitles(vtt) == segments
    assert "-->" in serialize_srt(segments)


def test_transcript_format_srt_on_captions_path():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}
        },
        subtitle_fetcher=lambda url: vtt,
    )
    out = prov.transcript(VIDEO_ID, None, format="srt")
    assert out["format"] == "srt"
    assert parse_subtitles(out["content"]) == out["segments"]
    assert out["segments"]  # default segment contract unchanged


def test_transcript_format_text_on_whisper_path():
    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=lambda path, language=None: ([{"start": 0.0, "end": 1.0, "text": "hello"}], "en"),
    )
    out = prov.transcript(VIDEO_ID, None, format="text")
    assert out["format"] == "text" and out["content"] == "hello"
    assert out["segments"] == [{"start_ms": 0, "end_ms": 1000, "text": "hello"}]


def test_transcript_default_format_has_no_content_field():
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}
        },
        subtitle_fetcher=lambda url: (FIXTURES / "transcript.vtt").read_text(),
    )
    out = prov.transcript(VIDEO_ID, None)
    assert "format" not in out and "content" not in out


def test_transcript_invalid_format_is_400():
    prov = _provider()
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, format="docx")
    assert exc.value.status == 400


def test_transcript_upstream_failure_is_502():
    def boom(url, language="en"):
        raise RuntimeError("connection reset")

    prov = _provider(subtitle_info=boom)
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None)
    assert exc.value.status == 502 and exc.value.error == "upstream_blocked"


def test_validate_language_normalization_and_rejection():
    from app.provider import validate_language

    assert validate_language("EN") == "en"
    assert validate_language(" eng-US ") == "eng-us"
    assert validate_language("auto") == "auto"
    for bad in ("", "english!!", "e"):
        with pytest.raises(ApiError) as exc:
            validate_language(bad)
        assert exc.value.status == 400


def test_pick_subtitle_lang_requested_language():
    subs = {
        "en": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}],
        "es": [{"ext": "vtt", "url": "https://example.invalid/es.vtt"}],
    }
    assert pick_subtitle_lang(subs, None, language="es")["language"] == "es"
    assert pick_subtitle_lang(subs, None)["language"] == "en"  # default unchanged
    assert pick_subtitle_lang({"en": subs["en"]}, None, language="es") is None


def test_pick_subtitle_lang_auto_prefers_english_then_any():
    subs = {
        "es": [{"ext": "vtt", "url": "https://example.invalid/es.vtt"}],
        "en": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}],
    }
    assert pick_subtitle_lang(subs, None, language="auto")["language"] == "en"
    only_es = pick_subtitle_lang({"es": subs["es"]}, None, language="auto")
    assert only_es["language"] == "es"


def test_transcript_requested_language_selects_matching_captions():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {
                "en": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}],
                "es": [{"ext": "vtt", "url": "https://example.invalid/es.vtt"}],
            }
        },
        subtitle_fetcher=lambda url, language="en": vtt,
    )
    out = prov.transcript(VIDEO_ID, None, language="es")
    assert out["source"] == "tiktok-captions"
    assert out["language"] == "es"


def test_transcript_whisper_hint_normalized_to_primary_code():
    hints = {}

    def fake_transcribe(path, language=None):
        hints["language"] = language
        return ([{"start": 0.0, "end": 1.0, "text": "hello"}], "en")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    out = prov.transcript(VIDEO_ID, None, language="eng-US")
    # Backends reject regional tags (eng-us/en-us); primary code is passed.
    assert hints["language"] == "en"
    assert out["source"] == "whisper"


def test_transcript_window_slices_captions_and_serializes():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]},
            "automatic_captions": {},
        },
        subtitle_fetcher=lambda url, language="en": vtt,
    )
    full = prov.transcript(VIDEO_ID, None)
    assert len(full["segments"]) >= 3
    first, second = full["segments"][0], full["segments"][1]
    windowed = prov.transcript(VIDEO_ID, None, from_ms=first["end_ms"], to_ms=second["end_ms"], format="srt")
    # Overlap semantics: [from,to) keeps segments starting before `to`
    # and ending after `from`; the first segment ends AT from_ms -> out.
    assert windowed["segments"] and windowed["segments"][0]["text"] == second["text"]
    assert all(s["start_ms"] < second["end_ms"] for s in windowed["segments"])
    assert parse_subtitles(windowed["content"]) == windowed["segments"]


def test_transcript_window_slices_whisper_path():
    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=lambda path, language=None: (
            [{"start": 0.0, "end": 1.0, "text": "one"}, {"start": 2.0, "end": 3.0, "text": "two"}], "en"
        ),
    )
    out = prov.transcript(VIDEO_ID, None, from_ms=1500)
    assert [s["text"] for s in out["segments"]] == ["two"]
    assert out["text"] == "two" and out["source"] == "whisper"


def test_transcript_invalid_window_is_400_before_upstream():
    calls = []

    def info(url, language="en"):
        calls.append(url)
        return {"subtitles": {}}

    prov = _provider(subtitle_info=info)
    for kwargs in ({"from_ms": 5000, "to_ms": 1000}, {"from_ms": -1}, {"to_ms": "soon"}, {"from_ms": True}):
        with pytest.raises(ApiError) as exc:
            prov.transcript(VIDEO_ID, None, **kwargs)
        assert exc.value.status == 400
    assert calls == []  # validation precedes any upstream fetch


def test_transcript_empty_window_returns_no_segments():
    # from_ms == to_ms is a valid (empty) window: strict overlap keeps
    # nothing — not even the segment spanning that instant.
    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=lambda path, language=None: (
            [{"start": 0.0, "end": 3.0, "text": "span"}], "en"
        ),
    )
    out = prov.transcript(VIDEO_ID, None, from_ms=1500, to_ms=1500)
    assert out["segments"] == [] and out["text"] == ""


def test_slice_segments_excludes_zero_length():
    from app.provider import slice_segments

    segs = [
        {"start_ms": 1000, "end_ms": 1000, "text": "zero"},
        {"start_ms": 1000, "end_ms": 2000, "text": "real"},
        {"start_ms": 3000, "end_ms": 3000, "text": "zero2"},
    ]
    assert [s["text"] for s in slice_segments(segs, 500, 4000)] == ["real"]
    assert slice_segments(segs, 1500, 1500) == []
    # Unbounded keeps everything, including zero-length segments.
    assert len(slice_segments(segs)) == 3


def test_transcript_max_chars_truncates_last_segment():
    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=lambda path, language=None: (
            [{"start": 0.0, "end": 1.0, "text": "one"}, {"start": 2.0, "end": 3.0, "text": "two"}], "en"
        ),
    )
    out = prov.transcript(VIDEO_ID, None, max_chars=4)
    # "one" (3) fits whole; "two" truncates to the remaining 1 char with
    # its end_ms scaled proportionally (2000 + 1000/3 -> 2333).
    assert [s["text"] for s in out["segments"]] == ["one", "t"]
    assert sum(len(s["text"]) for s in out["segments"]) == 4
    assert out["segments"][1]["end_ms"] == 2333
    assert out["text"] == "one t"
    empty = prov.transcript(VIDEO_ID, None, max_chars=0)
    assert empty["segments"] == [] and empty["text"] == ""


def test_transcript_invalid_max_chars_is_400_before_upstream():
    calls = []

    def info(url, language="en"):
        calls.append(url)
        return {"subtitles": {}}

    prov = _provider(subtitle_info=info)
    for bad in (-1, "many", True, 1.5):
        with pytest.raises(ApiError) as exc:
            prov.transcript(VIDEO_ID, None, max_chars=bad)
        assert exc.value.status == 400
    assert calls == []


def test_transcript_whisper_model_passed_to_transcriber():
    seen = {}

    def fake_transcribe(path, language=None, model=None):
        seen["model"] = model
        return ([{"start": 0.0, "end": 1.0, "text": "hello"}], "en")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    out = prov.transcript(VIDEO_ID, None, whisper_model="tiny")
    assert seen["model"] == "tiny" and out["source"] == "whisper"
    prov.transcript(VIDEO_ID, None)
    assert seen["model"] is None  # absent: env/default resolution downstream


def test_transcript_whisper_model_rejected_by_old_signature_transcriber():
    def old_fake(path, language=None):
        raise AssertionError("must not be called")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=old_fake,
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, whisper_model="large-v3")
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"


def test_transcript_invalid_whisper_model_is_400_before_upstream():
    calls = []

    def info(url, language="en"):
        calls.append(url)
        return {"subtitles": {}}

    prov = _provider(subtitle_info=info)
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, whisper_model="bad model!")
    assert exc.value.status == 400 and calls == []


def test_transcript_translate_passes_task_to_whisper():
    seen = {}

    def fake_transcribe(path, language=None, model=None, task=None):
        seen["task"] = task
        # Real backends report the SOURCE language even when translating.
        return ([{"start": 0.0, "end": 1.0, "text": "hello"}], "tr")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    out = prov.transcript(VIDEO_ID, None, language="tr", translate="en")
    assert seen["task"] == "translate"
    assert out["source"] == "whisper" and out["language"] == "en"
    prov.transcript(VIDEO_ID, None)
    assert seen["task"] is None  # absent: no translate task


def test_transcript_translate_rejected_by_old_signature_transcriber():
    def old_fake(path, language=None):
        raise AssertionError("must not be called")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=old_fake,
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, translate="en")
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"


def test_transcript_invalid_translate_is_400_before_upstream():
    calls = []

    def info(url, language="en"):
        calls.append(url)
        return {"subtitles": {}}

    prov = _provider(subtitle_info=info)
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, translate="fr")
    assert exc.value.status == 400 and calls == []


def test_transcript_word_timestamps_from_whisper_words():
    seen = {}

    class WordObj:
        word, start, end, probability = " world", 0.5, 1.0, 0.9

    def fake_transcribe(path, language=None, model=None, task=None, word_timestamps=False):
        seen["word_timestamps"] = word_timestamps
        seg = {
            "start": 0.0, "end": 1.0, "text": "hello world",
            "words": [{"word": " hello", "start": 0.0, "end": 0.4, "probability": 0.99}, WordObj()],
        }
        return ([seg], "en")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    out = prov.transcript(VIDEO_ID, None, word_timestamps=True)
    assert seen["word_timestamps"] is True
    assert out["segments"][0]["words"] == [
        {"word": "hello", "start_ms": 0, "end_ms": 400, "probability": 0.99},
        {"word": "world", "start_ms": 500, "end_ms": 1000, "probability": 0.9},
    ]
    prov.transcript(VIDEO_ID, None)
    assert seen["word_timestamps"] is False  # default off: no words requested


def test_transcript_word_timestamps_rejected_by_old_signature():
    def old_fake(path, language=None, model=None, task=None):
        raise AssertionError("must not be called")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=old_fake,
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, word_timestamps=True)
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"


def test_transcript_word_timestamps_not_on_captions_path():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}
        },
        subtitle_fetcher=lambda url: vtt,
    )
    out = prov.transcript(VIDEO_ID, None, word_timestamps=True)
    assert out["source"] == "tiktok-captions"
    assert all("words" not in s for s in out["segments"])
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, word_timestamps="yes-please")
    assert exc.value.status == 400


def test_truncate_by_chars_also_truncates_words():
    from app.provider import truncate_segments_by_chars

    seg = {
        "start_ms": 0, "end_ms": 1300, "text": "one two three",
        "words": [
            {"word": "one", "start_ms": 0, "end_ms": 300},
            {"word": "two", "start_ms": 400, "end_ms": 700},
            {"word": "three", "start_ms": 800, "end_ms": 1300},
        ],
    }
    out = truncate_segments_by_chars([seg], 7)
    assert out[0]["text"] == "one two"
    assert out[0]["end_ms"] == 700  # 1300 * 7/13
    # Words never outlive the truncated text/end bound.
    assert [w["word"] for w in out[0]["words"]] == ["one", "two"]
    assert out[0]["words"][1]["end_ms"] == 700
    assert seg["words"][2]["word"] == "three"  # input untouched


def test_merge_adjacent_segments_gap_and_words():
    from app.errors import ApiError as _ApiError
    from app.provider import merge_adjacent_segments, validate_merge_gap_ms

    assert validate_merge_gap_ms(None) is None
    assert validate_merge_gap_ms(0) == 0
    assert validate_merge_gap_ms("250") == 250
    for bad in (-1, "abc", True, 1.5):
        try:
            validate_merge_gap_ms(bad)
        except _ApiError as exc:
            assert exc.status == 400
        else:
            raise AssertionError(f"expected 400 for {bad!r}")

    segs = [
        {"start_ms": 0, "end_ms": 1000, "text": "one",
         "words": [{"word": "one", "start_ms": 0, "end_ms": 900}]},
        {"start_ms": 1100, "end_ms": 2000, "text": "two",
         "words": [{"word": "two", "start_ms": 1100, "end_ms": 1900}]},
        {"start_ms": 5000, "end_ms": 6000, "text": "three"},
    ]
    assert merge_adjacent_segments(segs, None) == segs
    assert merge_adjacent_segments(segs, None)[0] is not segs[0]  # copies
    assert len(merge_adjacent_segments(segs, 99)) == 3  # gap 100 > 99
    merged = merge_adjacent_segments(segs, 200)
    assert len(merged) == 2
    assert merged[0]["text"] == "one two"
    assert merged[0]["start_ms"] == 0 and merged[0]["end_ms"] == 2000
    assert [w["word"] for w in merged[0]["words"]] == ["one", "two"]
    assert "words" not in merged[1]
    assert segs[0]["text"] == "one" and len(segs[0]["words"]) == 1  # untouched


def test_transcript_merge_gap_on_captions_path():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}
        },
        subtitle_fetcher=lambda url: vtt,
    )
    full = prov.transcript(VIDEO_ID, None)
    assert len(full["segments"]) > 1
    merged = prov.transcript(VIDEO_ID, None, merge_gap_ms=10**9, format="srt")
    assert merged["source"] == "tiktok-captions"
    assert len(merged["segments"]) == 1
    assert merged["segments"][0]["text"] == full["text"]
    assert merged["content"].count("-->") == 1
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, merge_gap_ms=-5)
    assert exc.value.status == 400


def test_transcript_vad_filter_reaches_whisper():
    seen = {}

    def fake_transcribe(path, language=None, model=None, task=None, vad_filter=False):
        seen["vad_filter"] = vad_filter
        return ([{"start": 0.0, "end": 1.0, "text": "hello"}], "en")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    out = prov.transcript(VIDEO_ID, None, vad_filter=True)
    assert seen["vad_filter"] is True
    assert out["segments"][0]["text"] == "hello"
    prov.transcript(VIDEO_ID, None)
    assert seen["vad_filter"] is False  # default off: no VAD requested


def test_transcript_vad_filter_rejected_by_old_signature():
    def old_fake(path, language=None, model=None, task=None):
        raise AssertionError("must not be called")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=old_fake,
    )
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, vad_filter=True)
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"
    # Default (off) against the same old signature still works via a
    # signature-compatible fake below; the old one must not be called
    # with vad_filter either, so only the 503 path is locked here.


def test_transcript_vad_filter_not_on_captions_path():
    vtt = (FIXTURES / "transcript.vtt").read_text()
    prov = _provider(
        subtitle_info=lambda url, language="en": {
            "subtitles": {"eng-US": [{"ext": "vtt", "url": "https://example.invalid/en.vtt"}]}
        },
        subtitle_fetcher=lambda url: vtt,
    )
    out = prov.transcript(VIDEO_ID, None, vad_filter=True)
    assert out["source"] == "tiktok-captions"
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, vad_filter="yes-please")
    assert exc.value.status == 400


def test_default_transcribe_mlx_branch_rejects_vad_filter(monkeypatch):
    # mlx-whisper has no vad_filter option: the mlx branch must raise a
    # shaped 503 BEFORE calling mlx_whisper.transcribe (a stray kwarg
    # would TypeError into a misleading 502 at the provider layer).
    import platform
    import sys
    import types

    from app.tiktok_provider import _default_transcribe

    calls = []

    fake = types.ModuleType("mlx_whisper")

    def _transcribe(path, **kwargs):
        calls.append(kwargs)
        return {"segments": [{"start": 0.0, "end": 1.0, "text": "hi"}], "language": "en"}

    fake.transcribe = _transcribe
    monkeypatch.setitem(sys.modules, "mlx_whisper", fake)
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setenv("WHISPER_BACKEND", "mlx")

    with pytest.raises(ApiError) as exc:
        _default_transcribe("x.wav", vad_filter=True)
    assert exc.value.status == 503 and exc.value.error == "provider_unavailable"
    assert calls == []  # mlx transcribe never invoked with the bad kwarg
    # Control: without vad_filter the mlx branch works and stays clean.
    segments, language = _default_transcribe("x.wav")
    assert language == "en" and segments[0]["text"] == "hi"
    assert calls and "vad_filter" not in calls[0]


def test_transcript_min_segment_chars_drops_fragments_after_merge():
    def fake_transcribe(path, language=None, model=None, task=None, **kwargs):
        return (
            [
                {"start": 0.0, "end": 1.0, "text": "a"},
                {"start": 1.1, "end": 2.0, "text": "b"},
                {"start": 5.0, "end": 6.0, "text": "hello world"},
                {"start": 7.0, "end": 7.3, "text": "x"},
            ],
            "en",
        )

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    # Without merge, threshold 3 drops "a", "b" and "x" individually.
    plain = prov.transcript(VIDEO_ID, None, min_segment_chars=3)
    assert [s["text"] for s in plain["segments"]] == ["hello world"]
    # Merge runs BEFORE the filter: "a"+"b" merge into "a b" (len 3) and
    # survive; the lone "x" fragment still drops.
    merged = prov.transcript(
        VIDEO_ID, None, merge_gap_ms=200, min_segment_chars=3
    )
    assert [s["text"] for s in merged["segments"]] == ["a b", "hello world"]
    # Default 0 keeps everything; invalid values are a shaped 400.
    assert len(prov.transcript(VIDEO_ID, None)["segments"]) == 4
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, min_segment_chars=-1)
    assert exc.value.status == 400


def test_transcript_dedupe_segments_keeps_first_exact_text():
    def fake_transcribe(path, language=None, model=None, task=None, **kwargs):
        return (
            [
                {"start": 0.0, "end": 1.0, "text": "same chorus"},
                {"start": 2.0, "end": 3.0, "text": "verse line"},
                {"start": 4.0, "end": 5.0, "text": "same chorus"},
                {"start": 6.0, "end": 7.0, "text": "Same Chorus"},
                {"start": 8.0, "end": 9.0, "text": "same chorus"},
            ],
            "en",
        )

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    full = prov.transcript(VIDEO_ID, None)
    assert len(full["segments"]) == 5  # default off: repeats remain
    out = prov.transcript(VIDEO_ID, None, dedupe_segments=True)
    # Exact-text match: only verbatim repeats collapse; case differs kept.
    assert [s["text"] for s in out["segments"]] == [
        "same chorus", "verse line", "Same Chorus",
    ]
    assert [s["start_ms"] for s in out["segments"]] == [0, 2000, 6000]
    # max_chars truncation runs over the deduped set.
    capped = prov.transcript(
        VIDEO_ID, None, dedupe_segments=True, max_chars=11
    )
    assert [s["text"] for s in capped["segments"]] == ["same chorus"]
    with pytest.raises(ApiError) as exc:
        prov.transcript(VIDEO_ID, None, dedupe_segments="maybe")
    assert exc.value.status == 400


def test_transcript_whisper_receives_language_hint():
    hints = {}

    def fake_transcribe(path, language=None):
        hints["language"] = language
        return ([{"start": 0.0, "end": 1.0, "text": "hola"}], "es")

    prov = _provider(
        subtitle_info=lambda url, language="en": {"subtitles": {}},
        whisper_transcriber=fake_transcribe,
    )
    out = prov.transcript(VIDEO_ID, None, language="es")
    assert hints["language"] == "es"
    assert out["source"] == "whisper" and out["language"] == "es"


def test_preload_whisper_disabled_by_default(monkeypatch):
    import app.tiktok_provider as tp

    calls = []
    monkeypatch.setattr(tp, "_load_faster_model", lambda name: calls.append(name))
    monkeypatch.setattr(tp, "_preload_mlx", lambda name: calls.append(name))
    monkeypatch.delenv("FREE_SOCIAL_WHISPER_PRELOAD", raising=False)
    monkeypatch.setenv("WHISPER_BACKEND", "faster")
    prov = _provider()
    assert prov.preload_whisper() is False
    assert calls == []


def test_preload_whisper_faster_backend_uses_env_model(monkeypatch):
    import app.tiktok_provider as tp

    calls = []
    monkeypatch.setattr(tp, "_load_faster_model", lambda name: calls.append(name) or object())
    monkeypatch.setenv("FREE_SOCIAL_WHISPER_PRELOAD", "1")
    monkeypatch.setenv("WHISPER_BACKEND", "faster")
    monkeypatch.setenv("WHISPER_MODEL", "tiny")
    prov = _provider()
    assert prov.preload_whisper() is True
    assert calls == ["tiny"]


def test_preload_whisper_mlx_backend_on_apple_silicon(monkeypatch):
    import platform

    import app.tiktok_provider as tp

    calls = []
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(tp, "_preload_mlx", lambda name: calls.append(name))
    monkeypatch.setattr(tp, "_load_faster_model", lambda name: (_ for _ in ()).throw(AssertionError("faster must not load")))
    monkeypatch.setenv("FREE_SOCIAL_WHISPER_PRELOAD", "true")
    monkeypatch.setenv("WHISPER_BACKEND", "mlx")
    monkeypatch.delenv("WHISPER_MODEL", raising=False)
    prov = _provider()
    assert prov.preload_whisper() is True
    assert calls == ["mlx-community/whisper-small-mlx"]


def test_preload_whisper_failure_never_raises(monkeypatch):
    import app.tiktok_provider as tp

    def boom(name):
        raise RuntimeError("model download failed")

    monkeypatch.setattr(tp, "_load_faster_model", boom)
    monkeypatch.setenv("FREE_SOCIAL_WHISPER_PRELOAD", "1")
    monkeypatch.setenv("WHISPER_BACKEND", "faster")
    prov = _provider()
    assert prov.preload_whisper() is False  # startup continues; transcript errors stay shaped


def test_load_faster_model_caches_per_name(monkeypatch):
    import sys
    import types

    import app.tiktok_provider as tp

    constructed = []

    class FakeWhisperModel:
        def __init__(self, name):
            constructed.append(name)
            self.name = name

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(tp, "_MODEL_CACHE", {})
    first = tp._load_faster_model("small")
    second = tp._load_faster_model("small")
    other = tp._load_faster_model("tiny")
    assert first is second and other is not first
    assert constructed == ["small", "tiny"]


def test_preload_mlx_warms_via_transcribe_not_loader_submodule(monkeypatch):
    # Real mlx-whisper>=0.4 API: `load_models` is a submodule whose
    # `load_model` is the callable — calling the submodule raises TypeError.
    # Preload must warm via transcribe (ModelHolder), not the loader, and
    # must not stash an unused duplicate model in _MODEL_CACHE.
    import sys
    import types
    from pathlib import Path as _Path

    import app.tiktok_provider as tp

    calls = {}

    def fake_transcribe(path, path_or_hf_repo=None, language=None):
        calls["path"] = path
        calls["repo"] = path_or_hf_repo
        calls["language"] = language
        calls["existed"] = _Path(path).is_file()
        return {"segments": [], "language": "en"}

    fake = types.ModuleType("mlx_whisper")
    fake.transcribe = fake_transcribe
    loader_submodule = types.ModuleType("mlx_whisper.load_models")
    loader_submodule.load_model = lambda name: (_ for _ in ()).throw(AssertionError("loader must not be used"))
    fake.load_models = loader_submodule  # submodule, NOT callable (real API shape)
    monkeypatch.setitem(sys.modules, "mlx_whisper", fake)
    monkeypatch.setattr(tp, "_MODEL_CACHE", {})
    tp._preload_mlx("mlx-community/whisper-small-mlx")
    assert calls["repo"] == "mlx-community/whisper-small-mlx"
    assert calls["language"] == "en"
    assert calls["existed"] is True
    assert tp._MODEL_CACHE == {}  # no unused duplicate MLX copy retained


def test_warmup_calls_preload_whisper(monkeypatch):
    import app.tiktok_provider as tp

    calls = []
    prov = _provider()
    monkeypatch.setattr(prov, "preload_whisper", lambda: calls.append("preload") or True)

    class _Future:
        def result(self):
            return None

    def fake_run(coro, loop):
        coro.close()
        return _Future()

    monkeypatch.setattr(tp.asyncio, "run_coroutine_threadsafe", fake_run)
    monkeypatch.setattr(prov, "_ensure_loop", lambda: object())
    prov.warmup()
    assert calls == ["preload"]
