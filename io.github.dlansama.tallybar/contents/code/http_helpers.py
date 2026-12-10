from __future__ import annotations

import asyncio
import datetime as dt
import email.utils
import json
import re
import socket
import sys
import urllib.error
import urllib.request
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


def http_json(
    url: str,
    jar: CookieJar,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    _require_https(url)
    # A bearer-carrying request must not follow redirects (see _RefuseRedirects); cookie-only
    # callers still do, to https only.
    # → tests/test_http_helpers.py::test_http_json_refuses_redirects_only_for_bearer_requests
    bearer = any(k.lower() == "authorization" for k in (headers or {}))
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        _RefuseRedirects() if bearer else _HttpsOnlyRedirects(),
    )
    request_headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 TallyBar Plasma/0.1",
    }
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=body, method=method, headers=request_headers)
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


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a 3xx. CPython's redirect handler copies every request header —
    ``Authorization`` included — onto the redirect target, with no same-origin check and no
    https check (``_require_https`` only sees the first URL). Refusing makes urllib raise the
    3xx as an HTTPError, which the caller already turns into an error status."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_text(
    url: str,
    jar: CookieJar,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    _require_https(url)
    handlers: list[Any] = [urllib.request.HTTPCookieProcessor(jar)]
    # A bearer-carrying request must not follow redirects; cookie-only callers still do, to
    # https only (the jar scopes cookies to their own domain on every hop).
    if any(k.lower() == "authorization" for k in (headers or {})):
        handlers.append(_RefuseRedirects())
    else:
        handlers.append(_HttpsOnlyRedirects())
    opener = urllib.request.build_opener(*handlers)
    request_headers = {
        "Accept": "*/*",
        "User-Agent": "Mozilla/5.0 TallyBar Plasma/0.1",
    }
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=body, method=method, headers=request_headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_TEXT_BODY_BYTES)
            return int(response.status), raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_TEXT_ERROR_BYTES)
        return int(exc.code), raw.decode("utf-8", errors="replace")


async def http_json_async(
    url: str,
    jar: CookieJar,
    timeout: float,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    return await to_daemon_thread(http_json, url, jar, timeout, method, body, headers)


async def run_threaded_provider(
    func: Any,
    *args: Any,
    timeout: float,
    fallback: dict[str, Any],
) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(to_daemon_thread(func, *args), timeout=timeout)
    except TimeoutError:
        result = dict(fallback)
        result.update(status="timeout", message=f"{fallback['label']} telemetry timed out")
        return result
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            result = dict(fallback)
            result.update(status="timeout", message=f"{fallback['label']} telemetry timed out")
            return result
        label = str(fallback.get("label") or "Provider")
        print(f"tallybar: {label} error: {scrub_credentials(str(exc))[:160]}", file=sys.stderr)
        result = dict(fallback)
        result.update(status="api-error", message=f"Couldn't reach {label} — try again soon.")
        return result
    except Exception as exc:
        label = str(fallback.get("label") or "Provider")
        print(f"tallybar: {label} error: {scrub_credentials(str(exc))[:160]}", file=sys.stderr)
        result = dict(fallback)
        result.update(status="api-error", message=f"Couldn't load {label} usage — try again soon.")
        return result


async def bounded_provider(coro: Any, timeout: float, fallback: dict[str, Any]) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except TimeoutError:
        result = dict(fallback)
        result.update(status="timeout", message=f"{fallback['label']} telemetry timed out")
        return result
    except Exception as exc:
        label = str(fallback.get("label") or "Provider")
        print(f"tallybar: {label} error: {scrub_credentials(str(exc))[:160]}", file=sys.stderr)
        result = dict(fallback)
        result.update(status="api-error", message=f"Couldn't load {label} usage — try again soon.")
        return result
