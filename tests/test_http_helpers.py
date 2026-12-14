"""http_helpers credential redaction. scrub_credentials runs on the error strings that
land in provider 'message' fields and are persisted to ~/.tallybar/last_snapshot.json, so
a regex regression that stopped matching would write a raw token to disk."""

import sys
from pathlib import Path

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

from http_helpers import scrub_credentials  # noqa: E402


def test_scrub_redacts_bearer_token():
    assert scrub_credentials("Authorization: Bearer abc123_DEF-xyz.7 failed") == \
        "Authorization: Bearer [REDACTED] failed"


def test_scrub_redacts_github_tokens_and_token_auth_header():
    for prefix in ("gho_", "ghu_", "ghp_", "github_pat_"):
        tok = f"{prefix}SecretTokenValue123456"
        out = scrub_credentials(f"failed with {tok} on api.github.com")
        assert tok not in out
        assert f"{prefix}[REDACTED]" in out
    header = scrub_credentials("Authorization: token raw_secret_value_99 failed")
    assert "raw_secret_value_99" not in header
    assert header == "Authorization: token [REDACTED] failed"


def test_scrub_redacts_sk_api_key():
    assert scrub_credentials("openai key sk-ABCdef_012-9 rejected") == \
        "openai key sk-[REDACTED] rejected"


def test_scrub_passes_through_benign_text():
    assert scrub_credentials("connection refused on 127.0.0.1") == \
        "connection refused on 127.0.0.1"


def test_scrub_benign_http_status_unchanged():
    # A plain error string with no credential material must pass through verbatim.
    assert scrub_credentials("HTTP 403 from claude.ai") == "HTTP 403 from claude.ai"


def test_scrub_redacts_claude_session_key():
    out = scrub_credentials("Cookie: sessionKey=sk-ant-sid01-AbC_dEf-123 dropped")
    assert out == "Cookie: sessionKey=[REDACTED] dropped"
    assert "sk-ant-sid01" not in out


def test_scrub_redacts_csrf_token():
    assert scrub_credentials("agy --csrf_token=abc123_DEF-xyz spawned") == \
        "agy --csrf_token=[REDACTED] spawned"
    # colon / quoted forms
    assert scrub_credentials('{"csrf_token": "abc123DEF"}') == \
        '{"csrf_token=[REDACTED]"}'


def test_scrub_redacts_google_api_key():
    key = "AIza" + "B" * 35
    out = scrub_credentials(f"key {key} invalid")
    assert out == "key AIza[REDACTED] invalid"
    assert key not in out


def test_scrub_redacts_oauth_body_tokens():
    assert scrub_credentials("access_token=ya29xyz_abc-1&refresh_token=1//longvalue_here") == \
        "access_token=[REDACTED]&refresh_token=[REDACTED]"


def test_scrub_non_string_passthrough():
    assert scrub_credentials(None) is None
    assert scrub_credentials(42) == 42


# --- http_json / http_text transport branches ------------------------------
# Every provider funnels through these two functions, yet providers mock the higher-level
# http_*_async / http_text, leaving the real body-cap and HTTPError paths untested. These
# drive them directly with a fake opener.

import io  # noqa: E402
import urllib.error  # noqa: E402
from http.cookiejar import CookieJar  # noqa: E402
from unittest.mock import patch  # noqa: E402

import http_helpers  # noqa: E402


class _FakeResp:
    def __init__(self, status, body):
        self.status = status
        self._buf = io.BytesIO(body)
        self.read_caps = []

    def read(self, n=-1):
        self.read_caps.append(n)
        return self._buf.read() if n is None or n < 0 else self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeOpener:
    def __init__(self, resp=None, exc=None):
        self._resp = resp
        self._exc = exc

    def open(self, request, timeout=None):
        if self._exc is not None:
            raise self._exc
        return self._resp


def _http_error(code, body):
    return urllib.error.HTTPError("http://x", code, "Boom", {}, io.BytesIO(body))


def test_http_json_success_and_body_cap():
    resp = _FakeResp(200, b'{"a": 1}')
    with patch.object(http_helpers.urllib.request, "build_opener", return_value=_FakeOpener(resp)):
        status, data = http_helpers.http_json("https://x", CookieJar(), 1.0)
    assert status == 200 and data == {"a": 1}
    assert resp.read_caps == [http_helpers.MAX_JSON_BODY_BYTES]  # read is bounded, not unbounded


