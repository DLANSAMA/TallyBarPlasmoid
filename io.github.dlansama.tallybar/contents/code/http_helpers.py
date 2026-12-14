from __future__ import annotations

import asyncio
import datetime as dt
import email.utils
import functools
import http.client
import json
import re
import socket
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.cookiejar import CookieJar
from typing import Any

from io_helpers import to_daemon_thread

socket.setdefaulttimeout(15.0)

# Caps on bytes read from a response, bounding memory against a runaway or hostile
# response. JSON APIs are small; HTML scraping (Gemini) needs a larger body cap.
# Error bodies are read only for the diagnostic message, so they stay tiny.
MAX_JSON_BODY_BYTES = 2_000_000
MAX_TEXT_BODY_BYTES = 4_000_000
MAX_JSON_ERROR_BYTES = 5_000
MAX_TEXT_ERROR_BYTES = 20_000


def scrub_credentials(text: str) -> str:
    """Redact sensitive bearer tokens and API keys from error messages.

    Covers the credentials this backend actually handles: HTTP bearer tokens, OpenAI keys,
    Claude browser session cookies (sessionKey=sk-ant-sid01-…), Google OAuth access/refresh
    tokens + client secrets (Antigravity Cloud Code), Google API-key literals (AIza…), GitHub
    tokens (ghu_/gho_/ghp_/ghs_/ghr_/github_pat_), OAuth body k/v and JSON forms
    (access_token/refresh_token), the Antigravity CSRF token (--csrf_token=… in process
    cmdlines), and the Gemini/Google-One batchexecute session tokens (at=SNlM0e / sid=FdrFJe).
    Also covers Google browser session cookies (SID/HSID/APISID/SAPISID/OSID and their
    __Secure- variants) and generic JWTs (eyJ.eyJ.sig, e.g. the Antigravity id_token).
    urllib's exception strings don't currently echo request URLs/bodies, so these are
    defense-in-depth against a future code path that does interpolate a token into a
    surfaced message."""
    if not isinstance(text, str):
        return text
    text = re.sub(r"(?i)\bBearer\s+[a-zA-Z0-9_\-\.~+/=]+", "Bearer [REDACTED]", text)
    text = re.sub(r"(?i)(authorization\s*[:=]\s*token\s+)[a-zA-Z0-9_\-\.~+/=]+", r"\1[REDACTED]", text)
    text = re.sub(r"\b(gh[oup]_|github_pat_)[A-Za-z0-9_]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?<![a-zA-Z0-9_\-])sk-or-[a-zA-Z0-9_\-]+", "sk-or-[REDACTED]", text)
    text = re.sub(r"(?i)\b(OPENROUTER_API_KEY\s*[=:]\s*[\"']?)[^\s\"',}\]]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?<![a-zA-Z0-9_\-])sk-[a-zA-Z0-9_\-]{8,}", "sk-[REDACTED]", text)
    text = re.sub(r"ya29\.[a-zA-Z0-9_\-]+(?:\.[a-zA-Z0-9_\-]+)*", "ya29.[REDACTED]", text)
    text = re.sub(r"GOCSPX-[a-zA-Z0-9_\-]+", "GOCSPX-[REDACTED]", text)
    text = re.sub(r"1//[a-zA-Z0-9_\-]{20,}", "1//[REDACTED]", text)
    text = re.sub(r"AIza[0-9A-Za-z_\-]{35}", "AIza[REDACTED]", text)
    text = re.sub(r"\b(gh[pousr]_|github_pat_)[A-Za-z0-9_]+", r"\1[REDACTED]", text)
    text = re.sub(r"sessionKey=[^&\s\"']+", "sessionKey=[REDACTED]", text)
    text = re.sub(r"csrf_token[\"']?\s*[=:]\s*[\"']?[^&\s\"']+", "csrf_token=[REDACTED]", text)
    text = re.sub(r"\b(access_token|refresh_token)([\"']?\s*[=:]\s*[\"']?)[^&\s\"',}\]]+",
                  r"\1\2[REDACTED]", text)
    text = re.sub(r"\b(at|f\.sid|sid)=[^&\s\"']+", r"\1=[REDACTED]", text)
    # Google browser session cookies (SID/HSID/APISID/SAPISID/OSID + __Secure- variants).
    # '_' is a word char, so __Secure- has no leading \b; anchor on start-or-non-word instead.
    text = re.sub(r"(?i)(?<![\w-])__secure-[0-9]?p?(?:sid|apisid)\w*=[^&\s\"';]+",
                  "__Secure-[REDACTED]", text)
    text = re.sub(r"(?i)\b(s?sid|hsid|s?apisid|osid)=[^&\s\"';]+", r"\1=[REDACTED]", text)
    # ChatGPT / NextAuth session cookies (including chunked .0/.1 parts).
    text = re.sub(
        r"(?i)(?<![\w-])(__secure-next-auth\.session-token(?:\.\d+)?)=[^&\s\"';]+",
        r"\1=[REDACTED]",
        text,
    )
    # JWTs (eyJ header . eyJ payload . sig) — e.g. the Antigravity id_token. Linear, no backtracking.
    text = re.sub(r"eyJ[A-Za-z0-9_\-]+\.eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",
                  "[REDACTED-JWT]", text)
    # Any remaining raw values inside Cookie: / Set-Cookie: headers (preserving already-redacted markers).
    def _redact_cookie_header(match: re.Match[str]) -> str:
        prefix, body = match.group(1), match.group(2)
        redacted = re.sub(
            r"([!#$%&'*+\-.^_`|~0-9A-Za-z]+)=(?!\[REDACTED)(?:[^;\r\n]*)",
            r"\1=[REDACTED]",
            body,
        )
        return prefix + redacted

    text = re.sub(r"(?i)(\b(?:set-)?cookie\s*:\s*)([^\r\n]+)", _redact_cookie_header, text)
    return text


