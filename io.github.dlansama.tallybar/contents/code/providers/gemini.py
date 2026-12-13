"""Gemini provider: gemini.google.com usage scrape and Google One AI credits."""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from accounting import (
    compact_token_count,
    now_iso,
)
from cookies import BrowserCookie, cookiejar_for_domains, has_session_cookies
from http_helpers import HttpsKeepAliveSession, http_text, scrub_credentials
from io_helpers import atomic_write_text
from parsers import (
    fresh_credit_balance,
    parse_batchexecute_payload,
    parse_gemini_usage_info,
    parse_google_one_credits,
    relative_reset,
)


def _is_timeout_exc(exc: Exception) -> bool:
    """True for a socket/connect timeout (incl. one wrapped in urllib.error.URLError),
    so an in-fetch timeout is labelled status='timeout' rather than 'api-error'."""
    import urllib.error
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, urllib.error.URLError) and isinstance(getattr(exc, "reason", None), TimeoutError)


GEMINI_DOMAINS = ("gemini.google.com", "google.com", "accounts.google.com")
GEMINI_PRIMARY_DOMAINS = ("gemini.google.com",)
GEMINI_USAGE_URL = "https://gemini.google.com/usage"
GEMINI_BATCH_URL = "https://gemini.google.com/_/BardChatUi/data/batchexecute"
GEMINI_USAGE_INFO_RPC = "jSf9Qc"  # BardFrontendService.GetUsageInfo
GOOGLE_ONE_DOMAINS = ("one.google.com", "google.com", "accounts.google.com")
GOOGLE_ONE_PRIMARY_DOMAINS = ("one.google.com",)
GOOGLE_ONE_ACTIVITY_URL = "https://one.google.com/ai/activity"
GOOGLE_ONE_BATCH_URL = "https://one.google.com/_/SubscriptionsManagementUi/data/batchexecute"
GOOGLE_ONE_CREDITS_RPC = "DrWK4"


# ---------------------------------------------------------------------------
# Batchexecute RPC token cache (shared by Gemini and Google One)
#
# Both the Gemini /usage and Google One /ai/activity fetches are 2 round-trips: a GET of an
# HTML page ONLY to scrape three batchexecute tokens (at=SNlM0e / bl=cfb2h / sid=FdrFJe), then
# the POST RPC that returns the actual metered data. Those tokens are session-stable, so
# caching them lets a warm refresh skip the HTML GET and go straight to the live POST (measured
# ~0.3-0.6s saved per fetch). ONLY the tokens are cached — the metered data is always fetched
# live via the POST — and a stale token just fails/empties the POST and silently falls back to
# the full HTML scrape, so the displayed numbers can never be stale or wrong. The two pages
# carry different bl/sid (different web apps: BardChatUi vs SubscriptionsManagementUi), so each
# provider keeps its own cache file. 0600 atomic write (the tokens are session secrets).
# ---------------------------------------------------------------------------

_BATCH_TOKEN_TTL = 1800.0
_GEMINI_TOKEN_CACHE = Path.home() / ".tallybar" / "cache" / "gemini_tokens.json"
_GOOGLE_ONE_TOKEN_CACHE = Path.home() / ".tallybar" / "cache" / "google_one_tokens.json"


def _load_cached_batch_tokens(cache_path: Path) -> tuple[str, str, str] | None:
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    ts, at, bl, sid = data.get("ts"), data.get("at"), data.get("bl"), data.get("sid")
    if not (isinstance(ts, (int, float)) and at and bl and sid):
        return None
    if time.time() - ts > _BATCH_TOKEN_TTL:
        return None
    return str(at), str(bl), str(sid)


def _save_cached_batch_tokens(cache_path: Path, at: str, bl: str, sid: str) -> None:
    try:
        atomic_write_text(cache_path,
                          json.dumps({"at": at, "bl": bl, "sid": sid, "ts": time.time()}))
    except OSError:
        pass  # regenerable cache — a failed write just means a full scrape next run


def _load_gemini_tokens() -> tuple[str, str, str] | None:
    return _load_cached_batch_tokens(_GEMINI_TOKEN_CACHE)


def _save_gemini_tokens(at: str, bl: str, sid: str) -> None:
    _save_cached_batch_tokens(_GEMINI_TOKEN_CACHE, at, bl, sid)


