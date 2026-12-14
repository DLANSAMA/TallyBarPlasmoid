"""Claude provider: browser-API path, the Claude Code sign-in (OAuth) fallback and the
statusLine fallback."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
from pathlib import Path
from typing import Any

from accounting import (
    missing_cookie_provider,
    now_iso,
)
from cookies import BrowserCookie, cookiejar_for_domains, has_session_cookies
from http.cookiejar import CookieJar

from http_helpers import HttpsKeepAliveSession, RETRY_AFTER_KEY, http_json_async
from parsers import (
    fresh_credit_balance,
    add_pace_detail,
    claude_org_ids,
    epoch_to_utc,
    CLAUDE_PLANS_WITHOUT_SESSION,
    claude_plan_name,
    parse_claude_credit_balance,
    parse_claude_tier,
    parse_claude_usage,
    relative_reset,
)


def _claude_oauth_block() -> dict[str, Any] | None:
    """The ``claudeAiOauth`` object of ``~/.claude/.credentials.json``, or None when the file
    is missing, unreadable or shaped otherwise. Callers read only the keys they need."""
    try:
        raw = (Path.home() / ".claude" / ".credentials.json").read_text(encoding="utf-8")
        oauth = json.loads(raw).get("claudeAiOauth")
    except Exception:
        return None
    return oauth if isinstance(oauth, dict) else None


def _oauth_plan_name(oauth: dict[str, Any]) -> str | None:
    # rateLimitTier first: subscriptionType "max" is both Max and Ultra since the rename.
    return claude_plan_name(oauth.get("rateLimitTier")) or claude_plan_name(oauth.get("subscriptionType")) or None


def claude_tier_from_credentials() -> str | None:
    """Best-effort, zero-network tier label from the Claude Code OAuth creds file
    (``claudeAiOauth.rateLimitTier`` or, as a fallback, ``subscriptionType``), mapped through
    the SAME ``claude_plan_name`` the /organizations API path uses so the display label
    matches (e.g. "default_claude_max_20x" → "Ultra"). Read-only; never logs the token.
    Any error (missing file / bad JSON / missing keys) → None."""
    oauth = _claude_oauth_block()
    return _oauth_plan_name(oauth) if oauth else None


CLAUDE_DOMAINS = ("claude.ai",)
CLAUDE_API_BASE = "https://claude.ai/api"
CLAUDE_ORGANIZATIONS_URL = f"{CLAUDE_API_BASE}/organizations"

# The prepaid-credit balance and the monthly overage spend cap change over hours/days.
# Re-fetching them every refresh is the bulk of the call volume that trips claude.ai's
# Cloudflare rate limiter. Throttle: reuse the previous snapshot's values when they were
# fetched less than this many seconds ago, skipping the two GETs entirely.
CREDIT_REFRESH_SECONDS = 300


def _credit_balance_fresh(prev: Any) -> dict[str, Any] | None:
    """Return the previous snapshot's Claude ``creditBalance`` iff it was fetched within
    ``CREDIT_REFRESH_SECONDS`` — else None (stale/absent → re-fetch). None-safe."""
    return fresh_credit_balance(prev, CREDIT_REFRESH_SECONDS)


# A usage_summary miss (404/410, or 200 with no limits) is remembered so each refresh skips
# an extra claude.ai GET (the call volume that trips Cloudflare); re-probe after this long.
# Transient answers (403/429/5xx, network errors) are never recorded.
# → tests/test_providers.py::test_usage_summary_404_is_remembered_and_skipped,
#   ::test_usage_summary_transient_error_is_not_remembered
USAGE_SUMMARY_RETRY_SECONDS = 24 * 3600
_USAGE_SUMMARY_GONE = (404, 410)


def _usage_summary_skip_since(prev: Any) -> str | None:
    """The previous snapshot's ``usageSummaryUnavailableSince`` while still inside the retry
    window (-> skip the probe and carry the stamp), else None (-> probe usage_summary)."""
    if not isinstance(prev, dict):
        return None
    since = prev.get("usageSummaryUnavailableSince")
    if not isinstance(since, str) or not since:
        return None
    try:
        ts = dt.datetime.fromisoformat(since)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.UTC)
    age = (dt.datetime.now(dt.UTC) - ts).total_seconds()
    return since if 0 <= age < USAGE_SUMMARY_RETRY_SECONDS else None


# A 429 from claude.ai (Cloudflare) stops every claude.ai call until its Retry-After passes,
# clamped to this range (default when the header is absent); polling through a 429 extends it.
# → tests/test_providers.py::test_claude_429_backs_off_until_retry_after
RATE_LIMIT_BACKOFF_SECONDS = 300
RATE_LIMIT_BACKOFF_RANGE = (60, 1800)


def _rate_limited_until(prev: Any, key: str = "rateLimitedUntil") -> dt.datetime | None:
    """The previous snapshot's ``key`` stamp while it is still in the future, else None."""
    if not isinstance(prev, dict):
        return None
    until = prev.get(key)
    if not isinstance(until, str) or not until:
        return None
    try:
        ts = dt.datetime.fromisoformat(until)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.UTC)
    now = dt.datetime.now(dt.UTC)
    if ts <= now or (ts - now).total_seconds() > RATE_LIMIT_BACKOFF_RANGE[1]:
        return None
    return ts


