"""Hardening for credentialed Google calls (no-redirect opener) and symlink-preserving
credential save. Both are security/correctness measures:

- CPython's default HTTPRedirectHandler copies the Authorization: Bearer header / refresh-token
  body onto a cross-origin redirect target; _NO_REDIRECT_OPENER refuses 3xx (raises HTTPError).
- os.replace onto a symlinked creds path would swap in a regular file and fork the credential;
  the save resolves realpath first so rotation writes through the link.
"""

import http.server
import json
import os
import ssl
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

import providers.antigravity as agmod  # noqa: E402


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.end_headers()
        else:
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args):  # silence
        pass


def _serve():
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_no_redirect_opener_raises_on_3xx_for_credentialed_host(monkeypatch):
    # Treat the loopback test host as a credentialed Google host so the redirect gate fires; the
    # 302 must surface as an HTTPError (credential not leaked to the Location) instead of being
    # followed.
    server = _serve()
    try:
        host, port = server.server_address
        monkeypatch.setattr(agmod, "_CREDENTIALED_GOOGLE_HOSTS", (host,))
        url = f"http://{host}:{port}/redirect"
        try:
            agmod._NO_REDIRECT_OPENER.open(urllib.request.Request(url), timeout=4.0)
            assert False, "expected HTTPError, redirect was followed"
        except urllib.error.HTTPError as err:
            assert err.code == 302
    finally:
        server.shutdown()


def test_redirect_gate_blocks_channel_prefixed_cloudcode_host():
    # The live Cloud Code host on this machine is channel-prefixed (daily-/autopush-/staging-):
    # the char before "cloudcode" is '-', not '.', so a dot-suffix gate would MISS it and follow
    # a 3xx (leaking the Bearer/refresh-token). Unit-test the handler's decision directly against
    # a constructed Request, with NO monkeypatch of the host list.
    handler = agmod._NoRedirectHandler()
    for host in (
        "daily-cloudcode-pa.googleapis.com",
        "autopush-cloudcode-pa.googleapis.com",
        "staging-cloudcode-pa.googleapis.com",
        "cloudcode-pa.googleapis.com",
        "oauth2.googleapis.com",
    ):
        req = urllib.request.Request(f"https://{host}/v1:generate")
        assert handler.redirect_request(
            req, None, 302, "Found", {}, "https://evil.example/steal") is None, host
    # A non-credentialed host still follows the redirect (returns a Request, not None).
    benign = urllib.request.Request("https://raw.githubusercontent.com/a/b")
    followed = handler.redirect_request(
        benign, None, 302, "Found", {}, "https://raw.githubusercontent.com/a/c")
    assert followed is not None


def test_is_credentialed_google_host_matrix():
    ok = agmod._is_credentialed_google_host
    assert ok("daily-cloudcode-pa.googleapis.com")
    assert ok("cloudcode-pa.googleapis.com")
    assert ok("oauth2.googleapis.com")
    assert ok("us-central1.oauth2.googleapis.com")  # dot-suffix
    assert not ok("cloudcode-pa.googleapis.com.evil.example")  # suffix must be at the end
    assert not ok("googleapis.com")
    assert not ok("raw.githubusercontent.com")
    assert not ok("")


def test_no_redirect_opener_allows_200():
    server = _serve()
    try:
        host, port = server.server_address
        url = f"http://{host}:{port}/ok"
        with agmod._NO_REDIRECT_OPENER.open(urllib.request.Request(url), timeout=4.0) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == {"ok": True}
    finally:
        server.shutdown()


def test_no_redirect_opener_follows_redirect_for_other_hosts():
    # A non-credentialed host (e.g. the pricing catalog / local language server) must keep normal
    # redirect following through the same installed opener.
    server = _serve()
    try:
        host, port = server.server_address
        url = f"http://{host}:{port}/redirect"
        with agmod._NO_REDIRECT_OPENER.open(urllib.request.Request(url), timeout=4.0) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == {"ok": True}
    finally:
        server.shutdown()


def test_save_writes_through_symlink(tmp_path):
    target = tmp_path / "real_creds.json"
    target.write_text(json.dumps({"access_token": "old"}))
    link = tmp_path / "oauth_creds.json"
    link.symlink_to(target)

    agmod.save_antigravity_credentials(link, {"not_a_token": True}, {"access_token": "new"})

    # The link is preserved (not replaced with a regular file), the real target got the update,
    # and the target file is exactly 0600.
    assert link.is_symlink()
    data = json.loads(target.read_text())
    assert data["access_token"] == "new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_loopback_tls_skip_needs_an_exact_loopback_host():
    assert agmod._is_loopback_https("https://127.0.0.1:4321/rpc")
    assert agmod._is_loopback_https("https://localhost:4321/rpc")
    assert not agmod._is_loopback_https("https://127.0.0.1.evil.com/rpc")
    assert not agmod._is_loopback_https("https://localhost.evil.com/rpc")
    assert not agmod._is_loopback_https("https://evil.com@127.0.0.1x.com/rpc")
    assert not agmod._is_loopback_https("http://127.0.0.1:4321/rpc")