def test_http_json_non_json_success_falls_back_to_text():
    resp = _FakeResp(200, b"<html>not json</html>")
    with patch.object(http_helpers.urllib.request, "build_opener", return_value=_FakeOpener(resp)):
        status, data = http_helpers.http_json("https://x", CookieJar(), 1.0)
    assert status == 200 and data["text"].startswith("<html>")


def test_http_json_http_error_with_json_body():
    err = _http_error(429, b'{"error": "rate limited"}')
    with patch.object(http_helpers.urllib.request, "build_opener", return_value=_FakeOpener(exc=err)):
        status, data = http_helpers.http_json("https://x", CookieJar(), 1.0)
    assert status == 429 and data == {"error": "rate limited"}


def test_http_json_429_carries_retry_after():
    err = urllib.error.HTTPError("http://x", 429, "Boom", {"Retry-After": "90"},
                                 io.BytesIO(b'{"error": "rate limited"}'))
    with patch.object(http_helpers.urllib.request, "build_opener", return_value=_FakeOpener(exc=err)):
        status, data = http_helpers.http_json("https://x", CookieJar(), 1.0)
    assert status == 429 and data[http_helpers.RETRY_AFTER_KEY] == 90.0


def test_http_json_http_error_non_json_body_uses_reason():
    err = _http_error(500, b"Internal Server Error")
    with patch.object(http_helpers.urllib.request, "build_opener", return_value=_FakeOpener(exc=err)):
        status, data = http_helpers.http_json("https://x", CookieJar(), 1.0)
    assert status == 500 and data == {"error": "Boom"}


def test_http_text_success_and_error_caps():
    resp = _FakeResp(200, b"hello")
    with patch.object(http_helpers.urllib.request, "build_opener", return_value=_FakeOpener(resp)):
        status, text = http_helpers.http_text("https://x", CookieJar(), 1.0)
    assert status == 200 and text == "hello"
    assert resp.read_caps == [http_helpers.MAX_TEXT_BODY_BYTES]

    err = _http_error(403, b"forbidden")
    with patch.object(http_helpers.urllib.request, "build_opener", return_value=_FakeOpener(exc=err)):
        status, text = http_helpers.http_text("https://x", CookieJar(), 1.0)
    assert status == 403 and text == "forbidden"


# --- bounded_provider fallback shapes --------------------------------------

import asyncio  # noqa: E402
import pytest  # noqa: E402


@pytest.mark.asyncio
async def test_bounded_provider_timeout_shape():
    async def _slow():
        await asyncio.sleep(10)
    out = await http_helpers.bounded_provider(_slow(), timeout=0.01, fallback={"label": "Gemini"})
    assert out["status"] == "timeout" and "Gemini" in out["message"]


@pytest.mark.asyncio
async def test_bounded_provider_error_shape_is_redacted(capsys):
    async def _boom():
        raise RuntimeError("token Bearer abc123DEF leaked")
    out = await http_helpers.bounded_provider(_boom(), timeout=1.0, fallback={"label": "Codex"})
    assert out["status"] == "api-error"
    assert out["message"] == "Couldn't load Codex usage — try again soon."
    assert "abc123DEF" not in out["message"] and "Bearer" not in out["message"]
    err = capsys.readouterr().err
    assert "Bearer [REDACTED]" in err and "abc123DEF" not in err


@pytest.mark.asyncio
async def test_run_threaded_provider_url_error_plain_message_and_scrubbed_stderr(capsys):
    def _net_fail():
        raise urllib.error.URLError("dial failed with Bearer tokSECRET123")

    out = await http_helpers.run_threaded_provider(_net_fail, timeout=1.0, fallback={"label": "Gemini"})
    assert out["status"] == "api-error"
    assert out["message"] == "Couldn't reach Gemini — try again soon."
    assert "tokSECRET123" not in out["message"] and "dial failed" not in out["message"]
    err = capsys.readouterr().err
    assert "Bearer [REDACTED]" in err and "tokSECRET123" not in err