def _backoff_until(data: Any) -> dt.datetime:
    wait = data.get(RETRY_AFTER_KEY) if isinstance(data, dict) else None
    if not isinstance(wait, (int, float)):
        wait = RATE_LIMIT_BACKOFF_SECONDS
    lo, hi = RATE_LIMIT_BACKOFF_RANGE
    return dt.datetime.now(dt.UTC) + dt.timedelta(seconds=min(hi, max(lo, float(wait))))


def _rate_limited_message(until: dt.datetime, host: str = "claude.ai") -> str:
    return f"{host} is rate-limiting; retrying after {until.astimezone().strftime('%H:%M')}"


def _prev_monthly_limit(prev: Any) -> dict[str, Any] | None:
    """The previous snapshot's 'Monthly' (overage) limit row, if present — carried forward
    when the credit/overage GETs are throttled. None-safe."""
    if not isinstance(prev, dict):
        return None
    for lim in prev.get("limits") or []:
        if isinstance(lim, dict) and str(lim.get("label", "")).lower() == "monthly":
            return lim
    return None


# Claude Code statusLine capture (integrations/claude_code/statusline_capture.py)

# Written by the optional statusLine hook (Claude Code hands it the subscriber quota on every
# status update). Used only when the cookie path yields no limits, never over a live reading,
# which also carries the extra-usage rows this blob lacks.
# → tests/test_claude_statusline_fallback.py
CLAUDE_STATUSLINE_PATH = Path.home() / ".tallybar" / "claude_statusline.json"
# A capture only updates while Claude Code runs. Past this age it is ignored outright:
# the percentages only ever grow within a window, so a day-old reading is a misleading
# floor rather than a useful value. (Expired windows are dropped regardless — below.)
STATUSLINE_MAX_AGE_SECONDS = 6 * 3600
# Past this age the fallback is flagged ``stale`` (the UI's "(cached)" subtitle suffix).
STATUSLINE_STALE_AFTER_SECONDS = 900
_STATUSLINE_WINDOWS = (("five_hour", "Session", 300), ("seven_day", "Weekly", 10080))