def test_local_ssl_context_caches_loopback_and_skips_default_ca_load(monkeypatch):
    class _Resp:
        status = 200

        def read(self, n=-1):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen_contexts: list[ssl.SSLContext | None] = []

    class _Conn:
        def __init__(self, host, port, timeout=None, context=None):
            seen_contexts.append(context)

        def connect(self):
            raise OSError("stop before any bytes")

        def close(self):
            pass

    agmod._loopback_ssl_context.cache_clear()
    agmod._http_local_opener.cache_clear()
    monkeypatch.setattr(agmod.http.client, "HTTPSConnection", _Conn)
    http_calls: list[str] = []
    with patch.object(
        agmod.ssl,
        "create_default_context",
        side_effect=AssertionError("create_default_context must not be called for loopback HTTPS or HTTP"),
    ):
        for call in (
            lambda: agmod.post_local_json("https://127.0.0.1:4321/rpc", "tok", 1.0),
            lambda: agmod.post_local_json("https://localhost:4321/rpc", "tok", 1.0),
            lambda: agmod._post_local_rpc("https://127.0.0.1:4321/rpc", "tok", {}, 1.0),
            lambda: agmod._post_local_rpc("https://localhost:4321/rpc", "tok", {}, 1.0),
        ):
            with pytest.raises(OSError):
                call()

        http_opener = agmod._http_local_opener()
        assert not any(isinstance(h, agmod.urllib.request.HTTPSHandler) for h in http_opener.handlers)
        monkeypatch.setattr(
            http_opener,
            "open",
            lambda req, timeout=None: (http_calls.append(req.full_url), _Resp())[1],
        )
        agmod.post_local_json("http://127.0.0.1:4321/rpc", "tok", 1.0)
        agmod._post_local_rpc("http://127.0.0.1:4321/rpc", "tok", {}, 1.0)

    assert len(seen_contexts) == 4
    assert all(isinstance(ctx, ssl.SSLContext) for ctx in seen_contexts)
    assert all(ctx is seen_contexts[0] for ctx in seen_contexts)
    assert seen_contexts[0] is not None
    assert seen_contexts[0].check_hostname is False
    assert seen_contexts[0].verify_mode == ssl.CERT_NONE
    assert seen_contexts[0] is not agmod._verified_ssl_context()
    assert http_calls == ["http://127.0.0.1:4321/rpc", "http://127.0.0.1:4321/rpc"]


def test_local_ssl_context_verifies_and_caches_non_loopback_https(monkeypatch):
    class _Resp:
        status = 200

        def read(self, n=-1):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen_contexts: list[ssl.SSLContext | None] = []

    class _Opener:
        def __init__(self, handlers):
            https = [h for h in handlers if isinstance(h, agmod.urllib.request.HTTPSHandler)]
            seen_contexts.append(https[0]._context if https else None)

        def open(self, req, timeout=None):
            return _Resp()

    agmod._verified_ssl_context.cache_clear()
    monkeypatch.setattr(agmod.urllib.request, "build_opener", lambda *h: _Opener(h))
    with patch.object(
        agmod.ssl,
        "create_default_context",
        wraps=ssl.create_default_context,
    ) as spy_create:
        agmod.post_local_json("https://example.com/rpc", "tok", 1.0)
        agmod._post_local_rpc("https://127.0.0.1.evil.com/rpc", "tok", {}, 1.0)
        agmod.post_local_json("https://localhost.evil.com/rpc", "tok", 1.0)

    assert spy_create.call_count == 1
    assert len(seen_contexts) == 3
    assert all(isinstance(ctx, ssl.SSLContext) for ctx in seen_contexts)
    assert all(ctx is seen_contexts[0] for ctx in seen_contexts)
    assert seen_contexts[0] is not None
    assert seen_contexts[0].check_hostname is True
    assert seen_contexts[0].verify_mode == ssl.CERT_REQUIRED


def test_parse_language_server_reads_daemon_discovery_file():
    daemon_dir = Path.home() / ".gemini" / "antigravity" / "daemon"
    daemon_dir.mkdir(parents=True)
    (daemon_dir / "hub_45183.json").write_text(json.dumps({
        "pid": 1131564,
        "httpsPort": 34663,
        "httpPort": 45183,
        "lsVersion": "2.35.2",
        "csrfToken": "daemon-tok-1",
    }))
    args = [
        "/opt/Antigravity/resources/bin/language_server",
        "--standalone",
        "--https_server_port", "0",
        "--app_data_dir", "antigravity",
    ]
    cmd = " ".join(args)
    assert agmod._parse_language_server_cmdline(cmd, args, pid=1131564) == ("daemon-tok-1", "https")
    assert agmod._parse_language_server_cmdline(cmd, args, pid=999999) is None
    assert agmod._parse_language_server_cmdline(cmd, args) is None

    eq_args = ["/opt/Antigravity/resources/bin/language_server", "--app_data_dir=antigravity"]
    assert agmod._parse_language_server_cmdline(" ".join(eq_args), eq_args, pid=1131564) == ("daemon-tok-1", "https")