def _require_https(url: str) -> None:
    """Reject any non-``https://`` URL before it reaches an opener carrying cookies.

    These two helpers are the CREDENTIALED path — every caller hands them a CookieJar
    holding real browser session cookies (claude.ai, gemini.google.com, chatgpt.com), and
    urllib's default opener follows redirects. Without this gate a ``file://``/``ftp://``
    URL would be fetched by urllib's other handlers, and a plaintext ``http://`` hop would
    put a non-Secure cookie on the wire. Every call site passes an ``https://`` module
    constant today, so this costs nothing and pins that invariant.

    The LOCAL language-server calls deliberately do NOT come through here — they build
    their own request in ``providers/antigravity.post_local_json`` (self-signed loopback
    TLS, no cookie jar), so this gate can stay strict without a loopback exemption.

    Raises ValueError, which the callers' existing ``except Exception`` turns into a
    scrubbed ``api-error`` status rather than a crash."""
    if not isinstance(url, str) or not url.lower().startswith("https://"):
        raise ValueError(f"refusing non-https request URL: {str(url)[:60]!r}")


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a 3xx only to another ``https://`` URL. ``_require_https`` sees the first URL
    alone, and the cookie processor attaches every non-Secure jar cookie to a plaintext hop.
    The ValueError reaches the caller's ``except Exception`` as an ``api-error``.
    → tests/test_http_helpers.py::test_cookie_requests_refuse_a_plaintext_redirect"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a 3xx. CPython's redirect handler copies every request header —
    ``Authorization`` included — onto the redirect target, with no same-origin check and no
    https check (``_require_https`` only sees the first URL). Refusing makes urllib raise the
    3xx as an HTTPError, which the caller already turns into an error status."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# http_json puts a 429's Retry-After (seconds) in the error dict under this key.
RETRY_AFTER_KEY = "retryAfterSeconds"