def load_claude_statusline(path: Path | None = None) -> dict[str, Any] | None:
    """The raw statusLine capture ``{capturedAt, rateLimits}``, or None if absent/corrupt."""
    try:
        data = json.loads((path or CLAUDE_STATUSLINE_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("rateLimits"), dict):
        return None
    return data


def _parse_iso_utc(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=dt.UTC)


def claude_statusline_limits(capture: Any, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Session/Weekly limit rows from a statusLine capture — same shape parse_claude_usage
    emits (incl. pace detail). A window whose ``resetsAt`` has passed is DROPPED: it has
    reset since the capture, so its percentage no longer describes anything (Claude Code
    drops such windows from the blob itself). ``spend_limit`` is gateway-only and has no
    counterpart row in the cookie path, so it is not surfaced."""
    if not isinstance(capture, dict):
        return []
    windows = capture.get("rateLimits")
    if not isinstance(windows, dict):
        return []
    current = now or dt.datetime.now(dt.UTC)
    rows: list[dict[str, Any]] = []
    for key, label, window_minutes in _STATUSLINE_WINDOWS:
        w = windows.get(key)
        if not isinstance(w, dict):
            continue
        pct = w.get("usedPercent")
        resets = w.get("resetsAt")
        if not isinstance(pct, (int, float)) or isinstance(pct, bool):
            continue
        if not isinstance(resets, (int, float)) or isinstance(resets, bool) or resets <= 0:
            continue
        reset_at = epoch_to_utc(resets)
        if reset_at is None or reset_at <= current:
            continue
        reset_iso = reset_at.isoformat()
        rows.append(add_pace_detail({
            "label": label,
            "percent": max(0.0, min(100.0, float(pct))),
            "reset": relative_reset(reset_iso),
            "unit": "%",
        }, reset_iso, window_minutes))
    return rows


def apply_claude_statusline_fallback(provider: dict[str, Any], capture: Any,
                                     now: dt.datetime | None = None) -> dict[str, Any]:
    """Replace a Claude provider that produced no live limits with the statusLine reading.

    No-op when the provider has LIVE limits (a fresh cookie reading always wins), when the
    capture is missing/too old, or when every captured window has since reset. A provider
    that is itself a carried-forward last-good reading (``stale``) is replaced only if the
    capture is NEWER than that reading. The fallback is honest about its origin: source
    ``claude-statusline``, ``fetchedAt`` = the capture time, ``stale`` past 15 minutes."""
    if not isinstance(provider, dict):
        return provider
    if provider.get("limits") and not provider.get("stale"):
        return provider
    current = now or dt.datetime.now(dt.UTC)
    captured = _parse_iso_utc((capture or {}).get("capturedAt") if isinstance(capture, dict) else None)
    if captured is None:
        return provider
    age = (current - captured).total_seconds()
    if age < -60 or age > STATUSLINE_MAX_AGE_SECONDS:
        return provider
    if provider.get("stale"):
        carried = _parse_iso_utc(provider.get("staleAsOf"))
        if carried is not None and carried >= captured:
            return provider
    rows = claude_statusline_limits(capture, current)
    if not rows:
        return provider
    # Keep WHY the cookie path failed visible in the message — but not for a carried
    # reading (it didn't fail this run) or the --no-network "cookies-ready" state (no failure).
    original = str(provider.get("message") or provider.get("status") or "").strip()
    explain = original and not provider.get("stale") and provider.get("status") != "cookies-ready"
    result: dict[str, Any] = {
        "label": "Claude",
        "status": "ok",
        "source": "claude-statusline",
        "message": "Read Claude Code statusline quota" + (f" (claude.ai: {original})" if explain else ""),
        "limits": rows,
        "fetchedAt": captured.astimezone().isoformat(timespec="seconds"),
    }
    for key in ("accentColor", "tier", "creditBalance", "usageSummaryUnavailableSince"):
        if provider.get(key):
            result[key] = provider[key]
    if _rate_limited_until(provider) is not None:
        result["rateLimitedUntil"] = provider["rateLimitedUntil"]
    if "tier" not in result:
        disk_tier = claude_tier_from_credentials()
        if disk_tier:
            result["tier"] = disk_tier
    if age > STATUSLINE_STALE_AFTER_SECONDS:
        result["stale"] = True
        result["staleAsOf"] = result["fetchedAt"]
    return result


def read_claude_statusline_provider(
    capture: Any,
    accent_color: str = "#c07f63",
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Build a Claude provider reading directly from the statusLine capture (primary source mode)."""
    base: dict[str, Any] = {
        "label": "Claude",
        "status": "not-running",
        "source": "claude-statusline",
        "message": "No Claude Code statusLine capture found — configure the hook in Settings and run Claude Code.",
        "messageKey": "claude-statusline-missing",
        "limits": [],
        "accentColor": accent_color,
    }
    disk_tier = claude_tier_from_credentials()
    if disk_tier:
        base["tier"] = disk_tier
    if not isinstance(capture, dict):
        return base
    current = now or dt.datetime.now(dt.UTC)
    captured = _parse_iso_utc(capture.get("capturedAt"))
    if captured is None:
        base.update(
            status="api-empty",
            message="Claude Code statusLine capture has no valid timestamp — run Claude Code to refresh it.",
            messageKey="claude-statusline-invalid-timestamp",
        )
        return base
    age = (current - captured).total_seconds()
    if age < -60 or age > STATUSLINE_MAX_AGE_SECONDS:
        base.update(
            status="api-empty",
            message="Claude Code statusLine capture has expired — run Claude Code to refresh it.",
            messageKey="claude-statusline-expired",
        )
        return base
    rows = claude_statusline_limits(capture, current)
    if not rows:
        base.update(
            status="api-empty",
            message="Claude Code statusLine windows have reset — run Claude Code to refresh them.",
            messageKey="claude-statusline-reset",
        )
        return base
    result: dict[str, Any] = {
        "label": "Claude",
        "status": "ok",
        "source": "claude-statusline",
        "message": "Read Claude Code statusline quota",
        "limits": rows,
        "fetchedAt": captured.astimezone().isoformat(timespec="seconds"),
        "accentColor": accent_color,
    }
    if disk_tier:
        result["tier"] = disk_tier
    if age > STATUSLINE_STALE_AFTER_SECONDS:
        result["stale"] = True
        result["staleAsOf"] = result["fetchedAt"]
    return result


# Claude Code sign-in (OAuth) fallback

# Claude Code keeps an access token for the subscriber's account in ~/.claude/.credentials.json
# and renews it itself. Used only when the cookie path has no live limits, so a user with no
# browser cookie (or a locked KWallet) still gets the numbers. The token is NEVER renewed here
# and the refresh token is never read: only Claude Code renews the sign-in, so this works while
# its token is valid and the other routes cover the rest. Nothing from the request (token,
# headers, response body, exception text) reaches a message or diagnostic.
# → tests/test_claude_oauth.py
CLAUDE_OAUTH_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_OAUTH_BETA = "oauth-2025-04-20"
OAUTH_TOKEN_EXPIRY_MARGIN_SECONDS = 60
OAUTH_RATE_LIMIT_KEY = "oauthRateLimitedUntil"
_OAUTH_RENEW_MESSAGE = "Claude Code sign-in expired; open Claude Code to renew it"
# Stamps of the cookie path that must outlive a replacement of its result: dropping
# rateLimitedUntil would make the next refresh poll claude.ai through its own 429.
_COOKIE_PATH_STAMPS = ("rateLimitedUntil", "usageSummaryUnavailableSince", "creditBalance")


def _access_token(oauth: dict[str, Any], now: dt.datetime) -> str | None:
    """The stored access token, or None when absent or within the expiry margin of its end."""
    token = oauth.get("accessToken")
    expires_ms = oauth.get("expiresAt")
    if not isinstance(token, str) or not token:
        return None
    if isinstance(expires_ms, bool) or not isinstance(expires_ms, (int, float)):
        return None
    if expires_ms / 1000.0 - now.timestamp() <= OAUTH_TOKEN_EXPIRY_MARGIN_SECONDS:
        return None
    return token


def claude_needs_oauth(provider: Any) -> bool:
    """True when the Claude provider has no live limits (none, or only a carried last-good one)."""
    return isinstance(provider, dict) and not (provider.get("limits") and not provider.get("stale"))


async def run_claude_oauth(timeout: float, prev: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read the Claude limits with the Claude Code sign-in. ``{}`` when this machine has no
    Claude Code sign-in at all (nothing to try); otherwise a provider-shaped reading whose
    ``status`` is ok, unauthorized, api-error or timeout."""
    oauth = _claude_oauth_block()
    if oauth is None or not isinstance(oauth.get("accessToken"), str) or not oauth["accessToken"]:
        return {}
    result: dict[str, Any] = {"label": "Claude", "source": "claude-oauth", "limits": []}
    tier = _oauth_plan_name(oauth)
    if tier:
        result["tier"] = tier
    limited_until = _rate_limited_until(prev, OAUTH_RATE_LIMIT_KEY)
    if limited_until is not None:
        result.update(status="api-error", message=_rate_limited_message(limited_until, "Claude usage API"),
                      **{OAUTH_RATE_LIMIT_KEY: prev[OAUTH_RATE_LIMIT_KEY]})  # type: ignore[index]
        return result
    token = _access_token(oauth, dt.datetime.now(dt.UTC))
    if token is None:
        result.update(status="unauthorized", message=_OAUTH_RENEW_MESSAGE, messageKey="claude-oauth-expired")
        return result
    try:
        status, data = await http_json_async(
            CLAUDE_OAUTH_USAGE_URL, CookieJar(), timeout,
            headers={"Authorization": f"Bearer {token}", "anthropic-beta": CLAUDE_OAUTH_BETA},
        )
    except Exception as exc:
        import urllib.error
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, TimeoutError):
            result.update(status="timeout", message="Claude usage API request timed out", messageKey="timeout")
        else:
            result.update(status="api-error", message="Claude usage API request failed", messageKey="unreachable")
        return result
    if status in (401, 403):
        result.update(status="unauthorized", message=_OAUTH_RENEW_MESSAGE, messageKey="claude-oauth-expired")
    elif status == 429:
        until = _backoff_until(data)
        result.update(status="api-error", message=_rate_limited_message(until, "Claude usage API"),
                      **{OAUTH_RATE_LIMIT_KEY: until.isoformat(timespec="seconds")})
    elif status < 200 or status >= 300:
        result.update(status="api-error", message="Claude usage service is temporarily unavailable",
                      messageKey="service-unavailable")
    else:
        limits = parse_claude_usage(data, tier not in CLAUDE_PLANS_WITHOUT_SESSION)
        if limits:
            result.update(status="ok", message="Read Claude Code sign-in quota", limits=limits,
                          fetchedAt=now_iso())
            result.pop("messageKey", None)
        else:
            result.update(status="api-empty", message="Claude usage API returned no recognizable limits",
                          messageKey="no-usage-limits")
    return result


def apply_claude_oauth_fallback(provider: dict[str, Any], oauth: dict[str, Any]) -> dict[str, Any]:
    """Merge a ``run_claude_oauth`` reading into a Claude provider that has no live limits.

    A good reading replaces the provider (a carried last-good one included) and keeps the
    cookie path's own stamps. A failed one never hides what the cookie path reported, with two
    exceptions: its rate-limit stamp is kept, and when there are no browser cookies at all the
    expired Claude Code sign-in is the actionable fact (an unlock or sign-in prompt for a
    locked wallet or a rejected session would still be right)."""
    if not isinstance(provider, dict) or not oauth or not claude_needs_oauth(provider):
        return provider
    if oauth.get("status") == "ok":
        original = str(provider.get("message") or provider.get("status") or "").strip()
        explain = original and not provider.get("stale") and provider.get("status") != "cookies-ready"
        result: dict[str, Any] = {
            **{k: oauth[k] for k in ("label", "status", "source", "limits", "fetchedAt")},
            "message": oauth["message"] + (f" (claude.ai: {original})" if explain else ""),
        }
        for key in ("accentColor", "tier"):
            if provider.get(key) or oauth.get(key):
                result[key] = provider.get(key) or oauth.get(key)
        for key in _COOKIE_PATH_STAMPS:
            if provider.get(key):
                result[key] = provider[key]
        return result
    if oauth.get("status") == "unauthorized" and provider.get("status") == "missing-cookies":
        merged = {**provider, "status": "unauthorized", "message": oauth["message"], "signInHint": "terminal"}
        if oauth.get("messageKey"):
            merged["messageKey"] = oauth["messageKey"]
        else:
            merged.pop("messageKey", None)
        return merged
    if oauth.get(OAUTH_RATE_LIMIT_KEY):
        return {**provider, OAUTH_RATE_LIMIT_KEY: oauth[OAUTH_RATE_LIMIT_KEY]}
    return provider


_FAILED = 0
_FAILED_TIMEOUT = -1


def _is_timeout(exc: BaseException) -> bool:
    import urllib.error
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError)


async def _claude_get(url: str, jar: Any, timeout: float) -> tuple[int, Any]:
    """GET + JSON-decode, returning (status, data); a transport failure returns
    (_FAILED or _FAILED_TIMEOUT, None) instead of raising, so one endpoint's error does not
    abort the concurrent per-org batch."""
    try:
        return await http_json_async(url, jar, timeout)
    except Exception as exc:
        return (_FAILED_TIMEOUT if _is_timeout(exc) else _FAILED, None)


def _transient_usage_status(code: int) -> bool:
    return code in (_FAILED, _FAILED_TIMEOUT, 403, 429, 401) or code >= 500


async def run_claude_api(
    cookies: list[BrowserCookie],
    timeout: float,
    prev: dict[str, Any] | None = None,
    pinned_store: tuple[str, str] | None = None,
    preferred_profile: str | None = None,
) -> dict[str, Any]:
    domains = CLAUDE_DOMAINS
    if not has_session_cookies(
        cookies,
        domains,
        pinned_store=pinned_store,
        preferred_profile=preferred_profile,
    ):
        return missing_cookie_provider("Claude")
    jar = cookiejar_for_domains(
        cookies,
        domains,
        pinned_store=pinned_store,
        preferred_profile=preferred_profile,
    )
    # Zero-network fallback tier from the local OAuth creds file (read once). Stamped
    # onto the base result so EVERY degraded/early return (timeout, api-error,
    # unauthorized, api-empty) still shows a tier; the /organizations API result
    # (parse_claude_tier) overrides it on the success path when present.
    disk_tier = claude_tier_from_credentials()
    result: dict[str, Any] = {
        "label": "Claude",
        "status": "api-empty",
        "source": "browser-api",
        "message": "Cookies found, no usage fields returned",
        "limits": [],
    }
    if disk_tier:
        result["tier"] = disk_tier
    limited_until = _rate_limited_until(prev)
    if limited_until is not None:
        result.update(status="api-error", message=_rate_limited_message(limited_until),
                      rateLimitedUntil=prev["rateLimitedUntil"])  # type: ignore[index]
        return result
    with HttpsKeepAliveSession(jar=jar):
        try:
            status, data = await http_json_async(CLAUDE_ORGANIZATIONS_URL, jar, timeout)
        except Exception as exc:
            if _is_timeout(exc):
                result.update(status="timeout", message="Claude request timed out", messageKey="timeout")
            else:
                result.update(status="api-error", message="Couldn't reach Claude", messageKey="unreachable")
            return result
        if status == 401 or status == 403:
            # Surface a sign-in URL so the UI's error state is clickable.
            result.update(status="unauthorized", message="Claude session expired — sign in to claude.ai in your browser",
                          messageKey="unauthorized", actionUrl="https://claude.ai")
            return result
        if status == 429:
            until = _backoff_until(data)
            result.update(status="api-error", message=_rate_limited_message(until),
                          rateLimitedUntil=until.isoformat(timespec="seconds"))
            return result
        if status < 200 or status >= 300:
            result.update(status="api-error", message="Claude usage service is temporarily unavailable",
                          messageKey="service-unavailable")
            return result

        tier = parse_claude_tier(data) or disk_tier
        if tier:
            result["tier"] = tier
        session_window = tier not in CLAUDE_PLANS_WITHOUT_SESSION

        limits: list[dict[str, Any]] = []
        credit_balance: dict[str, Any] | None = None
        overage_limit: dict[str, Any] | None = None

        carried_credit = _credit_balance_fresh(prev)
        carried_monthly = _prev_monthly_limit(prev) if carried_credit is not None else None
        skip_credit_calls = carried_credit is not None
        if skip_credit_calls:
            credit_balance = carried_credit
            overage_limit = carried_monthly

        summary_skip_since = _usage_summary_skip_since(prev)
        summary_unavailable_since: str | None = summary_skip_since

        usage_failure: tuple[int, Any] | None = None
        for org_id in claude_org_ids(data):
            base = f"{CLAUDE_ORGANIZATIONS_URL}/{org_id}"
            # usage_summary is the PREFERRED source; only fetch the (heavier) /usage endpoint when
            # usage_summary produced no limits. Sequentialized (not gathered): Claude's ~0.9s
            # latency against a 12s budget makes the extra round-trip free, and it saves one GET
            # every refresh where usage_summary succeeds. The credit/overage GETs are fired
            # concurrently WITH usage_summary only when not throttled.
            extra_calls = []
            if not skip_credit_calls:
                extra_calls = [
                    _claude_get(f"{base}/prepaid/credits", jar, timeout),
                    _claude_get(f"{base}/overage_spend_limit", jar, timeout),
                ]
            summary: tuple[int, Any] | None = None
            if summary_skip_since is None:
                results = await asyncio.gather(_claude_get(f"{base}/usage_summary", jar, timeout), *extra_calls)
                summary, rest = results[0], list(results[1:])
            else:
                rest = list(await asyncio.gather(*extra_calls)) if extra_calls else []

            if not skip_credit_calls:
                cr, ov = rest[0], rest[1]
                if credit_balance is None and cr[0] == 200:
                    credit_balance = parse_claude_credit_balance(cr[1])
                    if credit_balance is not None:
                        credit_balance["fetchedAt"] = now_iso()
                    else:
                        # 200 but no parseable balance (no prepaid credits): stamp an
                        # amount-less sentinel so _credit_balance_fresh still throttles the
                        # GETs. The UI shows a credit row only when amount > 0
                        # (accounting.limits._extra_usage_detail), so it renders nothing.
                        credit_balance = {"fetchedAt": now_iso()}

                # Upstream Swift fetches a dedicated endpoint for the Extra-usage spend cap.
                # See ClaudeWebAPIFetcher.fetch / parseOverageSpendLimit.
                if overage_limit is None and ov[0] == 200 and isinstance(ov[1], dict):
                    if ov[1].get("is_enabled") is True or ov[1].get("isEnabled") is True:
                        parsed = parse_claude_usage({"extra_usage": ov[1]})
                        if parsed:
                            overage_limit = parsed[0]

            org_limits: list[dict[str, Any]] = []
            if summary is not None and summary[0] == 200:
                org_limits = parse_claude_usage(summary[1], session_window)
            if summary is not None:
                if org_limits:
                    summary_unavailable_since = None
                elif (summary[0] in _USAGE_SUMMARY_GONE or summary[0] == 200) and summary_unavailable_since is None:
                    summary_unavailable_since = now_iso()
            if not org_limits:
                usage = await _claude_get(f"{base}/usage", jar, timeout)
                if usage[0] == 200:
                    org_limits = parse_claude_usage(usage[1], session_window)
                elif _transient_usage_status(usage[0]):
                    usage_failure = usage
                if not org_limits and usage_failure is None and summary is not None \
                        and _transient_usage_status(summary[0]) and usage[0] in _USAGE_SUMMARY_GONE:
                    usage_failure = summary
            if org_limits:
                limits = org_limits
                break
    if not limits:
        limits = parse_claude_usage(data)
    if overage_limit is not None and not any(
        str(l.get("label", "")).lower() == "monthly" for l in limits
    ):
        limits.append(overage_limit)
    if credit_balance is not None:
        result["creditBalance"] = credit_balance
    if summary_unavailable_since:
        result["usageSummaryUnavailableSince"] = summary_unavailable_since
    if not limits and usage_failure is not None:
        code, body = usage_failure
        if code == _FAILED_TIMEOUT:
            result.update(status="timeout", message="Claude request timed out", messageKey="timeout")
        elif code == 429:
            until = _backoff_until(body)
            result.update(status="api-error", message=_rate_limited_message(until),
                          rateLimitedUntil=until.isoformat(timespec="seconds"))
        elif code in (401, 403):
            result.update(status="unauthorized", message="Claude session expired — sign in to claude.ai in your browser",
                          messageKey="unauthorized", actionUrl="https://claude.ai")
        else:
            result.update(
                status="api-error",
                message="Couldn't reach Claude" if code == _FAILED else "Claude usage service is temporarily unavailable",
                messageKey="unreachable" if code == _FAILED else "service-unavailable",
            )
        return result
    result.update(
        status="ok" if limits else "api-empty",
        message="Usage API returned data" if limits else "Claude didn't return any usage limits",
        limits=limits,
    )
    if limits:
        result.pop("messageKey", None)
    else:
        result["messageKey"] = "no-usage-limits"
    return result