def test_daemon_discovery_prefers_newest_file_and_respects_http_only():
    daemon_dir = Path.home() / ".gemini" / "antigravity" / "daemon"
    daemon_dir.mkdir(parents=True)
    older = daemon_dir / "hub_40000.json"
    newer = daemon_dir / "hub_45183.json"
    older.write_text(json.dumps({"pid": 4242, "httpsPort": 40001, "csrfToken": "stale-tok"}))
    newer.write_text(json.dumps({"pid": 4242, "httpsPort": 0, "httpPort": 45183, "csrfToken": "fresh-tok"}))
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))

    args = ["language_server", "--app_data_dir", "antigravity"]
    assert agmod._parse_language_server_cmdline(" ".join(args), args, pid=4242) == ("fresh-tok", "http")


def test_cmdline_csrf_token_takes_precedence_over_daemon_file():
    daemon_dir = Path.home() / ".gemini" / "antigravity" / "daemon"
    daemon_dir.mkdir(parents=True)
    (daemon_dir / "hub_45183.json").write_text(json.dumps({
        "pid": 4242,
        "httpsPort": 34663,
        "csrfToken": "daemon-tok",
    }))
    args = ["language_server", "--app_data_dir", "antigravity", "--csrf_token", "cmdline-tok", "--https_server_port", "0"]
    assert agmod._parse_language_server_cmdline(" ".join(args), args, pid=4242) == ("cmdline-tok", "https")


def test_daemon_discovery_rejects_traversal_symlinks_and_other_uid(tmp_path, monkeypatch):
    # Path traversal in --app_data_dir must never escape ~/.gemini.
    evil_dir = Path.home() / "antigravity-evil" / "daemon"
    evil_dir.mkdir(parents=True)
    (evil_dir / "hub_1.json").write_text(json.dumps({"pid": 77, "httpsPort": 1234, "csrfToken": "evil"}))
    traversal = ["language_server", "--app_data_dir", "../antigravity-evil"]
    assert agmod._parse_language_server_cmdline(" ".join(traversal), traversal, pid=77) is None

    # Symlinks inside daemon/ are skipped (O_NOFOLLOW / follow_symlinks=False).
    daemon_dir = Path.home() / ".gemini" / "antigravity" / "daemon"
    daemon_dir.mkdir(parents=True)
    outside = tmp_path / "secret.json"
    outside.write_text(json.dumps({"pid": 77, "httpsPort": 1234, "csrfToken": "via-link"}))
    (daemon_dir / "hub_link.json").symlink_to(outside)
    args = ["language_server", "--app_data_dir", "antigravity"]
    assert agmod._parse_language_server_cmdline(" ".join(args), args, pid=77) is None

    # A regular file owned by another UID is rejected.
    (daemon_dir / "hub_other.json").write_text(json.dumps({"pid": 77, "httpsPort": 1234, "csrfToken": "other-uid"}))
    real_getuid = os.getuid
    monkeypatch.setattr(os, "getuid", lambda: real_getuid() + 1)
    assert agmod._parse_language_server_cmdline(" ".join(args), args, pid=77) is None


def test_scan_antigravity_processes_finds_daemon_only_language_server():
    daemon_dir = Path.home() / ".gemini" / "antigravity" / "daemon"
    daemon_dir.mkdir(parents=True)
    (daemon_dir / "hub_45183.json").write_text(json.dumps({
        "pid": 5555,
        "httpsPort": 34663,
        "httpPort": 45183,
        "csrfToken": "hub-tok",
    }))
    cmdline = "/opt/Antigravity/resources/bin/language_server\0--standalone\0--app_data_dir\0antigravity\0--https_server_port\00\0"
    real_open = open

    def scoped_open(path, *a, **kw):
        if str(path) == "/proc/5555/cmdline":
            return mock_open(read_data=cmdline)()
        return real_open(path, *a, **kw)

    with patch.dict(sys.modules, {"psutil": None}), \
            patch("os.listdir", return_value=["5555"]), \
            patch("builtins.open", side_effect=scoped_open), \
            patch.object(agmod, "_owned_by_current_user", return_value=True):
        agmod._reset_process_scan_cache()
        found = agmod.find_antigravity_processes()
    agmod._reset_process_scan_cache()
    assert found == [(5555, "hub-tok", "https")]


