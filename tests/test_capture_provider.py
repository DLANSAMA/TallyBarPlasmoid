"""tools/capture_provider.py — the probe that makes a new provider cheap to add.

Only the offline halves are exercised: credential discovery, the no-credential
exit, and scrubbing. The network probes themselves need a real account, which is
the entire reason this tool exists.
"""
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).parent.parent
TOOL = REPO_ROOT / "tools" / "capture_provider.py"


def _load(monkeypatch, home):
    """Import the tool with HOME redirected, so credential discovery is sandboxed."""
    monkeypatch.setenv("HOME", str(home))
    spec = importlib.util.spec_from_file_location("capture_provider", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_copilot_token_found_in_nested_apps_json(monkeypatch, tmp_path):
    cfg = tmp_path / ".config" / "github-copilot"
    cfg.mkdir(parents=True)
    (cfg / "apps.json").write_text(json.dumps({
        "github.com:Iv1.abc": {"user": "octocat", "oauth_token": "gho_SECRETVALUE123"}
    }))
    mod = _load(monkeypatch, tmp_path)
    token, where = mod._copilot_token()
    assert token == "gho_SECRETVALUE123"
    assert "apps.json" in where


def test_copilot_token_absent_reports_every_location(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    token, where = mod._copilot_token()
    assert token is None
    # The message has to tell the user where to look, not just "not found".
    assert "apps.json" in where and "hosts.json" in where


def test_copilot_token_skips_non_github_com_hosts(monkeypatch, tmp_path):
    cfg = tmp_path / ".config" / "github-copilot"
    cfg.mkdir(parents=True)
    (cfg / "apps.json").write_text(json.dumps({
        "ghe.corp.com:Iv1.aaa": {"user": "octocat", "oauth_token": "ghu_enterprise_apps"},
    }))
    (cfg / "hosts.json").write_text(json.dumps({
        "other.example.com": {"oauth_token": "ghu_other_hosts"},
    }))
    mod = _load(monkeypatch, tmp_path)
    token, where = mod._copilot_token()
    assert token is None
    assert "apps.json" in where and "hosts.json" in where

    (cfg / "hosts.json").write_text(json.dumps({
        "other.example.com": {"oauth_token": "ghu_other_hosts"},
        "github.com": {"oauth_token": "ghu_github_hosts"},
    }))
    token, where = mod._copilot_token()
    assert token == "ghu_github_hosts"
    assert "hosts.json" in where


def test_cursor_token_read_from_a_real_sqlite_db(monkeypatch, tmp_path):
    """Cursor stores a JWT in its VS Code-style globalStorage DB."""
    gs = tmp_path / ".config" / "Cursor" / "User" / "globalStorage"
    gs.mkdir(parents=True)
    con = sqlite3.connect(gs / "state.vscdb")
    con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value BLOB)")
    con.execute("INSERT INTO ItemTable VALUES (?, ?)", ("cursorAuth/accessToken", "eyJhbGciOi.PAYLOAD.SIG"))
    con.execute("INSERT INTO ItemTable VALUES (?, ?)", ("unrelated/key", "noise"))
    con.commit(); con.close()

    mod = _load(monkeypatch, tmp_path)
    token, where = mod._cursor_token()
    assert token == "eyJhbGciOi.PAYLOAD.SIG"
    assert "state.vscdb" in where


def test_cursor_signed_out_db_is_reported_not_crashed(monkeypatch, tmp_path):
    gs = tmp_path / ".config" / "Cursor" / "User" / "globalStorage"
    gs.mkdir(parents=True)
    con = sqlite3.connect(gs / "state.vscdb")
    con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value BLOB)")
    con.commit(); con.close()

    mod = _load(monkeypatch, tmp_path)
    token, where = mod._cursor_token()
    assert token is None
    assert "signed out" in where