def _fetch_batchexecute_via_post(
    jar: Any,
    timeout: float,
    at: str,
    bl: str,
    sid: str,
    *,
    rpc_id: str,
    post_fn: Callable[[Any, float, str, str, str, str], tuple[int, str]],
    parse_fn: Callable[[Any], Any],
) -> Any:
    """POST a batchexecute RPC with the given tokens and return the parsed value, or None
    if the call didn't cleanly yield data (non-2xx, unparseable, or transport error). The
    cached fast path treats an invalid result as 'fall back to the full HTML scrape', so a
    stale/expired token never surfaces as a wrong or empty error."""
    try:
        rpc_status, text = post_fn(jar, timeout, rpc_id, at, bl, sid)
        if rpc_status < 200 or rpc_status >= 300:
            return None
        return parse_fn(parse_batchexecute_payload(text, rpc_id))
    except Exception:
        return None


def extract_embedded_config_value(html: str, key: str) -> str | None:
    patterns = [
        rf'"{re.escape(key)}":"((?:\\.|[^"\\])*)"',
        rf'\["{re.escape(key)}","((?:\\.|[^"\\])*)"\]',
    ]
    # Add semantic fallbacks for Google WIZ keys in case they are renamed.
    if key == "SNlM0e":  # API token
        patterns.append(r'"\w{6}":"(A[0-9a-zA-Z_-]{50,150}:[0-9]{13})"')
    elif key == "cfb2h": # Build label
        patterns.append(r'"\w{5}":"(boq_[0-9a-zA-Z_-]+)"')
    elif key == "FdrFJe": # Session ID
        patterns.append(r'"\w{6}":"([-0-9a-zA-Z]+:[0-9]+)"')

    for pattern in patterns:
        match = re.search(pattern, html)
        if not match:
            continue
        raw = match.group(1)
        try:
            return json.loads(f'"{raw}"')
        except Exception:
            return raw
    return None


_SIGNIN_URL_RE = re.compile(r"accounts\.google\.com/(?:v3/signin|ServiceLogin|AccountChooser)")
_SIGNIN_FULL_URL_RE = re.compile(
    r"https://accounts\.google\.com/(?:v3/signin|ServiceLogin|AccountChooser)[^\s\"'\\<>]*"
)
GEMINI_SIGNIN_FALLBACK = "https://gemini.google.com"


def _extract_signin_url(html: str) -> str:
    """The concrete sign-in URL embedded in the logged-out Google shell, or the Gemini
    home fallback. Trims a trailing HTML-escaped '\\u003d' etc. by stopping at the first
    quote/space (handled by the regex character class)."""
    match = _SIGNIN_FULL_URL_RE.search(html or "")
    return match.group(0) if match else GEMINI_SIGNIN_FALLBACK


def _looks_signed_out(html: str, at: str | None, bl: str | None, sid: str | None) -> bool:
    """The logged-OUT shell of a Google WIZ app: the page still renders (build label
    ``cfb2h`` and session id ``FdrFJe`` embedded) but the auth token ``SNlM0e`` is absent
    and a sign-in URL is present. Distinguishes 'cookies no longer authenticate — sign back
    in' (actionable) from a genuine page-shape regression (tokens gone wholesale). Safe
    against false positives on logged-in pages: those carry SNlM0e, so this is never reached."""
    return not at and bool(bl) and bool(sid) and bool(_SIGNIN_URL_RE.search(html))


def _post_batchexecute(
    batch_url: str,
    jar: Any,
    timeout: float,
    *,
    rpc_id: str,
    at: str,
    bl: str,
    sid: str,
    source_path: str,
    origin: str,
    referer: str,
    rpc_payload: str,
    rpc_tag: str,
    extra_params: dict[str, str] | None = None,
) -> tuple[int, str]:
    query: dict[str, str] = {
        "rpcids": rpc_id,
        "source-path": source_path,
        "bl": bl,
        "f.sid": sid,
        "hl": "en",
    }
    if extra_params:
        query.update(extra_params)
    query["_reqid"] = str(int(time.time()) % 900_000 + 100_000)
    query["rt"] = "c"
    params = urllib.parse.urlencode(query)
    f_req = json.dumps([[[rpc_id, rpc_payload, None, rpc_tag]]], separators=(",", ":"))
    body = urllib.parse.urlencode({"f.req": f_req, "at": at}).encode("utf-8")
    return http_text(
        f"{batch_url}?{params}",
        jar,
        timeout,
        method="POST",
        body=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "Origin": origin,
            "Referer": referer,
            "X-Same-Domain": "1",
        },
    )


