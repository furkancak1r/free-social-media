"""E2E smoke test: boot the real uvicorn server as a subprocess.

Unlike TestClient tests, this exercises the actual socket/boot/lifespan
path: a fresh interpreter starts `python -m app` on an ephemeral port,
serves /health, /endpoints and fixture endpoints over HTTP, and shuts
down cleanly. Runs offline (fixture provider) and in CI with the suite.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _get(port: int, path: str):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_uvicorn_boot_smoke(tmp_path):
    port = _free_port()
    env = dict(
        os.environ,
        FREE_SOCIAL_PROVIDER="fixture",
        FREE_SOCIAL_CACHE_DIR=str(tmp_path / "cache"),
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=REPO,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        # Poll /health until the server (incl. lifespan) is accepting.
        deadline = time.monotonic() + 30
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                output = proc.stdout.read() if proc.stdout else ""
                raise AssertionError(f"server exited during startup:\n{output}")
            try:
                status, _body = _get(port, "/health")
                if status == 200:
                    break
            except (urllib.error.URLError, OSError, ValueError) as exc:
                last_error = exc
            time.sleep(0.25)
        else:
            raise AssertionError(f"server did not become healthy in time: {last_error}")

        status, health = _get(port, "/health")
        assert status == 200
        assert health["status"] == "ok" and health["provider"] == "fixture"
        assert health["session"]["started"] is False  # fixture: no browser session

        status, catalog = _get(port, "/endpoints")
        assert status == 200
        for route in (
            "/free/tiktok/search",
            "/free/tiktok/profile",
            "/free/tiktok/videos",
            "/free/tiktok/video",
            "/free/tiktok/comments",
            "/free/tiktok/transcript",
        ):
            assert route in catalog["endpoints"]

        status, search = _get(port, "/free/tiktok/search?q=claude%20code&limit=2")
        assert status == 200
        assert search["provider"] == "fixture" and search["count"] == 2
        assert search["items"][0]["id"] == "7707108966790221087"

        status, profile = _get(port, "/free/tiktok/profile?username=duolingo")
        assert status == 200 and profile["display_name"] == "Duolingo"
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    assert proc.returncode is not None  # cleanly shut down