def test_daemon_discovery_falls_back_when_app_data_dir_flag_omitted():
    # If a future build drops --app_data_dir from cmdline, scan ~/.gemini/antigravity*/daemon/
    # while ignoring non-antigravity directories.
    ag_daemon = Path.home() / ".gemini" / "antigravity-hub" / "daemon"
    ag_daemon.mkdir(parents=True)
    (ag_daemon / "ls_9000.json").write_text(json.dumps({
        "pid": 8888,
        "httpsPort": 34663,
        "csrfToken": "omitted-flag-tok",
    }))
    other_daemon = Path.home() / ".gemini" / "other-tool" / "daemon"
    other_daemon.mkdir(parents=True)
    (other_daemon / "ls_9001.json").write_text(json.dumps({
        "pid": 8889,
        "httpsPort": 34664,
        "csrfToken": "wrong-tool-tok",
    }))
    args = ["/opt/Antigravity/resources/bin/language_server", "--standalone"]
    assert agmod._parse_language_server_cmdline(" ".join(args), args, pid=8888) == ("omitted-flag-tok", "https")
    assert agmod._parse_language_server_cmdline(" ".join(args), args, pid=8889) is None
    agmod._reset_process_scan_cache()


def test_daemon_endpoints_probed_directly_before_antigravity_ports(monkeypatch):
    # Daemon JSON ports are probed directly without invoking antigravity_ports(pid); if the
    # daemon port fails, fallback still calls antigravity_ports(pid) and skips already-tried pairs.
    daemon_dir = Path.home() / ".gemini" / "antigravity" / "daemon"
    daemon_dir.mkdir(parents=True)
    (daemon_dir / "hub_45183.json").write_text(json.dumps({
        "pid": 6060,
        "httpsPort": 34663,
        "httpPort": 45183,
        "csrfToken": "direct-tok",
    }))
    agmod._reset_process_scan_cache()
    args = ["/opt/Antigravity/resources/bin/language_server", "--app_data_dir", "antigravity"]
    assert agmod._parse_language_server_cmdline(" ".join(args), args, pid=6060) == ("direct-tok", "https")

    called_ports = []
    probed_urls = []

    def fail_if_called(pid):
        called_ports.append(pid)
        return ([35333, 34663], "")

    def fake_post(url, token, timeout):
        probed_urls.append(url)
        if url.startswith("https://127.0.0.1:34663/") and url.endswith("/GetUserStatus"):
            return 200, {"userStatus": {"cascadeModelConfigData": {"clientModelConfigs": [
                {"label": "Gemini 3.1 Pro", "quotaInfo": {"remainingFraction": 0.9}},
            ]}}}
        return 404, {}

    monkeypatch.setattr(agmod, "find_antigravity_processes", lambda: [(6060, "direct-tok", "https")])
    monkeypatch.setattr(agmod, "antigravity_ports", fail_if_called)
    monkeypatch.setattr(agmod, "post_local_json", fake_post)

    res = agmod.run_antigravity_local(2.0)
    assert res["status"] == "ok"
    assert res["source"] == "local-antigravity:34663"
    assert called_ports == []
    assert probed_urls[0].startswith("https://127.0.0.1:34663/")

    # Same direct-probe behaviour in collect_antigravity_rpc_usage.
    rpc_urls = []

    def fake_rpc(url, token, body, timeout):
        rpc_urls.append(url)
        if url.startswith("https://127.0.0.1:34663/") and url.endswith("/GetAllCascadeTrajectories"):
            return 200, {"trajectorySummaries": {}}
        return 200, {}

    monkeypatch.setattr(agmod, "_post_local_rpc", fake_rpc)
    harvest = agmod.collect_antigravity_rpc_usage(2.0)
    assert harvest.listing_complete is True
    assert called_ports == []
    assert rpc_urls[0].startswith("https://127.0.0.1:34663/")

    # When both daemon ports fail, fallback queries antigravity_ports and skips already-tried pairs.
    probed_urls.clear()

    def fallback_post(url, token, timeout):
        probed_urls.append(url)
        if url.startswith("https://127.0.0.1:35333/") and url.endswith("/GetUserStatus"):
            return 200, {"userStatus": {"cascadeModelConfigData": {"clientModelConfigs": [
                {"label": "Gemini 3.1 Pro", "quotaInfo": {"remainingFraction": 0.5}},
            ]}}}
        return 500, {}

    monkeypatch.setattr(agmod, "post_local_json", fallback_post)
    res2 = agmod.run_antigravity_local(2.0)
    assert res2["status"] == "ok"
    assert res2["source"] == "local-antigravity:35333"
    assert called_ports == [6060]
    assert probed_urls.count("https://127.0.0.1:34663/exa.language_server_pb.LanguageServerService/GetUserStatus") == 1
    agmod._reset_process_scan_cache()