def post_gemini_batchexecute(
    jar: Any,
    timeout: float,
    rpc_id: str,
    at: str,
    bl: str,
    sid: str,
) -> tuple[int, str]:
    return _post_batchexecute(
        GEMINI_BATCH_URL,
        jar,
        timeout,
        rpc_id=rpc_id,
        at=at,
        bl=bl,
        sid=sid,
        source_path="/usage",
        origin="https://gemini.google.com",
        referer=GEMINI_USAGE_URL,
        rpc_payload="[]",
        rpc_tag="generic",
    )


def _gemini_ok_result(result: dict[str, Any], limits: list[dict[str, Any]]) -> dict[str, Any]:
    result.pop("messageKey", None)
    result.update(
        status="ok",
        message="Read Gemini usage",
        limits=limits,
    )
    return result


def _run_batchexecute_provider(
    cookies: list[BrowserCookie],
    timeout: float,
    *,
    result: dict[str, Any],
    domains: tuple[str, ...],
    page_url: str,
    rpc_id: str,
    service_name: str,
    page_label: str,
    rpc_label: str,
    signin_host: str,
    parse_error_prefix: str,
    empty_message: str,
    load_tokens_fn: Callable[[], tuple[str, str, str] | None],
    save_tokens_fn: Callable[[str, str, str], None],
    post_fn: Callable[[Any, float, str, str, str, str], tuple[int, str]],
    parse_fn: Callable[[Any], Any],
    is_valid_fn: Callable[[Any], bool],
    build_ok_fn: Callable[[dict[str, Any], Any], dict[str, Any]],
    signin_fallback_url: str | None = None,
    plain_messages: dict[str, str] | None = None,
    pinned_store: tuple[str, str] | None = None,
    preferred_profile: str | None = None,
    primary_domains: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    plain = plain_messages or {}
    if not has_session_cookies(
        cookies,
        domains,
        pinned_store=pinned_store,
        preferred_profile=preferred_profile,
        primary_domains=primary_domains,
    ):
        return result

    jar = cookiejar_for_domains(
        cookies,
        domains,
        pinned_store=pinned_store,
        preferred_profile=preferred_profile,
        primary_domains=primary_domains,
    )

    with HttpsKeepAliveSession(jar=jar):
        cached = load_tokens_fn()
        if cached is not None:
            cached_data = _fetch_batchexecute_via_post(
                jar, timeout, *cached, rpc_id=rpc_id, post_fn=post_fn, parse_fn=parse_fn
            )
            if is_valid_fn(cached_data):
                return build_ok_fn(result, cached_data)

        try:
            status, html = http_text(
                page_url,
                jar,
                timeout,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
        except Exception as exc:
            if _is_timeout_exc(exc):
                result.update(status="timeout", message=f"{service_name} request timed out", messageKey="timeout")
            else:
                result.update(
                    status="api-error",
                    message=plain.get("unreachable") or scrub_credentials(str(exc))[:160],
                    messageKey="unreachable",
                )
            return result
        if status == 401 or status == 403:
            result.update(
                status="unauthorized",
                message=plain.get("unauthorized") or f"{service_name} rejected session cookies ({status})",
                messageKey="unauthorized",
            )
            if signin_fallback_url is not None:
                result["actionUrl"] = signin_fallback_url
            return result
        if status < 200 or status >= 300:
            result.update(
                status="api-error",
                message=plain.get("http-error") or f"{page_label} returned HTTP {status}",
                messageKey="service-unavailable",
            )
            return result

        at = extract_embedded_config_value(html, "SNlM0e")
        bl = extract_embedded_config_value(html, "cfb2h")
        sid = extract_embedded_config_value(html, "FdrFJe")
        if not at or not bl or not sid:
            if _looks_signed_out(html, at, bl, sid):
                result.update(
                    status="unauthorized",
                    message=f"Google session signed out — sign in to {signin_host} in your browser",
                    messageKey="google-signed-out",
                )
                if signin_fallback_url is not None:
                    result["actionUrl"] = _extract_signin_url(html)
            else:
                result.update(
                    status="api-empty",
                    message=plain.get("page-empty") or f"{page_label} loaded without required RPC tokens",
                    messageKey="page-empty",
                )
            return result

        try:
            rpc_status, text = post_fn(jar, timeout, rpc_id, at, bl, sid)
        except Exception as exc:
            if _is_timeout_exc(exc):
                result.update(status="timeout", message=f"{service_name} request timed out", messageKey="timeout")
            else:
                result.update(
                    status="api-error",
                    message=plain.get("unreachable") or scrub_credentials(str(exc))[:160],
                    messageKey="unreachable",
                )
            return result
        if rpc_status == 401 or rpc_status == 403:
            result.update(
                status="unauthorized",
                message=plain.get("unauthorized") or f"{rpc_label} rejected session cookies ({rpc_status})",
                messageKey="unauthorized",
            )
            if signin_fallback_url is not None:
                result["actionUrl"] = signin_fallback_url
            return result
        if rpc_status < 200 or rpc_status >= 300:
            result.update(
                status="api-error",
                message=plain.get("http-error") or f"{rpc_label} returned HTTP {rpc_status}",
                messageKey="service-unavailable",
            )
            return result

        try:
            payload = parse_batchexecute_payload(text, rpc_id)
            parsed = parse_fn(payload)
        except Exception as exc:
            result.update(
                status="api-error",
                message=plain.get("parse-error") or f"{parse_error_prefix}: {scrub_credentials(str(exc))[:120]}",
                messageKey="parse-error",
            )
            return result
        if not is_valid_fn(parsed):
            result.update(status="api-empty", message=empty_message, messageKey="no-usage-limits")
            return result

        save_tokens_fn(at, bl, sid)
        return build_ok_fn(result, parsed)


def run_gemini_web(
    cookies: list[BrowserCookie],
    timeout: float,
    pinned_store: tuple[str, str] | str | None = None,
    *,
    preferred_profile: str | None = None,
) -> dict[str, Any]:
    actual_pinned: tuple[str, str] | None = None
    actual_preferred: str | None = preferred_profile
    if isinstance(pinned_store, str):
        actual_preferred = pinned_store
    else:
        actual_pinned = pinned_store
    # gemini.google.com never returns the tier; apply_cost_summaries propagates it.
    # → tests/test_providers.py::test_gemini_web_result_never_carries_a_tier
    return _run_batchexecute_provider(
        cookies,
        timeout,
        result={
            "label": "Gemini",
            "status": "missing-cookies",
            "source": "gemini-web",
            "message": "No gemini.google.com browser session cookies",
            "messageKey": "missing-cookies",
            "limits": [],
        },
        domains=GEMINI_DOMAINS,
        pinned_store=actual_pinned,
        preferred_profile=actual_preferred,
        primary_domains=GEMINI_PRIMARY_DOMAINS,
        page_url=GEMINI_USAGE_URL,
        rpc_id=GEMINI_USAGE_INFO_RPC,
        service_name="Gemini",
        page_label="Gemini usage page",
        rpc_label="Gemini quota RPC",
        signin_host="gemini.google.com",
        parse_error_prefix="Gemini usage parse failed",
        empty_message="Gemini didn't return any usage limits",
        load_tokens_fn=_load_gemini_tokens,
        save_tokens_fn=_save_gemini_tokens,
        post_fn=post_gemini_batchexecute,
        parse_fn=parse_gemini_usage_info,
        is_valid_fn=bool,
        build_ok_fn=_gemini_ok_result,
        signin_fallback_url=GEMINI_SIGNIN_FALLBACK,
        plain_messages={
            "unreachable": "Couldn't reach Gemini",
            "unauthorized": "Gemini session expired — sign in to gemini.google.com in your browser",
            "http-error": "Gemini usage service is temporarily unavailable",
            "page-empty": "Couldn't read Gemini usage from the page",
            "parse-error": "Couldn't read Gemini usage response",
        },
    )


def post_google_one_batchexecute(
    jar: Any,
    timeout: float,
    rpc_id: str,
    at: str,
    bl: str,
    sid: str,
) -> tuple[int, str]:
    return _post_batchexecute(
        GOOGLE_ONE_BATCH_URL,
        jar,
        timeout,
        rpc_id=rpc_id,
        at=at,
        bl=bl,
        sid=sid,
        source_path="/ai/activity",
        origin="https://one.google.com",
        referer=GOOGLE_ONE_ACTIVITY_URL,
        rpc_payload="[null,[]]",
        rpc_tag="1",
        extra_params={
            "soc-app": "727",
            "soc-platform": "1",
            "soc-device": "1",
        },
    )


def _load_google_one_tokens() -> tuple[str, str, str] | None:
    return _load_cached_batch_tokens(_GOOGLE_ONE_TOKEN_CACHE)


def _save_google_one_tokens(at: str, bl: str, sid: str) -> None:
    _save_cached_batch_tokens(_GOOGLE_ONE_TOKEN_CACHE, at, bl, sid)


def _google_one_ok_result(result: dict[str, Any], credits: dict[str, Any]) -> dict[str, Any]:
    """Fill `result` with the ok creditBalance for a parsed `credits` dict (shared by the
    cached fast path and the full HTML-scrape path so both render identically)."""
    amount = credits["credits"]
    expiration = credits.get("expiration") or ""
    detail = f"Credits: {compact_token_count(amount)} available"
    if expiration:
        when = relative_reset(expiration)
        if when.startswith("Resets in "):
            when = when[len("Resets in "):]
        if when and when != "Reset due":
            detail += f" · expires in {when}"
    result.pop("messageKey", None)
    result.update(
        status="ok",
        message="Read one.google.com/ai/activity credit balance RPC",
        creditBalance={
            "label": "Credits",
            "amount": amount,
            "currency": "credits",
            "source": "google-one-ai",
            "detail": detail,
            "expiration": expiration,
            "fetchedAt": now_iso(),
        },
    )
    return result


# The Google One AI credit pool changes over hours/days. Re-fetching it every refresh means
# an authenticated one.google.com batchexecute RPC each cycle. Throttle it exactly like the Claude credit/overage GETs
# (claude.CREDIT_REFRESH_SECONDS): reuse the previous snapshot's balance when it was fetched
# less than this many seconds ago, skipping the RPC entirely.
GOOGLE_ONE_REFRESH_SECONDS = 300


def google_one_credit_fresh(prev: Any) -> dict[str, Any] | None:
    """Return the previous snapshot's Antigravity ``creditBalance`` iff it is the Google One
    AI credit pool (``source == "google-one-ai"``) and was fetched within
    ``GOOGLE_ONE_REFRESH_SECONDS`` — else None (stale/absent/other-source → re-fetch).

    ``prev`` is the previous snapshot's *antigravity* provider dict (the Google One balance
    lands there via ``apply_google_one_credits``)."""
    return fresh_credit_balance(prev, GOOGLE_ONE_REFRESH_SECONDS, source="google-one-ai")


def run_google_one_credits(
    cookies: list[BrowserCookie],
    timeout: float,
    pinned_store: tuple[str, str] | str | None = None,
    *,
    preferred_profile: str | None = None,
) -> dict[str, Any]:
    """Fetch the Google One AI credit balance via the DrWK4 batchexecute RPC.

    Returns a result dict whose ``creditBalance`` (when status is ``ok``) is the
    real Ultra/Pro AI credit pool, used to replace the misleading Code Assist
    "Pro" prompt/flow figures in the Antigravity section.
    """
    actual_pinned: tuple[str, str] | None = None
    actual_preferred: str | None = preferred_profile
    if isinstance(pinned_store, str):
        actual_preferred = pinned_store
    else:
        actual_pinned = pinned_store
    return _run_batchexecute_provider(
        cookies,
        timeout,
        result={
            "status": "missing-cookies",
            "source": "google-one-ai",
            "message": "No one.google.com browser session cookies",
            "messageKey": "missing-cookies",
            "creditBalance": None,
        },
        domains=GOOGLE_ONE_DOMAINS,
        pinned_store=actual_pinned,
        preferred_profile=actual_preferred,
        primary_domains=GOOGLE_ONE_PRIMARY_DOMAINS,
        page_url=GOOGLE_ONE_ACTIVITY_URL,
        rpc_id=GOOGLE_ONE_CREDITS_RPC,
        service_name="Google One",
        page_label="Google One activity page",
        rpc_label="Google One credits RPC",
        signin_host="one.google.com",
        parse_error_prefix="Google One credits parse failed",
        empty_message="Google One credits RPC returned no recognizable balance",
        load_tokens_fn=_load_google_one_tokens,
        save_tokens_fn=_save_google_one_tokens,
        post_fn=post_google_one_batchexecute,
        parse_fn=parse_google_one_credits,
        is_valid_fn=lambda v: v is not None,
        build_ok_fn=_google_one_ok_result,
    )