@pytest.mark.asyncio
async def test_bounded_provider_url_error_plain_message_and_scrubbed_stderr(capsys):
    async def _net_fail():
        raise urllib.error.URLError("dial failed with Bearer tokSECRET123")

    out = await http_helpers.bounded_provider(_net_fail(), timeout=1.0, fallback={"label": "Claude"})
    assert out["status"] == "api-error"
    assert out["message"] == "Couldn't reach Claude — try again soon."
    assert "tokSECRET123" not in out["message"] and "dial failed" not in out["message"]
    err = capsys.readouterr().err
    assert "Bearer [REDACTED]" in err and "tokSECRET123" not in err


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["bounded", "threaded"])
async def test_provider_wrappers_treat_url_error_timeout_as_timeout_without_stderr(mode, capsys):
    if mode == "bounded":
        async def _timeout_coro():
            raise urllib.error.URLError(TimeoutError("read timed out"))
        out = await http_helpers.bounded_provider(_timeout_coro(), timeout=1.0, fallback={"label": "Codex"})
    else:
        def _timeout_sync():
            raise urllib.error.URLError(TimeoutError("read timed out"))
        out = await http_helpers.run_threaded_provider(_timeout_sync, timeout=1.0, fallback={"label": "Codex"})

    assert out["status"] == "timeout"
    assert out["message"] == "Codex telemetry timed out"
    assert capsys.readouterr().err == ""


@pytest.mark.asyncio
async def test_bounded_provider_propagates_cancelled_error():
    async def _cancel():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await http_helpers.bounded_provider(_cancel(), timeout=1.0, fallback={"label": "Claude"})


# --- scheme gate -----------------------------------------------------------------
# http_json/http_text are the CREDENTIALED path: every caller passes a CookieJar of real
# browser session cookies, and urllib's default opener follows redirects. _require_https
# keeps a file://, ftp:// or plaintext http:// URL from ever reaching that opener.

import pytest  # noqa: E402

from http_helpers import _require_https, http_json, http_text  # noqa: E402


@pytest.mark.parametrize("url", [
    "http://claude.ai/api/organizations",        # plaintext downgrade
    "file:///etc/passwd",                        # urllib would happily open this
    "ftp://example.com/x",
    "HTTP://claude.ai/x",                        # case-insensitive check
    "",
    None,
])
def test_require_https_rejects_non_https(url):
    with pytest.raises(ValueError):
        _require_https(url)


@pytest.mark.parametrize("url", [
    "https://claude.ai/api/organizations",
    "HTTPS://gemini.google.com/usage",           # scheme compare is lowercased
])
def test_require_https_accepts_https(url):
    _require_https(url)  # must not raise


def test_http_helpers_reject_non_https_before_opening(monkeypatch):
    """The gate must fire BEFORE any opener is built — no socket, no cookie on the wire."""
    def _explode(*a, **k):
        raise AssertionError("build_opener must not be reached for a non-https URL")

    import urllib.request
    monkeypatch.setattr(urllib.request, "build_opener", _explode)

    from http.cookiejar import CookieJar
    for fn in (http_json, http_text):
        with pytest.raises(ValueError):
            fn("http://claude.ai/x", CookieJar(), 1.0)


# --- bearer requests never follow a redirect --------------------------------------

@pytest.mark.parametrize("fn", [http_helpers.http_json, http_helpers.http_text])
def test_http_helpers_refuse_redirects_only_for_bearer_requests(fn):
    seen = []

    def fake_build_opener(*handlers):
        seen.append(handlers)
        return _FakeOpener(_FakeResp(200, b"{}"))

    with patch.object(http_helpers.urllib.request, "build_opener", side_effect=fake_build_opener):
        fn("https://x", CookieJar(), 1.0, "POST", b"{}", {"Authorization": "Bearer t"})
        fn("https://x", CookieJar(), 1.0, "POST", b"{}", {"authorization": "Bearer t"})
        fn("https://x", CookieJar(), 1.0, headers={"Accept": "*/*"})
    assert any(isinstance(h, http_helpers._RefuseRedirects) for h in seen[0])
    assert any(isinstance(h, http_helpers._RefuseRedirects) for h in seen[1])
    assert not any(isinstance(h, http_helpers._RefuseRedirects) for h in seen[2])   # cookie callers unchanged
    assert any(isinstance(h, http_helpers._HttpsOnlyRedirects) for h in seen[2])