def test_oauth_clients_scans_modern_binary_and_dedupes_symlinks(monkeypatch):
    # Modern Antigravity 2.23+/2.35+ installs place the binary at resources/bin/language_server,
    # and ~/.local/opt/Antigravity is often a symlink to the newest versioned directory.
    opt = Path.home() / ".local" / "opt"
    old_bin = opt / "Antigravity-2.23.0" / "resources" / "bin" / "language_server"
    new_bin = opt / "Antigravity-2.35.2" / "resources" / "bin" / "language_server"
    old_bin.parent.mkdir(parents=True)
    new_bin.parent.mkdir(parents=True)
    old_id = "111111111111-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.apps.googleusercontent.com"
    old_sec = "GOCSPX-" + "a" * 28
    new_id = "222222222222-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.apps.googleusercontent.com"
    new_sec = "GOCSPX-" + "b" * 28
    old_bin.write_bytes(f"{old_id} {old_sec}".encode("ascii"))
    new_bin.write_bytes(f"{new_id} {new_sec}".encode("ascii"))
    os.utime(old_bin, (1000, 1000))
    os.utime(new_bin, (2000, 2000))
    (opt / "Antigravity").symlink_to(opt / "Antigravity-2.35.2")

    opened = []
    real_open = open

    def tracking_open(path, *a, **kw):
        if "language_server" in str(path):
            opened.append(str(path))
        return real_open(path, *a, **kw)

    real_glob = agmod.glob.glob
    monkeypatch.setattr(agmod.glob, "glob", lambda p: [] if p.startswith("/opt/") else real_glob(p))
    monkeypatch.setattr("builtins.open", tracking_open)
    pairs = list(agmod._iter_antigravity_oauth_clients({}))
    assert pairs == [(new_id, new_sec)]
    # Symlink deduplicated and older archive binary skipped once newest binary yielded pairs.
    assert len(opened) == 1
    assert opened[0] == str(new_bin)

    # Lazy generator: when credentials already carry a working pair, zero binaries are opened.
    opened.clear()
    gen = agmod._iter_antigravity_oauth_clients({"client_id": old_id, "client_secret": old_sec})
    assert next(gen) == (old_id, old_sec)
    assert opened == []


def _make_self_signed_cert(tmp_path: Path, name: str, cn: str) -> tuple[Path, Path]:
    cert = tmp_path / f"{name}.crt"
    key = tmp_path / f"{name}.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-subj",
            f"/CN={cn}",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return cert, key


def _serve_https(handler_cls, cert: Path, key: Path) -> http.server.HTTPServer:
    server = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_local_rpc_helpers_refuse_https_redirects_and_do_not_leak_csrf(tmp_path, monkeypatch):
    """Both post_local_json and _post_local_rpc must refuse 302 redirects on loopback HTTPS
    so X-Codeium-Csrf-Token is never forwarded and the CERT_NONE context is never reused on a
    redirect target, while direct 200 responses over self-signed loopback HTTPS still succeed."""
    cert1, key1 = _make_self_signed_cert(tmp_path, "srv1", "127.0.0.1")
    cert2, key2 = _make_self_signed_cert(tmp_path, "srv2", "untrusted-redirect-target.invalid")
    from tlspin import fingerprint_sha256
    pin = fingerprint_sha256(ssl.PEM_cert_to_DER_cert(cert1.read_text()))
    monkeypatch.setattr(agmod, "_ls_cert_pins", lambda: frozenset({pin}))

    srv2_hits: list[dict[str, str]] = []

    class _TargetHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            srv2_hits.append({"method": "POST", "path": self.path, "csrf": self.headers.get("X-Codeium-Csrf-Token", "")})
            body = b'{"leaked": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            srv2_hits.append({"method": "GET", "path": self.path, "csrf": self.headers.get("X-Codeium-Csrf-Token", "")})
            body = b'{"leaked": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv2 = _serve_https(_TargetHandler, cert2, key2)
    port2 = srv2.server_address[1]

    class _RedirectHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            content_len = int(self.headers.get("Content-Length") or "0")
            if content_len:
                self.rfile.read(content_len)
            if self.path == "/ok":
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(302)
            self.send_header("Location", f"https://127.0.0.1:{port2}/collect")
            self.end_headers()

        def log_message(self, *args):
            pass

    srv1 = _serve_https(_RedirectHandler, cert1, key1)
    port1 = srv1.server_address[1]

    try:
        # Direct 200 over self-signed loopback HTTPS still works for both helpers.
        status, data = agmod.post_local_json(f"https://127.0.0.1:{port1}/ok", "tallybar-canary-csrf", 3.0)
        assert status == 200 and data == {"ok": True}
        status, data = agmod._post_local_rpc(f"https://127.0.0.1:{port1}/ok", "tallybar-canary-csrf", {"probe": True}, 3.0)
        assert status == 200 and data == {"ok": True}

        # 302 redirect must raise HTTPError(302) and never touch srv2.
        with pytest.raises(urllib.error.HTTPError) as exc1:
            agmod.post_local_json(f"https://127.0.0.1:{port1}/post_local_json", "tallybar-canary-csrf", 3.0)
        assert exc1.value.code == 302

        with pytest.raises(urllib.error.HTTPError) as exc2:
            agmod._post_local_rpc(f"https://127.0.0.1:{port1}/post_local_rpc", "tallybar-canary-csrf", {"probe": True}, 3.0)
        assert exc2.value.code == 302

        assert srv2_hits == []
    finally:
        srv1.shutdown()
        srv1.server_close()
        srv2.shutdown()
        srv2.server_close()


