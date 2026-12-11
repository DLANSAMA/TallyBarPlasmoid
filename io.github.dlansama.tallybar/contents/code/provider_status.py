"""Concurrent cached status-page poller for TallyBar's seven providers.

Fetches public JSON status feeds from five uncredentialed HTTPS hosts (zero cookies,
zero Authorization headers), caches normalized results in
``~/.tallybar/provider_status_cache.json`` with a 5-minute TTL, and maps each host's
active incident onto the corresponding TallyBar provider keys.

Python 3.11+ stdlib only. Blocking HTTP calls run on daemon threads via
``io_helpers.to_daemon_thread`` so a stuck endpoint or DNS lookup never stalls the
one-shot backend's exit.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Any

from http_helpers import _HttpsOnlyRedirects, _require_https, scrub_credentials
from io_helpers import atomic_write_text, to_daemon_thread

STATUS_CACHE_PATH = Path.home() / ".tallybar" / "provider_status_cache.json"
STATUS_CACHE_VERSION = 1
STATUS_CACHE_TTL = 300.0
# A failing host is retried at most this often; its last error is still reported meanwhile.
STATUS_FAILURE_TTL = 600.0
STATUS_FETCH_TIMEOUT = 3.0
MAX_STATUS_BODY_BYTES = 2_000_000
_FUTURE_STAMP_TOLERANCE_SECONDS = 60.0

GOOGLE_GEMINI_PRODUCT_ID = "npdyhgECDJ6tB66MxXyo"
GOOGLE_STATUS_DASHBOARD_BASE = "https://www.google.com/appsstatus/dashboard/"

# Each entry maps one public status host to its feed URL, parser kind, canonical
# fallback URL, and the TallyBar provider key(s) it covers.
STATUS_FEEDS: tuple[dict[str, Any], ...] = (
    {
        "host": "status.claude.com",
        "feed_url": "https://status.claude.com/api/v2/summary.json",
        "page_url": "https://status.claude.com/",
        "allowed_hosts": ("status.claude.com", "stspg.io"),
        "kind": "statuspage",
        "providers": ("claude",),
    },
    {
        "host": "status.openai.com",
        "feed_url": "https://status.openai.com/api/v2/summary.json",
        "page_url": "https://status.openai.com/",
        "allowed_hosts": ("status.openai.com", "stspg.io"),
        "kind": "statuspage",
        "providers": ("codex",),
    },
    {
        "host": "www.google.com",
        "feed_url": "https://www.google.com/appsstatus/dashboard/incidents.json",
        "page_url": f"{GOOGLE_STATUS_DASHBOARD_BASE}products/{GOOGLE_GEMINI_PRODUCT_ID}/history",
        "allowed_hosts": ("www.google.com",),
        "kind": "google_apps",
        "providers": ("gemini", "antigravity"),
    },
    {
        "host": "www.githubstatus.com",
        "feed_url": "https://www.githubstatus.com/api/v2/summary.json",
        "page_url": "https://www.githubstatus.com/",
        "allowed_hosts": ("www.githubstatus.com", "stspg.io"),
        "kind": "statuspage",
        "providers": ("copilot",),
        "component_names": ("copilot",),
    },
    {
        "host": "status.cursor.com",
        "feed_url": "https://status.cursor.com/api/v2/summary.json",
        "page_url": "https://status.cursor.com/",
        "allowed_hosts": ("status.cursor.com", "stspg.io"),
        "kind": "statuspage",
        "providers": ("cursor",),
    },
)

_LEVEL_RANK: dict[str, int] = {
    "maintenance": 1,
    "minor": 2,
    "major": 3,
    "critical": 4,
}

_COMPONENT_STATUS_LEVEL: dict[str, str] = {
    "under_maintenance": "maintenance",
    "degraded_performance": "minor",
    "partial_outage": "major",
    "major_outage": "critical",
}

_COMPONENT_STATUS_LABEL: dict[str, str] = {
    "under_maintenance": "Under Maintenance",
    "degraded_performance": "Degraded Performance",
    "partial_outage": "Partial Outage",
    "major_outage": "Major Outage",
}


def _matching_feeds(providers: Collection[str] | None) -> tuple[dict[str, Any], ...]:
    if providers is None:
        return STATUS_FEEDS
    provider_set = set(providers)
    if not provider_set:
        return ()
    return tuple(
        feed for feed in STATUS_FEEDS
        if any(provider_key in provider_set for provider_key in feed["providers"])
    )


def has_status_feeds(providers: Collection[str] | None) -> bool:
    """Return True if at least one feed in ``STATUS_FEEDS`` covers ``providers``."""
    return bool(_matching_feeds(providers))


def _clean_text(value: Any, *, max_len: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:max_len]


def _default_allowed_hosts(fallback_url: str, *, include_stspg: bool = False) -> tuple[str, ...]:
    hosts: list[str] = []
    if isinstance(fallback_url, str) and fallback_url.strip():
        try:
            host = (urllib.parse.urlparse(fallback_url.strip()).hostname or "").lower()
        except ValueError:
            host = ""
        if host:
            hosts.append(host)
    if include_stspg and "stspg.io" not in hosts:
        hosts.append("stspg.io")
    return tuple(hosts)


def _safe_https_url(
    candidate: Any,
    fallback: str,
    allowed_hosts: Iterable[str] | None = None,
) -> str:
    if not isinstance(candidate, str):
        return fallback
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in candidate):
        return fallback
    url = candidate.strip()
    if not url or any(ch.isspace() for ch in url):
        return fallback
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return fallback
    if parsed.scheme != "https":
        return fallback
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return fallback
    if "\\" in parsed.netloc:
        return fallback
    try:
        port = parsed.port
    except ValueError:
        return fallback
    if port is not None and port != 443:
        return fallback
    host = (parsed.hostname or "").lower()
    if not host:
        return fallback
    hosts_iter = _default_allowed_hosts(fallback) if allowed_hosts is None else allowed_hosts
    allowed = {h.strip().lower() for h in hosts_iter if isinstance(h, str) and h.strip()}
    if host not in allowed:
        return fallback
    return url


def _normalize_level(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    token = raw.strip().lower()
    if token in ("critical", "service_outage", "outage", "high"):
        return "critical"
    if token in ("major", "service_disruption", "disruption", "medium"):
        return "major"
    if token in ("minor", "degraded", "service_information", "low"):
        return "minor"
    if token in ("maintenance", "scheduled"):
        return "maintenance"
    return None


def _normalize_incident(
    *,
    level: Any,
    title: Any,
    updated_at: Any,
    url: Any,
    fallback_url: str,
    allowed_hosts: Iterable[str] | None = None,
) -> dict[str, str] | None:
    norm_level = _normalize_level(level)
    norm_title = _clean_text(title)
    if not norm_level or not norm_title:
        return None
    return {
        "level": norm_level,
        "title": norm_title,
        "updatedAt": _clean_text(updated_at, max_len=64),
        "url": _safe_https_url(url, fallback_url, allowed_hosts=allowed_hosts),
    }


def _normalize_component_status(raw: Any) -> tuple[str, str] | None:
    if not isinstance(raw, str):
        return None
    token = raw.strip().lower()
    if token in _COMPONENT_STATUS_LEVEL:
        return _COMPONENT_STATUS_LEVEL[token], _COMPONENT_STATUS_LABEL[token]
    level = _normalize_level(token)
    if level is not None:
        return level, f"Service {level} issue"
    return None


def _matches_component_filter(name: Any, filter_tokens: tuple[str, ...]) -> bool:
    if not isinstance(name, str):
        return False
    lowered = name.strip().lower()
    if not lowered:
        return False
    return any(token in lowered for token in filter_tokens)


def _matching_incident_components(
    item: dict[str, Any],
    filter_tokens: tuple[str, ...],
) -> tuple[bool, list[dict[str, Any]]]:
    raw_components = item.get("components")
    named_components = [
        comp
        for comp in raw_components
        if isinstance(comp, dict) and isinstance(comp.get("name"), str) and comp["name"].strip()
    ] if isinstance(raw_components, list) else []
    if named_components:
        matched = [
            comp for comp in named_components
            if _matches_component_filter(comp.get("name"), filter_tokens)
        ]
        return bool(matched), matched
    # Early Statuspage incidents can arrive with an empty components list; fall back
    # to substring matching on the incident name so Copilot outages still surface.
    return _matches_component_filter(item.get("name"), filter_tokens), []


def parse_statuspage_summary(
    payload: Any,
    fallback_url: str,
    allowed_hosts: Iterable[str] | None = None,
    component_names: Collection[str] | None = None,
) -> dict[str, str] | None:
    """Extract the highest-severity active incident from a Statuspage v2 summary payload."""
    if not isinstance(payload, dict):
        return None

    hosts = (
        tuple(allowed_hosts)
        if allowed_hosts is not None
        else _default_allowed_hosts(fallback_url, include_stspg=True)
    )
    filter_tokens = tuple(
        token
        for raw in (component_names or ())
        if isinstance(raw, str) and (token := raw.strip().lower())
    )

    raw_page = payload.get("page")
    page: dict[str, Any] = raw_page if isinstance(raw_page, dict) else {}
    page_url = _safe_https_url(page.get("url"), fallback_url, allowed_hosts=hosts)
    page_updated = page.get("updated_at") or ""

    incidents = payload.get("incidents")
    best: tuple[tuple[int, str], dict[str, str]] | None = None
    if isinstance(incidents, list):
        for item in incidents:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status") or "").strip().lower()
            if status in ("resolved", "postmortem", "completed") or item.get("resolved_at"):
                continue
            matched_components: list[dict[str, Any]] = []
            if filter_tokens:
                matches, matched_components = _matching_incident_components(item, filter_tokens)
                if not matches:
                    continue
            impact = item.get("impact")
            level = _normalize_level(impact)
            if level is None:
                if filter_tokens:
                    best_comp_level: str | None = None
                    for comp in matched_components:
                        comp_info = _normalize_component_status(comp.get("status"))
                        if comp_info is not None and (
                            best_comp_level is None
                            or _LEVEL_RANK.get(comp_info[0], 0) > _LEVEL_RANK.get(best_comp_level, 0)
                        ):
                            best_comp_level = comp_info[0]
                    level = best_comp_level or "minor"
                else:
                    # Some active incidents carry impact="none" while still investigating; fall
                    # back to the top-level status indicator if it signals an issue.
                    raw_top = payload.get("status")
                    top_status: dict[str, Any] = raw_top if isinstance(raw_top, dict) else {}
                    level = _normalize_level(top_status.get("indicator")) or "minor"
            updated_at = item.get("updated_at") or item.get("created_at") or page_updated
            inc = _normalize_incident(
                level=level,
                title=item.get("name"),
                updated_at=updated_at,
                url=item.get("shortlink") or page_url,
                fallback_url=page_url,
                allowed_hosts=hosts,
            )
            if inc is None:
                continue
            rank = (_LEVEL_RANK.get(inc["level"], 0), inc["updatedAt"])
            if best is None or rank > best[0]:
                best = (rank, inc)

    if best is not None:
        return best[1]

    if filter_tokens:
        raw_components = payload.get("components")
        if isinstance(raw_components, list):
            best_comp: tuple[tuple[int, str], dict[str, str]] | None = None
            for comp in raw_components:
                if not isinstance(comp, dict):
                    continue
                if not _matches_component_filter(comp.get("name"), filter_tokens):
                    continue
                comp_info = _normalize_component_status(comp.get("status"))
                if comp_info is None:
                    continue
                comp_level, comp_label = comp_info
                comp_name = _clean_text(comp.get("name"))
                if not comp_name:
                    continue
                inc = _normalize_incident(
                    level=comp_level,
                    title=f"{comp_name}: {comp_label}",
                    updated_at=comp.get("updated_at") or page_updated,
                    url=page_url,
                    fallback_url=page_url,
                    allowed_hosts=hosts,
                )
                if inc is None:
                    continue
                rank = (_LEVEL_RANK.get(inc["level"], 0), inc["updatedAt"])
                if best_comp is None or rank > best_comp[0]:
                    best_comp = (rank, inc)
            if best_comp is not None:
                return best_comp[1]
        return None

    summary_status = payload.get("status")
    if isinstance(summary_status, dict):
        indicator = _normalize_level(summary_status.get("indicator"))
        if indicator is not None:
            return _normalize_incident(
                level=indicator,
                title=summary_status.get("description") or f"Service {indicator} issue",
                updated_at=page_updated,
                url=page_url,
                fallback_url=page_url,
                allowed_hosts=hosts,
            )
    return None


def parse_google_apps_incidents(
    payload: Any,
    fallback_url: str,
    product_id: str = GOOGLE_GEMINI_PRODUCT_ID,
    allowed_hosts: Iterable[str] | None = None,
) -> dict[str, str] | None:
    """Extract the highest-severity active incident for ``product_id`` from Google Apps Status."""
    if not isinstance(payload, list):
        return None

    hosts = (
        tuple(allowed_hosts)
        if allowed_hosts is not None
        else _default_allowed_hosts(fallback_url)
    )

    best: tuple[tuple[int, str], dict[str, str]] | None = None
    for item in payload:
        if not isinstance(item, dict):
            continue
        if item.get("end"):
            continue
        raw_products = item.get("affected_products")
        if isinstance(raw_products, list):
            products: list[Any] = raw_products
        else:
            alt_products = item.get("products")
            products = alt_products if isinstance(alt_products, list) else []
        if not any(isinstance(p, dict) and p.get("id") == product_id for p in products):
            continue

        recent = item.get("most_recent_update")
        recent_status = recent.get("status") if isinstance(recent, dict) else None
        if isinstance(recent_status, str) and recent_status.strip().upper() == "AVAILABLE":
            continue

        level = (
            _normalize_level(recent_status)
            or _normalize_level(item.get("status_impact"))
            or _normalize_level(item.get("severity"))
            or "minor"
        )
        updated_at = (
            (recent.get("modified") or recent.get("when") or recent.get("created") if isinstance(recent, dict) else None)
            or item.get("modified")
            or item.get("begin")
            or ""
        )
        raw_uri = item.get("uri")
        if isinstance(raw_uri, str) and raw_uri.strip():
            uri_clean = raw_uri.strip()
            try:
                uri_scheme = urllib.parse.urlsplit(uri_clean).scheme
            except ValueError:
                uri_scheme = "invalid"
            if uri_scheme == "https":
                inc_url = uri_clean
            elif uri_scheme or uri_clean.startswith("//"):
                inc_url = fallback_url
            else:
                inc_url = GOOGLE_STATUS_DASHBOARD_BASE + uri_clean.lstrip("/")
        else:
            inc_url = fallback_url

        inc = _normalize_incident(
            level=level,
            title=item.get("external_desc") or item.get("service_name"),
            updated_at=updated_at,
            url=inc_url,
            fallback_url=fallback_url,
            allowed_hosts=hosts,
        )
        if inc is None:
            continue
        rank = (_LEVEL_RANK.get(inc["level"], 0), inc["updatedAt"])
        if best is None or rank > best[0]:
            best = (rank, inc)

    return best[1] if best is not None else None


def _fetch_public_json(url: str, timeout: float) -> Any:
    """Fetch a public JSON feed over HTTPS with zero cookies and zero Authorization headers."""
    _require_https(url)
    # Deliberately omit HTTPCookieProcessor and any Authorization/Cookie headers: status feeds
    # are public endpoints and must never receive user credentials.
    opener = urllib.request.build_opener(_HttpsOnlyRedirects())
    request = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "TallyBar Plasma/0.1",
        },
    )
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(MAX_STATUS_BODY_BYTES)
        return json.loads(raw.decode("utf-8", errors="replace"))


def _is_fresh_timestamp(fetched_at: Any, now: float, ttl: float = STATUS_CACHE_TTL) -> bool:
    if isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float)):
        return False
    if not math.isfinite(fetched_at):
        return False
    age = now - float(fetched_at)
    return -_FUTURE_STAMP_TOLERANCE_SECONDS <= age <= ttl


def _valid_cached_incident(
    raw: Any,
    *,
    fallback_url: str = "",
    allowed_hosts: Iterable[str] | None = None,
) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    return _normalize_incident(
        level=raw.get("level"),
        title=raw.get("title"),
        updated_at=raw.get("updatedAt"),
        url=raw.get("url"),
        fallback_url=fallback_url,
        allowed_hosts=allowed_hosts,
    )


def _load_cache_raw() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(STATUS_CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != STATUS_CACHE_VERSION:
        return {}
    hosts = data.get("hosts")
    if not isinstance(hosts, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for host, entry in hosts.items():
        if isinstance(host, str) and isinstance(entry, dict):
            out[host] = entry
    return out


def _save_cache(hosts: dict[str, dict[str, Any]]) -> None:
    payload = json.dumps(
        {"version": STATUS_CACHE_VERSION, "hosts": hosts},
        separators=(",", ":"),
    )
    try:
        atomic_write_text(STATUS_CACHE_PATH, payload)
    except OSError:
        pass


def _incidents_from_host_map(
    host_entries: dict[str, dict[str, Any]],
    *,
    now: float | None = None,
    ttl: float = STATUS_CACHE_TTL,
    providers: Collection[str] | None = None,
) -> dict[str, dict[str, str]]:
    ts_now = time.time() if now is None else now
    provider_set = set(providers) if providers is not None else None
    incidents: dict[str, dict[str, str]] = {}
    for feed in _matching_feeds(provider_set):
        entry = host_entries.get(feed["host"])
        if not isinstance(entry, dict):
            continue
        if not _is_fresh_timestamp(entry.get("fetchedAt"), ts_now, ttl):
            continue
        raw_inc = entry.get("incident")
        if raw_inc is None:
            continue
        inc = _valid_cached_incident(
            raw_inc,
            fallback_url=str(feed["page_url"]),
            allowed_hosts=feed["allowed_hosts"],
        )
        if inc is not None:
            for provider_key in feed["providers"]:
                if provider_set is None or provider_key in provider_set:
                    incidents[provider_key] = dict(inc)
    return incidents


def load_cached_statuses(*, now: float | None = None, ttl: float = STATUS_CACHE_TTL) -> dict[str, dict[str, str]]:
    """Return active incidents from fresh cache entries only (zero network calls).

    Expired entries are ignored so stale incident banners clear automatically when running
    offline or under ``--no-network``.
    """
    return _incidents_from_host_map(_load_cache_raw(), now=now, ttl=ttl)


async def _poll_single_feed(
    feed: dict[str, Any],
    timeout: float,
) -> tuple[str, dict[str, str] | None, str | None]:
    host = str(feed["host"])
    feed_url = str(feed["feed_url"])
    page_url = str(feed["page_url"])
    kind = str(feed["kind"])
    try:
        payload = await asyncio.wait_for(
            to_daemon_thread(_fetch_public_json, feed_url, timeout),
            timeout=timeout,
        )
    except TimeoutError:
        return host, None, f"{host}: timed out"
    except urllib.error.HTTPError as exc:
        return host, None, f"{host}: HTTP {exc.code}"
    except Exception as exc:
        return host, None, f"{host}: {exc.__class__.__name__}: {exc}"

    allowed_hosts = tuple(feed["allowed_hosts"])
    if kind == "google_apps":
        incident = parse_google_apps_incidents(payload, page_url, allowed_hosts=allowed_hosts)
    else:
        incident = parse_statuspage_summary(
            payload,
            page_url,
            allowed_hosts=allowed_hosts,
            component_names=feed.get("component_names"),
        )
    return host, incident, None


async def poll_provider_statuses(
    timeout: float = STATUS_FETCH_TIMEOUT,
    *,
    no_network: bool = False,
    providers: Collection[str] | None = None,
) -> tuple[dict[str, dict[str, str]], str | None]:
    """Poll public status feeds concurrently (with 5-minute disk cache).

    Returns ``(incidents_by_provider, error_message_or_none)``. Never raises: per-host
    errors are collected into a scrubbed summary string so sibling tasks in ``build_snapshot``
    are never cancelled.
    """
    feeds = _matching_feeds(providers)
    if not feeds:
        return {}, None

    now = time.time()
    cached_hosts = await to_daemon_thread(_load_cache_raw)
    fresh_hosts: dict[str, dict[str, Any]] = {
        host: entry
        for host, entry in cached_hosts.items()
        if _is_fresh_timestamp(entry.get("fetchedAt"), now, STATUS_CACHE_TTL)
    }

    if no_network:
        return _incidents_from_host_map(fresh_hosts, now=now, providers=providers), None

    failed_hosts: dict[str, dict[str, Any]] = {
        host: entry
        for host, entry in cached_hosts.items()
        if host not in fresh_hosts
        and _is_fresh_timestamp(entry.get("failedAt"), now, STATUS_FAILURE_TTL)
    }
    held_errors = [str(failed_hosts[feed["host"]].get("error") or f"{feed['host']}: failed")
                   for feed in feeds if feed["host"] in failed_hosts]
    stale_feeds = [feed for feed in feeds
                   if feed["host"] not in fresh_hosts and feed["host"] not in failed_hosts]
    if not stale_feeds:
        held = scrub_credentials("; ".join(held_errors))[:160] if held_errors else None
        return _incidents_from_host_map(fresh_hosts, now=now, providers=providers), held

    host_timeout = max(0.05, min(STATUS_FETCH_TIMEOUT, float(timeout)))
    results = await asyncio.gather(
        *(_poll_single_feed(feed, host_timeout) for feed in stale_feeds)
    )

    updated = {**failed_hosts, **fresh_hosts}
    errors: list[str] = list(held_errors)
    fetched_now = time.time()
    for host, incident, err in results:
        if err is not None:
            errors.append(err)
            updated[host] = {"failedAt": fetched_now, "error": scrub_credentials(err)[:160]}
            continue
        updated[host] = {"fetchedAt": fetched_now, "incident": incident}

    await to_daemon_thread(_save_cache, updated)

    error_summary = scrub_credentials("; ".join(errors))[:160] if errors else None
    return _incidents_from_host_map(updated, now=fetched_now, providers=providers), error_summary
