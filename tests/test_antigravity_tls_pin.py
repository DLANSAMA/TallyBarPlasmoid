"""The loopback HTTPS path pins the language server's bundled cert and sends nothing otherwise."""
import hashlib
import http.server
import json
import shutil
import ssl
import subprocess
import threading
import urllib.error

import pytest

import providers.antigravity as ag
from tlspin import CertPinError, pem_cert_fingerprints_in_file, verify_cert_fingerprint


class _Quiet(http.server.HTTPServer):
    def handle_error(self, request, client_address):
        pass


class _QuietKeepAlive(http.server.ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, addr, handler_cls):
        self.tcp_connections = 0
        super().__init__(addr, handler_cls)

    def get_request(self):
        self.tcp_connections += 1
        return super().get_request()

    def handle_error(self, request, client_address):
        pass


def _make_cert(tmp_path, name):
    if not shutil.which("openssl"):
        pytest.skip("openssl missing")
    key, crt = tmp_path / f"{name}.key", tmp_path / f"{name}.crt"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
         "-out", str(crt), "-days", "2", "-subj", "/CN=localhost"],
        check=True, capture_output=True,
    )
    pem = crt.read_text()
    fp = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    return str(crt), str(key), fp, pem


@pytest.fixture
def certs(tmp_path):
    return _make_cert(tmp_path, "a"), _make_cert(tmp_path, "b")


@pytest.fixture
def serve():
    servers = []

    def start(cert, key):
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                seen.append(self.headers.get("X-Codeium-Csrf-Token"))
                out = json.dumps({"ok": True}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass

        srv = _Quiet(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"https://127.0.0.1:{srv.server_address[1]}/x", seen

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def _call(kind, url):
    if kind == "json":
        return ag.post_local_json(url, "tok-secret", 3.0)
    return ag._post_local_rpc(url, "tok-secret", {"a": 1}, 3.0)


@pytest.mark.parametrize("kind", ["json", "rpc"])
def test_pinned_cert_is_accepted(kind, certs, serve, monkeypatch):
    (ca, ka, fa, _), _b = certs
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset({fa}))
    url, seen = serve(ca, ka)
    assert _call(kind, url) == (200, {"ok": True})
    assert seen == ["tok-secret"]


@pytest.mark.parametrize("kind", ["json", "rpc"])
def test_mismatched_cert_receives_no_request(kind, certs, serve, monkeypatch):
    (_ca, _ka, fa, _), (cb, kb, _fb, _) = certs
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset({fa}))
    url, seen = serve(cb, kb)
    with pytest.raises(ssl.SSLError):
        _call(kind, url)
    assert seen == []


@pytest.mark.parametrize("kind", ["json", "rpc"])
def test_no_pins_means_nothing_is_sent(kind, certs, serve, monkeypatch):
    (ca, ka, _fa, _), _b = certs
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset())
    url, seen = serve(ca, ka)
    with pytest.raises(ssl.SSLError):
        _call(kind, url)
    assert seen == []


def test_local_rpc_session_pinned_cert_accepted_and_reuses_keepalive(certs, monkeypatch):
    (ca, ka, fa, _), _b = certs
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset({fa}))
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            seen.append(self.headers.get("X-Codeium-Csrf-Token"))
            out = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = _QuietKeepAlive(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(ca, ka)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    session = ag._LocalRpcSession()
    url = f"https://127.0.0.1:{srv.server_address[1]}/x"
    try:
        assert session.post(url, "tok-secret", {"n": 1}, 3.0) == (200, {"ok": True})
        assert session.post(url, "tok-secret", {"n": 2}, 3.0) == (200, {"ok": True})
        assert seen == ["tok-secret", "tok-secret"]
        assert srv.tcp_connections == 1
    finally:
        session.close()
        srv.shutdown()
        srv.server_close()


def test_local_rpc_session_mismatched_and_empty_pins_send_nothing(certs, serve, monkeypatch):
    (ca, ka, fa, _), (cb, kb, _fb, _) = certs
    url_b, seen_b = serve(cb, kb)
    url_a, seen_a = serve(ca, ka)
    session = ag._LocalRpcSession()
    try:
        monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset({fa}))
        with pytest.raises(ssl.SSLError):
            session.post(url_b, "tok-secret", {"a": 1}, 3.0)
        assert seen_b == []

        monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset())
        with pytest.raises(ssl.SSLError):
            session.post(url_a, "tok-secret", {"a": 1}, 3.0)
        assert seen_a == []
    finally:
        session.close()