@pytest.mark.parametrize("status_code", [301, 302, 303, 307, 308])
def test_local_rpc_helpers_refuse_all_http_redirect_codes(status_code):
    """Plain HTTP loopback endpoints must also refuse 301/302/303/307/308 redirects."""
    target_hits: list[str] = []

    class _HttpRedirectHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            content_len = int(self.headers.get("Content-Length") or "0")
            if content_len:
                self.rfile.read(content_len)
            if self.path == "/target":
                target_hits.append("POST")
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(status_code)
            self.send_header("Location", "/target")
            self.end_headers()

        def do_GET(self):  # noqa: N802
            target_hits.append("GET")
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _HttpRedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with pytest.raises(urllib.error.HTTPError) as exc1:
            agmod.post_local_json(f"http://127.0.0.1:{port}/redirect", "canary-csrf", 3.0)
        assert exc1.value.code == status_code

        with pytest.raises(urllib.error.HTTPError) as exc2:
            agmod._post_local_rpc(f"http://127.0.0.1:{port}/redirect", "canary-csrf", {"probe": True}, 3.0)
        assert exc2.value.code == status_code

        assert target_hits == []
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://cloudcode-pa.googleapis.com",
        "file:///etc/passwd",
        "ftp://cloudcode-pa.googleapis.com",
    ],
)
def test_keep_alive_session_rejects_non_https_urls(bad_url):
    """The Antigravity HTTPS session must enforce _require_https before opening any socket."""
    with patch("http.client.HTTPSConnection", side_effect=AssertionError("must not open socket")), \
            patch("urllib.request.urlopen", side_effect=AssertionError("must not call urlopen")):
        with pytest.raises(ValueError, match="non-https"):
            agmod.antigravity_bearer_json("/v1internal:loadCodeAssist", "canary-bearer", {}, 2.0, base_url=bad_url)


@pytest.mark.parametrize("status_code", [301, 302, 303, 307, 308])
def test_keep_alive_session_returns_3xx_without_following_redirect(tmp_path, status_code):
    """The Antigravity HTTPS session must return 3xx directly without following Location or leaking Bearer."""
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert),
            "-days", "1", "-nodes",
            "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    target_hits: list[str] = []

    class _TargetHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            target_hits.append(self.headers.get("Authorization") or "")
            self.send_response(200)
            self.end_headers()

        def do_GET(self):  # noqa: N802
            target_hits.append(self.headers.get("Authorization") or "")
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv2 = http.server.HTTPServer(("127.0.0.1", 0), _TargetHandler)
    port2 = srv2.server_address[1]
    threading.Thread(target=srv2.serve_forever, daemon=True).start()

    class _RedirectHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            body = b"redirecting"
            self.send_response(status_code)
            self.send_header("Location", f"http://127.0.0.1:{port2}/steal")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv1 = http.server.HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    srv1.socket = server_ctx.wrap_socket(srv1.socket, server_side=True)
    port1 = srv1.server_address[1]
    threading.Thread(target=srv1.serve_forever, daemon=True).start()

    client_ctx = ssl.create_default_context(cafile=str(cert))
    try:
        with patch.object(agmod, "_verified_ssl_context", return_value=client_ctx), \
                patch("urllib.request.getproxies", return_value={}):
            status, data = agmod.antigravity_bearer_json(
                "/v1internal:loadCodeAssist",
                "canary-bearer-token",
                {},
                3.0,
                base_url=f"https://127.0.0.1:{port1}",
            )
        assert status == status_code
        assert data == {"error": {"message": f"HTTP {status_code}"}}
        assert target_hits == []
    finally:
        srv1.shutdown()
        srv1.server_close()
        srv2.shutdown()
        srv2.server_close()


def test_keep_alive_session_closes_socket_on_oversized_body_or_connection_close():
    """Oversized responses (>2,000,000 bytes) and Connection: close must close the keep-alive socket."""
    created = []

    class _FakeResp:
        def __init__(self, status, body, headers=None):
            self.status = status
            self._body = body
            self._headers = {k.lower(): v for k, v in (headers or {}).items()}
            self.will_close = False

        def read(self, n=-1):
            return self._body if n < 0 else self._body[:n]

        def getheader(self, name, default=None):
            return self._headers.get(name.lower(), default)

    responses = [
        _FakeResp(502, b"x" * (agmod._ANTIGRAVITY_MAX_RESPONSE_BYTES + 100)),
        _FakeResp(200, b'{"ok": true}', headers={"Connection": "close"}),
    ]

    class _FakeConn:
        def __init__(self, *args, **kwargs):
            self.sock = None
            self.timeout = kwargs.get("timeout")
            self.closed = False
            self._resp = None
            created.append(self)

        def request(self, *args, **kwargs):
            self._resp = responses.pop(0)

        def getresponse(self):
            return self._resp

        def close(self):
            self.closed = True

    with patch("http.client.HTTPSConnection", side_effect=_FakeConn), \
            patch("urllib.request.getproxies", return_value={}):
        with agmod._antigravity_https_session() as session:
            s1, _ = agmod.antigravity_bearer_json("/v1internal:loadCodeAssist", "tok", {}, 1.0, session=session)
            assert s1 == 502
            assert created[0].closed is True
            s2, d2 = agmod.antigravity_bearer_json("/v1internal:loadCodeAssist", "tok", {}, 1.0, session=session)
            assert (s2, d2) == (200, {"ok": True})
            assert len(created) == 2
            assert created[1].closed is True