def test_refuse_redirects_never_forwards_the_bearer():
    """Loopback end to end: a 302 to a second server is raised as HTTPError and the bearer
    never reaches the redirect target (CPython's default handler would copy it there)."""
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hits = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    target = HTTPServer(("127.0.0.1", 0), Target)

    class Redirector(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/steal")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    source = HTTPServer(("127.0.0.1", 0), Redirector)
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (source, target)]
    for t in threads:
        t.start()
    try:
        opener = urllib.request.build_opener(http_helpers._RefuseRedirects())
        req = urllib.request.Request(f"http://127.0.0.1:{source.server_port}/", data=b"{}",
                                     method="POST", headers={"Authorization": "Bearer secret"})
        with pytest.raises(urllib.error.HTTPError) as err:
            opener.open(req, timeout=5)
        assert err.value.code == 302
        assert hits == []
    finally:
        for s in (source, target):
            s.shutdown()
            s.server_close()


def test_cookie_requests_refuse_a_plaintext_redirect(monkeypatch):
    """Cookie-only openers follow an https hop but never an http one; bearer openers refuse all."""
    import urllib.request
    from http.cookiejar import CookieJar

    handler = http_helpers._HttpsOnlyRedirects()
    req = urllib.request.Request("https://claude.ai/api/organizations")
    with pytest.raises(ValueError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://claude.ai/api/organizations")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://claude.ai/x").full_url == "https://claude.ai/x"

    seen = []

    def capture(*handlers):
        seen.append({type(h) for h in handlers})
        raise RuntimeError("stop")

    monkeypatch.setattr(urllib.request, "build_opener", capture)
    for call in (lambda: http_helpers.http_json("https://x.test/", CookieJar(), 1),
                 lambda: http_helpers.http_text("https://x.test/", CookieJar(), 1)):
        with pytest.raises(RuntimeError):
            call()
    for call in (lambda: http_helpers.http_json("https://x.test/", CookieJar(), 1, headers={"Authorization": "Bearer t"}),
                 lambda: http_helpers.http_text("https://x.test/", CookieJar(), 1, headers={"Authorization": "Bearer t"})):
        with pytest.raises(RuntimeError):
            call()
    assert [http_helpers._HttpsOnlyRedirects in s for s in seen] == [True, True, False, False]
    assert [http_helpers._RefuseRedirects in s for s in seen] == [False, False, True, True]


def test_retry_after_reads_seconds_and_http_dates():
    import datetime as dt
    import email.utils
    assert http_helpers.retry_after_seconds("120") == 120.0
    soon = email.utils.format_datetime(dt.datetime.now(dt.UTC) + dt.timedelta(seconds=300),
                                       usegmt=True)
    assert 290 <= http_helpers.retry_after_seconds(soon) <= 300
    for bad in (None, "", "soon", "-5"):
        assert http_helpers.retry_after_seconds(bad) is None


# --- HttpsKeepAliveSession --------------------------------------------------------

import http.client  # noqa: E402
import http.server  # noqa: E402
import shutil  # noqa: E402
import ssl  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402


def _make_loopback_cert(tmp_path):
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
    return cert, key


def test_verified_ssl_context_is_cached_and_strict():
    ctx1 = http_helpers._verified_ssl_context()
    ctx2 = http_helpers._verified_ssl_context()
    assert ctx1 is ctx2
    assert ctx1.check_hostname is True
    assert ctx1.verify_mode == ssl.CERT_REQUIRED


@pytest.mark.parametrize("bad_url", [
    "http://api2.cursor.sh/aiserver.v1.DashboardService/GetSandUsageStatus",
    "file:///etc/passwd",
    "ftp://api2.cursor.sh/x",
    "HTTP://api2.cursor.sh/x",
    "",
    None,
])
def test_keep_alive_session_rejects_non_https_before_opening_socket(bad_url):
    with patch("http.client.HTTPSConnection", side_effect=AssertionError("must not open socket")), \
            patch.object(http_helpers, "http_text", side_effect=AssertionError("must not call proxy fallback")):
        with http_helpers.HttpsKeepAliveSession() as session:
            with pytest.raises(ValueError, match="non-https"):
                session.request_text(bad_url, method="POST", headers={"Authorization": "Bearer secret"}, body=b"{}", timeout=1.0)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl CLI not available")
@pytest.mark.parametrize("status_code", [301, 302, 303, 307, 308])
def test_keep_alive_session_refuses_3xx_redirects_without_forwarding_bearer(tmp_path, status_code):
    cert, key = _make_loopback_cert(tmp_path)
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
        with patch.object(http_helpers, "_verified_ssl_context", return_value=client_ctx), \
                patch("urllib.request.getproxies", return_value={}):
            with http_helpers.HttpsKeepAliveSession() as session:
                status, text = session.request_text(
                    f"https://127.0.0.1:{port1}/rpc",
                    method="POST",
                    headers={"Authorization": "Bearer canary-secret"},
                    body=b"{}",
                    timeout=3.0,
                )
        assert status == status_code
        assert text == "redirecting"
        assert target_hits == []
    finally:
        srv1.shutdown()
        srv1.server_close()
        srv2.shutdown()
        srv2.server_close()


class _FakeHttpsResp:
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None, will_close: bool = False):
        self.status = status
        self._body = body
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.will_close = will_close
        self.read_caps: list[int] = []

    def read(self, n: int = -1) -> bytes:
        self.read_caps.append(n)
        return self._body if n < 0 else self._body[:n]

    def getheader(self, name: str, default=None):
        return self._headers.get(name.lower(), default)