def retry_after_seconds(value: Any) -> float | None:
    """A Retry-After header (delta-seconds or an HTTP date, RFC 9110 §10.2.3) as seconds
    from now, or None when absent or unreadable."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return max(0.0, (when - dt.datetime.now(dt.UTC)).total_seconds())


def _prepare_request(
    url: str,
    jar: CookieJar,
    *,
    method: str,
    body: bytes | None,
    headers: dict[str, str] | None,
    default_accept: str,
) -> tuple[urllib.request.OpenerDirector, urllib.request.Request]:
    _require_https(url)
    # A bearer-carrying request must not follow redirects (see _RefuseRedirects); cookie-only
    # callers still do, to https only (the jar scopes cookies to their own domain on every hop).
    # → tests/test_http_helpers.py::test_http_helpers_refuse_redirects_only_for_bearer_requests
    bearer = any(k.lower() == "authorization" for k in (headers or {}))
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        _RefuseRedirects() if bearer else _HttpsOnlyRedirects(),
    )
    request_headers = {
        "Accept": default_accept,
        "User-Agent": "Mozilla/5.0 TallyBar Plasma/0.1",
    }
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=body, method=method, headers=request_headers)
    return opener, request


def http_json(
    url: str,
    jar: CookieJar,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    opener, request = _prepare_request(
        url,
        jar,
        method=method,
        body=body,
        headers=headers,
        default_accept="application/json, text/plain, */*",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_JSON_BODY_BYTES)
            text = raw.decode("utf-8", errors="replace")
            try:
                return int(response.status), json.loads(text)
            except Exception:
                return int(response.status), {"text": text[:1000]}
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_JSON_ERROR_BYTES)
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            data = {"error": exc.reason}
        if int(exc.code) == 429 and isinstance(data, dict):
            wait = retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)
            if wait is not None:
                data[RETRY_AFTER_KEY] = wait
        return int(exc.code), data


def http_text(
    url: str,
    jar: CookieJar,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    opener, request = _prepare_request(
        url,
        jar,
        method=method,
        body=body,
        headers=headers,
        default_accept="*/*",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_TEXT_BODY_BYTES)
            return int(response.status), raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_TEXT_ERROR_BYTES)
        return int(exc.code), raw.decode("utf-8", errors="replace")


_STALE_SOCKET_ERRORS = (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError)


@functools.lru_cache(maxsize=1)
def _verified_ssl_context() -> ssl.SSLContext:
    """Cached verified TLS client context with hostname checking and CERT_REQUIRED."""
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _uses_https_proxy(host: str) -> bool:
    """True when the environment configures an HTTPS proxy that applies to ``host``."""
    proxies = urllib.request.getproxies()
    if not (proxies.get("https") or proxies.get("all")):
        return False
    return not urllib.request.proxy_bypass(host)


class HttpsKeepAliveSession:
    """Single-thread HTTP/1.1 keep-alive HTTPS session backed by ``http.client.HTTPSConnection``.

    Reuses one verified TLS connection across serial requests to the same ``(host, port)``,
    refuses non-``https://`` URLs before opening a socket or proxy fallback, never follows
    ``3xx`` redirects, enforces configurable ``max_body_bytes`` / ``max_error_bytes`` caps
    (defaulting to ``MAX_TEXT_BODY_BYTES`` / ``MAX_TEXT_ERROR_BYTES``), retries once on stale
    keep-alive disconnects, and delegates to ``proxy_fallback`` (or ``http_text`` when omitted)
    when an HTTPS proxy applies.

    NOT thread-safe: scope each instance to a single refresh call on one thread.
    """

    def __init__(
        self,
        *,
        ssl_context: ssl.SSLContext | None = None,
        max_body_bytes: int = MAX_TEXT_BODY_BYTES,
        max_error_bytes: int = MAX_TEXT_ERROR_BYTES,
        proxy_fallback: Callable[[str, str, dict[str, str] | None, bytes | None, float], tuple[int, str]] | None = None,
    ) -> None:
        self._conn: http.client.HTTPSConnection | None = None
        self._origin: tuple[str, int] | None = None
        self._ssl_context = ssl_context
        self._max_body_bytes = max_body_bytes
        self._max_error_bytes = max_error_bytes
        self._proxy_fallback = proxy_fallback

    def close(self) -> None:
        conn = self._conn
        self._conn = None
        self._origin = None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def __enter__(self) -> HttpsKeepAliveSession:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _ensure_connection(
        self,
        host: str,
        port: int | None,
        timeout: float,
    ) -> http.client.HTTPSConnection:
        origin = (host, port if port is not None else 443)
        if self._conn is not None and self._origin != origin:
            self.close()
        if self._conn is None:
            context = self._ssl_context if self._ssl_context is not None else _verified_ssl_context()
            self._conn = http.client.HTTPSConnection(
                host,
                port=port,
                timeout=timeout,
                context=context,
            )
            self._origin = origin
        else:
            self._conn.timeout = timeout
            if self._conn.sock is not None:
                self._conn.sock.settimeout(timeout)
        return self._conn

    def request_text(
        self,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 15.0,
    ) -> tuple[int, str]:
        _require_https(url)
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        if not host:
            raise ValueError(f"missing host in request URL: {url[:60]!r}")
        if _uses_https_proxy(host):
            if self._proxy_fallback is not None:
                return self._proxy_fallback(url, method, headers, body, timeout)
            return http_text(url, CookieJar(), timeout, method=method, body=body, headers=headers)

        port = parsed.port
        origin = (host, port if port is not None else 443)
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"

        req_headers = dict(headers) if headers else {}
        lower_keys = {k.lower() for k in req_headers}
        if "accept" not in lower_keys:
            req_headers["Accept"] = "*/*"
        if "user-agent" not in lower_keys:
            req_headers["User-Agent"] = "Mozilla/5.0 TallyBar Plasma/0.1"
        if "connection" not in lower_keys:
            req_headers["Connection"] = "keep-alive"

        for attempt in range(2):
            reusing = self._conn is not None and self._origin == origin
            try:
                conn = self._ensure_connection(host, port, timeout)
                conn.request(method, target, body=body, headers=req_headers)
                response = conn.getresponse()
                status = int(response.status)
                cap = self._max_body_bytes if 200 <= status < 300 else self._max_error_bytes
                raw = response.read(cap + 1)
                truncated = len(raw) > cap
                if truncated:
                    raw = raw[:cap]
                conn_hdr = (response.getheader("Connection") or "").lower()
                if truncated or getattr(response, "will_close", False) or "close" in conn_hdr:
                    self.close()
                return status, raw.decode("utf-8", errors="replace")
            except _STALE_SOCKET_ERRORS:
                self.close()
                if reusing and attempt == 0:
                    continue
                raise
            except Exception:
                self.close()
                raise
        raise RuntimeError("unreachable")


async def http_json_async(
    url: str,
    jar: CookieJar,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    return await to_daemon_thread(http_json, url, jar, timeout, method, body, headers)


def _timeout_fallback(fallback: dict[str, Any]) -> dict[str, Any]:
    from accounting.limits import set_provider_status

    return set_provider_status(
        dict(fallback),
        "timeout",
        f"{fallback['label']} telemetry timed out",
        "timeout",
    )


def _error_fallback(
    fallback: dict[str, Any],
    exc: Exception,
    message_template: str,
    message_key: str | None = None,
) -> dict[str, Any]:
    from accounting.limits import set_provider_status

    label = str(fallback.get("label") or "Provider")
    print(f"tallybar: {label} error: {scrub_credentials(str(exc))[:160]}", file=sys.stderr)
    return set_provider_status(
        dict(fallback),
        "api-error",
        message_template.format(label=label),
        message_key,
    )


async def run_threaded_provider(
    func: Any,
    *args: Any,
    timeout: float,
    fallback: dict[str, Any],
) -> dict[str, Any]:
    return await bounded_provider(to_daemon_thread(func, *args), timeout, fallback)


async def bounded_provider(coro: Any, timeout: float, fallback: dict[str, Any]) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except TimeoutError:
        return _timeout_fallback(fallback)
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return _timeout_fallback(fallback)
        return _error_fallback(fallback, exc, "Couldn't reach {label} — try again soon.", "unreachable")
    except Exception as exc:
        return _error_fallback(fallback, exc, "Couldn't load {label} usage — try again soon.")
