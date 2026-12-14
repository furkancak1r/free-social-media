"""CLI + MCP stdio tests (networkless, fixture provider).

CLI subcommands mirror the 6 HTTP operations; MCP tools/list must expose
exactly the tiktok_* tools (search, profile, videos, video, comments,
transcript) plus their 6 instagram_* mirrors.
"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import cli

REPO = Path(__file__).resolve().parents[1]
KNOWN_URL = "https://www.tiktok.com/@techbyrena/video/7707108966790221087"


def run_cli(capsys, *args):
    code = cli.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_cli_search(capsys):
    code, out, err = run_cli(capsys, "search", "--q", "claude code", "--limit", "2", "--json")
    assert code == 0 and err == ""
    body = json.loads(out)
    assert body["provider"] == "fixture" and body["count"] == 2
    code, out, _ = run_cli(
        capsys, "search", "--q", "claude code", "--publish-window", "all",
        "--sort", "relevance", "--limit", "1", "--offset", "1",
    )
    assert code == 0
    page2 = json.loads(out)
    code, out, _ = run_cli(
        capsys, "search", "--q", "claude code", "--publish-window", "all",
        "--sort", "relevance", "--limit", "1",
    )
    first = json.loads(out)
    assert page2["count"] == 1 and page2["items"][0]["id"] != first["items"][0]["id"]


def test_cli_profile_videos_video(capsys):
    code, out, _ = run_cli(capsys, "profile", "--username", "@duolingo", "--json")
    assert code == 0 and json.loads(out)["username"] == "duolingo"
    code, out, _ = run_cli(capsys, "videos", "--username", "duolingo", "--limit", "3")
    assert code == 0 and json.loads(out)["count"] == 3
    code, out, _ = run_cli(capsys, "video", "--url", KNOWN_URL)
    assert code == 0 and json.loads(out)["id"] == "7707108966790221087"


def test_cli_comments_transcript(capsys):
    code, out, _ = run_cli(capsys, "comments", "--id", "7707108966790221087", "--limit", "2")
    assert code == 0 and json.loads(out)["count"] == 2
    code, out, _ = run_cli(
        capsys, "comments", "--id", "7707108966790221087", "--limit", "5", "--sort", "top"
    )
    assert code == 0
    likes = [c["likes"] for c in json.loads(out)["items"]]
    assert likes == sorted(likes, reverse=True)
    code, out, _ = run_cli(
        capsys, "comments", "--id", "7707108966790221087", "--reply-to", "7707108966790221087-c1", "--limit", "2"
    )
    assert code == 0 and json.loads(out)["items"][0]["id"].endswith("-r1")
    code, out, _ = run_cli(capsys, "transcript", "--id", "7707108966790221087")
    assert code == 0 and json.loads(out)["segments"]
    code, out, _ = run_cli(
        capsys, "transcript", "--id", "7707108966790221087", "--from-ms", "2600", "--to-ms", "5000"
    )
    assert code == 0
    windowed = json.loads(out)
    assert len(windowed["segments"]) == 1 and windowed["segments"][0]["start_ms"] == 2600
    code, out, _ = run_cli(
        capsys, "transcript", "--id", "7707108966790221087", "--max-chars", "10"
    )
    assert code == 0
    capped = json.loads(out)
    assert sum(len(s["text"]) for s in capped["segments"]) == 10


def test_cli_cursor_roundtrip(capsys):
    code, out, _ = run_cli(capsys, "videos", "--username", "duolingo", "--limit", "2")
    assert code == 0
    page1 = json.loads(out)
    assert page1["next_cursor"] == "2"
    code, out, _ = run_cli(capsys, "videos", "--username", "duolingo", "--limit", "2", "--cursor", page1["next_cursor"])
    assert code == 0
    page2 = json.loads(out)
    assert page2["items"][0]["id"] != page1["items"][0]["id"]
    assert page2["next_cursor"] == "4"


def test_cli_transcript_language(capsys):
    code, out, _err = run_cli(capsys, "transcript", "--id", "7707108966790221087", "--language", "es")
    assert code == 0 and json.loads(out)["language"] == "es"


def test_cli_batch_processes_lines_and_continues_on_error(monkeypatch, capsys):
    lines = "\n".join([
        json.dumps({"op": "search", "q": "claude code", "limit": 2}),
        json.dumps({"op": "profile"}),  # missing username -> error line, batch continues
        json.dumps({"op": "videos", "username": "duolingo", "limit": 2}),
        "",  # blank lines are skipped
    ]) + "\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))
    code = cli.main(["batch"])
    out_lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert code == 1  # one failed line
    assert [entry["op"] for entry in out_lines] == ["search", "profile", "videos"]
    assert out_lines[0]["result"]["count"] == 2
    assert out_lines[1]["error"]["code"] == 400
    assert out_lines[2]["result"]["next_cursor"] == "2"


def test_cli_batch_malformed_and_unknown_op_lines(monkeypatch, capsys):
    lines = "\n".join([
        "not json",
        json.dumps({"op": "explode", "q": "x"}),
        json.dumps({"op": "transcript", "id": "7707108966790221087", "language": "es"}),
    ]) + "\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))
    code = cli.main(["batch"])
    out_lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert code == 1
    assert out_lines[0]["op"] is None and out_lines[0]["error"]["code"] == 400
    assert out_lines[1]["op"] == "explode" and out_lines[1]["error"]["code"] == 400
    assert out_lines[2]["result"]["language"] == "es"


def test_cli_batch_all_success_exit_zero(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        json.dumps({"op": "profile", "username": "duolingo"}) + "\n"
    ))
    assert cli.main(["batch"]) == 0
    entry = json.loads(capsys.readouterr().out.strip())
    assert entry["result"]["username"] == "duolingo"


def test_cli_batch_dry_run_validates_without_provider(monkeypatch, capsys):
    # A bogus provider would fail provider construction in normal mode;
    # dry-run never constructs one, so valid lines still pass.
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider-xyz")
    lines = "\n".join([
        json.dumps({"op": "search", "q": "claude code", "limit": 2,
                    "created_after": "2026-01-01"}),
        json.dumps({"op": "profile"}),  # missing username -> 400 line
        json.dumps({"op": "videos", "username": "duolingo", "limit": 11}),  # over max
        json.dumps({"op": "transcript", "id": "7707108966790221087",
                    "merge_gap_ms": 200, "dedupe_segments": True}),
        "not json",
        "",
    ]) + "\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))
    code = cli.main(["batch", "--dry-run"])
    out_lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert code == 1  # three invalid lines, processing continued
    assert [entry["op"] for entry in out_lines] == [
        "search", "profile", "videos", "transcript", None,
    ]
    assert out_lines[0]["result"] == {"dry_run": True}
    assert out_lines[1]["error"]["code"] == 400
    assert out_lines[2]["error"]["code"] == 400
    assert out_lines[3]["result"] == {"dry_run": True}
    assert out_lines[4]["error"]["code"] == 400
    # All-valid dry-run input exits 0.
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        json.dumps({"op": "comments", "id": "7707108966790221087",
                    "sort": "top", "min_replies": 3, "max_likes": 10}) + "\n"
    ))
    assert cli.main(["batch", "--dry-run"]) == 0
    entry = json.loads(capsys.readouterr().out.strip())
    assert entry == {"op": "comments", "result": {"dry_run": True}}


def test_cli_batch_dry_run_rejects_bad_offset_and_cursor(monkeypatch, capsys):
    # Negatives and malformed cursors must fail dry-run exactly like the
    # real batch path (validate_search_offset/validate_min_likes/
    # parse_cursor), not slip through as false positives.
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    lines = "\n".join([
        json.dumps({"op": "search", "q": "x", "offset": -1}),
        json.dumps({"op": "search", "q": "x", "min_likes": -5}),
        json.dumps({"op": "videos", "username": "duolingo", "cursor": "abc"}),
        json.dumps({"op": "videos", "username": "duolingo", "cursor": "-1"}),
        json.dumps({"op": "comments", "id": "7707108966790221087", "cursor": "1.5"}),
        json.dumps({"op": "comments", "id": "7707108966790221087", "max_likes": -1}),
        json.dumps({"op": "videos", "username": "duolingo", "cursor": "2"}),
        # no_cache is evaluated per line by real batch (_param_flag).
        json.dumps({"op": "profile", "username": "x", "no_cache": "banana"}),
    ]) + "\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))
    code = cli.main(["batch", "--dry-run"])
    out_lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert code == 1
    assert [entry["op"] for entry in out_lines] == [
        "search", "search", "videos", "videos", "comments", "comments", "videos", "profile",
    ]
    assert all(entry["error"]["code"] == 400 for entry in out_lines[:6])
    assert out_lines[6]["result"] == {"dry_run": True}  # valid cursor passes
    assert out_lines[7]["error"]["code"] == 400  # bad no_cache flag rejected


def test_cli_cache_prune(tmp_path, monkeypatch, capsys):
    from app.cache import DiskCache

    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    cache = DiskCache(tmp_path)
    cache.set("stale1", {"v": 1}, ttl_seconds=-1)  # already expired
    cache.set("stale2", {"v": 2}, ttl_seconds=-60)
    cache.set("fresh", {"v": 3}, ttl_seconds=3600)
    code, out, _ = run_cli(capsys, "cache-prune")
    assert code == 0
    summary = json.loads(out)
    assert summary["removed"] == 2
    assert summary["entries"] == 1 and summary["bytes"] > 0
    code, out, _ = run_cli(capsys, "cache-prune")
    assert code == 0 and json.loads(out)["removed"] == 0


def test_cli_cache_clear(tmp_path, monkeypatch, capsys):
    from app.cache import DiskCache

    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    cache = DiskCache(tmp_path)
    cache.set("live1", {"v": 1}, ttl_seconds=3600)  # still live: clear removes it too
    cache.set("live2", {"v": 2}, ttl_seconds=3600)
    cache.get("live1")  # hit, so counters are non-zero before clear
    code, out, _ = run_cli(capsys, "cache-clear")
    assert code == 0
    summary = json.loads(out)
    assert summary["removed"] == 2
    assert summary["freed_bytes"] > 0
    assert summary["entries"] == 0
    code, out, _ = run_cli(capsys, "cache-stats")
    assert code == 0
    body = json.loads(out)
    assert body["entries"] == 0 and body["bytes"] == 0
    assert body["hits"] == 0 and body["misses"] == 0 and body["corrupts"] == 0
    code, out, _ = run_cli(capsys, "cache-clear")
    assert code == 0 and json.loads(out)["removed"] == 0  # idempotent


def test_cli_output_writes_file_and_short_stdout(tmp_path, capsys):
    target = tmp_path / "result.json"
    code, out, err = run_cli(
        capsys, "transcript", "--id", "7707108966790221087", "-o", str(target)
    )
    assert code == 0 and err == ""
    summary = json.loads(out)
    assert summary["output"] == str(target)
    data = target.read_bytes()
    assert summary["bytes"] == len(data)
    assert json.loads(data)["segments"]  # full result in the file, not stdout
    assert "\n" not in out.strip()  # stdout is only the one-line summary


def test_cli_output_refuses_overwrite_and_no_file_on_error(tmp_path, capsys):
    existing = tmp_path / "taken.json"
    existing.write_text("sentinel")
    code, out, err = run_cli(
        capsys, "profile", "--username", "duolingo", "--output", str(existing)
    )
    assert code == 1 and out == ""
    body = json.loads(err)
    assert body["code"] == 400 and "already exists" in body["message"]
    assert existing.read_text() == "sentinel"  # untouched

    missing = tmp_path / "nope.json"
    code, out, err = run_cli(
        capsys, "videos", "--username", "duolingo", "--limit", "11", "-o", str(missing)
    )
    assert code == 1 and out == "" and not missing.exists()
    assert json.loads(err)["code"] == 400


def test_cli_output_empty_path_is_400_not_stdout(tmp_path, capsys):
    code, out, err = run_cli(capsys, "profile", "--username", "duolingo", "--output", "")
    assert code == 1 and out == ""
    body = json.loads(err)
    assert body["code"] == 400 and "must not be empty" in body["message"]


def test_cli_output_broken_symlink_not_overwritten(tmp_path, capsys):
    # A dangling symlink passes Path.exists() but the exclusive link
    # publish must still refuse instead of replacing through it.
    target = tmp_path / "missing-target.json"
    link = tmp_path / "link.json"
    link.symlink_to(target)
    code, out, err = run_cli(
        capsys, "profile", "--username", "duolingo", "-o", str(link)
    )
    assert code == 1 and out == ""
    assert json.loads(err)["code"] == 400
    assert link.is_symlink() and not target.exists()


def test_cli_doctor_clean_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.delenv("MS_TOKEN", raising=False)
    monkeypatch.delenv("TIKTOK_MS_TOKEN", raising=False)
    monkeypatch.delenv("FREE_SOCIAL_STATE_FILE", raising=False)
    code, out, err = run_cli(capsys, "doctor")
    assert code == 0 and err == ""
    body = json.loads(out)
    assert body["provider"] == "fixture"
    assert body["config_problems"] == []
    assert set(body["dependencies"]) == {
        "tiktokapi", "playwright", "yt_dlp", "mlx_whisper", "faster_whisper"
    }
    assert all(isinstance(v, bool) for v in body["dependencies"].values())
    assert body["auth"] == {"ms_token_present": False, "state_file": "unset"}
    assert body["cache"]["entries"] == 0


def test_cli_doctor_reports_config_problems_without_crashing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider")
    monkeypatch.setenv("TIKTOK_REGION", "XX")
    code, out, err = run_cli(capsys, "doctor")
    assert code == 1 and err == ""  # summary on stdout, exit signals problems
    body = json.loads(out)
    assert body["provider"] == "bogus-provider"
    joined = " | ".join(body["config_problems"])
    assert "FREE_SOCIAL_PROVIDER" in joined and "TIKTOK_REGION" in joined


def test_cli_doctor_survives_unresolvable_home(tmp_path, monkeypatch, capsys):
    # Browser-cache scan must degrade to "not present", never traceback.
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")

    def _boom():
        raise RuntimeError("no home")

    monkeypatch.setattr("app.cli.Path.home", _boom)
    code, out, err = run_cli(capsys, "doctor")
    assert code == 0 and err == ""
    body = json.loads(out)
    assert body["browser"]["chromium_cache_present"] is False


def test_cli_cache_stats(tmp_path, monkeypatch, capsys):
    from app.cache import DiskCache

    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", str(tmp_path))
    cache = DiskCache(tmp_path)
    cache.set("k1", {"v": 1}, ttl_seconds=3600)
    cache.get("k1")    # hit
    cache.get("nope")  # miss
    cache.flush()
    code, out, err = run_cli(capsys, "cache-stats")
    assert code == 0 and err == ""
    body = json.loads(out)
    assert body["entries"] == 1 and body["bytes"] > 0
    assert body["hits"] == 1 and body["misses"] == 1 and body["corrupts"] == 0


def test_cli_completion_bash_and_zsh(capsys):
    code, out, err = run_cli(capsys, "completion", "bash")
    assert code == 0 and err == ""
    assert "complete -F _free_social free-social" in out
    for word in ("doctor", "cache-prune", "cache-stats", "cache-clear", "completion", "--max-chars", "--output", "--from-ms"):
        assert word in out, word
    code, out, err = run_cli(capsys, "completion", "zsh")
    assert code == 0 and err == ""
    assert out.startswith("#compdef free-social")
    assert "compadd" in out and "doctor" in out and "--reply-to" in out
    code, out, err = run_cli(capsys, "completion", "fish")
    assert code == 0 and err == ""
    assert "complete -c free-social" in out
    assert "__fish_use_subcommand" in out
    assert "-l max-chars" in out and "-l word-timestamps" in out and "doctor" in out
    with pytest.raises(SystemExit) as exc:
        run_cli(capsys, "completion", "powershell")
    assert exc.value.code == 2


def test_cli_serve_invokes_uvicorn_with_host_port(monkeypatch, capsys):
    calls = []

    def fake_run(app, host=None, port=None, reload=False, access_log=True):
        calls.append({
            "app": app, "host": host, "port": port, "reload": reload,
            "access_log": access_log,
        })

    monkeypatch.setattr("uvicorn.run", fake_run)
    assert cli.main(["serve", "--host", "127.0.0.1", "--port", "8123"]) == 0
    assert calls == [{
        "app": "app.main:app", "host": "127.0.0.1", "port": 8123,
        "reload": False, "access_log": True,
    }]
    assert cli.main(["serve", "--port", "8124", "--reload"]) == 0
    assert calls[-1] == {
        "app": "app.main:app", "host": "127.0.0.1", "port": 8124,
        "reload": True, "access_log": True,
    }
    assert cli.main(["serve", "--port", "8125", "--no-access-log"]) == 0
    assert calls[-1] == {
        "app": "app.main:app", "host": "127.0.0.1", "port": 8125,
        "reload": False, "access_log": False,
    }
    # The two dev flags are independent of each other.
    assert cli.main(["serve", "--port", "8126", "--reload", "--no-access-log"]) == 0
    assert calls[-1]["reload"] is True and calls[-1]["access_log"] is False


def test_cli_serve_invalid_port_is_shaped_400(monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("uvicorn.run must not be called")

    monkeypatch.setattr("uvicorn.run", boom)
    code, out, err = run_cli(capsys, "serve", "--port", "0")
    assert code == 1 and out == ""
    body = json.loads(err)
    assert body["code"] == 400 and body["error"] == "bad_request"


def test_cli_login_requires_playwright(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_playwright_available", lambda: False)
    code, out, err = run_cli(capsys, "login")
    assert code == 1 and out == ""
    body = json.loads(err)
    assert body["code"] == 503 and body["error"] == "provider_unavailable"
    assert "playwright" in body["message"]


def test_cli_login_parser_flags():
    import argparse

    parser = cli.build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    login = sub.choices["login"]
    flags = {o for action in login._actions for o in action.option_strings}
    assert {"--state-file", "--env-file", "--no-env", "--timeout"} <= flags


def test_extract_ms_token():
    assert cli._extract_ms_token(
        [{"name": "sessionid", "value": "x"}, {"name": "msToken", "value": "tok"}]
    ) == "tok"
    assert cli._extract_ms_token([{"name": "msToken", "value": ""}]) is None
    assert cli._extract_ms_token([]) is None
    assert cli._extract_ms_token(None) is None


def test_write_env_value_preserves_lines_and_replaces_duplicates(tmp_path):
    env = tmp_path / ".env"
    cli._write_env_value(env, "MS_TOKEN", "first")
    assert env.read_text() == "MS_TOKEN=first\n"
    env.write_text("OTHER=1\nMS_TOKEN=old\nMS_TOKEN=dup\nLAST=2\n")
    cli._write_env_value(env, "MS_TOKEN", "new")
    assert env.read_text() == "OTHER=1\nMS_TOKEN=new\nLAST=2\n"


def test_cli_config_summary_effective_settings(monkeypatch, capsys):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "tiktokapi")
    monkeypatch.setenv("FREE_SOCIAL_CACHE", "off")
    monkeypatch.setenv("FREE_SOCIAL_CACHE_DIR", "/tmp/fs-cache")
    monkeypatch.setenv("FREE_SOCIAL_RATE_PER_HOUR", "7")
    monkeypatch.setenv("FREE_SOCIAL_TIMEOUT_SECONDS", "9")
    monkeypatch.setenv("FREE_SOCIAL_GZIP", "off")
    monkeypatch.setenv("FREE_SOCIAL_FIXTURE_SEED", "demo42")
    monkeypatch.setenv("MS_TOKEN", "supersecret-value")
    code, out, err = run_cli(capsys, "config")
    assert code == 0 and err == ""
    body = json.loads(out)
    assert body["provider"] == "tiktok"
    assert body["cache"] == {
        "enabled": False, "dir": "/tmp/fs-cache",
        "max_bytes": None, "negative_ttl_seconds": 60,
    }
    assert body["rate_limit"] == {"enabled": True, "per_hour": 7, "per_day": 200}
    assert body["timeout_seconds"] == 9
    assert body["gzip_enabled"] is False
    assert body["fixture_seed_present"] is True
    assert "supersecret-value" not in out  # secret-free by construction
    assert "config_problems" in body


def test_cli_config_strict_exit_code(monkeypatch, capsys):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    code, out, err = run_cli(capsys, "config", "--strict")
    body = json.loads(out)
    assert body["config_problems"] == []
    assert code == 0 and err == ""  # clean config: strict passes
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider-xyz")
    code, out, err = run_cli(capsys, "config")
    assert code == 0  # without --strict the summary still exits 0
    assert json.loads(out)["config_problems"]
    code, out, err = run_cli(capsys, "config", "--strict")
    assert code == 1 and err == ""  # doctor-style contract with --strict
    assert json.loads(out)["config_problems"]


def test_cli_validation_error_is_json_on_stderr(capsys):
    code, out, err = run_cli(capsys, "videos", "--username", "duolingo", "--limit", "11")
    assert code == 1 and out == ""
    body = json.loads(err)
    assert body["code"] == 400 and body["error"] == "bad_request"


def test_cli_unknown_provider_is_503_json(capsys, monkeypatch):
    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider")
    code, out, err = run_cli(capsys, "profile", "--username", "duolingo")
    assert code == 1 and out == ""
    body = json.loads(err)
    assert body["code"] == 503 and body["error"] == "provider_unavailable"


def _mcp_session():
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "tiktok_search", "arguments": {"q": "claude code", "limit": 2}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "tiktok_profile", "arguments": {"username": "duolingo"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "tiktok_unknown", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 6, "method": "ping"},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
         "params": {"name": "tiktok_videos", "arguments": {"username": "duolingo", "limit": 2, "cursor": "2"}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
         "params": {"name": "tiktok_comments",
                    "arguments": {"id": "7707108966790221087", "reply_to": "7707108966790221087-c1", "limit": 2}}},
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
         "params": {"name": "tiktok_transcript",
                    "arguments": {"id": "7707108966790221087", "from_ms": 2600, "to_ms": 5000}}},
        {"jsonrpc": "2.0", "id": 10, "method": "resources/list"},
        {"jsonrpc": "2.0", "id": 11, "method": "resources/read",
         "params": {"uri": "free-social://endpoints"}},
        {"jsonrpc": "2.0", "id": 12, "method": "resources/read",
         "params": {"uri": "free-social://nope"}},
        {"jsonrpc": "2.0", "id": 13, "method": "prompts/list"},
        {"jsonrpc": "2.0", "id": 14, "method": "prompts/get",
         "params": {"name": "summarize-transcript",
                    "arguments": {"url": KNOWN_URL, "language": "en"}}},
        {"jsonrpc": "2.0", "id": 15, "method": "prompts/get",
         "params": {"name": "no-such-prompt", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 16, "method": "logging/setLevel",
         "params": {"level": "debug"}},
        {"jsonrpc": "2.0", "id": 17, "method": "logging/setLevel",
         "params": {"level": "bogus"}},
    ]
    env = dict(os.environ, FREE_SOCIAL_PROVIDER="fixture")
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp"],
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True,
        text=True,
        cwd=REPO,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    by_id = {}
    for line in proc.stdout.splitlines():
        msg = json.loads(line)
        by_id[msg["id"]] = msg
    return by_id


def test_cli_mcp_subcommand_serves_same_catalog():
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    env = dict(os.environ, FREE_SOCIAL_PROVIDER="fixture")
    proc = subprocess.run(
        [sys.executable, "-m", "app.cli", "mcp"],
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True,
        text=True,
        cwd=REPO,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    by_id = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines()}
    names = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert names == {
        "tiktok_search", "tiktok_profile", "tiktok_videos",
        "tiktok_video", "tiktok_comments", "tiktok_transcript",
        "instagram_search", "instagram_profile", "instagram_videos",
        "instagram_video", "instagram_comments", "instagram_transcript",
        "x_search", "x_profile", "x_videos",
        "x_video", "x_comments", "x_transcript",
        "youtube_search", "youtube_profile", "youtube_videos",
        "youtube_video", "youtube_comments", "youtube_transcript",
    }


def test_mcp_tools_list_exposes_all_tools():
    by_id = _mcp_session()
    assert by_id[1]["result"]["serverInfo"]["name"] == "free-social-media"
    assert "logging" in by_id[1]["result"]["capabilities"]
    names = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert names == {
        "tiktok_search",
        "tiktok_profile",
        "tiktok_videos",
        "tiktok_video",
        "tiktok_comments",
        "tiktok_transcript",
        "instagram_search",
        "instagram_profile",
        "instagram_videos",
        "instagram_video",
        "instagram_comments",
        "instagram_transcript",
        "x_search",
        "x_profile",
        "x_videos",
        "x_video",
        "x_comments",
        "x_transcript",
        "youtube_search",
        "youtube_profile",
        "youtube_videos",
        "youtube_video",
        "youtube_comments",
        "youtube_transcript",
    }
    for tool in by_id[2]["result"]["tools"]:
        assert tool["inputSchema"]["type"] == "object" and tool["description"]
        assert tool["annotations"] == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        }


def test_mcp_resources_read_survives_bogus_provider(monkeypatch):
    # Provider resolution failure must not crash the stdio server: the
    # catalog still returns with provider "unknown" and an empty session.
    from app import mcp

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "bogus-provider")
    monkeypatch.setattr(mcp, "_PROVIDER", None)
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 99, "method": "resources/read",
        "params": {"uri": "free-social://endpoints"},
    })
    assert resp["id"] == 99 and "result" in resp
    catalog = json.loads(resp["result"]["contents"][0]["text"])
    assert catalog["provider"]["name"] == "unknown"
    assert catalog["provider"]["session"] == {
        "valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
        "has_browser": False, "started": False,
    }
    assert len(catalog["tools"]) == 24  # catalog itself is unaffected
    # The health resource survives the same failure with empty summaries.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 100, "method": "resources/read",
        "params": {"uri": "free-social://health"},
    })
    assert resp["id"] == 100 and "result" in resp
    health_contents = resp["result"]["contents"]
    assert health_contents[0]["uri"] == "free-social://health"
    health = json.loads(health_contents[0]["text"])
    assert health["provider"]["name"] == "unknown"
    assert health["provider"]["session"] == {
        "valid_sessions": 0, "total_sessions": 0, "invalid_sessions": 0,
        "has_browser": False, "started": False,
    }
    assert health["cache"] == {
        "hits": 0, "misses": 0, "corrupts": 0, "entries": 0, "bytes": 0,
        "oldest_entry_age_seconds": 0,
        "expired_entries": 0,
        "hit_rate": 0,
    }


def test_mcp_health_resource_summarizes_fixture(monkeypatch):
    from app import mcp

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setattr(mcp, "_PROVIDER", None)
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 101, "method": "resources/read",
        "params": {"uri": "free-social://health"},
    })
    assert resp["id"] == 101 and "result" in resp
    health = json.loads(resp["result"]["contents"][0]["text"])
    assert health["provider"]["name"] == "fixture"
    assert set(health["provider"]["session"]) == {
        "valid_sessions", "total_sessions", "invalid_sessions",
        "has_browser", "started",
    }
    assert set(health["cache"]) == {
        "hits", "misses", "corrupts", "entries", "bytes", "oldest_entry_age_seconds", "expired_entries", "hit_rate",
    }
    assert all(isinstance(v, (int, float)) and v >= 0 for v in health["cache"].values())
    assert 0 <= health["cache"]["hit_rate"] <= 1  # the one float field: a ratio


def test_mcp_config_resource_matches_cli_summary(monkeypatch):
    from app import mcp
    from app.cli import _config_summary

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")
    monkeypatch.setenv("MS_TOKEN", "super-secret-token-value")
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 102, "method": "resources/read",
        "params": {"uri": "free-social://config"},
    })
    assert resp["id"] == 102 and "result" in resp
    contents = resp["result"]["contents"]
    assert contents[0]["uri"] == "free-social://config"
    assert contents[0]["mimeType"] == "application/json"
    text = contents[0]["text"]
    assert "super-secret-token-value" not in text  # secret-free by construction
    payload = json.loads(text)
    assert payload == _config_summary()  # same source as `free-social config`
    assert payload["provider"] == "fixture"
    for key in ("cache", "rate_limit", "timeout_seconds", "gzip_enabled", "config_problems"):
        assert key in payload


def test_mcp_triage_comments_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 103, "method": "prompts/get",
        "params": {"name": "triage-comments",
                   "arguments": {"id": "7707108966790221087", "limit": 5, "sort": "top"}},
    })
    assert resp["id"] == 103 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_comments" in text
    assert "7707108966790221087" in text and "spam" in text
    assert "limit: 5" in text and "sort: top" in text
    # Defaults render without arguments (sort omitted, limit 20).
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 104, "method": "prompts/get",
        "params": {"name": "triage-comments", "arguments": {"url": KNOWN_URL}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert KNOWN_URL in text and "limit: 20" in text and "sort:" not in text


def test_mcp_compare_creators_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 105, "method": "prompts/get",
        "params": {"name": "compare-creators",
                   "arguments": {"creator_a": "@duolingo", "creator_b": "techbyrena"}},
    })
    assert resp["id"] == 105 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_profile" in text and "tiktok_videos" in text
    assert "creator_a: @duolingo" in text and "creator_b: techbyrena" in text
    # Missing arguments fall back to placeholders, never crash.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 106, "method": "prompts/get",
        "params": {"name": "compare-creators", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<creator A>" in text and "<creator B>" in text


def test_mcp_track_creators_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 107, "method": "prompts/get",
        "params": {"name": "track-creators",
                   "arguments": {"usernames": "@duolingo, techbyrena"}},
    })
    assert resp["id"] == 107 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_profile" in text and "tiktok_videos" in text
    assert "usernames: @duolingo, techbyrena" in text
    # Missing argument falls back to a placeholder, never crashes.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 108, "method": "prompts/get",
        "params": {"name": "track-creators", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<usernames>" in text


def test_mcp_research_topic_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 109, "method": "prompts/get",
        "params": {"name": "research-topic",
                   "arguments": {"q": "claude code tips", "region": "TR", "limit": 2}},
    })
    assert resp["id"] == 109 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_search" in text and "tiktok_transcript" in text
    assert "q: claude code tips" in text and "region: TR" in text and "limit: 2" in text
    # Defaults: region omitted, limit 3, placeholder topic without arguments.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 110, "method": "prompts/get",
        "params": {"name": "research-topic", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<topic>" in text and "limit: 3" in text and "region:" not in text


def test_mcp_find_duets_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 111, "method": "prompts/get",
        "params": {"name": "find-duets",
                   "arguments": {"q": "#chess duet", "region": "DE", "limit": 4}},
    })
    assert resp["id"] == 111 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_search" in text and "tiktok_transcript" in text
    assert "q: #chess duet" in text and "region: DE" in text and "limit: 4" in text
    assert "unknown" in text  # unsupported duet/stitch claims are guarded
    # Defaults: region omitted, limit 5, placeholder topic without arguments.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 112, "method": "prompts/get",
        "params": {"name": "find-duets", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<topic or hashtag>" in text and "limit: 5" in text and "region:" not in text


def test_mcp_translate_transcript_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 113, "method": "prompts/get",
        "params": {"name": "translate-transcript",
                   "arguments": {"id": "7707108966790221087", "language": "es"}},
    })
    assert resp["id"] == 113 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_transcript" in text and "translate=en" in text
    assert "translate: en" in text and "language: es" in text
    assert "7707108966790221087" in text
    # Defaults: language renders as "auto" so the tool detects the source
    # language instead of defaulting to "en" (which would defeat translation).
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 114, "method": "prompts/get",
        "params": {"name": "translate-transcript", "arguments": {"url": KNOWN_URL}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert KNOWN_URL in text and "language: auto" in text


def test_mcp_extract_quotes_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 115, "method": "prompts/get",
        "params": {"name": "extract-quotes",
                   "arguments": {"id": "7707108966790221087", "max_quotes": 3}},
    })
    assert resp["id"] == 115 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_transcript" in text and "start_ms" in text
    assert "7707108966790221087" in text and "max_quotes: 3" in text
    assert "language: en" in text  # summarize-transcript-style default
    # Defaults: language en, max_quotes 5, placeholder ref without arguments.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 116, "method": "prompts/get",
        "params": {"name": "extract-quotes", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<video url or id>" in text and "max_quotes: 5" in text


def test_mcp_draft_reply_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 117, "method": "prompts/get",
        "params": {"name": "draft-reply",
                   "arguments": {"username": "@duolingo", "message": "love the chess series", "tone": "brief"}},
    })
    assert resp["id"] == 117 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_profile" in text and "tiktok_videos" in text
    assert "username: @duolingo" in text and "message: love the chess series" in text
    assert "tone: brief" in text
    assert "Draft only" in text  # nothing is claimed sent
    # Defaults: optional message/tone omitted from rendered parts.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 118, "method": "prompts/get",
        "params": {"name": "draft-reply", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<username>" in text and "message:" not in text and "tone:" not in text


def test_mcp_fact_check_video_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 119, "method": "prompts/get",
        "params": {"name": "fact-check-video",
                   "arguments": {"id": "7707108966790221087", "limit": 7}},
    })
    assert resp["id"] == 119 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_transcript" in text and "tiktok_comments" in text
    assert "7707108966790221087" in text and "limit: 7" in text
    assert "language: en" in text  # summarize-transcript-style default
    assert "start_ms" in text and "not external verification" in text
    # Defaults: language en, comments limit 20, placeholder ref.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 120, "method": "prompts/get",
        "params": {"name": "fact-check-video", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<video url or id>" in text and "limit: 20" in text


def test_mcp_explain_video_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 122, "method": "prompts/get",
        "params": {"name": "explain-video",
                   "arguments": {"id": "7707108966790221087", "limit": 7}},
    })
    assert resp["id"] == 122 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_video" in text and "tiktok_transcript" in text
    assert "tiktok_comments" in text and "audience reacted" in text
    assert "7707108966790221087" in text and "limit: 7" in text
    assert "language: en" in text  # summarize-transcript-style default
    assert "start_ms" in text and "do not invent facts" in text
    # Defaults: language en, comments limit 20, placeholder ref.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 123, "method": "prompts/get",
        "params": {"name": "explain-video", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<video url or id>" in text and "limit: 20" in text


def test_mcp_compare_videos_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 124, "method": "prompts/get",
        "params": {"name": "compare-videos",
                   "arguments": {"id_a": "7707108966790221087", "id_b": "7714415587679930925", "limit": 7}},
    })
    assert resp["id"] == 124 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_video" in text and "tiktok_transcript" in text
    assert "tiktok_comments" in text and "BOTH" in text
    assert "video_a: 7707108966790221087" in text
    assert "video_b: 7714415587679930925" in text and "limit: 7" in text
    assert "language: en" in text  # summarize-transcript-style default
    assert "start_ms" in text and "do not invent facts" in text
    # Defaults: language en, comments limit 20, placeholders for both refs.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 125, "method": "prompts/get",
        "params": {"name": "compare-videos", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<video A url or id>" in text and "<video B url or id>" in text
    assert "limit: 20" in text


def test_mcp_trend_spotter_prompt_renders_messages():
    from app import mcp

    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 126, "method": "prompts/get",
        "params": {"name": "trend-spotter",
                   "arguments": {"q": "espresso", "region": "GB", "limit": 7}},
    })
    assert resp["id"] == 126 and "result" in resp
    messages = resp["result"]["messages"]
    assert messages[0]["role"] == "user"
    text = messages[0]["content"]["text"]
    assert "tiktok_search" in text and "rising themes" in text
    assert "q: espresso" in text and "region: GB" in text and "limit: 7" in text
    assert "do not invent" in text and "too thin" in text
    # Defaults: topic placeholder, limit 20, region omitted.
    resp = mcp.handle({
        "jsonrpc": "2.0", "id": 127, "method": "prompts/get",
        "params": {"name": "trend-spotter", "arguments": {}},
    })
    text = resp["result"]["messages"][0]["content"]["text"]
    assert "<topic>" in text and "limit: 20" in text and "region:" not in text


def test_mcp_comments_max_likes_tool_call(monkeypatch):
    from app import mcp

    monkeypatch.setenv("FREE_SOCIAL_PROVIDER", "fixture")

    def _call(arguments):
        return mcp.handle({
            "jsonrpc": "2.0", "id": 121, "method": "tools/call",
            "params": {"name": "tiktok_comments", "arguments": arguments},
        })

    full = json.loads(_call({"id": "7707108966790221087", "limit": 20})["result"]["content"][0]["text"])
    ceiling = min(c["likes"] for c in full["items"])
    resp = _call({"id": "7707108966790221087", "limit": 20, "max_likes": ceiling})
    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["count"] >= 1
    assert all(c["likes"] <= ceiling for c in payload["items"])
    bad = _call({"id": "7707108966790221087", "limit": 20, "max_likes": -1})
    assert bad["result"]["isError"] is True
    assert json.loads(bad["result"]["content"][0]["text"])["code"] == 400


def test_mcp_logging_set_level_applies_effective_level():
    import logging

    from app import mcp

    try:
        resp = mcp.handle({
            "jsonrpc": "2.0", "id": 41, "method": "logging/setLevel",
            "params": {"level": "debug"},
        })
        assert resp["result"] == {}
        assert mcp._logger.level == logging.DEBUG
        bad = mcp.handle({
            "jsonrpc": "2.0", "id": 42, "method": "logging/setLevel",
            "params": {"level": "bogus"},
        })
        assert bad["error"]["code"] == -32602
        assert mcp._logger.level == logging.DEBUG  # unchanged on rejection
    finally:
        mcp._logger.setLevel(logging.INFO)


def test_mcp_tool_call_and_errors():
    by_id = _mcp_session()
    search_result = by_id[3]["result"]
    assert search_result["isError"] is False
    payload = json.loads(search_result["content"][0]["text"])
    assert payload["provider"] == "fixture" and payload["count"] == 2
    profile = json.loads(by_id[4]["result"]["content"][0]["text"])
    assert profile["username"] == "duolingo"
    assert by_id[5]["result"]["isError"] is True
    assert json.loads(by_id[5]["result"]["content"][0]["text"])["code"] == 400
    assert by_id[6]["result"] == {}
    videos_page2 = json.loads(by_id[7]["result"]["content"][0]["text"])
    assert videos_page2["count"] == 2 and videos_page2["next_cursor"] == "4"
    assert videos_page2["items"][0]["id"] == "7714415587679930925"
    replies = json.loads(by_id[8]["result"]["content"][0]["text"])
    assert replies["reply_to"] == "7707108966790221087-c1"
    assert replies["items"][0]["id"].endswith("-r1")
    windowed = json.loads(by_id[9]["result"]["content"][0]["text"])
    assert len(windowed["segments"]) == 1 and windowed["segments"][0]["start_ms"] == 2600
    # Resources: catalog lists the endpoints resource; read returns the
    # same tool catalog (names + annotations) plus provider status.
    resources = by_id[10]["result"]["resources"]
    assert [r["uri"] for r in resources] == [
        "free-social://endpoints", "free-social://health", "free-social://config",
    ]
    assert all(r["mimeType"] == "application/json" for r in resources)
    contents = by_id[11]["result"]["contents"]
    assert contents[0]["uri"] == "free-social://endpoints"
    catalog = json.loads(contents[0]["text"])
    assert catalog["provider"]["name"] == "fixture"
    assert catalog["endpoints"] == [
        "/free/tiktok/search", "/free/tiktok/profile", "/free/tiktok/videos",
        "/free/tiktok/video", "/free/tiktok/comments", "/free/tiktok/transcript",
        "/free/instagram/search", "/free/instagram/profile", "/free/instagram/videos",
        "/free/instagram/video", "/free/instagram/comments", "/free/instagram/transcript",
        "/free/x/search", "/free/x/profile", "/free/x/videos",
        "/free/x/video", "/free/x/comments", "/free/x/transcript",
        "/free/youtube/search", "/free/youtube/profile", "/free/youtube/videos",
        "/free/youtube/video", "/free/youtube/comments", "/free/youtube/transcript",
    ]
    assert {t["name"] for t in catalog["tools"]} == {t["name"] for t in by_id[2]["result"]["tools"]}
    assert all(t["annotations"]["readOnlyHint"] is True for t in catalog["tools"])
    assert by_id[12]["error"]["code"] == -32002  # resource not found
    prompts = by_id[13]["result"]["prompts"]
    assert {p["name"] for p in prompts} == {
        "summarize-transcript", "search-and-shortlist", "profile-digest", "triage-comments",
        "compare-creators", "track-creators", "research-topic", "find-duets",
        "translate-transcript", "extract-quotes", "draft-reply", "fact-check-video",
        "explain-video", "compare-videos", "trend-spotter",
    }
    messages = by_id[14]["result"]["messages"]
    assert messages[0]["role"] == "user" and messages[0]["content"]["type"] == "text"
    text = messages[0]["content"]["text"]
    assert "tiktok_transcript" in text and KNOWN_URL in text and "language: en" in text
    assert by_id[15]["error"]["code"] == -32602  # unknown prompt
    assert by_id[16]["result"] == {}  # logging/setLevel accepted (debug)
    assert by_id[17]["error"]["code"] == -32602  # unknown level rejected