def test_keep_alive_session_enforces_body_caps_and_closes_on_truncation_or_close_header():
    created = []
    responses = [
        _FakeHttpsResp(200, b"a" * (http_helpers.MAX_TEXT_BODY_BYTES + 10)),
        _FakeHttpsResp(500, b"e" * (http_helpers.MAX_TEXT_ERROR_BYTES + 10)),
        _FakeHttpsResp(200, b"ok", headers={"Connection": "close"}),
        _FakeHttpsResp(200, b"reused-1"),
        _FakeHttpsResp(200, b"reused-2"),
    ]

    class _FakeConn:
        def __init__(self, host, port=None, timeout=None, context=None):
            self.host = host
            self.port = port
            self.timeout = timeout
            self.context = context
            self.sock = None
            self.closed = False
            self.requests = []
            self._resp = None
            created.append(self)

        def request(self, method, target, body=None, headers=None):
            self.requests.append((method, target, body, dict(headers or {})))
            self._resp = responses.pop(0)

        def getresponse(self):
            return self._resp

        def close(self):
            self.closed = True

    with patch("http.client.HTTPSConnection", side_effect=_FakeConn), \
            patch("urllib.request.getproxies", return_value={}):
        with http_helpers.HttpsKeepAliveSession() as session:
            s1, t1 = session.request_text("https://api2.cursor.sh/one", method="POST", body=b"{}", timeout=2.0)
            assert s1 == 200 and len(t1) == http_helpers.MAX_TEXT_BODY_BYTES
            assert created[0].closed is True
            assert created[0].requests[0][3]["Connection"] == "keep-alive"

            s2, t2 = session.request_text("https://api2.cursor.sh/two", method="POST", body=b"{}", timeout=2.0)
            assert s2 == 500 and len(t2) == http_helpers.MAX_TEXT_ERROR_BYTES
            assert created[1].closed is True

            s3, t3 = session.request_text("https://api2.cursor.sh/three", method="POST", body=b"{}", timeout=2.0)
            assert (s3, t3) == (200, "ok")
            assert created[2].closed is True

            s4, t4 = session.request_text("https://api2.cursor.sh/four", method="POST", body=b"{}", timeout=2.0)
            s5, t5 = session.request_text("https://api2.cursor.sh/five", method="POST", body=b"{}", timeout=2.0)
            assert (s4, t4) == (200, "reused-1")
            assert (s5, t5) == (200, "reused-2")
            assert len(created) == 4
            assert created[3].closed is False
        assert created[3].closed is True


def test_keep_alive_session_reopens_when_origin_changes():
    created = []

    class _FakeConn:
        def __init__(self, host, port=None, timeout=None, context=None):
            self.host = host
            self.port = port
            self.timeout = timeout
            self.sock = None
            self.closed = False
            created.append(self)

        def request(self, method, target, body=None, headers=None):
            pass

        def getresponse(self):
            return _FakeHttpsResp(200, b"ok")

        def close(self):
            self.closed = True

    with patch("http.client.HTTPSConnection", side_effect=_FakeConn), \
            patch("urllib.request.getproxies", return_value={}):
        with http_helpers.HttpsKeepAliveSession() as session:
            session.request_text("https://a.example/one", timeout=1.0)
            session.request_text("https://a.example:443/two", timeout=1.0)
            assert len(created) == 1
            session.request_text("https://b.example/three", timeout=1.0)
            assert len(created) == 2
            assert created[0].closed is True
        assert created[1].closed is True