def test_cursor_db_is_copied_before_reading(monkeypatch, tmp_path):
    """Cursor's DB is live; we must not hold a lock on the original."""
    gs = tmp_path / ".config" / "Cursor" / "User" / "globalStorage"
    gs.mkdir(parents=True)
    db = gs / "state.vscdb"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value BLOB)")
    con.execute("INSERT INTO ItemTable VALUES (?, ?)", ("cursorAuth/accessToken", "tok"))
    con.commit(); con.close()
    before = db.stat().st_mtime_ns

    mod = _load(monkeypatch, tmp_path)
    mod._cursor_token()
    assert db.stat().st_mtime_ns == before      # original untouched


@pytest.mark.parametrize("provider", ["copilot", "cursor"])
def test_missing_credential_exits_2_with_guidance(tmp_path, provider):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    proc = subprocess.run([sys.executable, str(TOOL), provider],
                          env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2
    assert "No " + provider in proc.stderr
    assert "free" in proc.stderr.lower()        # tells them it costs nothing to fix


def test_capture_output_is_scrubbed(monkeypatch, tmp_path):
    """The response document is scrubbed wholesale — these payloads carry ids and
    tokens we have not catalogued, so field-by-field redaction would miss some."""
    mod = _load(monkeypatch, tmp_path)
    doc = json.dumps({"token": "ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                      "id_token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"})
    cleaned = mod.scrub_credentials(doc)
    assert "ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" not in cleaned
    assert "ghp_[REDACTED]" in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig" not in cleaned
    assert "REDACTED" in cleaned


class _TrackingBytesIO:
    def __init__(self, payload: bytes):
        self._buf = io.BytesIO(payload)
        self.read_caps: list[int | None] = []

    def read(self, n: int = -1) -> bytes:
        self.read_caps.append(n)
        return self._buf.read() if n is None or n < 0 else self._buf.read(n)

    def close(self) -> None:
        self._buf.close()


class _FakeResp:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._stream = _TrackingBytesIO(body)

    @property
    def read_caps(self) -> list[int | None]:
        return self._stream.read_caps

    def read(self, n: int = -1) -> bytes:
        return self._stream.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self, resp=None, exc=None):
        self._resp = resp
        self._exc = exc

    def open(self, request, timeout=None):
        if self._exc is not None:
            raise self._exc
        return self._resp


@pytest.mark.parametrize("url", [
    "http://api.github.com/copilot_internal/user",
    "file:///etc/passwd",
    "ftp://example.com/resource",
    "",
    None,
])
def test_request_rejects_non_https_urls_before_opening(monkeypatch, tmp_path, url):
    mod = _load(monkeypatch, tmp_path)

    def _explode(*args, **kwargs):
        raise AssertionError("build_opener must not be called for non-HTTPS URLs")

    monkeypatch.setattr(urllib.request, "build_opener", _explode)
    result = mod._request(url, {"authorization": "Bearer tallybar-canary-token"})
    assert "error" in result
    assert "ValueError" in result["error"]
    assert "tallybar-canary-token" not in result["error"]


def test_request_installs_refuse_redirects_opener_for_https(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    seen_handlers = []

    def fake_build_opener(*handlers):
        seen_handlers.extend(handlers)
        return _FakeOpener(_FakeResp(200, b'{"ok": true}'))

    with patch.object(mod.urllib.request, "build_opener", side_effect=fake_build_opener):
        result = mod._request(
            "https://api.github.com/copilot_internal/user",
            {"authorization": "token secret"},
        )

    assert result == {"httpStatus": 200, "body": {"ok": True}}
    assert any(isinstance(h, mod._RefuseRedirects) for h in seen_handlers)


def test_request_refuses_302_redirect_without_forwarding_authorization(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    sink_hits: list[str | None] = []

    class SinkHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            sink_hits.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    sink_server = ThreadingHTTPServer(("127.0.0.1", 0), SinkHandler)
    sink_port = sink_server.server_port

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{sink_port}/sink")
            self.send_header("Content-Type", "application/json")
            body = b'{"redirected": true}'
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    redirect_server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    redirect_port = redirect_server.server_port

    threads = [
        threading.Thread(target=srv.serve_forever, daemon=True)
        for srv in (sink_server, redirect_server)
    ]
    for t in threads:
        t.start()

    try:
        url = f"http://127.0.0.1:{redirect_port}/start"
        headers = {"authorization": "Bearer tallybar-canary-token"}

        # First: non-HTTPS is rejected before touching the network.
        non_https_result = mod._request(url, headers)
        assert "error" in non_https_result and "ValueError" in non_https_result["error"]
        assert sink_hits == []

        # Second: with the scheme check bypassed for loopback HTTP, _RefuseRedirects
        # must still stop the 302 and prevent forwarding Authorization to the sink.
        monkeypatch.setattr(mod, "_require_https", lambda _url: None)
        redirect_result = mod._request(url, headers)
        assert redirect_result == {"httpStatus": 302, "body": {"redirected": True}}
        assert sink_hits == []
    finally:
        for srv in (redirect_server, sink_server):
            srv.shutdown()
            srv.server_close()


def test_request_bounds_success_and_error_body_reads(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)

    resp = _FakeResp(200, b'{"status": "ok"}')
    with patch.object(mod.urllib.request, "build_opener", return_value=_FakeOpener(resp)):
        ok_result = mod._request("https://api.github.com/copilot_internal/user", {})
    assert ok_result == {"httpStatus": 200, "body": {"status": "ok"}}
    assert resp.read_caps == [mod.MAX_JSON_BODY_BYTES]

    err_stream = _TrackingBytesIO(b'{"message": "forbidden"}')
    http_err = urllib.error.HTTPError(
        "https://api.github.com/copilot_internal/user", 403, "Forbidden", {}, err_stream
    )
    with patch.object(mod.urllib.request, "build_opener", return_value=_FakeOpener(exc=http_err)):
        err_result = mod._request("https://api.github.com/copilot_internal/user", {})
    assert err_result == {"httpStatus": 403, "body": {"message": "forbidden"}}
    assert err_stream.read_caps == [mod.MAX_JSON_ERROR_BYTES]

    empty_err = urllib.error.HTTPError(
        "https://api.github.com/copilot_internal/user", 502, "Bad Gateway", {}, None
    )
    with patch.object(mod.urllib.request, "build_opener", return_value=_FakeOpener(exc=empty_err)):
        empty_result = mod._request("https://api.github.com/copilot_internal/user", {})
    assert empty_result == {"httpStatus": 502, "body": ""}


def test_cursor_token_reads_uncheckpointed_wal_rows(monkeypatch, tmp_path):
    gs = tmp_path / ".config" / "Cursor" / "User" / "globalStorage"
    gs.mkdir(parents=True)
    db = gs / "state.vscdb"
    con = sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value BLOB)")
    con.execute("INSERT INTO ItemTable VALUES (?, ?)", ("cursorAuth/accessToken", "wal-only-token"))
    con.commit()
    try:
        mod = _load(monkeypatch, tmp_path)
        token, _ = mod._cursor_token()
        assert token == "wal-only-token"
    finally:
        con.close()


def test_capture_main_refuses_symlink_out(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_text("KEEP_ME")
    link = tmp_path / "out.json"
    link.symlink_to(sentinel)
    monkeypatch.setitem(mod.PROBES, "copilot", (lambda: ("tok", "src"), lambda _t: {"ok": True}, "hint"))
    rc = mod.main(["copilot", "--out", str(link)])
    assert rc != 0
    assert sentinel.read_text() == "KEEP_ME"


def test_capture_main_preserves_parent_dir_mode(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path)
    out_dir = tmp_path / "shared_dir"
    out_dir.mkdir(mode=0o755)
    os.chmod(out_dir, 0o755)
    out_file = out_dir / "capture-copilot.json"
    monkeypatch.setitem(mod.PROBES, "copilot", (lambda: ("tok", "src"), lambda _t: {"httpStatus": 200, "body": {}}, "hint"))
    rc = mod.main(["copilot", "--out", str(out_file)])
    assert rc == 0
    assert out_file.is_file()
    assert (out_file.stat().st_mode & 0o777) == 0o600
    assert (out_dir.stat().st_mode & 0o777) == 0o755