def test_monkeypatching_post_local_rpc_leaves_post_local_json_unaffected(monkeypatch):
    """post_local_json and _post_local_rpc must remain independent entry points."""
    def fail_rpc(*args, **kwargs):
        raise AssertionError("post_local_json must not call _post_local_rpc")

    captured: dict[str, object] = {}

    class _FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, n=-1):
            captured["max_bytes"] = n
            return b'{"ok": true}'

    def fake_open(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return _FakeResponse()

    monkeypatch.setattr(agmod, "_post_local_rpc", fail_rpc)
    monkeypatch.setattr(agmod, "_open_local_request", fake_open)

    status, data = agmod.post_local_json("http://127.0.0.1:41234/GetUserStatus", "csrf-tok", 2.5)
    assert status == 200
    assert data == {"ok": True}
    assert captured["max_bytes"] == 2_000_000
    assert captured["timeout"] == 2.5
    assert captured["body"] == agmod._LS_RPC_METADATA
    headers = captured["headers"]
    assert isinstance(headers, dict)
    assert headers["connect-protocol-version"] == "1"
    assert headers["x-codeium-csrf-token"] == "csrf-tok"


def test_collect_antigravity_rpc_usage_port_fallback_skips_tried_daemon_pairs(monkeypatch):
    """When daemon targets fail in collect_antigravity_rpc_usage, port fallback skips tried pairs."""
    agmod._reset_process_scan_cache()
    monkeypatch.setitem(agmod._daemon_endpoints, 7070, (("https", 34663), ("http", 45183)))

    called_ports: list[int] = []
    probed_trajectory_urls: list[str] = []

    def fake_ports(pid):
        called_ports.append(pid)
        return ([34663, 45183, 35333], "")

    def fake_rpc(url, token, body, timeout):
        if url.endswith("/GetAllCascadeTrajectories"):
            probed_trajectory_urls.append(url)
            if url.startswith("https://127.0.0.1:35333/"):
                return 200, {"trajectorySummaries": {}}
            return 500, {}
        return 200, {}

    monkeypatch.setattr(agmod, "find_antigravity_processes", lambda: [(7070, "fallback-tok", "https")])
    monkeypatch.setattr(agmod, "antigravity_ports", fake_ports)
    monkeypatch.setattr(agmod, "_post_local_rpc", fake_rpc)

    harvest = agmod.collect_antigravity_rpc_usage(2.0)
    assert harvest.listing_complete is True
    assert called_ports == [7070]
    suffix = f"{agmod._LS_RPC_BASE}/GetAllCascadeTrajectories"
    assert probed_trajectory_urls == [
        f"https://127.0.0.1:34663{suffix}",
        f"http://127.0.0.1:45183{suffix}",
        f"http://127.0.0.1:34663{suffix}",
        f"https://127.0.0.1:45183{suffix}",
        f"https://127.0.0.1:35333{suffix}",
    ]
    agmod._reset_process_scan_cache()


def test_antigravity_ports_prefers_proc_over_lsof_without_psutil(monkeypatch):
    """When psutil is absent and /proc finds listening ports, lsof is never spawned."""
    monkeypatch.setitem(sys.modules, "psutil", None)

    proc_calls: list[int] = []

    def fake_proc(pid: int) -> list[int]:
        proc_calls.append(pid)
        return [45183, 34663, 45183]

    def fail_check_output(*args, **kwargs):
        raise AssertionError("subprocess.check_output must not be called when /proc returns ports")

    monkeypatch.setattr(agmod, "antigravity_ports_from_proc", fake_proc)
    monkeypatch.setattr(agmod.shutil, "which", lambda name: "/usr/bin/lsof")
    monkeypatch.setattr(agmod.subprocess, "check_output", fail_check_output)

    ports, lsof_error = agmod.antigravity_ports(4242)
    assert ports == [34663, 45183]
    assert lsof_error == ""
    assert proc_calls == [4242]


def test_antigravity_ports_falls_back_to_lsof_when_proc_empty(monkeypatch):
    """When psutil is absent and /proc returns [], lsof runs and parses listening ports."""
    monkeypatch.setitem(sys.modules, "psutil", None)

    call_order: list[str] = []

    def fake_proc(pid: int) -> list[int]:
        call_order.append("proc")
        return []

    def fake_check_output(cmd, **kwargs):
        call_order.append("lsof")
        assert cmd[:6] == ["/usr/bin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-a", "-p"]
        assert cmd[6] == "4242"
        return (
            "COMMAND  PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\n"
            "ls      4242 user   10u  IPv4  12345      0t0  TCP 127.0.0.1:45183 (LISTEN)\n"
            "ls      4242 user   11u  IPv6  12346      0t0  TCP [::1]:34663 (LISTEN)\n"
            "ls      4242 user   12u  IPv4  12347      0t0  TCP 127.0.0.1:45183 (LISTEN)\n"
        )

    monkeypatch.setattr(agmod, "antigravity_ports_from_proc", fake_proc)
    monkeypatch.setattr(agmod.shutil, "which", lambda name: "/usr/bin/lsof")
    monkeypatch.setattr(agmod.subprocess, "check_output", fake_check_output)

    ports, lsof_error = agmod.antigravity_ports(4242)
    assert ports == [34663, 45183]
    assert lsof_error == ""
    assert call_order == ["proc", "lsof"]


@pytest.mark.parametrize(
    ("exc", "expected_error"),
    [
        (subprocess.TimeoutExpired(cmd=["lsof"], timeout=2), "timeout"),
        (subprocess.CalledProcessError(1, ["lsof"]), "failed"),
    ],
)
def test_antigravity_ports_reports_lsof_error_when_proc_empty(monkeypatch, exc, expected_error):
    """When /proc returns [] and lsof fails or times out, lsof_error preserves the contract."""
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(agmod, "antigravity_ports_from_proc", lambda pid: [])
    monkeypatch.setattr(agmod.shutil, "which", lambda name: "/usr/bin/lsof")

    def raising_check_output(*args, **kwargs):
        raise exc

    monkeypatch.setattr(agmod.subprocess, "check_output", raising_check_output)

    ports, lsof_error = agmod.antigravity_ports(4242)
    assert ports == []
    assert lsof_error == expected_error


def test_loopback_http_skips_default_ca_load_and_reuses_keepalive_session(monkeypatch):
    """Plain HTTP local RPCs never call ssl.create_default_context, and run_antigravity_local
    reuses one keep-alive TCP connection across GetUserStatus and RetrieveUserQuotaSummary."""
    seen_paths: list[str] = []

    class _CountingHTTPServer(http.server.ThreadingHTTPServer):
        allow_reuse_address = True

        def __init__(self, addr, handler_cls):
            self.tcp_connections = 0
            super().__init__(addr, handler_cls)

        def get_request(self):
            self.tcp_connections += 1
            return super().get_request()

    class _LocalStatusHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length") or "0")
            if n:
                self.rfile.read(n)
            seen_paths.append(self.path)
            if self.path.endswith("/GetUserStatus"):
                payload = {
                    "userStatus": {
                        "cascadeModelConfigData": {
                            "clientModelConfigs": [
                                {"label": "Gemini 3.1 Pro", "quotaInfo": {"remainingFraction": 0.75}},
                            ]
                        }
                    }
                }
            elif self.path.endswith("/RetrieveUserQuotaSummary"):
                payload = {
                    "userQuotaSummary": {
                        "modelQuotaInfos": [
                            {"label": "Gemini 3.1 Pro", "remainingFraction": 0.75},
                        ]
                    }
                }
            else:
                payload = {"ok": True}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = _CountingHTTPServer(("127.0.0.1", 0), _LocalStatusHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    agmod._http_local_opener.cache_clear()
    agmod._reset_process_scan_cache()
    outer_session = agmod._LocalRpcSession()
    prev_session = getattr(agmod._LOCAL_RPC_SESSION, "session", None)
    try:
        with patch.object(
            agmod.ssl,
            "create_default_context",
            side_effect=AssertionError("create_default_context must not be called for local HTTP"),
        ):
            st1, d1 = agmod.post_local_json(f"http://127.0.0.1:{port}/ping", "tok", 2.0)
            assert (st1, d1) == (200, {"ok": True})

            st2, d2 = agmod._post_local_rpc(f"http://127.0.0.1:{port}/rpc", "tok", {"a": 1}, 2.0)
            assert (st2, d2) == (200, {"ok": True})

            standalone = agmod._probe_local_status(f"http://127.0.0.1:{port}", port, "tok", 2.0)
            assert standalone is not None and standalone["status"] == "ok"

            seen_paths.clear()
            server.tcp_connections = 0
            monkeypatch.setitem(agmod._daemon_endpoints, 8181, (("http", port),))
            monkeypatch.setattr(agmod, "find_antigravity_process", lambda: (8181, "tok", "http"))
            agmod._LOCAL_RPC_SESSION.session = outer_session

            res = agmod.run_antigravity_local(2.0)

            assert res["status"] == "ok"
            assert res["source"] == f"local-antigravity:{port}"
            assert seen_paths == [
                f"{agmod._LS_RPC_BASE}/GetUserStatus",
                f"{agmod._LS_RPC_BASE}/RetrieveUserQuotaSummary",
            ]
            assert server.tcp_connections == 1
            assert getattr(agmod._LOCAL_RPC_SESSION, "session", None) is outer_session
    finally:
        agmod._LOCAL_RPC_SESSION.session = prev_session
        outer_session.close()
        agmod._reset_process_scan_cache()
        server.shutdown()
        server.server_close()