@pytest.mark.parametrize(
    "stale_exc",
    [
        http.client.RemoteDisconnected("closed"),
        BrokenPipeError("broken pipe"),
        ConnectionResetError("reset"),
    ],
)
def test_keep_alive_session_retries_once_on_stale_reused_connection(stale_exc):
    created = []
    call_idx = 0

    class _FakeConn:
        def __init__(self, host, port=None, timeout=None, context=None):
            self.host = host
            self.port = port
            self.timeout = timeout
            self.sock = None
            self.closed = False
            created.append(self)

        def request(self, method, target, body=None, headers=None):
            nonlocal call_idx
            call_idx += 1
            if call_idx == 2:
                raise stale_exc

        def getresponse(self):
            return _FakeHttpsResp(200, f"call-{call_idx}".encode())

        def close(self):
            self.closed = True

    with patch("http.client.HTTPSConnection", side_effect=_FakeConn), \
            patch("urllib.request.getproxies", return_value={}):
        with http_helpers.HttpsKeepAliveSession() as session:
            s1, t1 = session.request_text("https://api2.cursor.sh/one", method="POST", body=b"{}", timeout=1.0)
            s2, t2 = session.request_text("https://api2.cursor.sh/two", method="POST", body=b"{}", timeout=1.0)
    assert (s1, t1) == (200, "call-1")
    assert (s2, t2) == (200, "call-3")
    assert len(created) == 2
    assert created[0].closed is True
    assert created[1].closed is True


def test_keep_alive_session_does_not_retry_stale_error_on_fresh_connection():
    created = []

    class _FakeConn:
        def __init__(self, *args, **kwargs):
            self.sock = None
            self.closed = False
            created.append(self)

        def request(self, *args, **kwargs):
            raise http.client.RemoteDisconnected("fresh-drop")

        def close(self):
            self.closed = True

    with patch("http.client.HTTPSConnection", side_effect=_FakeConn), \
            patch("urllib.request.getproxies", return_value={}):
        with http_helpers.HttpsKeepAliveSession() as session:
            with pytest.raises(http.client.RemoteDisconnected):
                session.request_text("https://api2.cursor.sh/one", method="POST", body=b"{}", timeout=1.0)
    assert len(created) == 1
    assert created[0].closed is True


@pytest.mark.parametrize("proxies", [
    {"https": "http://proxy.corp:8080"},
    {"all": "http://proxy.corp:8080"},
])
def test_keep_alive_session_delegates_to_http_text_when_proxy_applies(proxies):
    seen = []

    def fake_http_text(url, jar, timeout, method="GET", body=None, headers=None):
        seen.append((url, timeout, method, body, headers))
        return 200, "via-proxy"

    with patch("urllib.request.getproxies", return_value=proxies), \
            patch("urllib.request.proxy_bypass", return_value=False), \
            patch("http.client.HTTPSConnection", side_effect=AssertionError("must not bypass proxy")), \
            patch.object(http_helpers, "http_text", side_effect=fake_http_text):
        with http_helpers.HttpsKeepAliveSession() as session:
            status, text = session.request_text(
                "https://api2.cursor.sh/rpc",
                method="POST",
                headers={"Authorization": "Bearer secret"},
                body=b"{}",
                timeout=3.5,
            )
    assert (status, text) == (200, "via-proxy")
    assert seen == [("https://api2.cursor.sh/rpc", 3.5, "POST", b"{}", {"Authorization": "Bearer secret"})]


def test_keep_alive_session_uses_direct_connection_when_proxy_bypassed():
    created = []

    class _FakeConn:
        def __init__(self, *args, **kwargs):
            self.sock = None
            self.closed = False
            created.append(self)

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return _FakeHttpsResp(200, b"direct")

        def close(self):
            self.closed = True

    with patch("urllib.request.getproxies", return_value={"https": "http://proxy.corp:8080"}), \
            patch("urllib.request.proxy_bypass", return_value=True), \
            patch("http.client.HTTPSConnection", side_effect=_FakeConn), \
            patch.object(http_helpers, "http_text", side_effect=AssertionError("must not use proxy fallback")):
        with http_helpers.HttpsKeepAliveSession() as session:
            status, text = session.request_text("https://api2.cursor.sh/rpc", timeout=1.0)
    assert (status, text) == (200, "direct")
    assert len(created) == 1
    assert created[0].closed is True


