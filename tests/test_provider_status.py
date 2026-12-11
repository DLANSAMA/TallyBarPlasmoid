"""Unit, integration, security, and QML tests for provider_status.py and incident banners."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import sys
import threading
import time
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO = Path(__file__).parent.parent
CODE_DIR = REPO / "io.github.dlansama.tallybar" / "contents" / "code"
UI = REPO / "io.github.dlansama.tallybar" / "contents" / "ui"
sys.path.insert(0, str(CODE_DIR))

import backend  # noqa: E402
import provider_status  # noqa: E402


# ---------------------------------------------------------------------------
# Feed parsers
# ---------------------------------------------------------------------------

def test_parse_statuspage_summary_active_incident_and_severity_ranking():
    payload = {
        "page": {"url": "https://status.claude.com", "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "major", "description": "Partial System Outage"},
        "incidents": [
            {
                "name": "Resolved older issue",
                "status": "resolved",
                "impact": "critical",
                "updated_at": "2026-12-09T11:00:00Z",
                "resolved_at": "2026-12-09T11:30:00Z",
                "shortlink": "https://stspg.io/old",
            },
            {
                "name": "Minor latency",
                "status": "monitoring",
                "impact": "minor",
                "updated_at": "2026-12-09T12:01:00Z",
                "shortlink": "https://stspg.io/minor",
            },
            {
                "name": "Elevated API errors on Claude",
                "status": "investigating",
                "impact": "major",
                "updated_at": "2026-12-09T12:05:00Z",
                "shortlink": "https://stspg.io/claude-outage",
            },
        ],
    }
    inc = provider_status.parse_statuspage_summary(payload, "https://status.claude.com/")
    assert inc == {
        "level": "major",
        "title": "Elevated API errors on Claude",
        "updatedAt": "2026-12-09T12:05:00Z",
        "url": "https://stspg.io/claude-outage",
    }


def test_parse_statuspage_summary_operational_returns_none():
    payload = {
        "page": {"url": "https://status.openai.com", "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "none", "description": "All Systems Operational"},
        "incidents": [],
    }
    assert provider_status.parse_statuspage_summary(payload, "https://status.openai.com/") is None


def test_parse_statuspage_summary_indicator_fallback_and_non_https_shortlink():
    payload = {
        "page": {"url": "https://status.x.ai/", "updated_at": "2026-12-09T12:10:00Z"},
        "status": {"indicator": "minor", "description": "Degraded Performance"},
        "incidents": [],
    }
    inc = provider_status.parse_statuspage_summary(payload, "https://status.x.ai/")
    assert inc == {
        "level": "minor",
        "title": "Degraded Performance",
        "updatedAt": "2026-12-09T12:10:00Z",
        "url": "https://status.x.ai/",
    }

    bad_link_payload = {
        "page": {"url": "https://status.claude.com/"},
        "status": {"indicator": "major"},
        "incidents": [{
            "name": "API issue",
            "status": "investigating",
            "impact": "major",
            "updated_at": "2026-12-09T12:10:00Z",
            "shortlink": "http://insecure.example/123",
        }],
    }
    inc2 = provider_status.parse_statuspage_summary(bad_link_payload, "https://status.claude.com/")
    assert inc2 is not None and inc2["url"] == "https://status.claude.com/"


def test_parse_statuspage_summary_component_filter_ignores_unrelated_github_incidents():
    payload = {
        "page": {"url": "https://www.githubstatus.com", "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "major", "description": "Partial System Outage"},
        "components": [
            {"name": "Actions", "status": "major_outage", "updated_at": "2026-12-09T12:00:00Z"},
            {"name": "Pages", "status": "degraded_performance", "updated_at": "2026-12-09T12:00:00Z"},
            {"name": "Copilot", "status": "operational", "updated_at": "2026-12-09T11:00:00Z"},
        ],
        "incidents": [
            {
                "name": "Incident with GitHub Actions",
                "status": "investigating",
                "impact": "major",
                "updated_at": "2026-12-09T12:05:00Z",
                "shortlink": "https://stspg.io/actions",
                "components": [{"name": "Actions", "status": "major_outage"}],
            },
            {
                "name": "GitHub Pages build delays",
                "status": "monitoring",
                "impact": "minor",
                "updated_at": "2026-12-09T12:06:00Z",
                "shortlink": "https://stspg.io/pages",
                "components": [],
            },
        ],
    }
    assert (
        provider_status.parse_statuspage_summary(
            payload,
            "https://www.githubstatus.com/",
            component_names=("copilot",),
        )
        is None
    )


def test_parse_statuspage_summary_component_filter_matches_copilot_incident_and_name_fallback():
    component_payload = {
        "page": {"url": "https://www.githubstatus.com", "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "major", "description": "Partial System Outage"},
        "incidents": [
            {
                "name": "Incident with GitHub Actions",
                "status": "investigating",
                "impact": "critical",
                "updated_at": "2026-12-09T12:10:00Z",
                "shortlink": "https://stspg.io/actions",
                "components": [{"name": "Actions", "status": "major_outage"}],
            },
            {
                "name": "Degraded completions in Copilot",
                "status": "investigating",
                "impact": "minor",
                "updated_at": "2026-12-09T12:05:00Z",
                "shortlink": "https://stspg.io/copilot",
                "components": [{"name": "Copilot", "status": "degraded_performance"}],
            },
        ],
    }
    inc = provider_status.parse_statuspage_summary(
        component_payload,
        "https://www.githubstatus.com/",
        component_names=("copilot",),
    )
    assert inc == {
        "level": "minor",
        "title": "Degraded completions in Copilot",
        "updatedAt": "2026-12-09T12:05:00Z",
        "url": "https://stspg.io/copilot",
    }

    # Early incident with empty components list falls back to case-insensitive name match,
    # and impact="none" does not inherit an unrelated page-wide major indicator.
    empty_components_payload = {
        "page": {"url": "https://www.githubstatus.com", "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "major", "description": "Partial System Outage"},
        "incidents": [
            {
                "name": "Investigating GitHub COPILOT chat errors",
                "status": "investigating",
                "impact": "none",
                "updated_at": "2026-12-09T12:08:00Z",
                "shortlink": "https://stspg.io/copilot-early",
                "components": [],
            },
        ],
    }
    inc2 = provider_status.parse_statuspage_summary(
        empty_components_payload,
        "https://www.githubstatus.com/",
        component_names=("copilot",),
    )
    assert inc2 == {
        "level": "minor",
        "title": "Investigating GitHub COPILOT chat errors",
        "updatedAt": "2026-12-09T12:08:00Z",
        "url": "https://stspg.io/copilot-early",
    }


def test_parse_statuspage_summary_component_filter_falls_back_to_degraded_component():
    payload = {
        "page": {"url": "https://www.githubstatus.com", "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "major", "description": "Partial System Outage"},
        "components": [
            {"name": "Actions", "status": "major_outage", "updated_at": "2026-12-09T12:12:00Z"},
            {"name": "Copilot", "status": "degraded_performance", "updated_at": "2026-12-09T12:10:00Z"},
        ],
        "incidents": [],
    }
    inc = provider_status.parse_statuspage_summary(
        payload,
        "https://www.githubstatus.com/",
        component_names=("copilot",),
    )
    assert inc == {
        "level": "minor",
        "title": "Copilot: Degraded Performance",
        "updatedAt": "2026-12-09T12:10:00Z",
        "url": "https://www.githubstatus.com",
    }


def test_parse_google_apps_incidents_filters_product_and_active_state():
    fallback = "https://www.google.com/appsstatus/dashboard/products/npdyhgECDJ6tB66MxXyo/history"
    payload = [
        {
            "id": "resolved-1",
            "external_desc": "Old Gemini issue",
            "end": "2026-12-08T10:00:00Z",
            "modified": "2026-12-08T10:00:00Z",
            "status_impact": "SERVICE_OUTAGE",
            "affected_products": [{"id": "npdyhgECDJ6tB66MxXyo", "title": "Gemini"}],
        },
        {
            "id": "other-product",
            "external_desc": "Gmail outage",
            "end": None,
            "modified": "2026-12-09T12:00:00Z",
            "status_impact": "SERVICE_OUTAGE",
            "affected_products": [{"id": "differentProductId", "title": "Gmail"}],
        },
        {
            "id": "active-gemini",
            "external_desc": "Elevated error rates in Gemini",
            "end": None,
            "modified": "2026-12-09T12:15:00Z",
            "uri": "incidents/abc123",
            "status_impact": "SERVICE_DISRUPTION",
            "affected_products": [{"id": "npdyhgECDJ6tB66MxXyo", "title": "Gemini"}],
            "most_recent_update": {
                "modified": "2026-12-09T12:20:00Z",
                "status": "SERVICE_DISRUPTION",
            },
        },
    ]
    inc = provider_status.parse_google_apps_incidents(payload, fallback)
    assert inc == {
        "level": "major",
        "title": "Elevated error rates in Gemini",
        "updatedAt": "2026-12-09T12:20:00Z",
        "url": "https://www.google.com/appsstatus/dashboard/incidents/abc123",
    }


@pytest.mark.parametrize("bad_url", [
    "https://untrusted.example/incident",
    "https://status.claude.com@untrusted.example/",
    "https://user:pass@status.claude.com/incident",
    "https://@status.claude.com/incident",
    "https://status.claude.com.untrusted.example/incident",
    "https://status.claude.com:8443/incident",
    "https://status.claude.com/inc ident",
    "https://status.claude.com/incident\nfoo",
    "https://status.claude.com/incident\x00foo",
    "https://status.claude.com\\@untrusted.example/",
    "https://status.openai.com/cross-feed",
    "http://status.claude.com/incident",
])
def test_parse_statuspage_summary_rejects_untrusted_and_spoofed_urls(bad_url):
    fallback = "https://status.claude.com/"
    payload = {
        "page": {"url": "https://untrusted.example/page", "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "major", "description": "Partial Outage"},
        "incidents": [{
            "name": "Test incident",
            "status": "investigating",
            "impact": "major",
            "updated_at": "2026-12-09T12:05:00Z",
            "shortlink": bad_url,
        }],
    }
    inc = provider_status.parse_statuspage_summary(payload, fallback)
    assert inc is not None
    assert inc["url"] == fallback

    # Also verify indicator-only fallback rejects untrusted page.url
    indicator_payload = {
        "page": {"url": bad_url, "updated_at": "2026-12-09T12:00:00Z"},
        "status": {"indicator": "minor", "description": "Degraded"},
        "incidents": [],
    }
    inc_ind = provider_status.parse_statuspage_summary(indicator_payload, fallback)
    assert inc_ind is not None
    assert inc_ind["url"] == fallback


def test_parse_statuspage_summary_accepts_stspg_shortlink_and_canonical_host():
    fallback = "https://status.openai.com/"
    payload = {
        "page": {"url": "https://status.openai.com/", "updated_at": "2026-12-09T12:00:00Z"},
        "incidents": [{
            "name": "API latency",
            "status": "investigating",
            "impact": "minor",
            "updated_at": "2026-12-09T12:05:00Z",
            "shortlink": "https://stspg.io/openai-inc",
        }],
    }
    inc = provider_status.parse_statuspage_summary(payload, fallback)
    assert inc is not None and inc["url"] == "https://stspg.io/openai-inc"


@pytest.mark.parametrize("bad_uri", [
    "https://untrusted.example/google-incident",
    "https://www.google.com@untrusted.example/",
    "https://www.google.com.untrusted.example/incidents/1",
    "https://www.google.com:8443/appsstatus/dashboard/incidents/1",
    "https://www.google.com/appsstatus/dashboard/incidents/1\tbad",
    "https://stspg.io/not-allowed-for-google",
    "//untrusted.example/proto-relative",
    "javascript:alert(1)",
])
def test_parse_google_apps_incidents_rejects_untrusted_and_spoofed_urls(bad_uri):
    fallback = "https://www.google.com/appsstatus/dashboard/products/npdyhgECDJ6tB66MxXyo/history"
    payload = [{
        "external_desc": "Test Gemini outage",
        "end": None,
        "uri": bad_uri,
        "status_impact": "SERVICE_DISRUPTION",
        "affected_products": [{"id": provider_status.GOOGLE_GEMINI_PRODUCT_ID}],
    }]
    inc = provider_status.parse_google_apps_incidents(payload, fallback)
    assert inc is not None
    assert inc["url"] == fallback


def test_parse_google_apps_incidents_accepts_absolute_google_url():
    fallback = "https://www.google.com/appsstatus/dashboard/products/npdyhgECDJ6tB66MxXyo/history"
    valid_url = "https://www.google.com/appsstatus/dashboard/incidents/xyz789"
    payload = [{
        "external_desc": "Gemini latency",
        "end": None,
        "uri": valid_url,
        "status_impact": "SERVICE_DISRUPTION",
        "affected_products": [{"id": provider_status.GOOGLE_GEMINI_PRODUCT_ID}],
    }]
    inc = provider_status.parse_google_apps_incidents(payload, fallback)
    assert inc is not None
    assert inc["url"] == valid_url


@pytest.mark.asyncio
async def test_poisoned_cache_replaces_only_untrusted_url_with_canonical_page_url():
    now = time.time()
    provider_status._save_cache({
        "status.claude.com": {
            "fetchedAt": now,
            "incident": {
                "level": "major",
                "title": "Claude outage",
                "updatedAt": "2026-12-09T12:00:00Z",
                "url": "https://untrusted.example/phish",
            },
        },
        "status.openai.com": {
            "fetchedAt": now,
            "incident": {
                "level": "minor",
                "title": "OpenAI latency",
                "updatedAt": "2026-12-09T12:00:00Z",
                "url": "https://status.openai.com@untrusted.example/",
            },
        },
        "www.google.com": {
            "fetchedAt": now,
            "incident": {
                "level": "critical",
                "title": "Gemini outage",
                "updatedAt": "2026-12-09T12:00:00Z",
                "url": "https://stspg.io/not-google",
            },
        },
    })

    cached = provider_status.load_cached_statuses(now=now)
    assert cached["claude"]["title"] == "Claude outage"
    assert cached["claude"]["url"] == "https://status.claude.com/"
    assert cached["codex"]["title"] == "OpenAI latency"
    assert cached["codex"]["url"] == "https://status.openai.com/"
    expected_google = (
        f"{provider_status.GOOGLE_STATUS_DASHBOARD_BASE}"
        f"products/{provider_status.GOOGLE_GEMINI_PRODUCT_ID}/history"
    )
    assert cached["gemini"]["title"] == "Gemini outage"
    assert cached["gemini"]["url"] == expected_google
    assert cached["antigravity"]["url"] == expected_google

    polled, err = await provider_status.poll_provider_statuses(no_network=True)
    assert err is None
    assert polled["claude"]["url"] == "https://status.claude.com/"
    assert polled["codex"]["url"] == "https://status.openai.com/"
    assert polled["gemini"]["url"] == expected_google


def test_backend_cli_no_network_sanitizes_poisoned_status_cache(monkeypatch, capsys):
    now = time.time()
    provider_status._save_cache({
        "status.claude.com": {
            "fetchedAt": now,
            "incident": {
                "level": "major",
                "title": "Claude outage",
                "updatedAt": "2026-12-09T12:00:00Z",
                "url": "https://untrusted.example/phish",
            },
        },
        "status.openai.com": {
            "fetchedAt": now,
            "incident": {
                "level": "minor",
                "title": "OpenAI latency",
                "updatedAt": "2026-12-09T12:00:00Z",
                "url": "https://status.openai.com@untrusted.example/",
            },
        },
        "www.google.com": {
            "fetchedAt": now,
            "incident": {
                "level": "critical",
                "title": "Gemini outage",
                "updatedAt": "2026-12-09T12:00:00Z",
                "url": "https://stspg.io/not-google",
            },
        },
    })
    expected_google = (
        f"{provider_status.GOOGLE_STATUS_DASHBOARD_BASE}"
        f"products/{provider_status.GOOGLE_GEMINI_PRODUCT_ID}/history"
    )
    monkeypatch.setattr(backend, "poll_provider_statuses", provider_status.poll_provider_statuses)

    async def _ok_rpc(*a, **k):
        return {"label": "Codex", "status": "ok", "source": "json-rpc", "limits": []}

    async def _benign_threaded(func, *a, **k):
        return {"label": "OK", "status": "ok", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=None), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_codex_rpc", side_effect=_ok_rpc), \
         patch("backend.run_threaded_provider", side_effect=_benign_threaded), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch.object(sys, "argv", ["backend.py", "--once", "--no-network"]):
        rc = backend.main()

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["providers"]["claude"]["incident"]["url"] == "https://status.claude.com/"
    assert out["providers"]["codex"]["incident"]["url"] == "https://status.openai.com/"
    assert out["providers"]["gemini"]["incident"]["url"] == expected_google
    assert out["providers"]["antigravity"]["incident"]["url"] == expected_google


# ---------------------------------------------------------------------------
# Security: HTTPS-only, zero cookies, zero Authorization headers
# ---------------------------------------------------------------------------

def test_fetch_public_json_refuses_non_https_and_sends_no_credentials():
    with pytest.raises(ValueError, match="non-https"):
        provider_status._fetch_public_json("http://status.claude.com/api/v2/summary.json", 1.0)
    with pytest.raises(ValueError, match="non-https"):
        provider_status._fetch_public_json("file:///etc/passwd", 1.0)

    captured_requests: list[urllib.request.Request] = []
    captured_handlers: list[tuple] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return b'{"status":{"indicator":"none"},"incidents":[]}'

    class _FakeOpener:
        def open(self, req, timeout=None):
            captured_requests.append(req)
            return _FakeResp()

    def _fake_build_opener(*handlers):
        captured_handlers.append(handlers)
        return _FakeOpener()

    with patch("urllib.request.build_opener", side_effect=_fake_build_opener):
        data = provider_status._fetch_public_json("https://status.claude.com/api/v2/summary.json", 3.0)

    assert data["status"]["indicator"] == "none"
    assert len(captured_requests) == 1
    header_keys = {k.lower() for k in captured_requests[0].header_items() for k in (k[0],)}
    assert "cookie" not in header_keys
    assert "authorization" not in header_keys
    # No HTTPCookieProcessor attached to the opener
    assert all(
        not isinstance(h, urllib.request.HTTPCookieProcessor)
        for group in captured_handlers
        for h in group
    )


# ---------------------------------------------------------------------------
# Concurrent polling, 5-minute atomic disk cache, timeout, and offline mode
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_poll_provider_statuses_maps_all_five_providers_and_caches_atomically():
    calls: list[str] = []

    def _fake_fetch(url: str, timeout: float):
        calls.append(url)
        if "status.claude.com" in url:
            return {
                "status": {"indicator": "major"},
                "incidents": [{
                    "name": "Elevated API errors on Claude",
                    "status": "investigating",
                    "impact": "major",
                    "updated_at": "2026-12-09T12:00:00Z",
                    "shortlink": "https://stspg.io/claude1",
                }],
            }
        if "www.google.com" in url:
            return [{
                "external_desc": "Gemini API degraded",
                "end": None,
                "modified": "2026-12-09T12:05:00Z",
                "uri": "incidents/gem1",
                "status_impact": "SERVICE_DISRUPTION",
                "affected_products": [{"id": "npdyhgECDJ6tB66MxXyo"}],
            }]
        return {"status": {"indicator": "none"}, "incidents": []}

    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        incidents, err = await provider_status.poll_provider_statuses(timeout=3.0)

    assert err is None
    # Five hosts fetched (Google shared between gemini & antigravity; xAI has no feed)
    assert len(calls) == 5
    assert incidents["claude"]["title"] == "Elevated API errors on Claude"
    assert incidents["gemini"]["title"] == "Gemini API degraded"
    assert incidents["antigravity"]["title"] == "Gemini API degraded"
    assert "codex" not in incidents
    assert "grok" not in incidents
    assert "copilot" not in incidents
    assert "cursor" not in incidents

    # Cache file written atomically at 0600
    assert provider_status.STATUS_CACHE_PATH.is_file()
    mode = stat.S_IMODE(os.stat(provider_status.STATUS_CACHE_PATH).st_mode)
    assert mode == 0o600

    # Second call within 5-minute TTL makes ZERO HTTP calls
    calls.clear()
    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        cached_incidents, err2 = await provider_status.poll_provider_statuses(timeout=3.0)
    assert err2 is None
    assert calls == []
    assert cached_incidents == incidents


@pytest.mark.asyncio
async def test_poll_provider_statuses_no_network_skips_http_and_clears_expired_cache():
    # Write an expired cache entry (6 minutes old)
    stale_ts = time.time() - (provider_status.STATUS_CACHE_TTL + 60.0)
    provider_status._save_cache({
        "status.claude.com": {
            "fetchedAt": stale_ts,
            "incident": {
                "level": "major",
                "title": "Old outage",
                "updatedAt": "2026-12-09T11:00:00Z",
                "url": "https://status.claude.com/",
            },
        }
    })

    calls: list[str] = []
    with patch.object(provider_status, "_fetch_public_json", side_effect=lambda u, t: calls.append(u)):
        incidents, err = await provider_status.poll_provider_statuses(no_network=True)

    assert calls == []
    assert err is None
    assert incidents == {}


@pytest.mark.asyncio
async def test_hanging_status_host_times_out_on_daemon_thread_without_blocking_siblings():
    unblock = threading.Event()
    worker_daemon: list[bool] = []

    def _fake_fetch(url: str, timeout: float):
        if "status.openai.com" in url:
            worker_daemon.append(threading.current_thread().daemon)
            unblock.wait(timeout=5.0)
            return {"status": {"indicator": "none"}, "incidents": []}
        if "status.claude.com" in url:
            return {
                "status": {"indicator": "minor"},
                "incidents": [{
                    "name": "Claude slowness",
                    "status": "investigating",
                    "impact": "minor",
                    "updated_at": "2026-12-09T12:00:00Z",
                }],
            }
        return {"status": {"indicator": "none"}, "incidents": []}

    t0 = time.monotonic()
    try:
        with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
            incidents, err = await provider_status.poll_provider_statuses(timeout=0.15)
    finally:
        unblock.set()
    elapsed = time.monotonic() - t0

    assert elapsed < 1.5
    assert worker_daemon == [True]
    assert incidents["claude"]["title"] == "Claude slowness"
    assert err is not None and "status.openai.com" in err and "timed out" in err


def test_no_xai_status_feed_is_polled():
    assert all("x.ai" not in feed["feed_url"] for feed in provider_status.STATUS_FEEDS)


@pytest.mark.asyncio
async def test_failed_status_host_is_negatively_cached_but_still_reported():
    calls: list[str] = []

    def _fake_fetch(url: str, timeout: float):
        calls.append(url)
        if "status.openai.com" in url:
            raise OSError("boom")
        return {"status": {"indicator": "none"}, "incidents": []}

    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        _, err = await provider_status.poll_provider_statuses(timeout=1.0)
    assert err is not None and "status.openai.com" in err
    assert len(calls) == 5

    calls.clear()
    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        _, err2 = await provider_status.poll_provider_statuses(timeout=1.0)
    assert calls == []
    assert err2 is not None and "status.openai.com" in err2

    later = time.time() + provider_status.STATUS_FAILURE_TTL + 1
    with patch.object(provider_status.time, "time", return_value=later), \
            patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        await provider_status.poll_provider_statuses(timeout=1.0)
    assert len(calls) == 5


# ---------------------------------------------------------------------------
# backend.py build_snapshot & main() integration
# ---------------------------------------------------------------------------

def _make_args(
    *,
    no_network: bool = False,
    timeout: float = 2.0,
    background: bool = False,
    provider: str | None = None,
):
    args = MagicMock()
    args.no_network = no_network
    args.timeout = timeout
    args.background = background
    args.provider = provider
    return args


@pytest.mark.asyncio
async def test_build_snapshot_attaches_incident_on_carried_forward_reading(monkeypatch):
    monkeypatch.setattr(backend, "poll_provider_statuses", provider_status.poll_provider_statuses)

    fresh_ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    cached_snapshot = {
        "ok": True,
        "timestamp": fresh_ts,
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "source": "browser-api",
                "limits": [{"label": "Session", "percent": 42, "reset": "2h"}],
                "fetchedAt": fresh_ts,
            }
        },
    }

    async def _claude_503(*a, **k):
        return {"label": "Claude", "status": "api-error", "source": "browser-api", "limits": [], "message": "HTTP 503"}

    async def _ok_rpc(*a, **k):
        return {"label": "Codex", "status": "ok", "source": "json-rpc", "limits": []}

    async def _benign_threaded(func, *a, **k):
        return {"label": "OK", "status": "ok", "limits": []}

    async def _noop_pricing(*a, **k):
        return True

    def _fake_status_fetch(url: str, timeout: float):
        if "status.claude.com" in url:
            return {
                "status": {"indicator": "major"},
                "incidents": [{
                    "name": "Elevated API errors on Claude",
                    "status": "investigating",
                    "impact": "major",
                    "updated_at": "2026-12-09T12:00:00Z",
                    "shortlink": "https://stspg.io/claude-503",
                }],
            }
        return {"status": {"indicator": "none"}, "incidents": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_claude_api", side_effect=_claude_503), \
         patch("backend.run_codex_rpc", side_effect=_ok_rpc), \
         patch("backend.run_threaded_provider", side_effect=_benign_threaded), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", _noop_pricing), \
         patch.object(provider_status, "_fetch_public_json", side_effect=_fake_status_fetch):
        snap = await backend.build_snapshot(_make_args())

    claude = snap["providers"]["claude"]
    # Carried forward cached reading still surfaces the live outage incident
    assert claude["status"] == "ok"
    assert claude["stale"] is True
    assert claude["incident"] == {
        "level": "major",
        "title": "Elevated API errors on Claude",
        "updatedAt": "2026-12-09T12:00:00Z",
        "url": "https://stspg.io/claude-503",
    }


@pytest.mark.asyncio
async def test_build_snapshot_no_network_skips_status_http(monkeypatch):
    monkeypatch.setattr(backend, "poll_provider_statuses", provider_status.poll_provider_statuses)
    http_calls: list[str] = []

    async def _ok_rpc(*a, **k):
        return {"label": "Codex", "status": "ok", "source": "json-rpc", "limits": []}

    async def _benign_threaded(func, *a, **k):
        return {"label": "OK", "status": "ok", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=None), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_codex_rpc", side_effect=_ok_rpc), \
         patch("backend.run_threaded_provider", side_effect=_benign_threaded), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch.object(provider_status, "_fetch_public_json", side_effect=lambda u, t: http_calls.append(u)):
        snap = await backend.build_snapshot(_make_args(no_network=True))

    assert http_calls == []
    for key in backend.PROVIDER_ORDER:
        assert "incident" not in snap["providers"][key]


@pytest.mark.asyncio
async def test_build_snapshot_status_poll_error_is_scrubbed_and_never_cancels_siblings(monkeypatch):
    async def _boom_poll(timeout: float = 3.0, *, no_network: bool = False, providers=None):
        raise RuntimeError("boom with Bearer ya29.SECRETTOKEN123456 " + "x" * 300)

    monkeypatch.setattr(backend, "poll_provider_statuses", _boom_poll)

    async def _ok_rpc(*a, **k):
        return {"label": "Codex", "status": "ok", "source": "json-rpc", "limits": [{"label": "Session", "percent": 10}]}

    async def _benign_threaded(func, *a, **k):
        return {"label": "OK", "status": "ok", "limits": []}

    async def _noop_pricing(*a, **k):
        return True

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=None), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_codex_rpc", side_effect=_ok_rpc), \
         patch("backend.run_threaded_provider", side_effect=_benign_threaded), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", _noop_pricing):
        snap = await backend.build_snapshot(_make_args())

    assert snap["providers"]["codex"]["status"] == "ok"
    err = snap["diagnostics"]["status_poll_error"]
    assert "ya29." not in err
    assert "[REDACTED]" in err
    assert len(err) <= 160


@pytest.mark.asyncio
async def test_poll_provider_statuses_offloads_cache_io_and_fsync_off_event_loop():
    loop_thread_id = threading.get_ident()
    fsync_threads: list[int] = []
    load_threads: list[int] = []

    real_fsync = os.fsync
    real_load = provider_status._load_cache_raw

    def _spy_fsync(fd: int) -> None:
        fsync_threads.append(threading.get_ident())
        real_fsync(fd)

    def _spy_load():
        load_threads.append(threading.get_ident())
        return real_load()

    def _fake_fetch(url: str, timeout: float):
        return {"status": {"indicator": "none"}, "incidents": []}

    with patch("os.fsync", side_effect=_spy_fsync), \
         patch.object(provider_status, "_load_cache_raw", side_effect=_spy_load), \
         patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        incidents, err = await provider_status.poll_provider_statuses(timeout=3.0)

    assert err is None
    assert incidents == {}
    assert load_threads and all(tid != loop_thread_id for tid in load_threads)
    # atomic_write_text still performs durable fsyncs, but never on the asyncio loop thread
    assert len(fsync_threads) >= 2
    assert all(tid != loop_thread_id for tid in fsync_threads)
    mode = stat.S_IMODE(os.stat(provider_status.STATUS_CACHE_PATH).st_mode)
    assert mode == 0o600


@pytest.mark.asyncio
async def test_poll_provider_statuses_filters_feeds_and_preserves_untargeted_cache_entries():
    assert provider_status.has_status_feeds({"grok"}) is False
    assert provider_status.has_status_feeds(set()) is False
    assert provider_status.has_status_feeds({"claude"}) is True
    assert provider_status.has_status_feeds(None) is True

    now = time.time()
    openai_inc = {
        "level": "minor",
        "title": "Codex latency",
        "updatedAt": "2026-12-09T12:00:00Z",
        "url": "https://status.openai.com/",
    }
    provider_status._save_cache({
        "status.openai.com": {"fetchedAt": now, "incident": openai_inc},
        "www.google.com": {"failedAt": now, "error": "www.google.com: HTTP 503"},
    })

    calls: list[str] = []

    def _fake_fetch(url: str, timeout: float):
        calls.append(url)
        return {
            "status": {"indicator": "major"},
            "incidents": [{
                "name": "Claude API outage",
                "status": "investigating",
                "impact": "major",
                "updated_at": "2026-12-09T12:05:00Z",
                "shortlink": "https://stspg.io/claude-out",
            }],
        }

    # Polling a provider with no feed makes zero HTTP calls and returns early.
    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        grok_inc, grok_err = await provider_status.poll_provider_statuses(providers={"grok"})
    assert grok_inc == {}
    assert grok_err is None
    assert calls == []

    # Scoped poll for claude only fetches status.claude.com, ignores untargeted held errors,
    # and preserves untargeted fresh positive and negative cache entries on disk.
    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        claude_inc, claude_err = await provider_status.poll_provider_statuses(providers={"claude"})

    assert claude_err is None
    assert calls == ["https://status.claude.com/api/v2/summary.json"]
    assert set(claude_inc.keys()) == {"claude"}
    assert claude_inc["claude"]["title"] == "Claude API outage"

    saved = provider_status._load_cache_raw()
    assert "status.claude.com" in saved
    assert saved["status.openai.com"]["incident"] == openai_inc
    assert saved["www.google.com"]["error"] == "www.google.com: HTTP 503"
    assert saved["www.google.com"]["failedAt"] == now


@pytest.mark.asyncio
async def test_poll_provider_statuses_copilot_and_cursor_scoped_and_filtered():
    assert provider_status.has_status_feeds({"copilot"}) is True
    assert provider_status.has_status_feeds({"cursor"}) is True

    calls: list[str] = []

    def _fake_fetch(url: str, timeout: float):
        calls.append(url)
        if "www.githubstatus.com" in url:
            return {
                "page": {"url": "https://www.githubstatus.com", "updated_at": "2026-12-09T12:00:00Z"},
                "status": {"indicator": "major", "description": "Partial System Outage"},
                "components": [
                    {"name": "Actions", "status": "major_outage", "updated_at": "2026-12-09T12:00:00Z"},
                    {"name": "Copilot", "status": "partial_outage", "updated_at": "2026-12-09T12:02:00Z"},
                ],
                "incidents": [
                    {
                        "name": "Actions workflow delays",
                        "status": "investigating",
                        "impact": "major",
                        "updated_at": "2026-12-09T12:01:00Z",
                        "shortlink": "https://stspg.io/actions",
                        "components": [{"name": "Actions", "status": "major_outage"}],
                    },
                ],
            }
        if "status.cursor.com" in url:
            return {
                "page": {"url": "https://status.cursor.com", "updated_at": "2026-12-09T12:00:00Z"},
                "status": {"indicator": "minor", "description": "Degraded Performance"},
                "incidents": [
                    {
                        "name": "Elevated Tab completion latency",
                        "status": "investigating",
                        "impact": "minor",
                        "updated_at": "2026-12-09T12:04:00Z",
                        "shortlink": "https://stspg.io/cursor1",
                    },
                ],
            }
        return {"status": {"indicator": "none"}, "incidents": []}

    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        copilot_inc, copilot_err = await provider_status.poll_provider_statuses(providers={"copilot"})
    assert copilot_err is None
    assert calls == ["https://www.githubstatus.com/api/v2/summary.json"]
    assert copilot_inc == {
        "copilot": {
            "level": "major",
            "title": "Copilot: Partial Outage",
            "updatedAt": "2026-12-09T12:02:00Z",
            "url": "https://www.githubstatus.com",
        }
    }

    calls.clear()
    with patch.object(provider_status, "_fetch_public_json", side_effect=_fake_fetch):
        cursor_inc, cursor_err = await provider_status.poll_provider_statuses(providers={"cursor"})
    assert cursor_err is None
    assert calls == ["https://status.cursor.com/api/v2/summary.json"]
    assert cursor_inc == {
        "cursor": {
            "level": "minor",
            "title": "Elevated Tab completion latency",
            "updatedAt": "2026-12-09T12:04:00Z",
            "url": "https://stspg.io/cursor1",
        }
    }


@pytest.mark.asyncio
async def test_build_snapshot_grok_single_provider_skips_status_http_and_preserves_incidents(monkeypatch):
    monkeypatch.setattr(backend, "poll_provider_statuses", provider_status.poll_provider_statuses)

    fresh_ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    claude_inc = {
        "level": "major",
        "title": "Carried Claude outage",
        "updatedAt": fresh_ts,
        "url": "https://status.claude.com/",
    }
    cached_snapshot = {
        "ok": True,
        "timestamp": fresh_ts,
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "source": "browser-api",
                "limits": [{"label": "Session", "percent": 30}],
                "fetchedAt": fresh_ts,
                "incident": claude_inc,
            },
        },
    }

    http_calls: list[str] = []

    async def _benign_threaded(func, *a, **k):
        return {"label": "Grok", "status": "ok", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.run_threaded_provider", side_effect=_benign_threaded), \
         patch.object(provider_status, "_fetch_public_json", side_effect=lambda u, t: http_calls.append(u)):
        snap = await backend.build_snapshot(_make_args(provider="grok"))

    assert http_calls == []
    assert snap["providers"]["claude"]["incident"] == claude_inc
    assert "incident" not in snap["providers"]["grok"]


@pytest.mark.asyncio
async def test_build_snapshot_scoped_provider_preserves_untargeted_carried_incidents(monkeypatch):
    monkeypatch.setattr(backend, "poll_provider_statuses", provider_status.poll_provider_statuses)

    fresh_ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    codex_inc = {
        "level": "minor",
        "title": "Carried Codex issue",
        "updatedAt": fresh_ts,
        "url": "https://status.openai.com/",
    }
    old_claude_inc = {
        "level": "major",
        "title": "Resolved Claude outage",
        "updatedAt": fresh_ts,
        "url": "https://status.claude.com/",
    }
    cached_snapshot = {
        "ok": True,
        "timestamp": fresh_ts,
        "providers": {
            "codex": {
                "label": "Codex",
                "status": "ok",
                "source": "json-rpc",
                "limits": [],
                "fetchedAt": fresh_ts,
                "incident": codex_inc,
            },
            "claude": {
                "label": "Claude",
                "status": "ok",
                "source": "browser-api",
                "limits": [{"label": "Session", "percent": 20}],
                "fetchedAt": fresh_ts,
                "incident": old_claude_inc,
            },
        },
    }

    http_calls: list[str] = []

    def _fake_status_fetch(url: str, timeout: float):
        http_calls.append(url)
        return {"status": {"indicator": "none"}, "incidents": []}

    async def _ok_claude(*a, **k):
        return {
            "label": "Claude",
            "status": "ok",
            "source": "browser-api",
            "limits": [{"label": "Session", "percent": 25}],
        }

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value=cached_snapshot), \
         patch("backend.collect_browser_sessions", return_value=([], {})), \
         patch("backend.run_claude_api", side_effect=_ok_claude), \
         patch.object(provider_status, "_fetch_public_json", side_effect=_fake_status_fetch):
        snap = await backend.build_snapshot(_make_args(provider="claude"))

    assert http_calls == ["https://status.claude.com/api/v2/summary.json"]
    assert "incident" not in snap["providers"]["claude"]
    assert snap["providers"]["codex"]["incident"] == codex_inc


def test_screen_locked_background_refresh_skips_status_http(capsys):
    http_calls: list[str] = []
    with patch("backend._screen_locked", return_value=True), \
         patch.object(provider_status, "_fetch_public_json", side_effect=lambda u, t: http_calls.append(u)), \
         patch.object(sys, "argv", ["backend.py", "--once", "--background"]):
        rc = backend.main()
    assert rc == 0
    assert http_calls == []
    out = json.loads(capsys.readouterr().out)
    assert out["diagnostics"]["refresh_skipped"] == "screen-locked"


# ---------------------------------------------------------------------------
# QML & README static contract checks (always run in CI without qml6)
# ---------------------------------------------------------------------------

def test_full_representation_incident_strip_contracts():
    src = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    assert "id: incidentBanner" in src
    assert "incidentBannerHeight" in src
    assert "root.incidentBannerText().length > 0 ? root.incidentBannerHeight : 0" in src
    # Placed below ProviderHeader and above degraded banner
    degraded_pos = src.index("visible: root.degradedText().length > 0")
    assert src.index("ProviderHeader {") < src.index("id: incidentBanner") < degraded_pos
    # Click opens via openExternalUrlSafe, accessible with i18n
    banner_block = src[src.index("id: incidentBanner"):degraded_pos]
    assert "import org.kde.kirigami as Kirigami" in src
    assert "textFormat: Text.PlainText" in banner_block
    assert "root.openExternalUrlSafe(root.incidentBannerUrl())" in banner_block
    assert "UIHelpers.safeIncidentUrl(" in src
    assert "Accessible.role: Accessible.Link" in banner_block
    assert re.search(r"Accessible\.name:\s*i18n\(", banner_block)


def test_readme_documents_all_five_status_hosts():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    section = readme[readme.index("### Hosts contacted"):readme.index("## Development")]
    for host in (
        "status.claude.com",
        "status.openai.com",
        "www.google.com",
        "www.githubstatus.com",
        "status.cursor.com",
    ):
        assert f"`{host}`" in section, f"{host} missing from README Hosts contacted table"
        line = next(ln for ln in section.splitlines() if f"`{host}`" in ln)
        assert "no credentials sent" in line.lower(), f"{host} row must note no credentials sent: {line}"
