from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import email.utils
import functools
import http.client
import json
import re
import socket
import ssl
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.cookiejar import CookieJar
from typing import Any, NamedTuple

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
    *,
    session: HttpsKeepAliveSession | None = None,
) -> tuple[int, Any]:
    active = session if session is not None else _ACTIVE_SESSION.get()
    if active is not None:
        return active.request_json(
            url,
            method=method,
            headers=headers,
            body=body,
            timeout=timeout,
            jar=jar,
        )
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
    *,
    session: HttpsKeepAliveSession | None = None,
) -> tuple[int, str]:
    active = session if session is not None else _ACTIVE_SESSION.get()
    if active is not None:
        return active.request_text(
            url,
            method=method,
            headers=headers,
            body=body,
            timeout=timeout,
            jar=jar,
        )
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
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_MAX_REDIRECTS = 10
_MAX_POOL_PER_ORIGIN = 8
_ACTIVE_SESSION: contextvars.ContextVar[HttpsKeepAliveSession | None] = contextvars.ContextVar(
    "_ACTIVE_SESSION",
    default=None,
)


class _RawResponse(NamedTuple):
    status: int
    reason: str
    raw: bytes
    location: str | None
    retry_after: str | None


def _close_connection(conn: http.client.HTTPSConnection) -> None:
    try:
        conn.close()
    except Exception:
        pass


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
    """Thread-safe HTTP/1.1 keep-alive HTTPS session backed by a per-origin pool of
    ``http.client.HTTPSConnection`` instances.

    Reuses verified TLS connections across serial and concurrent requests to the same
    ``(host, port)``, refuses non-``https://`` URLs before opening a socket or proxy fallback,
    attaches/extracts cookies via an optional ``CookieJar``, refuses all ``3xx`` redirects when
    an ``Authorization`` header is present, follows bounded ``https://``-only ``3xx`` redirects
    for cookie-only requests, enforces configurable ``max_body_bytes`` / ``max_error_bytes``
    caps for text requests (defaulting to ``MAX_TEXT_BODY_BYTES`` / ``MAX_TEXT_ERROR_BYTES``)
    and ``MAX_JSON_BODY_BYTES`` / ``MAX_JSON_ERROR_BYTES`` for JSON requests, retries once on
    stale keep-alive disconnects, and delegates to ``proxy_fallback`` (for text requests) or
    ``http_text`` / ``http_json`` when an HTTPS proxy applies.
    """

    def __init__(
        self,
        *,
        ssl_context: ssl.SSLContext | None = None,
        jar: CookieJar | None = None,
        max_body_bytes: int = MAX_TEXT_BODY_BYTES,
        max_error_bytes: int = MAX_TEXT_ERROR_BYTES,
        proxy_fallback: Callable[[str, str, dict[str, str] | None, bytes | None, float], tuple[int, str]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._pool: dict[tuple[str, int], list[http.client.HTTPSConnection]] = {}
        self._closed = False
        self._ssl_context = ssl_context
        self._jar = jar
        self._max_body_bytes = max_body_bytes
        self._max_error_bytes = max_error_bytes
        self._proxy_fallback = proxy_fallback
        self._context_tokens: list[contextvars.Token[HttpsKeepAliveSession | None]] = []

    def close(self) -> None:
        with self._lock:
            self._closed = True
            conns = [conn for bucket in self._pool.values() for conn in bucket]
            self._pool.clear()
        for conn in conns:
            _close_connection(conn)

    def __enter__(self) -> HttpsKeepAliveSession:
        with self._lock:
            self._closed = False
            self._context_tokens.append(_ACTIVE_SESSION.set(self))
        return self

    def __exit__(self, *exc: Any) -> None:
        token: contextvars.Token[HttpsKeepAliveSession | None] | None = None
        with self._lock:
            if self._context_tokens:
                token = self._context_tokens.pop()
        if token is not None:
            _ACTIVE_SESSION.reset(token)
        self.close()

    def _checkout_connection(
        self,
        host: str,
        port: int | None,
        timeout: float,
        *,
        allow_reuse: bool = True,
    ) -> tuple[http.client.HTTPSConnection, bool]:
        origin = (host, port if port is not None else 443)
        conn: http.client.HTTPSConnection | None = None
        if allow_reuse:
            with self._lock:
                bucket = self._pool.get(origin)
                if bucket:
                    conn = bucket.pop()
        if conn is not None:
            conn.timeout = timeout
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
            return conn, True
        context = self._ssl_context if self._ssl_context is not None else _verified_ssl_context()
        return http.client.HTTPSConnection(
            host,
            port=port,
            timeout=timeout,
            context=context,
        ), False

    def _return_connection(self, origin: tuple[str, int], conn: http.client.HTTPSConnection) -> None:
        close_now = False
        with self._lock:
            if self._closed:
                close_now = True
            else:
                bucket = self._pool.setdefault(origin, [])
                if len(bucket) < _MAX_POOL_PER_ORIGIN:
                    bucket.append(conn)
                else:
                    close_now = True
        if close_now:
            _close_connection(conn)

    def _send_once(
        self,
        url: str,
        parsed: urllib.parse.SplitResult,
        host: str,
        *,
        method: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
        default_accept: str,
        body_cap: int,
        error_cap: int,
        jar: CookieJar | None,
    ) -> _RawResponse:
        port = parsed.port
        origin = (host, port if port is not None else 443)
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"

        hop_headers = dict(headers)
        lower_keys = {k.lower() for k in hop_headers}
        if "accept" not in lower_keys:
            hop_headers["Accept"] = default_accept
        if "user-agent" not in lower_keys:
            hop_headers["User-Agent"] = "Mozilla/5.0 TallyBar Plasma/0.1"
        if "connection" not in lower_keys:
            hop_headers["Connection"] = "keep-alive"

        cookie_req: urllib.request.Request | None = None
        if jar is not None:
            cookie_req = urllib.request.Request(url, data=body, method=method, headers=hop_headers)
            jar.add_cookie_header(cookie_req)
            cookie_hdr = cookie_req.get_header("Cookie")
            if cookie_hdr is not None and "cookie" not in lower_keys:
                hop_headers["Cookie"] = cookie_hdr

        for attempt in range(2):
            conn, reusing = self._checkout_connection(host, port, timeout, allow_reuse=(attempt == 0))
            keep = False
            try:
                conn.request(method, target, body=body, headers=hop_headers)
                response = conn.getresponse()
                status = int(response.status)
                reason = getattr(response, "reason", "") or ""
                if (
                    jar is not None
                    and cookie_req is not None
                    and callable(getattr(response, "info", None))
                    and response.info() is not None
                ):
                    jar.extract_cookies(response, cookie_req)
                cap = body_cap if 200 <= status < 300 else error_cap
                raw = response.read(cap + 1)
                truncated = len(raw) > cap
                if truncated:
                    raw = raw[:cap]
                conn_hdr = (response.getheader("Connection") or "").lower()
                location = response.getheader("Location")
                retry_after = response.getheader("Retry-After")
                keep = not (truncated or getattr(response, "will_close", False) or "close" in conn_hdr)
                return _RawResponse(
                    status=status,
                    reason=reason,
                    raw=raw,
                    location=location,
                    retry_after=retry_after,
                )
            except _STALE_SOCKET_ERRORS:
                if reusing and attempt == 0:
                    continue
                raise
            finally:
                if keep:
                    self._return_connection(origin, conn)
                else:
                    _close_connection(conn)
        raise RuntimeError("unreachable")

    def _execute(
        self,
        url: str,
        *,
        method: str,
        headers: dict[str, str] | None,
        body: bytes | None,
        timeout: float,
        default_accept: str,
        body_cap: int,
        error_cap: int,
        jar: CookieJar | None,
        as_json: bool,
    ) -> tuple[int, Any]:
        current_url = url
        current_method = method
        current_body = body
        current_headers = dict(headers) if headers else {}
        has_auth = any(k.lower() == "authorization" for k in current_headers)
        effective_jar = jar if jar is not None else self._jar

        for hop in range(_MAX_REDIRECTS + 1):
            _require_https(current_url)
            parsed = urllib.parse.urlsplit(current_url)
            host = parsed.hostname or ""
            if not host:
                raise ValueError(f"missing host in request URL: {current_url[:60]!r}")
            if _uses_https_proxy(host):
                proxy_jar = effective_jar if effective_jar is not None else CookieJar()
                proxy_headers = current_headers if (current_headers or headers is not None) else None
                token = _ACTIVE_SESSION.set(None)
                try:
                    if not as_json and self._proxy_fallback is not None:
                        return self._proxy_fallback(current_url, current_method, proxy_headers, current_body, timeout)
                    if as_json:
                        return http_json(
                            current_url,
                            proxy_jar,
                            timeout,
                            method=current_method,
                            body=current_body,
                            headers=proxy_headers,
                        )
                    return http_text(
                        current_url,
                        proxy_jar,
                        timeout,
                        method=current_method,
                        body=current_body,
                        headers=proxy_headers,
                    )
                finally:
                    _ACTIVE_SESSION.reset(token)

            resp = self._send_once(
                current_url,
                parsed,
                host,
                method=current_method,
                headers=current_headers,
                body=current_body,
                timeout=timeout,
                default_accept=default_accept,
                body_cap=body_cap,
                error_cap=error_cap,
                jar=effective_jar,
            )

            if not has_auth and resp.status in _REDIRECT_STATUSES and resp.location:
                if hop >= _MAX_REDIRECTS:
                    raise urllib.error.URLError(f"too many redirects (>{_MAX_REDIRECTS})")
                next_url = urllib.parse.urljoin(current_url, resp.location.strip())
                _require_https(next_url)
                next_parsed = urllib.parse.urlsplit(next_url)
                if next_parsed.netloc.lower() != parsed.netloc.lower():
                    current_headers = {k: v for k, v in current_headers.items() if k.lower() != "host"}
                if resp.status in (301, 302, 303) and current_method.upper() not in ("GET", "HEAD"):
                    current_method = "GET"
                    current_body = None
                    current_headers = {
                        k: v
                        for k, v in current_headers.items()
                        if k.lower() not in ("content-length", "content-type", "content-encoding", "transfer-encoding")
                    }
                current_url = next_url
                continue

            text = resp.raw.decode("utf-8", errors="replace")
            if not as_json:
                return resp.status, text
            if 200 <= resp.status < 300:
                try:
                    return resp.status, json.loads(text)
                except Exception:
                    return resp.status, {"text": text[:1000]}
            try:
                data: Any = json.loads(text)
            except Exception:
                data = {"error": resp.reason}
            if resp.status == 429 and isinstance(data, dict):
                wait = retry_after_seconds(resp.retry_after)
                if wait is not None:
                    data[RETRY_AFTER_KEY] = wait
            return resp.status, data
        raise RuntimeError("unreachable")

    def request_text(
        self,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 15.0,
        *,
        jar: CookieJar | None = None,
    ) -> tuple[int, str]:
        status, text = self._execute(
            url,
            method=method,
            headers=headers,
            body=body,
            timeout=timeout,
            default_accept="*/*",
            body_cap=self._max_body_bytes,
            error_cap=self._max_error_bytes,
            jar=jar,
            as_json=False,
        )
        return status, str(text)

    def request_json(
        self,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 15.0,
        *,
        jar: CookieJar | None = None,
    ) -> tuple[int, Any]:
        return self._execute(
            url,
            method=method,
            headers=headers,
            body=body,
            timeout=timeout,
            default_accept="application/json, text/plain, */*",
            body_cap=MAX_JSON_BODY_BYTES,
            error_cap=MAX_JSON_ERROR_BYTES,
            jar=jar,
            as_json=True,
        )


async def http_json_async(
    url: str,
    jar: CookieJar,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    *,
    session: HttpsKeepAliveSession | None = None,
) -> tuple[int, Any]:
    active = session if session is not None else _ACTIVE_SESSION.get()
    if active is not None:
        return await to_daemon_thread(
            functools.partial(
                http_json,
                url,
                jar,
                timeout,
                method,
                body,
                headers,
                session=active,
            )
        )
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