def test_keep_alive_session_enforces_custom_body_and_error_caps():
    created = []
    responses = [
        _FakeHttpsResp(200, b"a" * 30),
        _FakeHttpsResp(502, b"e" * 20),
        _FakeHttpsResp(200, b"ok"),
    ]

    class _FakeConn:
        def __init__(self, *args, **kwargs):
            self.sock = None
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
        with http_helpers.HttpsKeepAliveSession(max_body_bytes=16, max_error_bytes=8) as session:
            s1, t1 = session.request_text("https://api.example/one", timeout=1.0)
            assert (s1, t1) == (200, "a" * 16)
            assert created[0].closed is True

            s2, t2 = session.request_text("https://api.example/two", timeout=1.0)
            assert (s2, t2) == (502, "e" * 8)
            assert created[1].closed is True

            s3, t3 = session.request_text("https://api.example/three", timeout=1.0)
            assert (s3, t3) == (200, "ok")
            assert created[2].closed is False
        assert created[2].closed is True


def test_keep_alive_session_delegates_to_custom_proxy_fallback():
    seen = []

    def custom_fallback(url, method, headers, body, timeout):
        seen.append((url, method, headers, body, timeout))
        return 200, "custom-proxy"

    with patch("urllib.request.getproxies", return_value={"https": "http://proxy.corp:8080"}), \
            patch("urllib.request.proxy_bypass", return_value=False), \
            patch("http.client.HTTPSConnection", side_effect=AssertionError("must not bypass proxy")), \
            patch.object(http_helpers, "http_text", side_effect=AssertionError("must use custom fallback")):
        with http_helpers.HttpsKeepAliveSession(proxy_fallback=custom_fallback) as session:
            status, text = session.request_text(
                "https://api.example/rpc",
                method="POST",
                headers={"Authorization": "Bearer secret"},
                body=b"{}",
                timeout=2.5,
            )
    assert (status, text) == (200, "custom-proxy")
    assert seen == [("https://api.example/rpc", "POST", {"Authorization": "Bearer secret"}, b"{}", 2.5)]


def test_keep_alive_session_rejects_non_https_before_custom_proxy_fallback():
    def fail_fallback(*args, **kwargs):
        raise AssertionError("must not call custom proxy fallback for non-https URL")

    with patch("urllib.request.getproxies", return_value={"https": "http://proxy.corp:8080"}), \
            patch("urllib.request.proxy_bypass", return_value=False):
        with http_helpers.HttpsKeepAliveSession(proxy_fallback=fail_fallback) as session:
            with pytest.raises(ValueError, match="non-https"):
                session.request_text("http://api.example/rpc", timeout=1.0)


@pytest.mark.asyncio
async def test_http_fallbacks_replace_or_clear_inherited_message_key():
    from accounting import default_provider, missing_cookie_provider

    # Direct _timeout_fallback replaces inherited placeholder keys with "timeout".
    for base in (default_provider("Claude", "browser"), missing_cookie_provider("Gemini")):
        out_to = http_helpers._timeout_fallback(base)
        assert out_to["status"] == "timeout"
        assert out_to["messageKey"] == "timeout"

    # Direct _error_fallback clears inherited messageKey by default and sets an explicit key when provided.
    out_err = http_helpers._error_fallback(default_provider("Codex", "cli"), RuntimeError("boom"), "Couldn't load {label}")
    assert out_err["status"] == "api-error"
    assert "messageKey" not in out_err

    out_unreachable = http_helpers._error_fallback(
        missing_cookie_provider("Claude"),
        urllib.error.URLError("offline"),
        "Couldn't reach {label}",
        "unreachable",
    )
    assert out_unreachable["status"] == "api-error"
    assert out_unreachable["messageKey"] == "unreachable"

    # bounded_provider never preserves no-usage-data or missing-cookies across timeout/URLError/Exception.
    async def _slow():
        await asyncio.sleep(10)

    async def _url_fail():
        raise urllib.error.URLError("down")

    async def _boom():
        raise RuntimeError("unexpected")

    res_timeout = await http_helpers.bounded_provider(_slow(), timeout=0.01, fallback=default_provider("Grok", "local"))
    assert res_timeout["status"] == "timeout"
    assert res_timeout["messageKey"] == "timeout"

    res_url = await http_helpers.bounded_provider(_url_fail(), timeout=1.0, fallback=missing_cookie_provider("Claude"))
    assert res_url["status"] == "api-error"
    assert res_url["messageKey"] == "unreachable"

    res_exc = await http_helpers.bounded_provider(_boom(), timeout=1.0, fallback=default_provider("Codex", "cli"))
    assert res_exc["status"] == "api-error"
    assert "messageKey" not in res_exc