def test_local_rpc_session_https_stale_keepalive_repins_on_reconnect(certs, monkeypatch):
    (ca, ka, fa, _), (_cb, _kb, fb, _) = certs
    active_pins = [frozenset({fa})]
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: active_pins[0])
    seen = []
    calls = 0

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            nonlocal calls
            calls += 1
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if calls in (2, 4):
                # Drop the reused keep-alive connection before responding to force a reconnect.
                self.close_connection = True
                return
            seen.append(self.headers.get("X-Codeium-Csrf-Token"))
            out = json.dumps({"ok": True, "call": calls}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = _QuietKeepAlive(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(ca, ka)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    session = ag._LocalRpcSession()
    url = f"https://127.0.0.1:{srv.server_address[1]}/x"
    try:
        assert session.post(url, "tok-secret", {"n": 1}, 3.0) == (200, {"ok": True, "call": 1})
        assert session._conn is not None and session._conn.auto_open == 0
        # Call 2 drops keep-alive -> reconnects, re-verifies pin, succeeds on call 3.
        assert session.post(url, "tok-secret", {"n": 2}, 3.0) == (200, {"ok": True, "call": 3})
        assert srv.tcp_connections == 2
        assert seen == ["tok-secret", "tok-secret"]

        # Swap expected pin to cert B: call 4 drops keep-alive, reconnect must fail pin check
        # before sending any bytes.
        active_pins[0] = frozenset({fb})
        with pytest.raises(ssl.SSLError):
            session.post(url, "tok-secret", {"n": 3}, 3.0)
        assert seen == ["tok-secret", "tok-secret"]
    finally:
        session.close()
        srv.shutdown()
        srv.server_close()


def test_pin_failure_does_not_downgrade_to_plain_http(certs, serve, monkeypatch):
    (_ca, _ka, fa, _), (cb, kb, _fb, _) = certs
    url_b, seen_b = serve(cb, kb)
    port = int(url_b.rsplit(":", 1)[1].split("/", 1)[0])
    attempted_urls = []
    real_post_json = ag.post_local_json
    real_post_rpc = ag._post_local_rpc

    def spy_post_json(url, token, timeout):
        attempted_urls.append(url)
        return real_post_json(url, token, timeout)

    def spy_post_rpc(url, token, body, timeout):
        attempted_urls.append(url)
        return real_post_rpc(url, token, body, timeout)

    ag._reset_process_scan_cache()
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset({fa}))
    monkeypatch.setattr(ag, "find_antigravity_process", lambda: (4242, "tok-secret", "https"))
    monkeypatch.setattr(ag, "find_antigravity_processes", lambda: [(4242, "tok-secret", "https")])
    monkeypatch.setattr(ag, "antigravity_ports", lambda pid: ([port], ""))
    monkeypatch.setattr(ag, "post_local_json", spy_post_json)
    monkeypatch.setattr(ag, "_post_local_rpc", spy_post_rpc)
    try:
        res = ag.run_antigravity_local(2.0)
        assert res["status"] == "api-error"
        assert all(u.startswith("https://") for u in attempted_urls), attempted_urls
        assert seen_b == []

        attempted_urls.clear()
        harvest = ag.collect_antigravity_rpc_usage(2.0)
        assert harvest.usage == {}
        assert all(u.startswith("https://") for u in attempted_urls), attempted_urls
        assert seen_b == []
    finally:
        ag._reset_process_scan_cache()


def test_http_error_status_raises_httperror(certs, monkeypatch):
    (ca, ka, fa, _), _b = certs
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: frozenset({fa}))

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(403)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"no")

        def log_message(self, *a):
            pass

    srv = _Quiet(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(ca, ka)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            ag.post_local_json(f"https://127.0.0.1:{srv.server_address[1]}/x", "t", 3.0)
        assert exc.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_plain_http_loopback_is_unaffected(monkeypatch):
    monkeypatch.setattr(ag, "_ls_cert_pins", lambda: pytest.fail("pins must not be consulted"))
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.headers.get("X-Codeium-Csrf-Token"))
            out = b'{"p": 1}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = _Quiet(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert ag.post_local_json(f"http://127.0.0.1:{srv.server_address[1]}/x", "t", 3.0) == (200, {"p": 1})
        assert seen == ["t"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_pem_scan_finds_embedded_cert_and_skips_corrupt(certs, tmp_path):
    (_c, _k, fa, pem), _b = certs
    corrupt = "-----BEGIN CERTIFICATE-----\nAAAA!!!notbase64\n-----END CERTIFICATE-----\n"
    blob = tmp_path / "bin"
    blob.write_bytes(b"\x00\xff junk" * 50 + corrupt.encode() + b"\x01\x02" + pem.encode() + b"tail\x00")
    assert pem_cert_fingerprints_in_file(blob) == frozenset({fa})
    assert pem_cert_fingerprints_in_file(tmp_path / "missing") == frozenset()
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    assert pem_cert_fingerprints_in_file(empty) == frozenset()


def test_verify_cert_fingerprint_fails_closed():
    der = b"cert"
    fp = hashlib.sha256(der).hexdigest()
    assert verify_cert_fingerprint(der, [fp]) == fp
    for peer, allowed in ((der, []), (None, [fp]), (b"", [fp]), (der, ["0" * 64]), (der, [5, "é"])):
        with pytest.raises(ssl.SSLError):
            verify_cert_fingerprint(peer, allowed)


def test_ls_cert_pins_scans_proc_exe_memoizes_and_resets(certs, tmp_path, monkeypatch):
    (_ca, _ka, fa, pem_a), (_cb, _kb, fb, pem_b) = certs
    bin_a = tmp_path / "language_server_a"
    bin_b = tmp_path / "language_server_b"
    bin_a.write_bytes(b"\x00\xffpad" * 20 + pem_a.encode() + b"\x00tail")
    bin_b.write_bytes(b"\xfe\x01pad" * 20 + pem_b.encode() + b"\x00tail")

    active_bin = [bin_a]
    proc_calls = 0
    exe_calls = 0

    def fake_procs():
        nonlocal proc_calls
        proc_calls += 1
        return [(9001, "tok-a", "https")]

    def fake_exe(pid):
        nonlocal exe_calls
        exe_calls += 1
        assert pid == 9001
        return active_bin[0]

    ag._reset_process_scan_cache()
    monkeypatch.setattr(ag, "find_antigravity_processes", fake_procs)
    monkeypatch.setattr(ag, "_proc_exe_path", fake_exe)
    try:
        assert ag._ls_cert_pins() == frozenset({fa})
        assert ag._ls_cert_pins() == frozenset({fa})
        assert proc_calls == 1
        assert exe_calls == 1
        assert ag._ls_cert_pins_cache == frozenset({fa})

        ag._reset_process_scan_cache()
        assert ag._ls_cert_pins_cache is None

        active_bin[0] = bin_b
        assert ag._ls_cert_pins() == frozenset({fb})
        assert proc_calls == 2
        assert exe_calls == 2
    finally:
        ag._reset_process_scan_cache()


def test_daemon_endpoints_pin_failure_suppresses_http_port(monkeypatch):
    https_port = 34663
    http_port = 45183
    https_calls = []
    http_calls = []

    def fail_pin(host, port, timeout):
        https_calls.append(port)
        raise CertPinError("pin mismatch")

    def forbid_http_conn(host, port=None, *args, **kwargs):
        http_calls.append(("conn", host, port))
        raise AssertionError(f"plain HTTP connection attempted on {host}:{port}")

    def forbid_http_opener():
        http_calls.append(("opener",))
        raise AssertionError("plain HTTP opener called after pin failure")

    ag._reset_process_scan_cache()
    monkeypatch.setitem(ag._daemon_endpoints, 4242, [("https", https_port), ("http", http_port)])
    monkeypatch.setattr(ag, "find_antigravity_process", lambda: (4242, "tok-secret", "https"))
    monkeypatch.setattr(ag, "find_antigravity_processes", lambda: [(4242, "tok-secret", "https")])
    monkeypatch.setattr(ag, "antigravity_ports", lambda pid: ([https_port, http_port], ""))
    monkeypatch.setattr(ag, "_connect_pinned_loopback_https", fail_pin)
    monkeypatch.setattr(ag.http.client, "HTTPConnection", forbid_http_conn)
    monkeypatch.setattr(ag, "_http_local_opener", forbid_http_opener)
    try:
        res = ag.run_antigravity_local(2.0)
        assert res["status"] == "api-error"
        assert https_calls == [https_port, http_port]
        assert http_calls == []

        https_calls.clear()
        harvest = ag.collect_antigravity_rpc_usage(2.0)
        assert harvest.usage == {}
        assert https_calls == [https_port, http_port]
        assert http_calls == []
    finally:
        ag._reset_process_scan_cache()
