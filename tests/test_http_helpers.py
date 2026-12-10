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
    soon = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=300),
                                       usegmt=True)
    assert 290 <= http_helpers.retry_after_seconds(soon) <= 300
    for bad in (None, "", "soon", "-5"):
        assert http_helpers.retry_after_seconds(bad) is None
