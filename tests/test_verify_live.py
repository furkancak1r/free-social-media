"""verify_live runner tests (networkless: fake provider injected)."""
import importlib.util
from pathlib import Path

from app.errors import ApiError

REPO = Path(__file__).resolve().parents[1]


def _load_module():
    spec = importlib.util.spec_from_file_location("verify_live", REPO / "scripts" / "verify_live.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeProvider:
    name = "fake"

    def __init__(self):
        self.closes = 0

    def close(self):
        self.closes += 1

    def search(self, query, *, publish_window, sort, limit, region="US", offset=0, min_likes=0, exclude_authors=None, hashtag=None, dedupe_authors=False, created_after=None, created_before=None, min_duration_ms=0, max_likes=None, max_shares=None):
        return {"count": 1, "items": [{"id": "111"}], "next_cursor": None}

    def profile(self, username):
        raise ApiError(502, "blocked", "upstream_blocked")

    def videos(self, username, *, limit, cursor=None, sort=None, publish_window="all", min_duration_ms=None, max_duration_ms=None, hashtag=None):
        return {"count": 1, "items": [{"id": "222"}], "next_cursor": None}

    def video(self, video_id, url):
        return {"id": video_id, "likes": 7, "views": 70}

    def comments(self, video_id, url, *, limit, cursor=None, reply_to=None, sort=None, exclude_authors=None, hashtag=None, min_replies=0, max_likes=None):
        return {"count": 1, "items": [{"id": "c1"}], "next_cursor": None}

    def transcript(self, video_id, url, *, language="en", format="json", from_ms=None, to_ms=None, max_chars=None, whisper_model=None, translate=None, word_timestamps=False, merge_gap_ms=None, vad_filter=False, min_segment_chars=None, dedupe_segments=False):
        return {"source": "tiktok-captions", "language": "eng-US",
                "segments": [{"start_ms": 0, "end_ms": 1000, "text": "hi"}]}


def test_run_checks_records_shaped_rows():
    mod = _load_module()
    rows = mod.run_checks(_FakeProvider())
    assert [r["op"] for r in rows] == ["search", "profile", "videos", "video", "comments", "transcript"]
    assert [r["status"] for r in rows] == [200, 502, 200, 200, 200, 200]
    assert "count=1" in rows[0]["detail"]
    assert "upstream_blocked" in rows[1]["detail"]
    assert "source=tiktok-captions" in rows[5]["detail"]
    assert all(isinstance(r["elapsed_ms"], int) for r in rows)


def test_render_and_append_ledger_without_secrets(tmp_path, monkeypatch):
    mod = _load_module()
    monkeypatch.setenv("MS_TOKEN", "super-secret-value")
    rows = mod.run_checks(_FakeProvider())
    section = mod.render_section(
        rows,
        generated_at="2026-12-10T00:00:00Z",
        token_present=True,
        state_present=False,
    )
    ledger = tmp_path / "LIVE_CHECKS.md"
    mod.append_ledger(ledger, section)
    mod.append_ledger(ledger, section)
    text = ledger.read_text()
    assert "super-secret-value" not in text  # presence boolean only, never the value
    assert "MS_TOKEN: set" in text and "FREE_SOCIAL_STATE_FILE: unset" in text
    assert text.count("\n## 2026-12-10T00:00:00Z") == 2  # appended twice


def test_main_closes_provider(monkeypatch, tmp_path):
    mod = _load_module()
    fake = _FakeProvider()
    monkeypatch.setattr(mod, "get_provider", lambda use_cache=False: fake)
    ledger = tmp_path / "LIVE_CHECKS.md"
    assert mod.main(["--ledger", str(ledger)]) == 0
    assert fake.closes == 1  # browser session released, no orphans


def test_run_checks_multiline_error_detail_stays_one_row():
    mod = _load_module()
    prov = _FakeProvider()

    def boom_profile(username):
        raise ApiError(502, "line1\nline2 | pipe\nline3", "upstream_blocked")

    prov.profile = boom_profile
    rows = mod.run_checks(prov)
    profile_row = next(r for r in rows if r["op"] == "profile")
    assert "\n" not in profile_row["detail"]
    section = mod.render_section(rows, generated_at="2026-12-10T00:00:00Z",
                                   token_present=False, state_present=False)
    table_rows = [line for line in section.splitlines() if line.startswith("| profile |")]
    assert len(table_rows) == 1 and "\\|" in table_rows[0]


def test_main_forces_live_tiktok_provider(monkeypatch, tmp_path):
    mod = _load_module()
    seen_env = {}

    def fake_get_provider(use_cache=False):
        seen_env["provider"] = __import__("os").environ.get("FREE_SOCIAL_PROVIDER")
        return _FakeProvider()

    monkeypatch.setattr(mod, "get_provider", fake_get_provider)
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")  # accidental fixture env must not win
    ledger = tmp_path / "LIVE_CHECKS.md"
    assert mod.main(["--ledger", str(ledger)]) == 0
    assert seen_env["provider"] == "tiktok"
    assert "- Provider: tiktok" in ledger.read_text()


def test_run_checks_scrubs_secrets_paths_and_home(tmp_path, monkeypatch):
    mod = _load_module()
    from pathlib import Path as _P

    state = str(tmp_path / "secret-state.json")
    monkeypatch.setenv("MS_TOKEN", "supersecret-token")
    monkeypatch.setenv("FREE_SOCIAL_STATE_FILE", state)
    prov = _FakeProvider()

    def boom(username):
        raise ApiError(502, f"failed reading {state} token=supersecret-token under {_P.home()}", "upstream_blocked")

    prov.profile = boom
    rows = mod.run_checks(prov)
    detail = next(r["detail"] for r in rows if r["op"] == "profile")
    assert "supersecret-token" not in detail
    assert state not in detail
    assert str(_P.home()) not in detail
    section = mod.render_section(rows, generated_at="2026-12-10T00:00:00Z",
                                   token_present=True, state_present=True)
    assert "supersecret-token" not in section and state not in section


def test_main_writes_ledger_and_prints_completion(monkeypatch, tmp_path, capsys):
    mod = _load_module()
    monkeypatch.setattr(mod, "get_provider", lambda use_cache=False: _FakeProvider())
    monkeypatch.setenv("MS_TOKEN", "super-secret-value")
    ledger = tmp_path / "LIVE_CHECKS.md"
    assert mod.main(["--ledger", str(ledger)]) == 0
    out = capsys.readouterr().out
    assert "verify_live_complete" in out
    assert "super-secret-value" not in out
    assert ledger.is_file() and "tiktok_search" not in ledger.read_text()  # rows use op names
    assert "| search | 200 |" in ledger.read_text()
