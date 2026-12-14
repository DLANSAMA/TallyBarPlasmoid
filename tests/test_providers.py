"""Unit tests for the provider-orchestration functions.

These exercise the per-provider fetch paths in ``providers/`` — the missing-cookie
guards, the success paths (with all network I/O mocked), and the auth/error branches.
Everything external (HTTP, subprocess, /proc, OAuth creds) is mocked, so the tests are
fully deterministic and offline.
"""
import contextlib
import datetime as dt
import http.client
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"))

import providers  # noqa: E402
from cookies import BrowserCookie  # noqa: E402


def _cookie(host: str, name: str = "sess", value: str = "abc") -> BrowserCookie:
    """Build a minimal BrowserCookie whose host will match a provider domain."""
    return BrowserCookie(
        browser="Chrome",
        profile="Default",
        host=host,
        name=name,
        path="/",
        value=value,
        secure=True,
        expires_utc=0,
    )



@pytest.mark.asyncio
async def test_openai_cookie_api_missing_cookies():
    res = await providers.codex.run_openai_cookie_api([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "missing-cookies"
    assert res["label"] == "Codex"
    assert res["limits"] == []


@pytest.mark.asyncio
async def test_openai_cookie_api_success():
    usage = {"primary": {"usagePercent": 42, "reset": "in 3 hours"}}
    with patch("providers.codex.http_json_async", return_value=(200, usage)):
        res = await providers.codex.run_openai_cookie_api([_cookie("chatgpt.com")], timeout=1.0)
    assert res["status"] == "ok"
    assert res["source"] == "browser-api"
    assert any(abs(lim["percent"] - 42.0) < 0.01 for lim in res["limits"])


@pytest.mark.asyncio
async def test_openai_cookie_api_empty():
    with patch("providers.codex.http_json_async", return_value=(200, {"unrelated": True})):
        res = await providers.codex.run_openai_cookie_api([_cookie("openai.com")], timeout=1.0)
    assert res["status"] == "api-empty"
    assert res["limits"] == []


@pytest.mark.asyncio
async def test_openai_cookie_api_unauthorized():
    with patch("providers.codex.http_json_async", return_value=(401, {})):
        res = await providers.codex.run_openai_cookie_api([_cookie("chatgpt.com")], timeout=1.0)
    assert res["status"] == "unauthorized"
    assert "401" not in res["message"] and "chatgpt.com" in res["message"]


@pytest.mark.asyncio
async def test_openai_cookie_api_server_error():
    with patch("providers.codex.http_json_async", return_value=(500, {})):
        res = await providers.codex.run_openai_cookie_api([_cookie("chatgpt.com")], timeout=1.0)
    assert res["status"] == "api-error"
    assert "500" not in res["message"] and "HTTP" not in res["message"]



@pytest.mark.asyncio
async def test_codex_rpc_missing_cli():
    with patch("providers.codex.shutil.which", return_value=None):
        res = await providers.codex.run_codex_rpc(timeout=1.0)
    assert res["status"] == "missing-cli"
    assert res["label"] == "Codex"
    assert res["limits"] == []
    assert "install" in res["message"].lower() and "codex login" in res["message"]


class _FakeRpcChild:
    """Stand-in for JsonRpcChild: the handshake is a no-op and account/rateLimits/read
    returns a canned result, so run_codex_rpc's success mapping can be driven without a
    real codex subprocess."""
    def __init__(self, rate_limits_result):
        self._result = rate_limits_result
        self.terminated = False

    async def request(self, method, params=None, timeout=0.0):
        if method == "account/rateLimits/read":
            return {"result": self._result}
        return {"result": {}}

    def notify(self, method, params=None):
        pass

    async def drain(self):
        pass

    async def terminate(self):
        self.terminated = True


class _SignedOutRpcChild(_FakeRpcChild):
    async def request(self, method, params=None, timeout=0.0):
        if method == "account/rateLimits/read":
            return {"error": {"message": "codex account authentication required to read rate limits"}}
        return {"result": {}}


@pytest.mark.asyncio
async def test_codex_rpc_signed_out_is_unauthorized_with_login_advice():
    child = _SignedOutRpcChild({})

    async def _fake_start(codex, argv):
        return child

    with patch("providers.codex.shutil.which", return_value="/usr/bin/codex"), \
         patch("providers.codex.JsonRpcChild.start", side_effect=_fake_start):
        res = await providers.codex.run_codex_rpc(timeout=2.0)
    assert res["status"] == "unauthorized"
    assert res["message"] == providers.codex.CODEX_SIGNED_OUT and "codex login" in res["message"]
    assert res["signInHint"] == "terminal"
    assert child.terminated is True


class _ApiKeyRpcChild(_FakeRpcChild):
    async def request(self, method, params=None, timeout=0.0):
        if method == "account/rateLimits/read":
            return {"error": {"message": "chatgpt authentication required to read rate limits"}}
        return {"result": {}}


@pytest.mark.asyncio
async def test_codex_rpc_api_key_sign_in_says_use_chatgpt():
    # Signed in with an API key, codex is NOT signed out: the advice is to sign in with ChatGPT.
    async def _fake_start(codex, argv):
        return _ApiKeyRpcChild({})

    with patch("providers.codex.shutil.which", return_value="/usr/bin/codex"), \
         patch("providers.codex.JsonRpcChild.start", side_effect=_fake_start):
        res = await providers.codex.run_codex_rpc(timeout=2.0)
    assert res["status"] == "unauthorized"
    assert res["message"] == providers.codex.CODEX_API_KEY_SIGN_IN
    assert "API key" in res["message"] and "ChatGPT" in res["message"]
    assert res["message"] != providers.codex.CODEX_SIGNED_OUT
    assert res["signInHint"] == "terminal"


@pytest.mark.parametrize("plan_type, name", [
    ("pro", "Pro"), ("plus", "Plus"), ("free", "Free"), ("team", "Team"),
    ("prolite", "Pro Lite"), ("edu_plus", "Edu Plus"), ("edu_pro", "Edu Pro"),
    ("education", "Edu"), ("self_serve_business_usage_based", "Business"),
    ("enterprise_cbp_usage_based", "Enterprise"), ("free_workspace", "Free"),
    ("go", "Go"), ("k12", "K-12"), ("some_new_plan", "Some New Plan"),
])
def test_codex_plan_name_maps_chatgpt_plan_ids(plan_type, name):
    assert providers.codex.codex_plan_name(plan_type) == name


@pytest.mark.asyncio
async def test_codex_rpc_success_maps_limits_and_tier():
    result = {
        "planType": "pro",
        "rateLimits": {
            "primary": {"usedPercent": 42.0, "resetDescription": "in 3h"},
            "secondary": {"usedPercent": 7.5, "resetDescription": "in 5d"},
        },
    }
    child = _FakeRpcChild(result)

    async def _fake_start(codex, argv):
        return child

    with patch("providers.codex.shutil.which", return_value="/usr/bin/codex"), \
         patch("providers.codex.JsonRpcChild.start", side_effect=_fake_start):
        res = await providers.codex.run_codex_rpc(timeout=2.0)

    assert res["status"] == "ok"
    assert res["source"] == "codex-json-rpc"
    assert res["tier"] == "Pro"                                   # normalize_tier("pro")
    labels = [row["label"] for row in res["limits"]]
    assert "Session" in labels and "Weekly" in labels
    session = next(r for r in res["limits"] if r["label"] == "Session")
    assert session["percent"] == 42.0
    assert child.terminated is True                              # child always cleaned up


@pytest.mark.asyncio
async def test_codex_rpc_empty_rate_limits_is_api_empty():
    child = _FakeRpcChild({"rateLimits": {}})

    async def _fake_start(codex, argv):
        return child

    with patch("providers.codex.shutil.which", return_value="/usr/bin/codex"), \
         patch("providers.codex.JsonRpcChild.start", side_effect=_fake_start):
        res = await providers.codex.run_codex_rpc(timeout=2.0)
    assert res["status"] == "api-empty" and res["limits"] == []


class _FakeRpcChildRpcError:
    """Stand-in for JsonRpcChild whose account/rateLimits/read reply is a JSON-RPC
    error shape ({"error": {...}}) rather than a result."""
    def __init__(self, error):
        self._error = error
        self.terminated = False

    async def request(self, method, params=None, timeout=0.0):
        if method == "account/rateLimits/read":
            return {"error": self._error}
        return {"result": {}}

    def notify(self, method, params=None):
        pass

    async def drain(self):
        pass

    async def terminate(self):
        self.terminated = True


@pytest.mark.asyncio
async def test_codex_rpc_error_shape_maps_to_api_error():
    child = _FakeRpcChildRpcError({"code": -32000, "message": "internal server error"})

    async def _fake_start(codex, argv):
        return child

    with patch("providers.codex.shutil.which", return_value="/usr/bin/codex"), \
         patch("providers.codex.JsonRpcChild.start", side_effect=_fake_start):
        res = await providers.codex.run_codex_rpc(timeout=2.0)

    assert res["status"] == "api-error"
    assert "internal server error" not in res["message"] and "app-server" not in res["message"]
    assert res["limits"] == []
    assert child.terminated is True


@pytest.mark.asyncio
async def test_codex_rpc_error_shape_unauthenticated_maps_to_unauthorized():
    child = _FakeRpcChildRpcError({"code": -32001, "message": "Not authenticated"})

    async def _fake_start(codex, argv):
        return child

    with patch("providers.codex.shutil.which", return_value="/usr/bin/codex"), \
         patch("providers.codex.JsonRpcChild.start", side_effect=_fake_start):
        res = await providers.codex.run_codex_rpc(timeout=2.0)

    assert res["status"] == "unauthorized"
    assert child.terminated is True



@pytest.mark.asyncio
async def test_claude_api_missing_cookies():
    res = await providers.claude.run_claude_api([_cookie("chatgpt.com")], timeout=1.0)
    assert res["status"] == "missing-cookies"
    assert res["label"] == "Claude"


@pytest.mark.asyncio
async def test_claude_api_success():
    # http_json_async is called repeatedly: first the /organizations list, then the
    # per-org credits/overage/usage endpoints. side_effect feeds each call in order.
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    five_hour_usage = {"five_hour": {"utilization": 37, "resets_at": "2099-01-01T00:00:00Z"}}

    def side_effect(url, jar, timeout):
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/prepaid/credits"):
            return (404, {})
        if url.endswith("/overage_spend_limit"):
            return (404, {})
        if url.endswith("/usage_summary"):
            return (200, five_hour_usage)
        return (404, {})

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "ok"
    assert res["tier"] == "Pro"
    assert any(lim["label"] == "Session" for lim in res["limits"])


@pytest.mark.asyncio
async def test_claude_api_empty_when_no_usage():
    # Org list returns, but every usage endpoint is empty -> api-empty.
    orgs = [{"uuid": "org-1"}]

    def side_effect(url, jar, timeout):
        if url.endswith("/organizations"):
            return (200, orgs)
        return (404, {})

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "api-empty"
    assert res["limits"] == []


@pytest.mark.asyncio
async def test_claude_api_unauthorized():
    with patch("providers.claude.http_json_async", return_value=(403, {})):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "unauthorized"
    assert "403" not in res["message"] and "claude.ai" in res["message"]


def test_claude_tier_from_credentials_valid(tmp_path, monkeypatch):
    creds = tmp_path / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text(json.dumps({"claudeAiOauth": {"subscriptionType": "max",
                                                   "accessToken": "secret"}}))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert providers.claude.claude_tier_from_credentials() == "Max"


def test_claude_tier_from_credentials_rate_limit_fallback(tmp_path, monkeypatch):
    creds = tmp_path / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text(json.dumps({"claudeAiOauth": {"rateLimitTier": "default_claude_max_20x"}}))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert providers.claude.claude_tier_from_credentials() == "Ultra"


def test_claude_tier_from_credentials_rate_limit_tier_beats_ambiguous_max(tmp_path, monkeypatch):
    # Since the 2026-10-30 rename, subscriptionType "max" covers both Max and Ultra.
    creds = tmp_path / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text(json.dumps({"claudeAiOauth": {"subscriptionType": "max",
                                                   "rateLimitTier": "default_claude_max_20x"}}))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert providers.claude.claude_tier_from_credentials() == "Ultra"
    creds.write_text(json.dumps({"claudeAiOauth": {"subscriptionType": "max",
                                                   "rateLimitTier": "default_claude_max_5x"}}))
    assert providers.claude.claude_tier_from_credentials() == "Max"


def test_claude_tier_from_credentials_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert providers.claude.claude_tier_from_credentials() is None


def test_claude_tier_from_credentials_malformed(tmp_path, monkeypatch):
    creds = tmp_path / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text("{not valid json")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert providers.claude.claude_tier_from_credentials() is None


@pytest.mark.asyncio
async def test_claude_api_unauthorized_still_carries_disk_tier(tmp_path, monkeypatch):
    # A failed (unauthorized) scrape still shows a tier from the local creds file.
    creds = tmp_path / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text(json.dumps({"claudeAiOauth": {"subscriptionType": "max"}}))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with patch("providers.claude.http_json_async", return_value=(403, {})):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "unauthorized"   # status unchanged
    assert res["tier"] == "Max"              # disk fallback stamped


@pytest.mark.asyncio
async def test_claude_api_success_tier_overrides_disk(tmp_path, monkeypatch):
    # API tier wins over the disk fallback when the scrape succeeds.
    creds = tmp_path / ".claude" / ".credentials.json"
    creds.parent.mkdir(parents=True)
    creds.write_text(json.dumps({"claudeAiOauth": {"subscriptionType": "max"}}))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    summary = {"five_hour": {"utilization": 5, "resets_at": "2099-01-01T00:00:00Z"}}

    def side_effect(url, jar, timeout):
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage_summary"):
            return (200, summary)
        return (404, {})

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "ok"
    assert res["tier"] == "Pro"   # API "Pro" beats disk "Max"


@pytest.mark.asyncio
async def test_claude_api_prefers_usage_summary_sequential_skips_usage():
    # usage_summary is PREFERRED and the /usage endpoint is now only fetched when
    # usage_summary produced NO limits. When usage_summary succeeds, /usage must NOT
    # be fetched at all (one fewer GET per refresh — rate-limit avoidance).
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    summary = {"five_hour": {"utilization": 50, "resets_at": "2099-01-01T00:00:00Z"}}
    seen: set[str] = set()

    def side_effect(url, jar, timeout):
        seen.add(url.rsplit("/", 1)[-1])
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage_summary"):
            return (200, summary)
        return (404, {})

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)

    assert res["status"] == "ok"
    session = next(lim for lim in res["limits"] if lim["label"] == "Session")
    assert session["percent"] == 50
    # usage_summary + the two throttled endpoints were fetched; /usage was SKIPPED.
    assert {"credits", "overage_spend_limit", "usage_summary"} <= seen
    assert "usage" not in seen


@pytest.mark.asyncio
async def test_claude_api_falls_back_to_usage_when_summary_empty():
    # usage_summary returns no limits -> /usage IS fetched and used.
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    usage = {"five_hour": {"utilization": 77, "resets_at": "2099-01-01T00:00:00Z"}}
    seen: set[str] = set()

    def side_effect(url, jar, timeout):
        seen.add(url.rsplit("/", 1)[-1])
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage_summary"):
            return (200, {})  # no recognizable limits
        if url.endswith("/usage"):
            return (200, usage)
        return (404, {})

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)

    assert res["status"] == "ok"
    session = next(lim for lim in res["limits"] if lim["label"] == "Session")
    assert session["percent"] == 77
    assert "usage" in seen  # the fallback fired


@pytest.mark.asyncio
async def test_claude_api_throttles_credit_calls_when_prev_fresh():
    # prev's creditBalance.fetchedAt < CREDIT_REFRESH_SECONDS -> credits + overage GETs
    # are SKIPPED and the prior creditBalance + Monthly row are carried forward.
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    summary = {"five_hour": {"utilization": 42, "resets_at": "2099-01-01T00:00:00Z"}}
    seen: set[str] = set()

    def side_effect(url, jar, timeout):
        seen.add(url.rsplit("/", 1)[-1])
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage_summary"):
            return (200, summary)
        return (404, {})

    fresh = dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    prev = {
        "creditBalance": {"amount": 12.5, "fetchedAt": fresh},
        "limits": [{"label": "Monthly", "percent": 33, "usedText": "$3.30 / $10"}],
    }

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0, prev=prev)

    assert res["status"] == "ok"
    # The warm path hits EXACTLY the org list + usage_summary — no credits/overage,
    # and no /usage fallback (usage_summary produced a limit). An EXACT-set assertion
    # (not just "credits not in seen") catches any newly-added call regressing the throttle.
    assert seen == {"organizations", "usage_summary"}
    # Prior values carried forward.
    assert res["creditBalance"]["amount"] == 12.5
    assert any(str(lim.get("label", "")).lower() == "monthly" for lim in res["limits"])


@pytest.mark.asyncio
async def test_claude_api_refetches_credit_calls_when_prev_stale():
    # prev's fetchedAt >= CREDIT_REFRESH_SECONDS -> the two GETs fire again.
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    summary = {"five_hour": {"utilization": 42, "resets_at": "2099-01-01T00:00:00Z"}}
    seen: set[str] = set()

    def side_effect(url, jar, timeout):
        seen.add(url.rsplit("/", 1)[-1])
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage_summary"):
            return (200, summary)
        return (404, {})

    old = (dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1000)).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")
    prev = {"creditBalance": {"amount": 12.5, "fetchedAt": old}, "limits": []}

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0, prev=prev)

    assert res["status"] == "ok"
    assert "credits" in seen
    assert "overage_spend_limit" in seen


@pytest.mark.asyncio
async def test_claude_api_fetches_credit_calls_when_prev_none():
    # No prev -> both GETs fire (baseline behaviour, back-compatible default).
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    summary = {"five_hour": {"utilization": 42, "resets_at": "2099-01-01T00:00:00Z"}}
    seen: set[str] = set()

    def side_effect(url, jar, timeout):
        seen.add(url.rsplit("/", 1)[-1])
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage_summary"):
            return (200, summary)
        return (404, {})

    with patch("providers.claude.http_json_async", side_effect=side_effect):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)

    assert res["status"] == "ok"
    assert {"credits", "overage_spend_limit"} <= seen


@pytest.mark.asyncio
async def test_claude_api_throttles_when_credit_balance_unparseable():
    # /prepaid/credits answers 200 but has NO parseable prepaid balance (the common
    # case for accounts without prepaid credits). The first refresh must still stamp an
    # amount-less sentinel creditBalance carrying fetchedAt, so the SECOND refresh within
    # CREDIT_REFRESH_SECONDS skips the two slow GETs entirely — and after the window they fire.
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_pro"}]
    summary = {"five_hour": {"utilization": 42, "resets_at": "2099-01-01T00:00:00Z"}}

    def make_side_effect(seen):
        def side_effect(url, jar, timeout):
            seen.add(url.rsplit("/", 1)[-1])
            if url.endswith("/organizations"):
                return (200, orgs)
            if url.endswith("/usage_summary"):
                return (200, summary)
            # /prepaid/credits + /overage_spend_limit answer 200 with nothing parseable.
            return (200, {})
        return side_effect

    # First refresh (no prev): credits + overage ARE fetched, come back empty, and a
    # sentinel creditBalance is stamped.
    seen1: set[str] = set()
    with patch("providers.claude.parse_claude_credit_balance", return_value=None), \
         patch("providers.claude.http_json_async", side_effect=make_side_effect(seen1)):
        res1 = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)

    assert res1["status"] == "ok"
    assert {"credits", "overage_spend_limit"} <= seen1
    # The sentinel: an amount-less dict with a fresh fetchedAt (throttle gate).
    assert isinstance(res1["creditBalance"], dict)
    assert "amount" not in res1["creditBalance"]
    assert isinstance(res1["creditBalance"].get("fetchedAt"), str)

    # Second refresh within the window, feeding res1 as prev: the two slow GETs are SKIPPED.
    seen2: set[str] = set()
    with patch("providers.claude.parse_claude_credit_balance", return_value=None), \
         patch("providers.claude.http_json_async", side_effect=make_side_effect(seen2)):
        res2 = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0, prev=res1)

    assert res2["status"] == "ok"
    assert "credits" not in seen2
    assert "overage_spend_limit" not in seen2

    # A prev whose sentinel is older than the window: the two GETs fire again.
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1000)).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")
    stale_prev = {"creditBalance": {"fetchedAt": old}, "limits": []}
    seen3: set[str] = set()
    with patch("providers.claude.parse_claude_credit_balance", return_value=None), \
         patch("providers.claude.http_json_async", side_effect=make_side_effect(seen3)):
        res3 = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0, prev=stale_prev)

    assert res3["status"] == "ok"
    assert "credits" in seen3
    assert "overage_spend_limit" in seen3



def test_gemini_web_missing_cookies():
    res = providers.gemini.run_gemini_web([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "missing-cookies"
    assert res["label"] == "Gemini"


def test_gemini_web_unauthorized():
    # Empty token cache -> the full-scrape path.
    with patch("providers.gemini._load_gemini_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(401, "")):
        res = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)
    assert res["status"] == "unauthorized"
    assert "401" not in res["message"] and "gemini.google.com" in res["message"]


def test_gemini_web_missing_rpc_tokens():
    # 200 but the HTML lacks the SNlM0e/cfb2h/FdrFJe tokens -> api-empty.
    with patch("providers.gemini._load_gemini_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html>no tokens here</html>")):
        res = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)
    assert res["status"] == "api-empty"
    assert "RPC" not in res["message"] and "Gemini" in res["message"]


# The logged-OUT shell of the WIZ app (observed live 2026-07-02): the page still embeds
# cfb2h/FdrFJe but NOT the auth token SNlM0e, and carries a sign-in URL. That means the
# session cookies no longer authenticate — actionable, so it must classify as
# `unauthorized` (not `api-empty`, which reads as a page-shape regression).
_SIGNED_OUT_HTML = (
    '<html><script>window.WIZ_global_data = {"cfb2h":"boq_assistantbardwebserver_1",'
    '"FdrFJe":"-813:20"};</script>'
    '<a href="https://accounts.google.com/ServiceLogin?continue=x">Sign in</a></html>'
)


def test_gemini_web_signed_out_shell_is_unauthorized():
    with patch("providers.gemini._load_gemini_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, _SIGNED_OUT_HTML)):
        res = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)
    assert res["status"] == "unauthorized"
    assert "sign in to gemini.google.com" in res["message"]


def test_google_one_signed_out_shell_is_unauthorized():
    with patch("providers.gemini._load_google_one_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, _SIGNED_OUT_HTML)):
        res = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)
    assert res["status"] == "unauthorized"
    assert "sign in to one.google.com" in res["message"]


def test_gemini_web_fast_path_skips_html_get(monkeypatch):
    # Cached tokens + a POST that yields limits => the usage-HTML GET is skipped; limits still
    # come from the live POST.
    monkeypatch.setattr(providers.gemini, "_load_gemini_tokens", lambda: ("AT", "BL", "SID"))
    limits = [{"label": "Session", "percent": 12.0, "unit": "%"}]

    def post(jar, timeout, rpc, at, bl, sid):
        assert (at, bl, sid) == ("AT", "BL", "SID")  # cached tokens used
        return (200, "payload")

    with patch("providers.gemini.http_text",
               side_effect=AssertionError("usage-HTML GET must be skipped on a cache hit")), \
         patch("providers.gemini.post_gemini_batchexecute", side_effect=post), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_gemini_usage_info", return_value=limits):
        res = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)

    assert res["status"] == "ok"
    assert res["limits"] == limits


def test_gemini_web_falls_back_when_cached_tokens_empty(monkeypatch):
    # Cached tokens present but the POST yields EMPTY limits (stale) => the full HTML scrape
    # runs and succeeds. An empty cached result never surfaces as a wrong/empty answer.
    monkeypatch.setattr(providers.gemini, "_load_gemini_tokens", lambda: ("OLD", "OLD", "OLD"))
    monkeypatch.setattr(providers.gemini, "_save_gemini_tokens", lambda *a: None)
    fresh = [{"label": "Weekly", "percent": 8.0, "unit": "%"}]
    gets = {"n": 0}

    def http_text(url, *a, **k):
        gets["n"] += 1
        return (200, "<html>fresh</html>")

    # First parse (cached fast-path POST) -> empty; second (scrape POST) -> fresh limits.
    parsed = iter([[], fresh])
    with patch("providers.gemini.http_text", side_effect=http_text), \
         patch("providers.gemini.extract_embedded_config_value",
               side_effect=lambda h, key: {"SNlM0e": "A", "cfb2h": "B", "FdrFJe": "S"}[key]), \
         patch("providers.gemini.post_gemini_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_gemini_usage_info", side_effect=lambda p: next(parsed)):
        res = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)

    assert res["status"] == "ok"
    assert res["limits"] == fresh
    assert gets["n"] == 1  # the HTML GET ran (fallback engaged)


def test_gemini_web_full_flow_caches_then_fast_path(tmp_path, monkeypatch):
    # End-to-end: cold run scrapes HTML + persists tokens (0600 atomic); next run reads that
    # cache and skips the GET.
    monkeypatch.setattr(providers.gemini, "_GEMINI_TOKEN_CACHE", tmp_path / "g.json")
    limits = [{"label": "Session", "percent": 5.0, "unit": "%"}]

    with patch("providers.gemini.http_text", return_value=(200, "<html>cold</html>")), \
         patch("providers.gemini.extract_embedded_config_value",
               side_effect=lambda h, key: {"SNlM0e": "A", "cfb2h": "B", "FdrFJe": "S"}[key]), \
         patch("providers.gemini.post_gemini_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_gemini_usage_info", return_value=limits):
        cold = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)

    assert cold["status"] == "ok"
    import json
    persisted = json.loads((tmp_path / "g.json").read_text(encoding="utf-8"))
    assert (persisted["at"], persisted["bl"], persisted["sid"]) == ("A", "B", "S")
    assert (tmp_path / "g.json").stat().st_mode & 0o777 == 0o600  # session secrets -> 0600

    with patch("providers.gemini.http_text",
               side_effect=AssertionError("GET must be skipped once tokens are cached")), \
         patch("providers.gemini.post_gemini_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_gemini_usage_info", return_value=limits):
        warm = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)

    assert warm["status"] == "ok"
    assert warm["limits"] == limits



def test_google_one_credits_missing_cookies():
    # offline / no one.google.com cookies -> missing-cookies, no credit balance.
    res = providers.gemini.run_google_one_credits([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "missing-cookies"
    assert res["creditBalance"] is None


def test_google_one_credits_empty_without_tokens():
    # Cookies match, page loads 200 but without RPC tokens -> api-empty; empty token cache -> full-scrape path.
    with patch("providers.gemini._load_google_one_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html></html>")):
        res = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)
    assert res["status"] == "api-empty"
    assert res["creditBalance"] is None


def test_google_one_credits_fast_path_skips_html_get(monkeypatch):
    # Cached tokens + a POST that yields a balance => the ~0.6s activity-HTML GET is skipped
    # entirely; the balance still comes from the live POST.
    monkeypatch.setattr(providers.gemini, "_load_google_one_tokens", lambda: ("AT", "BL", "SID"))

    def post_with_cached(jar, timeout, rpc, at, bl, sid):
        assert (at, bl, sid) == ("AT", "BL", "SID")  # the cached tokens were used
        return (200, "payload")

    with patch("providers.gemini.http_text",
               side_effect=AssertionError("activity-HTML GET must be skipped on a cache hit")), \
         patch("providers.gemini.post_google_one_batchexecute", side_effect=post_with_cached), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_google_one_credits", return_value={"credits": 1234, "expiration": ""}):
        res = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)

    assert res["status"] == "ok"
    assert res["creditBalance"]["amount"] == 1234


def test_google_one_credits_falls_back_when_cached_tokens_stale(monkeypatch):
    # Cached tokens present but the POST yields no balance (stale/expired) => the full HTML
    # scrape runs, succeeds, and refreshes the cache. A stale token never surfaces as an error.
    monkeypatch.setattr(providers.gemini, "_load_google_one_tokens", lambda: ("OLD", "OLD", "OLD"))
    saved: dict[str, str] = {}
    monkeypatch.setattr(providers.gemini, "_save_google_one_tokens",
                        lambda at, bl, sid: saved.update(at=at, bl=bl, sid=sid))

    def post(jar, timeout, rpc, at, bl, sid):
        return (200, "payload") if at == "FRESH_AT" else (401, "")  # cached OLD tokens rejected

    with patch("providers.gemini.http_text", return_value=(200, "<html>fresh</html>")), \
         patch("providers.gemini.extract_embedded_config_value",
               side_effect=lambda h, key: {"SNlM0e": "FRESH_AT", "cfb2h": "FRESH_BL", "FdrFJe": "FRESH_SID"}[key]), \
         patch("providers.gemini.post_google_one_batchexecute", side_effect=post), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_google_one_credits", return_value={"credits": 999, "expiration": ""}):
        res = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)

    assert res["status"] == "ok"
    assert res["creditBalance"]["amount"] == 999
    assert saved == {"at": "FRESH_AT", "bl": "FRESH_BL", "sid": "FRESH_SID"}  # fresh tokens cached


def test_google_one_credits_full_flow_caches_then_fast_path(tmp_path, monkeypatch):
    # End-to-end: a cold run (no cache) scrapes the HTML, persists the tokens atomically, and
    # the NEXT run reads that cache and skips the GET — the real save+load round-trip.
    monkeypatch.setattr(providers.gemini, "_GOOGLE_ONE_TOKEN_CACHE", tmp_path / "tok.json")

    with patch("providers.gemini.http_text", return_value=(200, "<html>cold</html>")), \
         patch("providers.gemini.extract_embedded_config_value",
               side_effect=lambda h, key: {"SNlM0e": "A", "cfb2h": "B", "FdrFJe": "S"}[key]), \
         patch("providers.gemini.post_google_one_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_google_one_credits", return_value={"credits": 42, "expiration": ""}):
        cold = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)

    assert cold["status"] == "ok"
    import json
    persisted = json.loads((tmp_path / "tok.json").read_text(encoding="utf-8"))
    assert (persisted["at"], persisted["bl"], persisted["sid"]) == ("A", "B", "S")
    assert isinstance(persisted["ts"], (int, float))
    assert (tmp_path / "tok.json").stat().st_mode & 0o777 == 0o600  # session secrets -> 0600

    # Second run: cache present and fresh -> fast path, no HTML GET.
    with patch("providers.gemini.http_text",
               side_effect=AssertionError("GET must be skipped once tokens are cached")), \
         patch("providers.gemini.post_google_one_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_google_one_credits", return_value={"credits": 42, "expiration": ""}):
        warm = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)

    assert warm["status"] == "ok"
    assert warm["creditBalance"]["amount"] == 42


def test_google_one_credits_zero_balance_accepted_on_fast_path_and_full_scrape(monkeypatch):
    # 0 credits is a valid balance (`credits is not None`), so it must NOT trigger HTML fallback
    # on the cached fast path and must NOT map to `api-empty` on the full scrape.
    monkeypatch.setattr(providers.gemini, "_load_google_one_tokens", lambda: ("AT", "BL", "SID"))
    with patch("providers.gemini.http_text",
               side_effect=AssertionError("zero balance must not fall back to HTML GET")), \
         patch("providers.gemini.post_google_one_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_google_one_credits", return_value={"credits": 0, "expiration": ""}):
        fast = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)
    assert fast["status"] == "ok"
    assert fast["creditBalance"]["amount"] == 0

    saved: dict[str, str] = {}
    monkeypatch.setattr(providers.gemini, "_load_google_one_tokens", lambda: None)
    monkeypatch.setattr(providers.gemini, "_save_google_one_tokens",
                        lambda at, bl, sid: saved.update(at=at, bl=bl, sid=sid))
    with patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value",
               side_effect=lambda h, key: {"SNlM0e": "A", "cfb2h": "B", "FdrFJe": "S"}[key]), \
         patch("providers.gemini.post_google_one_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"_": 1}), \
         patch("providers.gemini.parse_google_one_credits", return_value={"credits": 0, "expiration": ""}):
        full = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)
    assert full["status"] == "ok"
    assert full["creditBalance"]["amount"] == 0
    assert saved == {"at": "A", "bl": "B", "sid": "S"}


@pytest.mark.parametrize("code", [401, 403])
def test_batchexecute_auth_action_url_parity(code):
    # Gemini attaches actionUrl on 401/403 (HTML and RPC) and signed-out shells;
    # Google One never attaches actionUrl and uses distinct HTML vs RPC fallback labels.
    with patch("providers.gemini._load_gemini_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(code, "")):
        gem_html = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)
    assert gem_html["status"] == "unauthorized"
    assert gem_html["messageKey"] == "unauthorized"
    assert gem_html["message"] == "Gemini session expired — sign in to gemini.google.com in your browser"
    assert gem_html["actionUrl"] == providers.gemini.GEMINI_SIGNIN_FALLBACK

    with patch("providers.gemini._load_google_one_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(code, "")):
        g1_html = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)
    assert g1_html["status"] == "unauthorized"
    assert g1_html["messageKey"] == "unauthorized"
    assert g1_html["message"] == f"Google One rejected session cookies ({code})"
    assert "actionUrl" not in g1_html

    tokens = lambda h, key: {"SNlM0e": "A", "cfb2h": "B", "FdrFJe": "S"}[key]
    with patch("providers.gemini._load_gemini_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value", side_effect=tokens), \
         patch("providers.gemini.post_gemini_batchexecute", return_value=(code, "")):
        gem_rpc = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)
    assert gem_rpc["status"] == "unauthorized"
    assert gem_rpc["messageKey"] == "unauthorized"
    assert gem_rpc["message"] == "Gemini session expired — sign in to gemini.google.com in your browser"
    assert gem_rpc["actionUrl"] == providers.gemini.GEMINI_SIGNIN_FALLBACK

    with patch("providers.gemini._load_google_one_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value", side_effect=tokens), \
         patch("providers.gemini.post_google_one_batchexecute", return_value=(code, "")):
        g1_rpc = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)
    assert g1_rpc["status"] == "unauthorized"
    assert g1_rpc["messageKey"] == "unauthorized"
    assert g1_rpc["message"] == f"Google One credits RPC rejected session cookies ({code})"
    assert "actionUrl" not in g1_rpc


def test_batchexecute_signed_out_action_url_parity():
    with patch("providers.gemini._load_gemini_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, _SIGNED_OUT_HTML)):
        gem = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)
    assert gem["status"] == "unauthorized"
    assert gem["actionUrl"] == "https://accounts.google.com/ServiceLogin?continue=x"

    with patch("providers.gemini._load_google_one_tokens", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, _SIGNED_OUT_HTML)):
        g1 = providers.gemini.run_google_one_credits([_cookie("one.google.com")], timeout=1.0)
    assert g1["status"] == "unauthorized"
    assert "actionUrl" not in g1


@pytest.mark.parametrize(
    "runner,cookie_domain,load_attr,post_attr,service_name,unreachable_msg,page_http_msg,rpc_http_msg,parse_msg",
    [
        (
            providers.gemini.run_gemini_web,
            "gemini.google.com",
            "_load_gemini_tokens",
            "post_gemini_batchexecute",
            "Gemini",
            "Couldn't reach Gemini",
            "Gemini usage service is temporarily unavailable",
            "Gemini usage service is temporarily unavailable",
            "Couldn't read Gemini usage response",
        ),
        (
            providers.gemini.run_google_one_credits,
            "one.google.com",
            "_load_google_one_tokens",
            "post_google_one_batchexecute",
            "Google One",
            "connection refused",
            "Google One activity page returned HTTP 503",
            "Google One credits RPC returned HTTP 502",
            "Google One credits parse failed: malformed",
        ),
    ],
    ids=["gemini", "google-one"],
)
def test_batchexecute_timeout_and_http_error_mapping(
    runner, cookie_domain, load_attr, post_attr, service_name, unreachable_msg, page_http_msg, rpc_http_msg, parse_msg
):
    import urllib.error

    cookies = [_cookie(cookie_domain)]
    tokens = lambda h, key: {"SNlM0e": "A", "cfb2h": "B", "FdrFJe": "S"}[key]

    # HTML GET timeout -> timeout
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", side_effect=TimeoutError("slow")):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "timeout"
    assert res["messageKey"] == "timeout"
    assert res["message"] == f"{service_name} request timed out"

    # HTML GET non-timeout exception -> unreachable api-error
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", side_effect=OSError("connection refused")):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "api-error"
    assert res["messageKey"] == "unreachable"
    assert res["message"] == unreachable_msg

    # HTML GET non-2xx -> api-error
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", return_value=(503, "")):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "api-error"
    assert res["messageKey"] == "service-unavailable"
    assert res["message"] == page_http_msg

    # HTML GET 200 with empty body still proceeds to token extraction -> page-empty
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "")):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "api-empty"
    assert res["messageKey"] == "page-empty"

    # RPC POST wrapped TimeoutError -> timeout
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value", side_effect=tokens), \
         patch(f"providers.gemini.{post_attr}", side_effect=urllib.error.URLError(TimeoutError())):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "timeout"
    assert res["messageKey"] == "timeout"
    assert res["message"] == f"{service_name} request timed out"

    # RPC POST non-timeout exception -> unreachable api-error
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value", side_effect=tokens), \
         patch(f"providers.gemini.{post_attr}", side_effect=OSError("connection refused")):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "api-error"
    assert res["messageKey"] == "unreachable"
    assert res["message"] == unreachable_msg

    # RPC POST non-2xx -> api-error
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value", side_effect=tokens), \
         patch(f"providers.gemini.{post_attr}", return_value=(502, "")):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "api-error"
    assert res["messageKey"] == "service-unavailable"
    assert res["message"] == rpc_http_msg

    # Parse failure -> api-error with service-specific prefix
    with patch(f"providers.gemini.{load_attr}", return_value=None), \
         patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value", side_effect=tokens), \
         patch(f"providers.gemini.{post_attr}", return_value=(200, "bad")), \
         patch("providers.gemini.parse_batchexecute_payload", side_effect=ValueError("malformed")):
        res = runner(cookies, timeout=1.0)
    assert res["status"] == "api-error"
    assert res["messageKey"] == "parse-error"
    assert res["message"] == parse_msg


@pytest.mark.parametrize(
    "runner,cookie_domain",
    [
        (providers.gemini.run_gemini_web, "gemini.google.com"),
        (providers.gemini.run_google_one_credits, "one.google.com"),
    ],
    ids=["gemini", "google-one"],
)
def test_batchexecute_string_pinned_store_forwarded_as_preferred_profile(runner, cookie_domain):
    cookies = [_cookie(cookie_domain)]
    seen: list[tuple[tuple[str, str] | None, str | None]] = []

    def fake_has_session_cookies(
        _cookies,
        _domains,
        *,
        pinned_store=None,
        preferred_profile=None,
        primary_domains=None,
    ):
        seen.append((pinned_store, preferred_profile))
        return False

    with patch("providers.gemini.has_session_cookies", side_effect=fake_has_session_cookies):
        res = runner(cookies, timeout=1.0, pinned_store="Chrome:Profile 1")
    assert res["status"] == "missing-cookies"
    assert seen == [(None, "Chrome:Profile 1")]


def test_post_batchexecute_wrappers_build_expected_requests():
    import urllib.parse

    captured: list[tuple[str, dict]] = []

    def fake_http_text(url, jar, timeout, **kwargs):
        captured.append((url, kwargs))
        return (200, "ok")

    with patch("providers.gemini.http_text", side_effect=fake_http_text):
        providers.gemini.post_gemini_batchexecute(None, 5.0, "jSf9Qc", "AT1", "BL1", "SID1")
        providers.gemini.post_google_one_batchexecute(None, 5.0, "DrWK4", "AT2", "BL2", "SID2")

    gem_url, gem_kw = captured[0]
    gem_parsed = urllib.parse.urlparse(gem_url)
    gem_qs = urllib.parse.parse_qs(gem_parsed.query)
    assert gem_url.startswith(providers.gemini.GEMINI_BATCH_URL + "?")
    assert gem_qs["rpcids"] == ["jSf9Qc"]
    assert gem_qs["source-path"] == ["/usage"]
    assert "soc-app" not in gem_qs
    assert urllib.parse.parse_qs(gem_kw["body"].decode("utf-8")) == {
        "f.req": ['[[["jSf9Qc","[]",null,"generic"]]]'],
        "at": ["AT1"],
    }
    assert gem_kw["headers"]["Origin"] == "https://gemini.google.com"
    assert gem_kw["headers"]["Referer"] == providers.gemini.GEMINI_USAGE_URL

    g1_url, g1_kw = captured[1]
    g1_parsed = urllib.parse.urlparse(g1_url)
    g1_qs = urllib.parse.parse_qs(g1_parsed.query)
    assert g1_url.startswith(providers.gemini.GOOGLE_ONE_BATCH_URL + "?")
    assert g1_qs["rpcids"] == ["DrWK4"]
    assert g1_qs["source-path"] == ["/ai/activity"]
    assert g1_qs["soc-app"] == ["727"]
    assert g1_qs["soc-platform"] == ["1"]
    assert g1_qs["soc-device"] == ["1"]
    assert urllib.parse.parse_qs(g1_kw["body"].decode("utf-8")) == {
        "f.req": ['[[["DrWK4","[null,[]]",null,"1"]]]'],
        "at": ["AT2"],
    }
    assert g1_kw["headers"]["Origin"] == "https://one.google.com"
    assert g1_kw["headers"]["Referer"] == providers.gemini.GOOGLE_ONE_ACTIVITY_URL



def test_antigravity_local_not_running():
    # No language-server process found -> not-running fallback (no /proc touched).
    with patch("providers.antigravity.find_antigravity_process", return_value=None), \
         patch("providers.antigravity.antigravity_installed", return_value=True):
        res = providers.antigravity.run_antigravity_local(timeout=1.0)
    assert res["status"] == "not-running"
    assert res["label"] == "Antigravity"
    assert res["limits"] == []


def test_antigravity_remote_no_credentials():
    # No OAuth credentials on disk -> the early "missing-oauth" fallback (no
    # ~/.gemini read happens because load_antigravity_oauth_credentials is mocked
    # to return an empty list).
    with patch("providers.antigravity.load_antigravity_oauth_credentials", return_value=[]):
        res = providers.antigravity.run_antigravity_remote(timeout=1.0)
    assert res["status"] == "missing-oauth"
    assert res["label"] == "Antigravity"
    assert res["limits"] == []


def test_antigravity_remote_oauth_unavailable(capsys):
    # A credential source exists but the per-credential fetch fails for every
    # source -> the loop returns "api-error" with plain user copy while logging scrubbed details.
    creds = ({"access_token": "tok"}, Path("/dev/null"), {}, "antigravity-cli-oauth")
    with patch("providers.antigravity.load_antigravity_oauth_credentials", return_value=[creds]), \
         patch(
             "providers.antigravity.run_antigravity_remote_with_credentials",
             side_effect=RuntimeError("boom Bearer ya29.SECRET123456"),
         ):
        res = providers.antigravity.run_antigravity_remote(timeout=1.0)
    assert res["status"] == "api-error"
    assert "boom" not in res["message"]
    assert "antigravity-cli-oauth" not in res["message"]
    assert "ya29." not in res["message"]
    assert "; " not in res["message"]
    assert res["limits"] == []
    err = capsys.readouterr().err
    assert "ya29.SECRET123456" not in err
    assert "[REDACTED]" in err


# ---------------------------------------------------------------------------
# run_antigravity_remote_with_credentials + the OAuth-refresh/Cloud-Code-API
# chain it drives (antigravity_token_expiry_seconds, refresh_antigravity_
# credentials, antigravity_bearer_json, antigravity_project_id). Only
# urllib.request.urlopen is mocked (matching test_backend.py's
# test_post_local_json_ssl_relaxed style) so the real request-construction,
# expiry, refresh and persistence logic all actually run.
# ---------------------------------------------------------------------------

_ANTIGRAVITY_QUOTA_SAMPLE = {
    "groups": [
        {
            "displayName": "Gemini Models",
            "buckets": [
                {"bucketId": "gemini-weekly", "window": "weekly",
                 "resetTime": "2099-06-28T03:18:59Z", "remainingFraction": 0.9},
                {"bucketId": "gemini-5h", "window": "5h",
                 "resetTime": "2099-06-24T01:03:34Z", "remainingFraction": 0.8},
            ],
        },
    ],
}


class _FakeHTTPResponse:
    """Minimal stand-in for both `urllib.request.urlopen` and `http.client.HTTPResponse`."""

    def __init__(self, status, payload, headers=None, will_close=False):
        self.status = status
        self._payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.will_close = will_close

    def read(self, n=-1):
        if n is None or n < 0:
            return self._payload
        return self._payload[:n]

    def getheader(self, name, default=None):
        return self._headers.get(name.lower(), default)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_antigravity_transport(handler, *, connections=None):
    """Patch both `urllib.request.urlopen` (OAuth token refresh) and `http.client.HTTPSConnection`
    (Cloud Code keep-alive RPCs) through a single per-URL handler, with proxy lookup cleared so
    the host environment cannot redirect tests onto the proxy fallback."""

    class _FakeHTTPSConnection:
        def __init__(self, host, port=None, timeout=None, context=None):
            self.host = host
            self.port = port
            self.timeout = timeout
            self.context = context
            self.sock = None
            self.closed = False
            self.requests = []
            self._pending_response = None
            if connections is not None:
                connections.append(self)

        def request(self, method, target, body=None, headers=None):
            netloc = f"{self.host}:{self.port}" if self.port else self.host
            url = f"https://{netloc}{target}"
            req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
            self.requests.append(req)
            self._pending_response = handler(req, timeout=self.timeout, context=self.context)

        def getresponse(self):
            return self._pending_response

        def close(self):
            self.closed = True

    stack = contextlib.ExitStack()
    stack.enter_context(patch("urllib.request.urlopen", side_effect=handler))
    stack.enter_context(patch("http.client.HTTPSConnection", side_effect=_FakeHTTPSConnection))
    stack.enter_context(patch("urllib.request.getproxies", return_value={}))
    return stack


def _fake_urlopen(oauth_payload=None, oauth_raises=None,
                   load_code_assist=(200, {"currentTier": {"name": "Google AI Ultra"}}),
                   quota_summary=(200, _ANTIGRAVITY_QUOTA_SAMPLE)):
    """Build a request stand-in that routes on request URL, mirroring the
    per-URL side_effect style used for run_claude_api / run_codex_rpc above."""
    def fake(request, timeout=None, context=None):
        url = request.full_url
        if "oauth2.googleapis.com/token" in url:
            if oauth_raises is not None:
                raise oauth_raises
            return _FakeHTTPResponse(200, oauth_payload or {})
        if "loadCodeAssist" in url:
            return _FakeHTTPResponse(*load_code_assist)
        if "retrieveUserQuotaSummary" in url:
            return _FakeHTTPResponse(*quota_summary)
        return _FakeHTTPResponse(404, {})
    return fake


def test_antigravity_remote_with_credentials_success(tmp_path):
    # Non-expired token -> no refresh call; loadCodeAssist + retrieveUserQuotaSummary both
    # succeed -> the quota-summary primary path wins ("ok" + limitsSource=quota-summary).
    credentials = {
        "access_token": "tok-1",
        "expiry_date": int((time.time() + 3600) * 1000),  # 1h from now, epoch-ms
    }
    with _patch_antigravity_transport(_fake_urlopen()):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=1.0,
        )
    assert res["status"] == "ok"
    assert res["source"] == "test-source"
    assert res["limitsSource"] == "quota-summary"
    assert res["tier"] == "Google AI Ultra"
    assert len(res["limits"]) == 2  # one group x (5h, weekly)


def test_antigravity_summary_without_gemini_group_takes_gemini_from_available_models(tmp_path):
    summary = {"groups": [{"displayName": "Claude and GPT models", "buckets": [
        {"bucketId": "3p-weekly", "window": "weekly",
         "resetTime": "2099-06-28T03:18:59Z", "remainingFraction": 1},
        {"bucketId": "3p-5h", "window": "5h",
         "resetTime": "2099-06-24T01:03:34Z", "remainingFraction": 1},
    ]}]}
    models = {"models": {
        "gemini-3-flash": {"quotaInfo": {"remainingFraction": 0.75,
                                         "resetTime": "2099-06-24T00:33:30Z"}},
        "claude-opus-5-5-high": {"quotaInfo": {"remainingFraction": 1,
                                               "resetTime": "2099-06-24T01:03:34Z"}},
    }}
    base = _fake_urlopen(quota_summary=(200, summary))

    def fake(request, timeout=None, context=None):
        if "fetchAvailableModels" in request.full_url:
            return _FakeHTTPResponse(200, models)
        return base(request, timeout, context)

    credentials = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}
    with _patch_antigravity_transport(fake):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=1.0,
        )
    assert res["limitsSource"] == "quota-summary"
    assert [(lane["label"], lane.get("sublabel")) for lane in res["limits"]] == [
        ("Gemini", None), ("Claude · GPT", "5-hour"), ("Claude · GPT", "Weekly")]
    assert res["limits"][0]["percent"] == 25.0


def test_antigravity_daily_summary_without_gemini_never_reads_prod(tmp_path):
    claude_group = {"displayName": "Claude and GPT models", "buckets": [
        {"window": "weekly", "resetTime": "2099-06-28T03:18:59Z", "remainingFraction": 1},
        {"window": "5h", "resetTime": "2099-06-24T01:03:34Z", "remainingFraction": 1},
    ]}
    unused_gemini_group = {"displayName": "Gemini Models", "buckets": [
        {"window": "weekly", "resetTime": "2099-06-27T04:27:51Z", "remainingFraction": 1},
        {"window": "5h", "resetTime": "2099-06-24T00:33:30Z", "remainingFraction": 1},
    ]}
    models = {"models": {"gemini-3-flash": {
        "displayName": "Gemini 3 Flash",
        "quotaInfo": {"remainingFraction": 0.75, "resetTime": "2099-06-24T00:33:30Z"},
    }}}
    base = _fake_urlopen()
    seen = []

    def fake(request, timeout=None, context=None):
        url = request.full_url
        seen.append(url)
        if "retrieveUserQuotaSummary" in url:
            groups = [claude_group] if "daily-" in url else [unused_gemini_group, claude_group]
            return _FakeHTTPResponse(200, {"groups": groups})
        if "fetchAvailableModels" in url:
            return _FakeHTTPResponse(200, models)
        return base(request, timeout, context)

    credentials = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}
    with patch.object(providers.antigravity, "antigravity_cloudcode_host",
                      return_value="daily-cloudcode-pa.googleapis.com"), \
            _patch_antigravity_transport(fake):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=1.0,
        )
    assert [(lane["label"], lane.get("sublabel"), lane["percent"]) for lane in res["limits"]] == [
        ("Gemini", None, 25.0), ("Claude · GPT", "5-hour", 0.0), ("Claude · GPT", "Weekly", 0.0)]
    assert all("daily-" in url for url in seen if "cloudcode-pa" in url)


@pytest.mark.parametrize("hours_left, sublabel", [(2.9, "5-hour"), (30.0, None)])
def test_antigravity_daily_gemini_fill_is_labelled_by_its_reset(tmp_path, hours_left, sublabel):
    reset = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=hours_left)).isoformat()
    claude_group = {"displayName": "Claude and GPT models", "buckets": [
        {"window": "5h", "resetTime": "2099-06-24T01:03:34Z", "remainingFraction": 1}]}
    models = {"models": {"gemini-3-flash": {
        "displayName": "Gemini 3 Flash",
        "quotaInfo": {"remainingFraction": 0.955, "resetTime": reset}}}}
    base = _fake_urlopen()

    def fake(request, timeout=None, context=None):
        url = request.full_url
        if "retrieveUserQuotaSummary" in url:
            return _FakeHTTPResponse(200, {"groups": [claude_group]})
        if "fetchAvailableModels" in url:
            return _FakeHTTPResponse(200, models)
        return base(request, timeout, context)

    credentials = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}
    with patch.object(providers.antigravity, "antigravity_cloudcode_host",
                      return_value="daily-cloudcode-pa.googleapis.com"), \
            _patch_antigravity_transport(fake):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=1.0)
    assert res["limits"][0]["label"] == "Gemini"
    assert res["limits"][0].get("sublabel") == sublabel


def test_antigravity_remote_with_credentials_expired_token_refreshes(tmp_path):
    # Expired token -> refresh_antigravity_credentials exchanges the refresh_token for a new
    # access_token via oauth2.googleapis.com/token, persists it (save_antigravity_credentials),
    # and the Cloud Code calls that follow use the REFRESHED token.
    path = tmp_path / "creds.json"
    credentials = {
        "access_token": "old-tok",
        "refresh_token": "refresh-abc",
        "expiry_date": int((time.time() - 100) * 1000),  # already expired
        "client_id": "111111111111-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.apps.googleusercontent.com",
        "client_secret": "GOCSPX-" + "a" * 28,
    }
    seen_auth_headers = []
    fake = _fake_urlopen(oauth_payload={"access_token": "new-tok", "expires_in": 3600, "token_type": "Bearer"})

    def wrapped(request, timeout=None, context=None):
        auth = request.get_header("Authorization")
        if auth:
            seen_auth_headers.append(auth)
        return fake(request, timeout=timeout, context=context)

    with _patch_antigravity_transport(wrapped):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, path, {}, "test-source", timeout=1.0,
        )
    assert res["status"] == "ok"
    # The Cloud Code calls made AFTER the refresh must carry the new token, not the old one.
    assert "Bearer new-tok" in seen_auth_headers
    assert "Bearer old-tok" not in seen_auth_headers
    # refresh_antigravity_credentials persisted the refreshed credentials via
    # save_antigravity_credentials -> atomic_write_text (real disk write to tmp_path).
    assert "new-tok" in path.read_text(encoding="utf-8")


def test_antigravity_remote_with_credentials_refresh_failure(tmp_path):
    # Expired token, and the refresh POST itself fails for every OAuth client pair
    # (network error) -> refresh_antigravity_credentials returns None -> "oauth-expired",
    # without ever reaching the Cloud Code API calls.
    credentials = {
        "access_token": "old-tok",
        "refresh_token": "refresh-abc",
        "expiry_date": int((time.time() - 100) * 1000),
        "client_id": "111111111111-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.apps.googleusercontent.com",
        "client_secret": "GOCSPX-" + "a" * 28,
    }
    fake = _fake_urlopen(oauth_raises=OSError("network down"))
    with _patch_antigravity_transport(fake):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=1.0,
        )
    assert res["status"] == "oauth-expired"
    assert "test-source" not in res["message"]
    assert "sign-in expired" in res["message"].lower()
    assert not (tmp_path / "creds.json").exists()  # never reached the persist step


def test_antigravity_remote_initial_rpcs_run_concurrently(tmp_path):
    # Barrier(2) proves loadCodeAssist and retrieveUserQuotaSummary are in-flight at the same time;
    # sequential execution would time out at the barrier.
    barrier = threading.Barrier(2, timeout=2.0)
    base = _fake_urlopen()

    def fake(request, timeout=None, context=None):
        if "loadCodeAssist" in request.full_url or "retrieveUserQuotaSummary" in request.full_url:
            barrier.wait()
        return base(request, timeout=timeout, context=context)

    credentials = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}
    with _patch_antigravity_transport(fake):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=2.0,
        )
    assert res["status"] == "ok"
    assert res["limitsSource"] == "quota-summary"


def test_antigravity_remote_401_refresh_is_single_flight_and_retries_both(tmp_path):
    path = tmp_path / "creds.json"
    credentials = {
        "access_token": "stale-tok",
        "refresh_token": "refresh-abc",
        "expiry_date": int((time.time() + 3600) * 1000),
        "client_id": "111111111111-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.apps.googleusercontent.com",
        "client_secret": "GOCSPX-" + "a" * 28,
    }
    oauth_calls = []
    rpc_auth = []
    lock = threading.Lock()
    base = _fake_urlopen(oauth_payload={"access_token": "fresh-tok", "expires_in": 3600, "token_type": "Bearer"})

    def fake(request, timeout=None, context=None):
        url = request.full_url
        if "oauth2.googleapis.com/token" in url:
            with lock:
                oauth_calls.append(url)
            return base(request, timeout=timeout, context=context)
        auth = request.get_header("Authorization")
        with lock:
            rpc_auth.append((url, auth))
        if auth == "Bearer stale-tok":
            return _FakeHTTPResponse(401, {"error": {"message": "UNAUTHENTICATED"}})
        return base(request, timeout=timeout, context=context)

    with _patch_antigravity_transport(fake):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, path, {}, "test-source", timeout=2.0,
        )
    assert res["status"] == "ok"
    assert len(oauth_calls) == 1
    assert any("loadCodeAssist" in u and a == "Bearer fresh-tok" for u, a in rpc_auth)
    assert any("retrieveUserQuotaSummary" in u and a == "Bearer fresh-tok" for u, a in rpc_auth)


@pytest.mark.parametrize("lca_status, expected_status", [(500, "api-error"), (401, "unauthorized")])
def test_antigravity_remote_load_code_assist_error_precedence(tmp_path, lca_status, expected_status):
    # Even if the concurrent summary thread raises a network exception, loadCodeAssist's
    # 401 and non-200/403 status gates must win rather than surfacing the worker error.
    def fake(request, timeout=None, context=None):
        if "loadCodeAssist" in request.full_url:
            return _FakeHTTPResponse(lca_status, {"error": {"message": f"HTTP {lca_status}"}})
        if "retrieveUserQuotaSummary" in request.full_url:
            raise OSError("summary network failure")
        return _FakeHTTPResponse(404, {})

    credentials = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}
    with _patch_antigravity_transport(fake):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=2.0,
        )
    assert res["status"] == expected_status


@pytest.mark.parametrize(
    "stale_exc",
    [
        http.client.RemoteDisconnected("remote closed"),
        BrokenPipeError("broken pipe"),
        ConnectionResetError("connection reset"),
    ],
)
def test_antigravity_keep_alive_session_reconnects_once_on_stale_socket(stale_exc):
    conns = []
    call_idx = 0

    def fake(request, timeout=None, context=None):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 2:
            raise stale_exc
        return _FakeHTTPResponse(200, {"call": call_idx})

    with _patch_antigravity_transport(fake, connections=conns):
        with providers.antigravity._antigravity_https_session() as session:
            s1, d1 = providers.antigravity.antigravity_bearer_json(
                "/v1internal:loadCodeAssist", "tok", {}, 1.0, session=session)
            s2, d2 = providers.antigravity.antigravity_bearer_json(
                "/v1internal:fetchAvailableModels", "tok", {}, 1.0, session=session)
    assert (s1, d1) == (200, {"call": 1})
    assert (s2, d2) == (200, {"call": 3})
    # First connection was closed on stale error and replaced with a second connection, also closed on exit.
    assert len(conns) == 2
    assert conns[0].closed and conns[1].closed


def test_antigravity_remote_reuses_keep_alive_connection_for_followup_rpcs(tmp_path):
    # 4-RPC fallback path: loadCodeAssist + summary (concurrent, 2 conns) then fetchAvailableModels (403)
    # and retrieveUserQuota (200) must reuse the caller thread's connection (still only 2 connections total).
    conns = []
    models = {"models": {"gemini-3-flash": {
        "displayName": "Gemini 3 Flash",
        "quotaInfo": {"remainingFraction": 0.5, "resetTime": "2099-06-24T00:33:30Z"},
    }}}
    base = _fake_urlopen(quota_summary=(200, {"groups": []}))

    def fake(request, timeout=None, context=None):
        if "fetchAvailableModels" in request.full_url:
            return _FakeHTTPResponse(403, {"error": {"message": "PERMISSION_DENIED"}})
        if "retrieveUserQuota" in request.full_url and "Summary" not in request.full_url:
            return _FakeHTTPResponse(200, models)
        return base(request, timeout=timeout, context=context)

    credentials = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}
    with _patch_antigravity_transport(fake, connections=conns):
        res = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=2.0,
        )
    assert res["status"] == "partial"
    assert len(conns) == 2
    assert sorted(len(c.requests) for c in conns) == [1, 3]
    assert all(c.closed for c in conns)


def test_antigravity_session_falls_back_to_urlopen_when_https_proxy_configured():
    urlopen_calls = []

    def fake_urlopen(request, timeout=None):
        urlopen_calls.append(request.full_url)
        return _FakeHTTPResponse(200, {"proxied": True})

    with patch("urllib.request.getproxies", return_value={"https": "http://proxy.local:8080"}), \
            patch("urllib.request.proxy_bypass", return_value=False), \
            patch("urllib.request.urlopen", side_effect=fake_urlopen), \
            patch("http.client.HTTPSConnection", side_effect=AssertionError("must not bypass HTTPS proxy")):
        status, data = providers.antigravity.antigravity_bearer_json(
            "/v1internal:loadCodeAssist", "tok", {}, 1.0,
        )
    assert status == 200
    assert data == {"proxied": True}
    assert len(urlopen_calls) == 1


def test_choose_antigravity_result_parity_with_concurrent_remote(tmp_path):
    credentials = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}
    with _patch_antigravity_transport(_fake_urlopen()):
        remote = providers.antigravity.run_antigravity_remote_with_credentials(
            credentials, tmp_path / "creds.json", {}, "test-source", timeout=1.0,
        )
    local = {
        "label": "Antigravity",
        "status": "ok",
        "source": "antigravity-local",
        "tier": "Google AI Pro",
        "creditBalance": 420,
        "limits": [],
    }
    merged = providers.antigravity.choose_antigravity_result(local, remote)
    assert merged["status"] == "ok"
    assert merged["limitsSource"] == "quota-summary"
    assert merged["tier"] == "Google AI Pro"
    assert merged["creditBalance"] == 420
    assert len(merged["limits"]) == 2


def test_antigravity_token_expiry_seconds_variants():
    # Direct unit coverage of the pure helper: epoch seconds, epoch milliseconds, and
    # ISO-8601 (with trailing Z and over-precise fractional seconds) all resolve to the
    # same instant; missing/unparseable input is None.
    now = time.time()
    assert abs(providers.antigravity.antigravity_token_expiry_seconds({"expiry": now}) - now) < 1
    ms = now * 1000
    assert abs(providers.antigravity.antigravity_token_expiry_seconds({"expiry_date": ms}) - now) < 1
    iso = dt.datetime.fromtimestamp(now, tz=dt.UTC).isoformat().replace("+00:00", "Z")
    assert abs(providers.antigravity.antigravity_token_expiry_seconds({"expiryDate": iso}) - now) < 2
    iso_ns = dt.datetime.fromtimestamp(now, tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z"
    assert abs(providers.antigravity.antigravity_token_expiry_seconds({"expiryDate": iso_ns}) - now) < 2
    assert providers.antigravity.antigravity_token_expiry_seconds({}) is None
    assert providers.antigravity.antigravity_token_expiry_seconds({"expiry": "not-a-date"}) is None


def test_antigravity_project_id_variants():
    assert providers.antigravity.antigravity_project_id("nope") is None
    assert providers.antigravity.antigravity_project_id({}) is None
    assert providers.antigravity.antigravity_project_id({"cloudaicompanionProject": "proj-1"}) == "proj-1"
    assert providers.antigravity.antigravity_project_id(
        {"cloudaicompanionProject": {"id": "proj-2"}}) == "proj-2"
    assert providers.antigravity.antigravity_project_id(
        {"cloudaicompanionProject": {"projectId": "proj-3"}}) == "proj-3"


def test_antigravity_oauth_pairs_from_data():
    # Single client id + secret -> exactly that pair.
    data = b"111111111111-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.apps.googleusercontent.com " + \
        b"GOCSPX-" + b"a" * 28
    pairs = providers.antigravity.antigravity_oauth_pairs_from_data(data)
    assert pairs == [
        ("111111111111-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.apps.googleusercontent.com", "GOCSPX-" + "a" * 28)
    ]
    # No secret at all -> no pairs (both lists must be non-empty).
    assert providers.antigravity.antigravity_oauth_pairs_from_data(
        b"111111111111-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.apps.googleusercontent.com") == []


# ---------------------------------------------------------------------------
# apply_google_one_credits (providers/antigravity.py)
# Replaces Antigravity's misleading Code Assist prompt/flow "credits" with the
# real Google One AI credit pool, and DROPS the "Monthly credit pool" lane.
# ---------------------------------------------------------------------------

def test_apply_google_one_credits_replaces_pool_and_sets_balance():
    # With a Google One result carrying a creditBalance dict, the
    # provider's creditBalance is overwritten from Google One and the
    # misleading "Monthly credit pool" lane is stripped from limits.
    antigravity = {
        "label": "Antigravity",
        "status": "ok",
        "creditBalance": {"source": "antigravity-plan-status", "remaining": 500},
        "limits": [
            {"label": "Gemini", "percent": 10, "reset": "Daily"},
            {"label": "Credits", "percent": 99, "reset": "Monthly credit pool"},
        ],
    }
    google_one = {
        "creditBalance": {"source": "google-one", "remaining": 12345, "total": 50000},
    }
    providers.antigravity.apply_google_one_credits(antigravity, google_one)

    # Balance comes from Google One, not the stale plan-status figure.
    assert antigravity["creditBalance"] == {
        "source": "google-one",
        "remaining": 12345,
        "total": 50000,
    }
    # The "Monthly credit pool" lane is gone; the unrelated Gemini lane survives.
    resets = [lane.get("reset") for lane in antigravity["limits"]]
    assert "Monthly credit pool" not in resets
    assert antigravity["limits"] == [
        {"label": "Gemini", "percent": 10, "reset": "Daily"},
    ]


def test_apply_google_one_credits_none_clears_plan_status_balance():
    # Documented offline behaviour: when Google One could not be
    # fetched (google_one is None), an existing plan-status creditBalance is
    # dropped rather than left showing the wrong prompt/flow figure — and the
    # "Monthly credit pool" lane is still removed.
    antigravity = {
        "label": "Antigravity",
        "status": "ok",
        "creditBalance": {"source": "antigravity-plan-status", "remaining": 500},
        "limits": [
            {"label": "Gemini", "percent": 10, "reset": "Daily"},
            {"label": "Credits", "percent": 99, "reset": "Monthly credit pool"},
        ],
    }
    providers.antigravity.apply_google_one_credits(antigravity, None)

    # The stale plan-status balance is cleared entirely.
    assert "creditBalance" not in antigravity
    # The pool lane is dropped even with no Google One replacement.
    assert antigravity["limits"] == [
        {"label": "Gemini", "percent": 10, "reset": "Daily"},
    ]


def test_apply_google_one_credits_none_keeps_non_plan_status_balance():
    # Guards the source-gated clear: a creditBalance that is NOT from
    # "antigravity-plan-status" must survive a None Google One result (only the
    # misleading plan-status figure is the one we drop when offline).
    antigravity = {
        "label": "Antigravity",
        "status": "ok",
        "creditBalance": {"source": "google-one", "remaining": 777},
        "limits": [{"label": "Credits", "percent": 99, "reset": "Monthly credit pool"}],
    }
    providers.antigravity.apply_google_one_credits(antigravity, None)

    assert antigravity["creditBalance"] == {"source": "google-one", "remaining": 777}
    # The pool lane is still removed regardless of the balance source.
    assert antigravity["limits"] == []



def test_run_grok_local_not_running(tmp_path):
    from providers import grok as grok_mod
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=tmp_path / "absent", log_path=tmp_path / "nope")
    assert res["status"] == "not-running"
    assert res["limits"] == []


def test_run_grok_local_ok_from_log(tmp_path):
    from providers import grok as grok_mod
    home = tmp_path / ".grok"
    logs = home / "logs"
    logs.mkdir(parents=True)
    (home / "auth.json").write_text("{}", encoding="utf-8")
    line = json.dumps({
        "ts": "2026-07-10T12:00:00Z",
        "msg": "billing: fetched credits config",
        "ctx": {
            "config": {
                "creditUsagePercent": 42.5,
                "currentPeriod": {
                    "type": "USAGE_PERIOD_TYPE_WEEKLY",
                    "end": "2030-07-11T00:00:00+00:00",
                },
            },
            "subscriptionTier": "SuperGrok",
        },
    })
    (logs / "unified.jsonl").write_text(line + "\n", encoding="utf-8")
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=logs / "unified.jsonl")
    assert res["status"] == "ok"
    assert res["tier"] == "SuperGrok"
    assert res["limits"][0]["percent"] == 42.5
    assert res["limits"][0]["label"] == "Weekly"


def test_run_grok_local_finds_billing_buried_under_large_tail(tmp_path):
    """Billing is logged at session start; multi-MB of later tool noise must not hide it.
    The reverse chunked scan has to walk past a large non-billing tail."""
    from providers import grok as grok_mod
    home = tmp_path / ".grok"
    logs = home / "logs"
    logs.mkdir(parents=True)
    billing = json.dumps({
        "ts": "2026-07-10T12:00:00Z",
        "msg": "billing: fetched credits config",
        "ctx": {
            "config": {
                "creditUsagePercent": 33.0,
                "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY",
                                  "end": "2030-07-11T00:00:00+00:00"},
            },
            "subscriptionTier": "SuperGrok",
        },
    })
    # ~600KB of filler after the billing line (larger than one reverse chunk).
    filler = json.dumps({
        "ts": "2026-07-10T12:01:00Z",
        "msg": "shell.tool.exec_done",
        "ctx": {"tool_name": "read_file", "pad": "x" * 200},
    }) + "\n"
    log_path = logs / "unified.jsonl"
    with log_path.open("w", encoding="utf-8") as handle:
        handle.write(billing + "\n")
        # Write until the file is clearly larger than one 256KB reverse chunk.
        written = 0
        while written < 600_000:
            handle.write(filler)
            written += len(filler)
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log_path)
    assert res["status"] == "ok"
    assert res["limits"][0]["percent"] == 33.0


def _billing_line(
    *,
    ts: str,
    percent: float | None,
    start: str,
    end: str,
    tier: str = "SuperGrok",
) -> str:
    """Real-shape billing line; omit creditUsagePercent when percent is None."""
    config: dict = {
        "currentPeriod": {
            "type": "USAGE_PERIOD_TYPE_WEEKLY",
            "start": start,
            "end": end,
        },
        "historyLen": 0 if percent is None else 1,
    }
    if percent is not None:
        config["creditUsagePercent"] = percent
    return json.dumps({
        "ts": ts,
        "msg": "billing: fetched credits config",
        "ctx": {"config": config, "subscriptionTier": tier},
    })


def test_run_grok_local_skips_midperiod_null_percent(tmp_path):
    """Incomplete newer snapshot (no percent, same period) must not zero the bar.

    Live logs (2026-07-15) show bursts of historyLen==0 configs mid-week after
    a real metered percent was already reported for the same period.
    """
    from providers import grok as grok_mod
    home = tmp_path / ".grok"
    logs = home / "logs"
    logs.mkdir(parents=True)
    start = "2026-07-11T13:20:44.991585+00:00"
    end = "2026-07-18T13:20:44.991585+00:00"
    lines = [
        _billing_line(ts="2026-07-15T12:00:00Z", percent=46.0, start=start, end=end),
        _billing_line(ts="2026-07-15T16:41:16Z", percent=None, start=start, end=end),
        _billing_line(ts="2026-07-15T16:41:22Z", percent=None, start=start, end=end),
    ]
    log_path = logs / "unified.jsonl"
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log_path,
                                  now=dt.datetime(2026, 7, 15, 17, 0, tzinfo=dt.UTC))
    assert res["status"] == "ok"
    assert res["limits"][0]["percent"] == 46.0
    assert res["period"]["start"] == start


def test_run_grok_local_new_period_without_percent_is_zero(tmp_path):
    """After weekly reset the newest events omit percent for the new period.

    Must show 0% on the *new* window — not stick on last week's metered %.
    """
    from providers import grok as grok_mod
    home = tmp_path / ".grok"
    logs = home / "logs"
    logs.mkdir(parents=True)
    old_start = "2026-07-11T13:20:44.991585+00:00"
    old_end = "2026-07-18T13:20:44.991585+00:00"
    new_start = "2026-07-18T13:20:44.991585+00:00"
    new_end = "2026-07-25T13:20:44.991585+00:00"
    lines = [
        _billing_line(ts="2026-07-18T13:07:10Z", percent=46.0, start=old_start, end=old_end),
        _billing_line(ts="2026-07-18T14:06:51Z", percent=None, start=new_start, end=new_end),
        _billing_line(ts="2026-07-18T14:06:54Z", percent=None, start=new_start, end=new_end),
    ]
    log_path = logs / "unified.jsonl"
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log_path,
                                  now=dt.datetime(2026, 7, 18, 15, 0, tzinfo=dt.UTC))
    assert res["status"] == "ok"
    assert res["limits"][0]["percent"] == 0.0
    assert res["period"]["start"] == new_start
    assert res["period"]["end"] == new_end
    assert res["limits"][0]["resetAt"] == new_end


def test_grok_billing_period_follows_new_period_without_percent(tmp_path):
    """Billing-week token window must advance with the new period, not stay on last week."""
    from providers.grok import grok_billing_period
    old_start = "2026-07-11T13:20:44.991585+00:00"
    old_end = "2026-07-18T13:20:44.991585+00:00"
    new_start = "2026-07-18T13:20:44.991585+00:00"
    new_end = "2026-07-25T13:20:44.991585+00:00"
    log = tmp_path / "unified.jsonl"
    log.write_text(
        "\n".join([
            _billing_line(ts="2026-07-18T13:07:10Z", percent=46.0, start=old_start, end=old_end),
            _billing_line(ts="2026-07-18T14:06:54Z", percent=None, start=new_start, end=new_end),
        ]) + "\n",
        encoding="utf-8",
    )
    result = grok_billing_period(log_path=log, now=dt.datetime(2026, 7, 18, 15, 0, tzinfo=dt.UTC))
    assert result is not None
    start, end = result
    assert start == dt.datetime.fromisoformat(new_start)
    assert end == dt.datetime.fromisoformat(new_end)



def _billing_event_line(start: str, end: str, percent: float = 91.0) -> str:
    """Build a single-line billing event in the real log format."""
    return json.dumps({
        "ts": "2026-07-10T19:59:33.398Z",
        "src": "shell",
        "pid": 2012917,
        "lvl": "info",
        "msg": "billing: fetched credits config",
        "ctx": {
            "config": {
                "creditUsagePercent": percent,
                "currentPeriod": {
                    "type": "USAGE_PERIOD_TYPE_WEEKLY",
                    "start": start,
                    "end": end,
                },
            },
            "subscriptionTier": "SuperGrok",
        },
    })


def test_grok_billing_period_returns_aware_datetimes(tmp_path):
    """A log with the real-shape billing event returns (start, end) aware datetimes."""
    from providers.grok import grok_billing_period
    start_iso = "2026-07-04T13:20:44.991585+00:00"
    end_iso   = "2026-07-11T13:20:44.991585+00:00"
    log = tmp_path / "unified.jsonl"
    log.write_text(_billing_event_line(start_iso, end_iso) + "\n", encoding="utf-8")

    result = grok_billing_period(log_path=log, now=dt.datetime(2026, 7, 10, 20, 0, tzinfo=dt.UTC))
    assert result is not None
    start, end = result
    assert start.tzinfo is not None
    assert end.tzinfo is not None
    assert start == dt.datetime.fromisoformat(start_iso)
    assert end   == dt.datetime.fromisoformat(end_iso)
    assert start < end


def test_grok_billing_period_missing_file(tmp_path):
    """Missing log file → None (no crash)."""
    from providers.grok import grok_billing_period
    result = grok_billing_period(log_path=tmp_path / "nonexistent.jsonl")
    assert result is None


def test_grok_billing_period_no_billing_event(tmp_path):
    """Log with only non-billing lines → None."""
    from providers.grok import grok_billing_period
    log = tmp_path / "unified.jsonl"
    log.write_text(json.dumps({"ts": "2026-07-10T12:00:00Z", "msg": "some other event"}) + "\n",
                   encoding="utf-8")
    result = grok_billing_period(log_path=log)
    assert result is None


def test_grok_billing_period_event_without_period_start(tmp_path):
    """Billing event missing the period start key → None."""
    from providers.grok import grok_billing_period
    event = json.dumps({
        "msg": "billing: fetched credits config",
        "ctx": {
            "config": {"creditUsagePercent": 50.0},
            "subscriptionTier": "SuperGrok",
        },
    })
    log = tmp_path / "unified.jsonl"
    log.write_text(event + "\n", encoding="utf-8")
    result = grok_billing_period(log_path=log)
    assert result is None



def test_compute_local_cost_summaries_passes_billing_week_to_grok(tmp_path):
    """compute_local_cost_summaries passes the grok_billing_period start/end to
    local_grok_token_summary as keyword args, and propagates the return value."""
    import providers.cost as cost_mod

    week_start = dt.datetime(2026, 7, 4, 13, 20, 44, tzinfo=dt.UTC)
    week_end   = dt.datetime(2026, 7, 11, 13, 20, 44, tzinfo=dt.UTC)
    sentinel = {"source": "local-grok-logs", "billingWeekTokens": 42}

    captured_kwargs: dict = {}

    def _fake_grok_summary(**kwargs):
        captured_kwargs.update(kwargs)
        return sentinel

    with patch("providers.grok.grok_billing_period", return_value=(week_start, week_end)), \
         patch("accounting.local_grok_token_summary", side_effect=_fake_grok_summary), \
         patch("accounting.local_claude_token_summary", return_value=None), \
         patch("accounting.local_codex_token_summary", return_value=None), \
         patch("accounting.local_gemini_token_summary", return_value=None), \
         patch("providers.cost.antigravity_ledger_cost_summary", return_value=None):
        summaries = cost_mod.compute_local_cost_summaries()

    assert captured_kwargs.get("week_start") == week_start
    assert captured_kwargs.get("week_end") == week_end
    assert summaries["grok"] is sentinel


def test_compute_local_cost_summaries_grok_billing_period_exception_is_swallowed(tmp_path):
    """An exception from grok_billing_period must not propagate — summaries still computed."""
    import providers.cost as cost_mod

    def _raises():
        raise RuntimeError("disk error")

    with patch("providers.grok.grok_billing_period", side_effect=_raises), \
         patch("accounting.local_grok_token_summary", return_value=None), \
         patch("accounting.local_claude_token_summary", return_value=None), \
         patch("accounting.local_codex_token_summary", return_value=None), \
         patch("accounting.local_gemini_token_summary", return_value=None), \
         patch("providers.cost.antigravity_ledger_cost_summary", return_value=None):
        summaries = cost_mod.compute_local_cost_summaries()

    assert "grok" in summaries


def _grok_billing_log(tmp_path, ts_iso):
    """A ~/.grok tree whose single billing event carries `ts_iso`."""
    home = tmp_path / ".grok"
    logs = home / "logs"
    logs.mkdir(parents=True)
    (home / "auth.json").write_text("{}", encoding="utf-8")
    line = json.dumps({
        "ts": ts_iso,
        "msg": "billing: fetched credits config",
        "ctx": {
            "config": {
                "creditUsagePercent": 57.0,
                "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY",
                                  "end": "2030-07-11T00:00:00+00:00"},
            },
            "subscriptionTier": "SuperGrok",
        },
    })
    (logs / "unified.jsonl").write_text(line + "\n", encoding="utf-8")
    return home, logs / "unified.jsonl"


def test_grok_fetched_at_is_the_capture_time_not_the_read_time(tmp_path):
    """The weekly bar is xAI's own number, but it only reaches the log when the CLI
    runs — so its age is the last session's age, not our refresh's. Stamping now_iso() would claim a freshness we never had."""
    import datetime as dt
    from providers import grok as grok_mod

    ts = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)).isoformat()
    home, log = _grok_billing_log(tmp_path, ts)
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log)

    assert res["status"] == "ok"
    assert res["fetchedAt"] == ts          # the event's own stamp, not "now"
    assert res.get("stale") is not True     # 5 minutes old is fresh


def test_grok_marks_itself_stale_when_the_vendor_number_is_old(tmp_path):
    """Past the threshold the provider sets `stale`, which the UI already renders as
    a "(cached)" suffix — no QML change needed, same contract the carry-forward uses."""
    import datetime as dt
    from providers import grok as grok_mod

    ts = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=15)).isoformat()
    home, log = _grok_billing_log(tmp_path, ts)
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log)

    assert res["status"] == "ok"
    assert res["stale"] is True
    assert res["limits"][0]["percent"] == 57.0   # the number itself is unchanged


def test_grok_without_a_timestamp_falls_back_and_is_not_marked_stale(tmp_path):
    """A billing line with no `ts` must not be guessed at in either direction."""
    from providers import grok as grok_mod
    home, log = _grok_billing_log(tmp_path, "")
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log)
    assert res["status"] == "ok"
    assert res["fetchedAt"]                 # falls back to now
    assert res.get("stale") is not True     # unknown age is not evidence of staleness


def test_run_grok_local_zeroes_bar_after_period_ends(tmp_path):
    """The billing event is only logged when the grok CLI runs. After a quiet week the newest
    event describes a period that is over — the pool has reset, so the bar must read 0% with
    the reset projected to the current period's end, not last week's 85% and "Reset due"."""
    from providers import grok as grok_mod
    home = tmp_path / ".grok"
    logs = home / "logs"
    logs.mkdir(parents=True)
    start = "2026-07-11T13:20:44+00:00"
    end = "2026-07-18T13:20:44+00:00"
    log_path = logs / "unified.jsonl"
    log_path.write_text(_billing_line(ts="2026-07-17T12:00:00Z", percent=85.0, start=start, end=end) + "\n",
                        encoding="utf-8")
    now = dt.datetime(2026, 7, 29, 9, 0, tzinfo=dt.UTC)  # 1.8 periods after it ended
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log_path, now=now)
    limit = res["limits"][0]
    assert limit["percent"] == 0.0
    assert limit["resetAt"] == "2026-08-01T13:20:44+00:00"   # 07-18 + 2 whole weeks
    assert res["period"]["start"] == "2026-07-25T13:20:44+00:00" and res["period"]["projected"] is True
    assert "ended" in res["message"]
    assert res["stale"] is True   # the vendor reading itself is still old


def test_run_grok_local_keeps_percent_within_the_period(tmp_path):
    from providers import grok as grok_mod
    home = tmp_path / ".grok"
    logs = home / "logs"
    logs.mkdir(parents=True)
    log_path = logs / "unified.jsonl"
    log_path.write_text(_billing_line(ts="2026-07-17T12:00:00Z", percent=85.0,
                                      start="2026-07-11T13:20:44+00:00", end="2026-07-18T13:20:44+00:00") + "\n",
                        encoding="utf-8")
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=log_path,
                                  now=dt.datetime(2026, 7, 17, 13, 0, tzinfo=dt.UTC))
    assert res["limits"][0]["percent"] == 85.0
    assert "projected" not in res["period"]


def test_grok_billing_period_rolls_forward_after_period_ends(tmp_path):
    """The "This week" token window must follow the current period, not the ended one."""
    from providers.grok import grok_billing_period
    log = tmp_path / "unified.jsonl"
    log.write_text(_billing_line(ts="2026-07-17T12:00:00Z", percent=85.0,
                                 start="2026-07-11T13:20:44+00:00", end="2026-07-18T13:20:44+00:00") + "\n",
                   encoding="utf-8")
    start, end = grok_billing_period(log_path=log, now=dt.datetime(2026, 7, 20, tzinfo=dt.UTC))
    assert start == dt.datetime(2026, 7, 18, 13, 20, 44, tzinfo=dt.UTC)
    assert end == dt.datetime(2026, 7, 25, 13, 20, 44, tzinfo=dt.UTC)


_LIVE_START = "2030-07-04T00:00:00+00:00"
_LIVE_END = "2030-07-11T00:00:00+00:00"
_LIVE_BODY = json.dumps({"config": {
    "creditUsagePercent": 8.0,
    "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "start": _LIVE_START, "end": _LIVE_END},
    "productUsage": [{"product": "GrokBuild", "usagePercent": 8.0}],
}})


def _grok_live_home(tmp_path, *, auth=None, expires_at="2099-01-01T00:00:00.123456789Z", log_percent=42.5):
    """~/.grok with a sign-in and (unless log_percent is None) one old billing log line."""
    home = tmp_path / ".grok"
    (home / "logs").mkdir(parents=True)
    if auth is None:
        auth = {"https://auth.x.ai::acct": {"key": "tok-secret", "auth_mode": "oidc",
                                            "expires_at": expires_at, "refresh_token": "refresh-secret"}}
    (home / "auth.json").write_text(auth if isinstance(auth, str) else json.dumps(auth))
    if log_percent is not None:
        line = _billing_line(ts="2026-07-10T12:00:00Z", percent=log_percent,
                             start=_LIVE_START, end=_LIVE_END, tier="SuperGrok Plus")
        (home / "logs" / "unified.jsonl").write_text(line if line.endswith("\n") else line + "\n")
    return home


def _fake_http(result):
    """Records each call; returns `result`, or raises it when it is an exception."""
    calls = []

    def http(url, jar, timeout, method="GET", body=None, headers=None):
        calls.append({"url": url, "method": method, "headers": headers, "timeout": timeout})
        if isinstance(result, BaseException):
            raise result
        return result
    return http, calls


def test_grok_live_reading_replaces_the_log_reading(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, calls = _fake_http((200, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert res["status"] == "ok"
    assert res["limits"][0]["percent"] == 8.0
    assert res["source"] == "grok-billing-api"
    assert res["tier"] == "SuperGrok Plus"
    assert "stale" not in res
    assert len(calls) == 1
    assert calls[0]["url"] == grok_mod._BILLING_URL
    assert calls[0]["method"] == "GET"
    assert calls[0]["headers"]["Authorization"] == "Bearer tok-secret"
    assert calls[0]["headers"]["Accept"] == "application/json"


def test_grok_live_reading_carries_the_product_split(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, _ = _fake_http((200, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert res["limits"][0]["sublabel"] == "Grok Build 8%"


def test_grok_ended_period_drops_the_product_split(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    log = home / "logs" / "unified.jsonl"
    event = json.loads(log.read_text().splitlines()[0])
    event["ctx"]["config"]["productUsage"] = [{"product": "GrokBot", "usagePercent": 42.5}]
    log.write_text(json.dumps(event) + "\n")
    during = dt.datetime(2030, 7, 8, tzinfo=dt.UTC)
    after = dt.datetime(2030, 7, 12, tzinfo=dt.UTC)     # the reading's week has ended
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, now=during)
    assert res["limits"][0]["percent"] == 42.5 and res["limits"][0]["sublabel"] == "Grok Bot 43%"
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, now=after)
    assert res["limits"][0]["percent"] == 0.0
    assert "sublabel" not in res["limits"][0]


def test_grok_live_reading_is_off_without_network(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, calls = _fake_http((200, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, http=http)
    assert calls == []
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"


def test_grok_live_reading_skips_an_expired_token(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path, expires_at="2000-01-01T00:00:00Z")
    http, calls = _fake_http((200, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert calls == []
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"


def test_grok_live_reading_skips_a_token_about_to_expire(tmp_path):
    from providers import grok as grok_mod
    expires_at = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat()
    home = _grok_live_home(tmp_path, expires_at=expires_at)
    http, calls = _fake_http((200, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert calls == []
    assert res["limits"][0]["percent"] == 42.5


def test_grok_live_reading_falls_back_on_a_rejected_token(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, calls = _fake_http((401, '{"error":"Invalid or expired credentials"}'))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert len(calls) == 1
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"
    assert "tok-secret" not in json.dumps(res)
    assert "refresh-secret" not in json.dumps(res)


def test_grok_live_reading_ignores_a_well_formed_error_reply(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, calls = _fake_http((500, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert len(calls) == 1
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"


@pytest.mark.parametrize("exc", [urllib.error.URLError("down"), TimeoutError("slow")])
def test_grok_live_reading_falls_back_on_a_network_error(tmp_path, exc):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, _calls = _fake_http(exc)
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"
    assert "tok-secret" not in json.dumps(res)


@pytest.mark.parametrize("body", ["not json", '{"config": {}}', "[]", '{"config": "x"}', '{"other": 1}'])
def test_grok_live_reading_falls_back_on_an_unreadable_body(tmp_path, body):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, _calls = _fake_http((200, body))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"


def test_grok_live_reading_works_without_a_log_event(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path, log_percent=None)
    http, _calls = _fake_http((200, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert res["status"] == "ok"
    assert res["limits"][0]["percent"] == 8.0
    assert res["source"] == "grok-billing-api"
    assert "tier" not in res


def test_grok_live_reading_uses_the_latest_unexpired_sign_in(tmp_path):
    from providers import grok as grok_mod
    auth = {
        "a": {"key": "tok-a", "expires_at": "2000-01-01T00:00:00Z"},
        "b": {"key": "tok-b", "expires_at": "2098-01-01T00:00:00Z"},
        "c": {"key": "tok-c", "expires_at": "2099-01-01T00:00:00Z"},
        "d": {"key": "", "expires_at": "2100-01-01T00:00:00Z"},
        "e": {"key": "tok-e"},
        "f": "not a record",
    }
    home = _grok_live_home(tmp_path, auth=auth)
    http, calls = _fake_http((200, _LIVE_BODY))
    grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert calls[0]["headers"]["Authorization"] == "Bearer tok-c"


@pytest.mark.parametrize("auth", ["{not json", "[]"])
def test_grok_live_reading_ignores_an_unreadable_sign_in_file(tmp_path, auth):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path, auth=auth)
    http, calls = _fake_http((200, _LIVE_BODY))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert calls == []
    assert res["limits"][0]["percent"] == 42.5


@pytest.mark.parametrize("timeout, expected", [(1.0, 1.0), (1.5, 1.0), (12.0, 6.0), (30.0, 8.0)])
def test_grok_live_request_gets_half_the_budget_capped_at_8s(tmp_path, timeout, expected):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, calls = _fake_http((200, _LIVE_BODY))
    grok_mod.run_grok_local(timeout=timeout, grok_home=home, network=True, http=http)
    assert calls[0]["timeout"] == expected


_WEEKLY = "USAGE_PERIOD_TYPE_WEEKLY"


def _live_config_body(*, start, end, percent=None):
    config = {"currentPeriod": {"type": _WEEKLY, "start": start, "end": end}}
    if percent is not None:
        config["creditUsagePercent"] = percent
    return json.dumps({"config": config})


def test_grok_live_reading_gives_up_on_a_stalled_request(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)

    def slow(url, jar, timeout, method="GET", body=None, headers=None):
        time.sleep(3.0)
        return (200, _LIVE_BODY)

    started = time.monotonic()
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=slow)
    elapsed = time.monotonic() - started
    assert elapsed < 2.5
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"


def test_grok_live_reading_without_a_percent_keeps_the_same_periods_reading(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, calls = _fake_http((200, _live_config_body(start=_LIVE_START, end=_LIVE_END)))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert len(calls) == 1
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"


def test_grok_live_reading_without_a_percent_opens_a_new_period_at_zero(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, _calls = _fake_http((200, _live_config_body(start="2030-07-11T00:00:00+00:00",
                                                      end="2030-07-18T00:00:00+00:00")))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert res["limits"][0]["percent"] == 0.0
    assert res["source"] == "grok-billing-api"
    assert res["status"] == "ok"


def test_grok_live_reading_without_a_percent_and_no_log_is_zero(tmp_path):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path, log_percent=None)
    http, _calls = _fake_http((200, _live_config_body(start=_LIVE_START, end=_LIVE_END)))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert res["status"] == "ok"
    assert res["limits"][0]["percent"] == 0.0
    assert res["source"] == "grok-billing-api"


@pytest.mark.parametrize("end", ["2000-01-08T00:00:00+00:00", "garbage"])
def test_grok_live_reading_falls_back_when_its_period_is_over_or_unreadable(tmp_path, end):
    from providers import grok as grok_mod
    home = _grok_live_home(tmp_path)
    http, calls = _fake_http((200, _live_config_body(start="2000-01-01T00:00:00+00:00", end=end, percent=8.0)))
    res = grok_mod.run_grok_local(timeout=1.0, grok_home=home, network=True, http=http)
    assert len(calls) == 1
    assert res["limits"][0]["percent"] == 42.5
    assert res["source"] == "local-grok-build"


def test_roll_period_forward_non_weekly_ended_is_unknown():
    from providers.grok import roll_period_forward
    s0 = dt.datetime(2026, 6, 1, tzinfo=dt.UTC)
    e0 = dt.datetime(2026, 7, 1, tzinfo=dt.UTC)
    assert roll_period_forward(s0, e0, "USAGE_PERIOD_TYPE_MONTHLY", dt.datetime(2026, 7, 5, tzinfo=dt.UTC)) \
        == (None, None, True)
    assert roll_period_forward(s0, e0, "USAGE_PERIOD_TYPE_MONTHLY", dt.datetime(2026, 6, 5, tzinfo=dt.UTC)) \
        == (s0, e0, False)


# --- usage_summary: stop re-probing an endpoint that answered "not here" ---

def _claude_side_effect(seen, summary_status=404, summary_body=None):
    orgs = [{"uuid": "org-1", "rate_limit_tier": "claude_max"}]
    usage = {"five_hour": {"utilization": 37, "resets_at": "2099-01-01T00:00:00Z"}}

    def side_effect(url, jar, timeout):
        seen.append(url.rsplit("/", 1)[-1])
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage_summary"):
            return (summary_status, summary_body if summary_body is not None else {})
        if url.endswith("/usage"):
            return (200, usage)
        return (404, {})
    return side_effect


@pytest.mark.asyncio
async def test_usage_summary_404_is_remembered_and_skipped():
    seen: list[str] = []
    with patch("providers.claude.http_json_async", side_effect=_claude_side_effect(seen)):
        first = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert first["status"] == "ok" and "usage_summary" in seen and "usage" in seen
    stamp = first["usageSummaryUnavailableSince"]

    seen.clear()
    with patch("providers.claude.http_json_async", side_effect=_claude_side_effect(seen)):
        second = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0, prev=first)
    assert second["status"] == "ok"
    assert "usage_summary" not in seen and "usage" in seen   # one authenticated GET saved
    assert second["usageSummaryUnavailableSince"] == stamp   # clock runs from first detection


@pytest.mark.asyncio
async def test_usage_summary_reprobed_after_retry_window():
    old = (dt.datetime.now(dt.UTC)
           - dt.timedelta(seconds=providers.claude.USAGE_SUMMARY_RETRY_SECONDS + 60)).isoformat()
    seen: list[str] = []
    ok_summary = {"five_hour": {"utilization": 12, "resets_at": "2099-01-01T00:00:00Z"}}
    with patch("providers.claude.http_json_async",
               side_effect=_claude_side_effect(seen, summary_status=200, summary_body=ok_summary)):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0,
                                                    prev={"usageSummaryUnavailableSince": old})
    assert "usage_summary" in seen and "usage" not in seen   # probed again, and it works now
    assert "usageSummaryUnavailableSince" not in res


@pytest.mark.asyncio
async def test_usage_summary_transient_error_is_not_remembered():
    """A Cloudflare 429/403 blip must not switch the usage_summary probe off for a day."""
    seen: list[str] = []
    with patch("providers.claude.http_json_async", side_effect=_claude_side_effect(seen, summary_status=429)):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["status"] == "ok" and "usage" in seen
    assert "usageSummaryUnavailableSince" not in res


@pytest.mark.asyncio
async def test_claude_429_backs_off_until_retry_after():
    seen: list[str] = []

    def limited(url, jar, timeout):
        seen.append(url)
        return (429, {"error": "rate limited", "retryAfterSeconds": 600})
    with patch("providers.claude.http_json_async", side_effect=limited):
        first = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert first["status"] == "api-error" and "rate-limiting" in first["message"]
    until = dt.datetime.fromisoformat(first["rateLimitedUntil"])
    left = (until - dt.datetime.now(dt.UTC)).total_seconds()
    assert 590 <= left <= 601

    seen.clear()
    with patch("providers.claude.http_json_async", side_effect=limited):
        second = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0, prev=first)
    assert seen == []   # no claude.ai call while the back-off runs
    assert second["status"] == "api-error"
    assert second["rateLimitedUntil"] == first["rateLimitedUntil"]


@pytest.mark.asyncio
async def test_claude_429_back_off_is_clamped_and_defaulted():
    lo, hi = providers.claude.RATE_LIMIT_BACKOFF_RANGE
    for body, want in (({"retryAfterSeconds": 86400}, hi), ({"retryAfterSeconds": 1}, lo),
                       ({}, providers.claude.RATE_LIMIT_BACKOFF_SECONDS)):
        with patch("providers.claude.http_json_async", return_value=(429, body)):
            res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
        left = (dt.datetime.fromisoformat(res["rateLimitedUntil"])
                - dt.datetime.now(dt.UTC)).total_seconds()
        assert want - 2 <= left <= want + 1


@pytest.mark.asyncio
async def test_claude_expired_back_off_probes_again():
    past = (dt.datetime.now(dt.UTC) - dt.timedelta(seconds=5)).isoformat()
    seen: list[str] = []
    with patch("providers.claude.http_json_async", side_effect=_claude_side_effect(seen)):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0,
                                                    prev={"rateLimitedUntil": past})
    assert res["status"] == "ok" and "organizations" in seen
    assert "rateLimitedUntil" not in res


# ---------------------------------------------------------------------------
# run_grok_bot (providers/grok_bot.py) — no live network, no real wallet, no real
# ~/.config/Grok Bot/sand-secrets.json: the store, HTTP and KWallet are all injected.
# ---------------------------------------------------------------------------

import base64  # noqa: E402
import hashlib  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

from providers import grok_bot  # noqa: E402

_GB_SCOPE = "ab" * 32
_GB_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJncm9rLWJvdC11c2VyIn0.c2lnbmF0dXJl"
_GB_MACHINE_ID = "11111111-2222-4333-8444-555555555555"
_GB_NOW_MS = 1_700_000_000_000
_GB_USAGE = {
    "usagePercent": 42.0,
    "nextResetTimestampUtc": "2099-01-05T00:00:00Z",
    "grokPlanLabel": "Grok Pro",
    "cursorPlanName": "Pro",
}


def _gb_plain(text: str) -> str:
    return "plaintext:v1:" + base64.b64encode(text.encode()).decode()


def _gb_store(tmp_path, *, token=None, machine_id=None, team=None, active=_GB_SCOPE,
              accounts=None, extra=None):
    """Write a sand-secrets.json shaped like the app's (cursor-accounts is plain JSON)."""
    account = {"cursor-access-token": _gb_plain(_GB_TOKEN) if token is None else token}
    if team is not None:
        account["cursor-selected-team-id"] = team
    store = {
        "cursor-machine-id": _gb_plain(_GB_MACHINE_ID) if machine_id is None else machine_id,
        "cursor-accounts": json.dumps({
            "active": active,
            "accounts": {_GB_SCOPE: account} if accounts is None else accounts,
        }),
    }
    store.update(extra or {})
    path = tmp_path / "sand-secrets.json"
    path.write_text(json.dumps(store))
    return path


class _GbHttp:
    """Records every request; answers from a url -> (status, body) map."""

    def __init__(self, responses=None, exc=None):
        self.responses = responses or {}
        self.exc = exc
        self.calls = []

    def __call__(self, url, jar, timeout, method="GET", body=None, headers=None):
        self.calls.append({"url": url, "method": method, "body": body, "headers": dict(headers or {})})
        if self.exc is not None:
            raise self.exc
        return self.responses[url]


class _GbWallet:
    def __init__(self, status="ok", passwords=None):
        self.status = status
        self.passwords = passwords or {}
        self.closed = False

    def safe_storage_passwords(self):
        return self.passwords

    def close(self):
        self.closed = True


def _gb_usage_http(usage=None, period=None):
    responses = {grok_bot.GROK_BOT_USAGE_URL: (200, json.dumps(_GB_USAGE if usage is None else usage))}
    if period is not None:
        responses[grok_bot.GROK_BOT_PERIOD_URL] = (200, json.dumps(period))
    return _GbHttp(responses)


def _gb_run(tmp_path, http, *, store=None, wallet=None, **kw):
    wallets = []

    def factory(**kwargs):
        w = wallet or _GbWallet()
        wallets.append((w, kwargs))
        return w

    result = grok_bot.run_grok_bot(
        5.0,
        background=kw.pop("background", True),
        secrets_path=store if store is not None else _gb_store(tmp_path),
        http_text=http,
        wallet_factory=factory,
        now_ms=_GB_NOW_MS,
    )
    return result, wallets


def _gb_assert_no_secrets(result):
    dumped = json.dumps(result)
    for secret in (_GB_TOKEN, _GB_MACHINE_ID, _GB_SCOPE, grok_bot.cursor_checksum(_GB_MACHINE_ID, _GB_NOW_MS)):
        assert secret not in dumped


def test_grok_bot_checksum_matches_the_apps_own_tg():
    """Vectors from running the app's own kut/Tg (sand 0.63.0 main-app.cjs; unchanged in 0.78.5) under node with
    Date.now pinned. JS `>>` is int32 with a 5-bit shift count, so `t>>40`/`t>>32` are
    `t>>8`/`t`: the first two bytes repeat the last two. Zeroing them (the obvious Python
    shift) gives "paaotEjt…" for the first vector — a checksum the app never sends."""
    assert grok_bot.cursor_checksum(_GB_MACHINE_ID, 1_700_000_000_000) == "Vfb45Bi9" + _GB_MACHINE_ID
    assert grok_bot.cursor_checksum(_GB_MACHINE_ID, 1_759_350_000_000) == "fQwOF9Oq" + _GB_MACHINE_ID


def test_grok_bot_weekly_row_from_usage_status(tmp_path):
    http = _gb_usage_http()
    res, wallets = _gb_run(tmp_path, http)
    assert res["status"] == "ok" and res["label"] == "Grok Bot" and res["source"] == "grok-bot"
    assert len(res["limits"]) == 1
    row = res["limits"][0]
    assert row["label"] == "Weekly" and row["percent"] == 42.0 and row["unit"] == "percent"
    assert row["windowMinutes"] == 10080
    assert row["resetAt"].startswith("2099-01-05T00:00:00")
    assert res["tier"] == "Grok Pro"
    assert res["fetchedAt"]
    # Plaintext secrets need no wallet; no included limit means no period request.
    assert wallets == []
    assert [c["url"] for c in http.calls] == [grok_bot.GROK_BOT_USAGE_URL]
    _gb_assert_no_secrets(res)


def test_grok_bot_request_shape(tmp_path):
    http = _gb_usage_http()
    _gb_run(tmp_path, http, store=_gb_store(tmp_path, team=_gb_plain("4242")))
    call = http.calls[0]
    assert call["method"] == "POST" and call["body"] == b"{}"
    h = call["headers"]
    assert h["Content-Type"] == "application/json"
    assert h["Connect-Protocol-Version"] == "1"
    assert h["Authorization"] == f"Bearer {_GB_TOKEN}"
    assert h["User-Agent"] == ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Sand/0.78.5 Safari/537.36")
    assert h["x-cursor-client-type"] == "sand"
    assert h["x-cursor-client-source"] == "sand-desktop"
    assert h["x-cursor-client-version"] == "0.78.5"
    assert h["x-cursor-client-os"] == "linux"
    assert h["x-sand-box-namespace"] == "prod"
    assert h["x-ghost-mode"] == "true"
    assert h["x-cursor-checksum"] == "Vfb45Bi9" + _GB_MACHINE_ID
    assert h["x-cursor-team-id"] == "4242"


@pytest.mark.parametrize("team", [None, _gb_plain("0"), _gb_plain("-3"), _gb_plain("team")])
def test_grok_bot_team_header_only_for_a_positive_id(tmp_path, team):
    http = _gb_usage_http()
    _gb_run(tmp_path, http, store=_gb_store(tmp_path, team=team))
    assert "x-cursor-team-id" not in http.calls[0]["headers"]


@pytest.mark.parametrize("brand", [2, "SAND_BILLING_BRAND_GROK"])
def test_grok_bot_grok_brand_tier_reads_as_a_week(tmp_path, brand):
    res, _ = _gb_run(tmp_path, _gb_usage_http({**_GB_USAGE, "billingBrand": brand}))
    assert res["tier"] == "Grok Pro week"
    assert [r["label"] for r in res["limits"]] == ["Weekly"]   # not a second percent bar
    no_label = {k: v for k, v in _GB_USAGE.items() if k != "grokPlanLabel"}
    res, _ = _gb_run(tmp_path, _gb_usage_http({**no_label, "billingBrand": brand}))
    assert res["tier"] == "Pro week"
    bare = {k: v for k, v in no_label.items() if k != "cursorPlanName"}
    res, _ = _gb_run(tmp_path, _gb_usage_http({**bare, "billingBrand": brand}))
    assert res["tier"] == "Grok week"   # xAI sells non-SuperGrok plans too


def test_grok_bot_cursor_brand_falls_back_to_cursor_plan_name(tmp_path):
    usage = {"usagePercent": 5, "billingBrand": 1, "cursorPlanName": "Pro"}
    res, _ = _gb_run(tmp_path, _gb_usage_http(usage))
    assert res["tier"] == "Pro"


def test_grok_bot_pooled_allowance_has_no_bar(tmp_path):
    res, _ = _gb_run(tmp_path, _gb_usage_http({**_GB_USAGE, "usesPooledEnterpriseAllowance": True}))
    assert res["status"] == "ok"
    assert res["limits"] == []                 # never an invented 0% bar
    assert "pooled" in res["message"]


def test_grok_bot_missing_percent_has_no_bar(tmp_path):
    usage = {k: v for k, v in _GB_USAGE.items() if k != "usagePercent"}
    res, _ = _gb_run(tmp_path, _gb_usage_http(usage))
    assert res["status"] == "ok" and res["limits"] == []


def test_grok_bot_percent_is_clamped_not_scaled(tmp_path):
    res, _ = _gb_run(tmp_path, _gb_usage_http({**_GB_USAGE, "usagePercent": 140.5}))
    assert res["limits"][0]["percent"] == 100.0
    res, _ = _gb_run(tmp_path, _gb_usage_http({**_GB_USAGE, "usagePercent": 0.4}))
    assert res["limits"][0]["percent"] == 0.4


@pytest.mark.parametrize("reset", [
    "2099-01-05T00:00:00Z",
    {"seconds": "4071254400", "nanos": 0},
    4071254400,
    4071254400000,
])
def test_grok_bot_reset_timestamp_shapes(reset):
    row = grok_bot.map_grok_bot_weekly({"usagePercent": 1, "nextResetTimestampUtc": reset})
    assert row["resetAt"] == "2099-01-05T00:00:00+00:00"


def test_grok_bot_on_demand_row(tmp_path):
    usage = {**_GB_USAGE, "hasNonZeroIncludedLimit": True}
    period = {"spendLimitUsage": {"individualUsed": 250, "individualLimit": 5000}}
    http = _gb_usage_http(usage, period)
    res, _ = _gb_run(tmp_path, http)
    assert [r["label"] for r in res["limits"]] == ["Weekly", "On-demand"]
    od = res["limits"][1]
    assert od["used"] == 2.5 and od["limit"] == 50.0 and od["unit"] == "usd"
    assert od["percent"] == 5.0 and "windowMinutes" not in od
    # The existing on-demand slot renders it: isExtraUsage + "This month: $used / $limit".
    from accounting import enrich_ui_formatting
    snap = {"grokbot": res}
    enrich_ui_formatting(snap)
    assert od["isExtraUsage"] is True and res["limits"][0]["isExtraUsage"] is False
    assert snap["grokbot"]["formattedExtraUsageDetail"] == "This month: $2.50 / $50.00"
    assert [c["url"] for c in http.calls] == [grok_bot.GROK_BOT_USAGE_URL, grok_bot.GROK_BOT_PERIOD_URL]


@pytest.mark.parametrize("spend", [
    {"individualLimit": 5000},                          # individualUsed missing
    {"individualUsed": 250},                            # individualLimit missing
    {"individualUsed": 250, "individualLimit": 0},
    {"individualUsed": 250, "individualLimit": 2147483647},   # the app's "unlimited"
    {"individualUsed": 250, "individualLimit": 3000000000},
])
def test_grok_bot_no_on_demand_row_without_a_real_limit(tmp_path, spend):
    usage = {**_GB_USAGE, "hasNonZeroIncludedLimit": True}
    res, _ = _gb_run(tmp_path, _gb_usage_http(usage, {"spendLimitUsage": spend}))
    assert [r["label"] for r in res["limits"]] == ["Weekly"]


def test_grok_bot_on_demand_needs_an_included_limit_and_a_weekly_bar(tmp_path):
    period = {"spendLimitUsage": {"individualUsed": 250, "individualLimit": 5000}}
    http = _gb_usage_http(_GB_USAGE, period)             # hasNonZeroIncludedLimit absent
    res, _ = _gb_run(tmp_path, http)
    assert len(http.calls) == 1 and [r["label"] for r in res["limits"]] == ["Weekly"]
    pooled = {**_GB_USAGE, "hasNonZeroIncludedLimit": True, "usesPooledEnterpriseAllowance": True}
    http = _gb_usage_http(pooled, period)
    res, _ = _gb_run(tmp_path, http)
    assert len(http.calls) == 1 and res["limits"] == []


def test_grok_bot_period_failure_keeps_the_weekly_bar(tmp_path):
    usage = {**_GB_USAGE, "hasNonZeroIncludedLimit": True}
    http = _GbHttp({grok_bot.GROK_BOT_USAGE_URL: (200, json.dumps(usage)),
                    grok_bot.GROK_BOT_PERIOD_URL: (500, "boom")})
    res, _ = _gb_run(tmp_path, http)
    assert res["status"] == "ok" and [r["label"] for r in res["limits"]] == ["Weekly"]


def test_grok_bot_http_error_never_echoes_the_body(tmp_path):
    body = json.dumps({"code": "permission_denied",
                       "message": f"bad Authorization: Bearer {_GB_TOKEN} checksum {_GB_MACHINE_ID}"})
    res, _ = _gb_run(tmp_path, _GbHttp({grok_bot.GROK_BOT_USAGE_URL: (403, body)}))
    assert res["status"] == "api-error"
    assert "HTTP" not in res["message"] and "403" not in res["message"] and "permission_denied" not in res["message"]
    assert _GB_TOKEN not in res["message"]
    _gb_assert_no_secrets(res)


def test_grok_bot_401_is_unauthorized(tmp_path):
    res, _ = _gb_run(tmp_path, _GbHttp({grok_bot.GROK_BOT_USAGE_URL: (401, f"Bearer {_GB_TOKEN}")}))
    assert res["status"] == "unauthorized"
    assert "sign in again" in res["message"]
    _gb_assert_no_secrets(res)


def test_grok_bot_415_is_api_error(tmp_path):
    res, _ = _gb_run(tmp_path, _GbHttp({grok_bot.GROK_BOT_USAGE_URL: (415, "")}))
    assert res["status"] == "api-error" and "415" not in res["message"] and "HTTP" not in res["message"]


def test_grok_bot_timeout_and_network_errors(tmp_path):
    res, _ = _gb_run(tmp_path, _GbHttp(exc=urllib.error.URLError(TimeoutError("timed out"))))
    assert res["status"] == "timeout"
    res, _ = _gb_run(tmp_path, _GbHttp(exc=ValueError(f"Bearer {_GB_TOKEN}")))
    assert res["status"] == "api-error" and "ValueError" not in res["message"]
    _gb_assert_no_secrets(res)


def test_antigravity_no_port_omits_lsof_jargon():
    with patch("providers.antigravity.find_antigravity_process", return_value=(1234, "tok", "https")), \
         patch("providers.antigravity.antigravity_ports", return_value=([], "failed")):
        res = providers.antigravity.run_antigravity_local(timeout=1.0)
    assert res["status"] == "no-port"
    assert "lsof" not in res["message"].lower() and "retry" in res["message"].lower()


def test_grok_bot_no_store_is_not_running(tmp_path):
    http = _GbHttp()
    res, wallets = _gb_run(tmp_path, http, store=tmp_path / "missing" / "sand-secrets.json")
    assert res["status"] == "not-running" and "sign in" in res["message"]
    assert http.calls == [] and wallets == []


@pytest.mark.parametrize("accounts, active", [
    ({}, None),                                                     # nobody signed in
    ({_GB_SCOPE: {"cursor-refresh-token": "x"}}, _GB_SCOPE),        # no access token
    ({_GB_SCOPE: {}, "cd" * 32: {}}, None),                         # several, none active
])
def test_grok_bot_no_signed_in_account_is_not_running(tmp_path, accounts, active):
    http = _GbHttp()
    res, _ = _gb_run(tmp_path, http, store=_gb_store(tmp_path, accounts=accounts, active=active))
    assert res["status"] == "not-running" and http.calls == []


def test_grok_bot_single_account_is_used_without_an_active_marker(tmp_path):
    http = _gb_usage_http()
    res, _ = _gb_run(tmp_path, http, store=_gb_store(tmp_path, active=None))
    assert res["status"] == "ok"


def test_grok_bot_undecryptable_blob_is_unauthorized(tmp_path):
    blob = "v10" + "x" * 32
    wrapped = base64.b64encode(blob.encode()).decode()
    http = _GbHttp()
    res, wallets = _gb_run(tmp_path, http, store=_gb_store(tmp_path, token=wrapped),
                           wallet=_GbWallet(passwords={"chromium": [b"wrong"]}))
    assert res["status"] == "unauthorized"
    assert wrapped not in res["message"] and "v10" not in res["message"]
    assert http.calls == []
    assert wallets and wallets[0][0].closed


@pytest.mark.parametrize("status", ["wallet-locked", "wallet-state-unknown"])
def test_grok_bot_locked_wallet_status_comes_from_the_client(tmp_path, status):
    wrapped = base64.b64encode(b"v10" + b"\0" * 32).decode()
    http = _GbHttp()
    res, wallets = _gb_run(tmp_path, http, store=_gb_store(tmp_path, token=wrapped),
                           wallet=_GbWallet(status=status), background=True)
    assert res["status"] == status
    assert http.calls == []
    w, kwargs = wallets[0]
    assert w.closed and kwargs["background"] is True


_GB_OPENSSL = shutil.which("openssl")


def _gb_encrypt_v10(password: bytes, plaintext: bytes) -> bytes:
    """A real Chromium/Electron v10 blob (same recipe as
    test_cookies_decrypt_and_orchestration._encrypt_v10_cbc)."""
    from crypto import LINUX_IV, SALT
    key = hashlib.pbkdf2_hmac("sha1", password, SALT, 1, 16)
    ct = subprocess.run([_GB_OPENSSL, "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", LINUX_IV.hex()],
                        input=plaintext, capture_output=True, check=True).stdout
    return b"v10" + ct


@pytest.mark.skipif(_GB_OPENSSL is None, reason="openssl CLI not available")
def test_grok_bot_decrypts_with_the_chromium_safe_storage_password(tmp_path):
    from crypto import OpenSslEvp
    if not OpenSslEvp().available:
        pytest.skip("libcrypto unavailable")
    password = b"chromium-safe-storage-password"

    def wrap(text):
        return base64.b64encode(_gb_encrypt_v10(password, text.encode())).decode()

    store = _gb_store(
        tmp_path,
        token=wrap(_GB_TOKEN),
        machine_id=f"scoped:v1:{_GB_SCOPE}:" + wrap(_GB_MACHINE_ID),
        team=wrap("77"),
    )
    http = _gb_usage_http()
    res, wallets = _gb_run(tmp_path, http, store=store,
                           wallet=_GbWallet(passwords={"chromium": [password]}))
    assert res["status"] == "ok"
    assert len(wallets) == 1 and wallets[0][0].closed          # opened once, then closed
    h = http.calls[0]["headers"]
    assert h["Authorization"] == f"Bearer {_GB_TOKEN}"
    assert h["x-cursor-checksum"].endswith(_GB_MACHINE_ID)
    assert h["x-cursor-team-id"] == "77"
    _gb_assert_no_secrets(res)


def test_grok_bot_store_path_lives_under_config():
    # conftest rehomes it per test; the shape is what the app uses (Electron userData).
    assert grok_bot.GROK_BOT_SECRETS_PATH.parts[-3:] == (".config", "Grok Bot", "sand-secrets.json")


@pytest.mark.skipif(_GB_OPENSSL is None, reason="openssl CLI not available")
def test_grok_bot_reuses_single_tls_connection_across_three_endpoints(tmp_path):
    """Real local TLS loopback: GetSandUsageStatus, GetCurrentPeriodUsage, and
    GetUserPrepaidBilling must all travel over a single accepted TCP + TLS connection."""
    import http.server
    import ssl
    import threading
    import http_helpers

    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            _GB_OPENSSL, "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert),
            "-days", "1", "-nodes",
            "-subj", "/CN=127.0.0.1",
            "-addext", "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    accepted_connections = 0
    handled_paths: list[str] = []
    connection_headers: list[str] = []

    usage_payload = json.dumps({
        **_GB_USAGE,
        "hasNonZeroIncludedLimit": True,
        "isUnified": True,
    }).encode()
    period_payload = json.dumps({
        "spendLimitUsage": {"individualUsed": 1250, "individualLimit": 5000},
    }).encode()
    prepaid_payload = json.dumps({
        "billingMode": "BILLING_MODE_PREPAID",
        "spentThisMonthCents": "450",
    }).encode()

    class _CountingTlsServer(http.server.HTTPServer):
        def get_request(self):
            nonlocal accepted_connections
            conn, addr = super().get_request()
            accepted_connections += 1
            return conn, addr

    class _GrokBotHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            handled_paths.append(self.path)
            connection_headers.append((self.headers.get("Connection") or "").lower())
            if self.path.endswith("/GetSandUsageStatus"):
                payload = usage_payload
            elif self.path.endswith("/GetCurrentPeriodUsage"):
                payload = period_payload
            elif self.path.endswith("/GetUserPrepaidBilling"):
                payload = prepaid_payload
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    srv = _CountingTlsServer(("127.0.0.1", 0), _GrokBotHandler)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    srv.socket = server_ctx.wrap_socket(srv.socket, server_side=True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    client_ctx = ssl.create_default_context(cafile=str(cert))
    base = f"https://127.0.0.1:{port}/aiserver.v1.DashboardService"
    try:
        with patch.object(http_helpers, "_verified_ssl_context", return_value=client_ctx), \
                patch("urllib.request.getproxies", return_value={}), \
                patch.object(grok_bot, "GROK_BOT_USAGE_URL", f"{base}/GetSandUsageStatus"), \
                patch.object(grok_bot, "GROK_BOT_PERIOD_URL", f"{base}/GetCurrentPeriodUsage"), \
                patch.object(grok_bot, "GROK_BOT_PREPAID_URL", f"{base}/GetUserPrepaidBilling"):
            res = grok_bot.run_grok_bot(
                5.0,
                background=True,
                secrets_path=_gb_store(tmp_path),
                http_text=None,
                wallet_factory=lambda **kw: _GbWallet(),
                now_ms=_GB_NOW_MS,
            )
    finally:
        srv.shutdown()
        srv.server_close()

    assert res["status"] == "ok"
    assert [lim["label"] for lim in res["limits"]] == ["Weekly", "On-demand"]
    assert res["prepaidSpentCents"] == 450
    assert res["extraUsageText"] == "Prepaid usage: $4.50 this month"
    assert handled_paths == [
        "/aiserver.v1.DashboardService/GetSandUsageStatus",
        "/aiserver.v1.DashboardService/GetCurrentPeriodUsage",
        "/aiserver.v1.DashboardService/GetUserPrepaidBilling",
    ]
    assert connection_headers == ["keep-alive", "keep-alive", "keep-alive"]
    assert accepted_connections == 1
    _gb_assert_no_secrets(res)


def test_grok_bot_keep_alive_timeout_and_error_redaction_and_close(tmp_path):
    """When http_text is None, run_grok_bot maps TimeoutError to timeout, scrubs/hides
    secret exception text behind fixed messages, and closes the scoped session."""
    closed = []

    class _FailingSession:
        def __init__(self, exc):
            self._exc = exc

        def __enter__(self):
            return self

        def __exit__(self, *args):
            closed.append(True)

        def request_text(self, *args, **kwargs):
            raise self._exc

    with patch.object(grok_bot, "HttpsKeepAliveSession", return_value=_FailingSession(TimeoutError("read timed out"))):
        res = grok_bot.run_grok_bot(
            5.0,
            background=True,
            secrets_path=_gb_store(tmp_path),
            http_text=None,
            wallet_factory=lambda **kw: _GbWallet(),
            now_ms=_GB_NOW_MS,
        )
    assert res["status"] == "timeout"
    assert res["message"] == "Grok Bot request timed out"
    assert res["messageKey"] == "timeout"
    assert len(closed) == 1

    with patch.object(grok_bot, "HttpsKeepAliveSession", return_value=_FailingSession(OSError(f"Bearer {_GB_TOKEN}"))):
        res = grok_bot.run_grok_bot(
            5.0,
            background=True,
            secrets_path=_gb_store(tmp_path),
            http_text=None,
            wallet_factory=lambda **kw: _GbWallet(),
            now_ms=_GB_NOW_MS,
        )
    assert res["status"] == "api-error"
    assert res["message"] == "Couldn't reach the Grok Bot usage service"
    assert res["messageKey"] == "unreachable"
    assert len(closed) == 2
    _gb_assert_no_secrets(res)


@pytest.mark.parametrize("limits", [[{"label": "Session", "percent": 12.0, "unit": "%"}], []])
def test_gemini_web_result_never_carries_a_tier(monkeypatch, limits):
    """gemini.google.com never reports the subscription tier; it arrives only through
    apply_cost_summaries' propagation from Antigravity's GetUserStatus."""
    monkeypatch.setattr(providers.gemini, "_load_gemini_tokens", lambda: ("AT", "BL", "SID"))
    monkeypatch.setattr(providers.gemini, "_save_gemini_tokens", lambda *a: None)
    with patch("providers.gemini.http_text", return_value=(200, "<html></html>")), \
         patch("providers.gemini.extract_embedded_config_value", return_value="X"), \
         patch("providers.gemini.post_gemini_batchexecute", return_value=(200, "payload")), \
         patch("providers.gemini.parse_batchexecute_payload", return_value={"tier": "Ultra", "_": 1}), \
         patch("providers.gemini.parse_gemini_usage_info", return_value=limits):
        res = providers.gemini.run_gemini_web([_cookie("gemini.google.com")], timeout=1.0)
    assert res["status"] == ("ok" if limits else "api-empty")
    assert "tier" not in res


def _summary_lane(label, window, percent):
    return {"label": label, "percent": percent, "reset": "", "unit": "%",
            "sublabel": "5-hour" if window == "5h" else "Weekly", "window": window}


def test_choose_antigravity_fills_a_missing_group_from_the_desktop_app():
    remote = {"status": "ok", "limitsSource": "quota-summary", "limits": [
        _summary_lane("Gemini", "5h", 4.5),            # model-quota fill: no weekly
        _summary_lane("Claude · GPT", "5h", 0.0), _summary_lane("Claude · GPT", "weekly", 0.0)]}
    local = {"status": "ok", "limitsSource": "quota-summary", "tier": "Google AI Ultra", "limits": [
        _summary_lane("Gemini", "5h", 4.2), _summary_lane("Gemini", "weekly", 12.8),
        _summary_lane("Claude · GPT", "5h", 9.0), _summary_lane("Claude · GPT", "weekly", 9.0),
        {"label": "Credits", "percent": 1.0, "reset": "Monthly credit pool", "unit": "%"}]}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert [(lane["label"], lane["window"], lane["percent"]) for lane in out["limits"]] == [
        ("Gemini", "5h", 4.2), ("Gemini", "weekly", 12.8),
        ("Claude · GPT", "5h", 0.0), ("Claude · GPT", "weekly", 0.0)]
    assert out["tier"] == "Google AI Ultra"


def test_choose_antigravity_keeps_the_cloud_lanes_without_a_desktop_summary():
    remote = {"status": "ok", "limitsSource": "quota-summary",
              "limits": [_summary_lane("Gemini", "5h", 4.5)]}
    local = {"status": "ok", "limits": [{"label": "Gemini", "percent": 50.0, "reset": "", "unit": "%"}]}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert out["limits"] == remote["limits"]


def test_local_quota_summary_unwraps_the_language_server_reply():
    reply = {"response": {"groups": [{"displayName": "Gemini Models", "buckets": [
        {"window": "weekly", "remainingFraction": 0.872, "resetTime": "2099-10-23T22:12:01Z"},
        {"window": "5h", "remainingFraction": 0.958, "resetTime": "2099-10-18T01:37:32Z"}]}]}}
    with patch.object(providers.antigravity, "post_local_json", return_value=(200, reply)):
        lanes = providers.antigravity._local_quota_summary("http://127.0.0.1:1", "t", 1.0)
    assert [(lane["label"], lane["window"]) for lane in lanes] == [("Gemini", "5h"), ("Gemini", "weekly")]
    with patch.object(providers.antigravity, "post_local_json", side_effect=OSError("down")):
        assert providers.antigravity._local_quota_summary("http://127.0.0.1:1", "t", 1.0) == []


def _claude_idle_usage_side_effect(orgs):
    usage = {"five_hour": None,
             "seven_day": {"utilization": 9.0, "resets_at": "2099-11-12T20:00:00+00:00"}}

    def side_effect(url, jar, timeout):
        if url.endswith("/organizations"):
            return (200, orgs)
        if url.endswith("/usage"):
            return (200, usage)
        return (404, {})
    return side_effect


@pytest.mark.asyncio
async def test_claude_ultra_has_no_idle_session_row():
    # Verified Ultra has no 5-hour window: five_hour null is permanent, not "not started".
    orgs = [{"uuid": "org-1", "rate_limit_tier": "default_claude_max_20x", "plan_display_name": "Ultra"}]
    with patch("providers.claude.http_json_async", side_effect=_claude_idle_usage_side_effect(orgs)):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["tier"] == "Ultra"
    assert [l["label"] for l in res["limits"]] == ["Weekly"]


@pytest.mark.asyncio
async def test_claude_max_keeps_idle_session_row():
    orgs = [{"uuid": "org-1", "rate_limit_tier": "default_claude_max_5x"}]
    with patch("providers.claude.http_json_async", side_effect=_claude_idle_usage_side_effect(orgs)):
        res = await providers.claude.run_claude_api([_cookie("claude.ai")], timeout=1.0)
    assert res["tier"] == "Max"
    assert [l["label"] for l in res["limits"]] == ["Session", "Weekly"]
    assert res["limits"][0]["idle"] is True


# The live X Subscription shape (2026-11-05): the plan is in cursorPlanName, the label is generic.
_GB_UNIFIED = {**_GB_USAGE, "grokPlanLabel": "Grok Bot Plan", "cursorPlanName": "Premium",
               "billingBrand": "SAND_BILLING_BRAND_GROK", "isUnified": True}


def test_grok_bot_x_subscription_plan_name(tmp_path):
    res, _ = _gb_run(tmp_path, _gb_usage_http(_GB_UNIFIED))
    assert res["status"] == "ok" and res["tier"] == "Premium week"


@pytest.mark.parametrize("billing, text", [
    ({"billingMode": "PREPAID_BILLING_MODE_PREPAID", "eligible": True, "spentThisMonthCents": "1234"},
     "Prepaid usage: $12.34 this month"),
    ({"billingMode": "PREPAID_BILLING_MODE_PREPAID", "spentThisMonthCents": "0"}, None),
    ({"billingMode": "PREPAID_BILLING_MODE_POSTPAID", "spentThisMonthCents": "500"}, None),
    ({"billingMode": "PREPAID_BILLING_MODE_PREPAID", "spentThisMonthCents": "12e9"}, None),
])
def test_grok_bot_prepaid_spend_line(tmp_path, billing, text):
    http = _gb_usage_http(_GB_UNIFIED)
    http.responses[grok_bot.GROK_BOT_PREPAID_URL] = (200, json.dumps(billing))
    res, _ = _gb_run(tmp_path, http)
    assert res["status"] == "ok" and [r["label"] for r in res["limits"]] == ["Weekly"]
    assert res.get("extraUsageText") == text


def test_grok_bot_prepaid_failure_keeps_the_weekly_bar(tmp_path):
    http = _gb_usage_http(_GB_UNIFIED)
    http.responses[grok_bot.GROK_BOT_PREPAID_URL] = (500, "{}")
    res, _ = _gb_run(tmp_path, http)
    assert res["status"] == "ok" and "extraUsageText" not in res
    plain_http = _gb_usage_http()                           # not unified: no prepaid call
    plain, _ = _gb_run(tmp_path, plain_http)
    assert grok_bot.GROK_BOT_PREPAID_URL not in [c["url"] for c in plain_http.calls]
    assert "extraUsageText" not in plain


def test_grok_bot_prepaid_text_feeds_the_extra_usage_line():
    from accounting.limits import enrich_ui_formatting
    p = {"limits": [{"label": "Weekly", "percent": 10}], "extraUsageText": "Prepaid usage: $1.00 this month"}
    enrich_ui_formatting({"grokbot": p})
    assert p["formattedExtraUsageDetail"] == "Prepaid usage: $1.00 this month"


@pytest.mark.asyncio
async def test_claude_get_returns_a_failure_tuple_never_none():
    from providers import claude as claude_mod

    async def boom(*a, **k):
        raise urllib.error.URLError("down")

    async def slow(*a, **k):
        raise TimeoutError

    with patch.object(claude_mod, "http_json_async", boom):
        assert await claude_mod._claude_get("u", None, 1.0) == (claude_mod._FAILED, None)
    with patch.object(claude_mod, "http_json_async", slow):
        assert await claude_mod._claude_get("u", None, 1.0) == (claude_mod._FAILED_TIMEOUT, None)


# --- Grok Bot folded into the one Grok tab ------------------------------------------

def _fold_grok(**kw):
    base = {"label": "Grok", "status": "ok", "message": "Grok Build usage", "source": "grok-billing-api",
            "fetchedAt": "2026-11-07T12:00:00+00:00",
            "limits": [{"label": "Weekly", "percent": 53.0, "unit": "percent", "sublabel": "Grok Bot 53%"}]}
    return {**base, **kw}


def _fold_bot(**kw):
    base = {"label": "Grok Bot", "status": "ok", "source": "grok-bot", "tier": "SuperGrok week",
            "fetchedAt": "2026-11-07T12:01:00+00:00", "extraUsageText": "Prepaid $12.00 spent this month",
            "limits": [{"label": "Weekly", "percent": 53.76, "unit": "percent"},
                       {"label": "On-demand", "percent": 10.0, "unit": "usd", "used": 5.0, "limit": 50.0}]}
    return {**base, **kw}


def test_fold_grok_bot_keeps_the_pool_bar_and_adds_the_extras():
    from providers.grok import fold_grok_bot
    out = fold_grok_bot(_fold_grok(), _fold_bot())
    assert [lim["label"] for lim in out["limits"]] == ["Weekly", "On-demand"]
    assert out["limits"][0]["percent"] == 53.0                      # not Grok Bot's 53.76
    assert out["source"] == "grok-billing-api"
    assert out["extraUsageText"] == "Prepaid $12.00 spent this month"
    assert out["tier"] == "SuperGrok week"                          # only because Grok had none
    assert fold_grok_bot(_fold_grok(tier="SuperGrok Plus"), _fold_bot())["tier"] == "SuperGrok Plus"


def test_fold_grok_bot_fresher_bar_replaces_a_stale_cli_reading():
    from providers.grok import fold_grok_bot
    old_log = _fold_grok(source="local-grok-build", stale=True, tier="SuperGrok",
                         fetchedAt="2026-11-06T00:21:55.379Z", period={"end": "2026-11-10T11:37:05+00:00"},
                         limits=[{"label": "Weekly", "percent": 31.0, "unit": "percent"}])
    bot = _fold_bot(fetchedAt="2026-11-09T19:59:20-05:00", tier="Premium week",
                    limits=[{"label": "Weekly", "percent": 0.74, "unit": "percent"},
                            {"label": "On-demand", "percent": 10.0, "unit": "usd", "used": 5.0, "limit": 50.0}])
    out = fold_grok_bot(old_log, bot)
    assert [(lim["label"], lim["percent"]) for lim in out["limits"]] == [("Weekly", 0.74), ("On-demand", 10.0)]
    assert (out["source"], out["fetchedAt"], out["tier"]) == ("grok-bot", "2026-11-09T19:59:20-05:00", "Premium week")
    assert "stale" not in out and out["period"] == old_log["period"] and out["label"] == "Grok"
    # A carried Grok Bot reading still wins when it is the newer one, and says it is cached.
    carried = fold_grok_bot(old_log, {**bot, "stale": True, "staleAsOf": "2026-11-09T19:59:20-05:00"})
    assert carried["limits"][0]["percent"] == 0.74 and carried["stale"] is True


def test_fold_grok_bot_never_replaces_a_current_or_newer_cli_reading():
    from providers.grok import fold_grok_bot
    bot = _fold_bot(fetchedAt="2026-11-07T12:01:00+00:00")
    live = _fold_grok()                                           # not stale: the billing endpoint's
    assert fold_grok_bot(live, bot)["limits"][0]["percent"] == 53.0
    newer_log = _fold_grok(stale=True, fetchedAt="2026-11-07T13:00:00+00:00")
    out = fold_grok_bot(newer_log, bot)                           # stale, but newer than Grok Bot's
    assert out["limits"][0]["percent"] == 53.0 and out["stale"] is True and out["source"] == "grok-billing-api"
    undated = fold_grok_bot(_fold_grok(stale=True), {**bot, "fetchedAt": None})
    assert undated["limits"][0]["percent"] == 53.0                # no time on Grok Bot's: not newer
    no_bar = _fold_bot(fetchedAt="2026-11-09T12:00:00+00:00", limits=[])
    assert fold_grok_bot(_fold_grok(stale=True), no_bar)["limits"][0]["percent"] == 53.0


def test_fold_grok_bot_failure_never_touches_a_grok_reading():
    from providers.grok import fold_grok_bot
    grok = _fold_grok()
    for status in ("wallet-locked", "unauthorized", "api-error", "timeout", "not-running", "idle"):
        assert fold_grok_bot(grok, {"status": status, "message": "x", "limits": []}) == grok
    assert fold_grok_bot(grok, None) == grok


def test_fold_grok_bot_weekly_bar_stands_in_when_there_is_no_cli_reading():
    from providers.grok import fold_grok_bot
    cli_less = {"label": "Grok", "status": "not-running", "message": "Grok Build data dir (~/.grok) not found",
                "limits": []}
    out = fold_grok_bot(cli_less, _fold_bot())
    assert out["status"] == "ok" and out["label"] == "Grok"
    assert [lim["percent"] for lim in out["limits"]] == [53.76, 10.0]
    assert out["tier"] == "SuperGrok week" and out["source"] == "grok-bot"


def test_fold_grok_bot_shows_a_failure_with_a_remedy_only_when_it_is_the_sole_source():
    from providers.grok import fold_grok_bot
    cli_less = {"label": "Grok", "status": "not-running", "message": "no ~/.grok", "limits": []}
    locked = {"status": "wallet-locked", "message": "KWallet is locked — unlock it to read the Grok Bot sign-in",
              "limits": []}
    out = fold_grok_bot(cli_less, locked)
    assert out["status"] == "wallet-locked" and "KWallet" in out["message"]
    # Grok Bot simply not signed in is not a failure worth a banner on the Grok tab.
    assert fold_grok_bot(cli_less, {"status": "not-running", "message": "x", "limits": []}) == cli_less
    # A CLI that reports "api-empty" (installed, no usage yet) is not "not-running": left alone.
    quiet = {"label": "Grok", "status": "api-empty", "message": "No Grok Build usage data yet", "limits": []}
    assert fold_grok_bot(quiet, locked) == quiet
    # missing-dependency also surfaces on the Grok tab when Grok Bot is the sole source.
    missing_dep = {"status": "missing-dependency", "message": "Install python-gobject or libsecret-tools", "limits": []}
    out_dep = fold_grok_bot(cli_less, missing_dep)
    assert out_dep["status"] == "missing-dependency"


@pytest.mark.skipif(_GB_OPENSSL is None, reason="openssl CLI not available")
def test_grok_bot_decrypts_v11_token_from_secret_service(tmp_path):
    from crypto import LINUX_IV, SALT, OpenSslEvp
    if not OpenSslEvp().available:
        pytest.skip("libcrypto unavailable")
    password = b"secret-service-chromium-pw"
    key = hashlib.pbkdf2_hmac("sha1", password, SALT, 1, 16)

    def wrap_v11(text: str) -> str:
        ct = subprocess.run(
            [_GB_OPENSSL, "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", LINUX_IV.hex()],
            input=text.encode(),
            capture_output=True,
            check=True,
        ).stdout
        return base64.b64encode(b"v11" + ct).decode()

    store = _gb_store(tmp_path, token=wrap_v11(_GB_TOKEN))
    http = _gb_usage_http()

    class _SecretServiceWallet(_GbWallet):
        backend = "secret-service"

    res, wallets = _gb_run(
        tmp_path,
        http,
        store=store,
        wallet=_SecretServiceWallet(passwords={"chromium": [password]}),
    )
    assert res["status"] == "ok"
    assert http.calls[0]["headers"]["Authorization"] == f"Bearer {_GB_TOKEN}"
    assert wallets and wallets[0][0].closed
    _gb_assert_no_secrets(res)


def test_grok_bot_reports_missing_dependency_when_no_keyring_transport_available(tmp_path):
    wrapped = base64.b64encode(b"v11" + b"\x02" * 32).decode()
    store = _gb_store(tmp_path, token=wrapped)
    http = _gb_Http = _GbHttp()

    with patch.dict("sys.modules", {"gi": None}), \
         patch("crypto.shutil.which", return_value=None):
        res = grok_bot.run_grok_bot(
            timeout=5.0,
            background=True,
            secrets_path=store,
            http_text=_gb_Http,
        )

    assert res["status"] == "missing-dependency"
    assert "python-gobject" in res["message"]
    assert http.calls == []



def test_codex_rpc_launch_flags_are_accepted_by_the_installed_codex():
    """A codex release that drops an approval policy exits at start-up, and the tab then reads
    "JSON-RPC child stdout closed". Launching it with no input needs no sign-in or network."""
    import shutil
    import subprocess
    codex = shutil.which("codex")
    if not codex:
        pytest.skip("codex CLI not installed")
    # Closed stdin: a valid launch reads EOF and exits 0; a rejected flag exits 2 straight away
    # (--help would skip that check).
    done = subprocess.run([codex, *providers.codex.CODEX_APP_SERVER_ARGS], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[:300]


def test_antigravity_remote_without_credentials_claims_nothing_about_install(monkeypatch):
    # agy keeps its sign-in in the system keyring, so no token file proves neither
    # "not installed" nor "signed out".
    monkeypatch.setattr(providers.antigravity, "load_antigravity_oauth_credentials", lambda: [])
    res = providers.antigravity.run_antigravity_remote(timeout=1.0)
    assert res["status"] == "missing-oauth"
    assert "install" not in res["message"].lower()


@pytest.mark.parametrize("make", [
    lambda home: (home / ".gemini" / "antigravity-cli").mkdir(parents=True),
    lambda home: (home / ".gemini" / "antigravity").mkdir(parents=True),
    lambda home: (home / ".config" / "Antigravity").mkdir(parents=True),
])
def test_antigravity_installed_detects_app_or_cli(make, monkeypatch):
    monkeypatch.setattr(providers.antigravity.shutil, "which", lambda name: None)
    assert providers.antigravity.antigravity_installed() is False
    make(Path.home())
    assert providers.antigravity.antigravity_installed() is True


def test_antigravity_installed_finds_agy_on_path(monkeypatch):
    monkeypatch.setattr(providers.antigravity.shutil, "which",
                        lambda name: "/usr/local/bin/agy" if name == "agy" else None)
    assert providers.antigravity.antigravity_installed() is True


def _no_antigravity_running(monkeypatch, installed):
    monkeypatch.setattr(providers.antigravity, "find_antigravity_process", lambda: None)
    monkeypatch.setattr(providers.antigravity, "antigravity_installed", lambda: installed)
    monkeypatch.setattr(providers.antigravity, "load_antigravity_oauth_credentials", lambda: [])


def test_antigravity_not_installed_says_install_not_sign_in(monkeypatch):
    _no_antigravity_running(monkeypatch, installed=False)
    local = providers.antigravity.run_antigravity_local(timeout=1.0)
    out = providers.antigravity.choose_antigravity_result(
        local, providers.antigravity.run_antigravity_remote(timeout=1.0))
    assert out["status"] == "missing-cli"
    assert out["message"] == providers.antigravity.ANTIGRAVITY_NOT_INSTALLED
    assert "sign in" not in out["message"].lower()
    assert "noCredentials" not in out and out["limits"] == []
    # Offline (no remote reading) gives the same advice.
    assert providers.antigravity.choose_antigravity_result(local, None)["status"] == "missing-cli"


def test_antigravity_installed_with_keyring_sign_in_says_open_it(monkeypatch):
    # Installed, closed, no token file (agy's sign-in is in the keyring): open it, don't reinstall.
    _no_antigravity_running(monkeypatch, installed=True)
    local = providers.antigravity.run_antigravity_local(timeout=1.0)
    out = providers.antigravity.choose_antigravity_result(
        local, providers.antigravity.run_antigravity_remote(timeout=1.0))
    assert out["status"] == "not-running"
    assert out["message"] == providers.antigravity.ANTIGRAVITY_NOT_RUNNING
    assert "install" not in out["message"].lower()
    assert "noCredentials" not in out


def test_antigravity_running_without_saved_sign_in_adds_no_install_advice():
    # The app is up but its API port wasn't found; the missing token file must not append
    # "install it" advice to the local problem.
    local = {"status": "no-port", "message": "Antigravity process found, no listening API port", "limits": []}
    remote = {"status": "missing-oauth", "message": "No saved Antigravity sign-in found",
              "noCredentials": True, "limits": []}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert out["status"] == "no-port"
    assert out["message"] == local["message"]


@pytest.mark.parametrize("creds", [
    {"token": {"foo": "bar"}},
    {"access_token": "tok", "expiry_date": 1},
])
def test_choose_antigravity_result_credentials_present_but_server_down_says_open_it(creds, monkeypatch):
    path = providers.antigravity.antigravity_cli_oauth_credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(creds))
    monkeypatch.setattr(providers.antigravity, "refresh_antigravity_credentials", lambda *a, **k: None)
    remote = providers.antigravity.run_antigravity_remote(timeout=1.0)
    assert remote["status"] in ("oauth-unavailable", "oauth-expired", "missing-oauth")
    assert not remote.get("noCredentials")
    local = {"status": "not-running", "message": "Antigravity isn't running — open it to read live usage.", "limits": []}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert out["status"] == "not-running"
    assert "open it" in out["message"] and ";" not in out["message"]


def test_choose_antigravity_result_keeps_remote_outage_text_when_server_down(monkeypatch):
    path = providers.antigravity.antigravity_cli_oauth_credentials_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"access_token": "tok", "expiry_date": 4102444800000}))
    monkeypatch.setattr(
        providers.antigravity, "run_antigravity_remote_with_credentials",
        lambda *a, **k: {"status": "api-error", "message": "Antigravity remote usage returned HTTP 503", "limits": []})
    remote = providers.antigravity.run_antigravity_remote(timeout=1.0)
    assert remote["status"] == "api-error" and "noCredentials" not in remote
    local = {"status": "not-running", "message": "Antigravity isn't running — open it to read live usage.", "limits": []}
    out = providers.antigravity.choose_antigravity_result(local, remote)
    assert "HTTP 503" in out["message"] and "noCredentials" not in out


_FORBIDDEN_PROVIDER_COPY = ("antigravity-cli-oauth", "tallybar-oauth", "~/.grok", "HTTP ", "; ")


def _assert_plain_provider_message(msg: str) -> None:
    assert msg.strip()
    for token in _FORBIDDEN_PROVIDER_COPY:
        assert token not in msg, f"unexpected {token!r} in {msg!r}"


def test_antigravity_remote_messages_are_plain_language(tmp_path):
    # Expired, unauthorized, HTTP 503, api-empty, and partial states must never expose
    # internal source keys, raw HTTP codes, or false cached-limits claims.
    creds = {"access_token": "tok-1", "expiry_date": int((time.time() + 3600) * 1000)}

    for source_name in ("antigravity-cli-oauth", "tallybar-oauth"):
        # Missing access token
        missing = providers.antigravity.run_antigravity_remote_with_credentials(
            {}, tmp_path / "creds.json", {}, source_name, timeout=1.0)
        assert missing["status"] == "missing-oauth"
        _assert_plain_provider_message(missing["message"])

        # Unauthorized (401)
        with _patch_antigravity_transport(_fake_urlopen(load_code_assist=(401, {}))), \
             patch("providers.antigravity.refresh_antigravity_credentials", return_value=None):
            unauth = providers.antigravity.run_antigravity_remote_with_credentials(
                dict(creds), tmp_path / "creds.json", {}, source_name, timeout=1.0)
        assert unauth["status"] == "unauthorized"
        _assert_plain_provider_message(unauth["message"])

        # Remote HTTP 503
        with _patch_antigravity_transport(_fake_urlopen(load_code_assist=(503, {}))):
            err = providers.antigravity.run_antigravity_remote_with_credentials(
                dict(creds), tmp_path / "creds.json", {}, source_name, timeout=1.0)
        assert err["status"] == "api-error"
        _assert_plain_provider_message(err["message"])

        # Partial daily-quota read: neutral message, does NOT claim cached limits are shown
        def _partial_urlopen(request, timeout=None, context=None):
            url = request.full_url
            if "loadCodeAssist" in url:
                return _FakeHTTPResponse(200, {})
            if "retrieveUserQuotaSummary" in url:
                return _FakeHTTPResponse(403, {})
            if "fetchAvailableModels" in url:
                return _FakeHTTPResponse(403, {})
            if "retrieveUserQuota" in url:
                return _FakeHTTPResponse(200, {
                    "buckets": [
                        {"modelId": "gemini-3-flash", "remainingFraction": 0.8,
                         "resetTime": "2099-06-24T01:03:34Z"}
                    ]
                })
            return _FakeHTTPResponse(404, {})

        with _patch_antigravity_transport(_partial_urlopen):
            partial = providers.antigravity.run_antigravity_remote_with_credentials(
                dict(creds), tmp_path / "creds.json", {}, source_name, timeout=1.0)
        assert partial["status"] == "partial"
        assert partial["limits"] == []
        _assert_plain_provider_message(partial["message"])
        assert "cached" not in partial["message"].lower()
        assert "last-known" not in partial["message"].lower()


def test_antigravity_remote_and_choose_pick_single_prioritized_message():
    sources = [
        ({"access_token": "a"}, Path("/dev/null"), {}, "antigravity-cli-oauth"),
        ({"access_token": "b"}, Path("/dev/null"), {}, "tallybar-oauth"),
    ]
    responses = iter([
        {"status": "oauth-expired", "message": "Antigravity sign-in expired — open Antigravity or sign in again.", "limits": []},
        {"status": "api-error", "message": "Couldn't reach Antigravity — try again soon.", "limits": []},
    ])
    with patch("providers.antigravity.load_antigravity_oauth_credentials", return_value=sources), \
         patch("providers.antigravity.run_antigravity_remote_with_credentials", side_effect=lambda *a, **k: next(responses)):
        remote = providers.antigravity.run_antigravity_remote(timeout=1.0)
    assert remote["status"] == "api-error"
    assert remote["message"] == "Couldn't reach Antigravity — try again soon."
    _assert_plain_provider_message(remote["message"])

    local = {"status": "not-running", "message": providers.antigravity.ANTIGRAVITY_NOT_RUNNING, "limits": []}
    chosen = providers.antigravity.choose_antigravity_result(local, remote)
    assert chosen["status"] == "api-error"
    assert chosen["message"] == remote["message"]
    _assert_plain_provider_message(chosen["message"])


def test_run_grok_local_messages_are_plain_language(tmp_path):
    from providers import grok as grok_mod

    # 1. Not set up (~/.grok absent)
    absent = grok_mod.run_grok_local(timeout=1.0, grok_home=tmp_path / "missing", log_path=tmp_path / "none")
    assert absent["status"] == "not-running"
    _assert_plain_provider_message(absent["message"])

    # 2. Installed but signed out (no auth.json, no billing event)
    home = tmp_path / "grok_home"
    home.mkdir()
    signed_out = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=home / "logs" / "unified.jsonl")
    assert signed_out["status"] == "not-running"
    _assert_plain_provider_message(signed_out["message"])
    assert "sign in" in signed_out["message"].lower()

    # 3. Signed in (auth.json present) but no usage yet
    (home / "auth.json").write_text("{}", encoding="utf-8")
    no_usage = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=home / "logs" / "unified.jsonl")
    assert no_usage["status"] == "api-empty"
    _assert_plain_provider_message(no_usage["message"])

    # 4. Unreadable/incomplete billing event
    logs = home / "logs"
    logs.mkdir()
    bad_event = json.dumps({"ts": "2026-07-10T12:00:00Z", "msg": "billing: fetched credits config", "ctx": {}})
    (logs / "unified.jsonl").write_text(bad_event + "\n", encoding="utf-8")
    unreadable = grok_mod.run_grok_local(timeout=1.0, grok_home=home, log_path=logs / "unified.jsonl")
    assert unreadable["status"] == "api-empty"
    _assert_plain_provider_message(unreadable["message"])
    assert "unparseable" not in unreadable["message"].lower()
    assert "billing event" not in unreadable["message"].lower()


def test_non_gemini_providers_emit_structured_message_keys():
    import asyncio
    from providers import claude as claude_mod
    from providers import codex as codex_mod
    from providers import copilot as copilot_mod
    from providers import cursor as cursor_mod
    from providers import antigravity as agy_mod

    # Claude statusLine states
    assert claude_mod.read_claude_statusline_provider(None)["messageKey"] == "claude-statusline-missing"
    assert claude_mod.read_claude_statusline_provider({"capturedAt": "bad"})["messageKey"] == "claude-statusline-invalid-timestamp"
    assert claude_mod.read_claude_statusline_provider({"capturedAt": "2020-01-01T00:00:00+00:00"})["messageKey"] == "claude-statusline-expired"

    # Codex RPC missing-cli
    with patch("providers.codex.shutil.which", return_value=None):
        codex_missing = asyncio.run(codex_mod.run_codex_rpc(timeout=1.0))
    assert codex_missing["status"] == "missing-cli"
    assert codex_missing["messageKey"] == "codex-not-installed"

    # Copilot states & ok clears inherited messageKey
    assert copilot_mod._result_from_copilot_response(429, {})["messageKey"] == "rate-limited"
    assert copilot_mod._result_from_copilot_response(503, {})["messageKey"] == "service-unavailable"
    assert copilot_mod._result_from_copilot_response(200, "not-a-dict")["messageKey"] == "parse-error"
    assert copilot_mod._result_from_copilot_response(200, {})["messageKey"] == "no-usage-limits"
    with patch("providers.copilot.discover_copilot_tokens", return_value=[]), \
         patch("providers.copilot.discover_gh_tokens", return_value=[]):
        copilot_missing = copilot_mod.run_copilot_api(timeout=1.0)
    assert copilot_missing["messageKey"] == "no-local-credentials"
    copilot_ok = copilot_mod._base_result(status="ok", message="Read GitHub Copilot quota", limits=[{"label": "Plan", "percent": 10}])
    assert "messageKey" not in copilot_ok

    # Cursor states & ok clears inherited messageKey
    with patch("providers.cursor.discover_cursor_token", return_value=None):
        cursor_missing = cursor_mod.run_cursor_api(timeout=1.0)
    assert cursor_missing["messageKey"] == "no-local-credentials"
    with patch("providers.cursor.discover_cursor_token", return_value="tok"), \
         patch("providers.cursor.http_json", return_value=(401, {})):
        cursor_unauth = cursor_mod.run_cursor_api(timeout=1.0)
    assert cursor_unauth["messageKey"] == "cursor-unauthorized"
    with patch("providers.cursor.discover_cursor_token", return_value="tok"), \
         patch("providers.cursor.http_json", return_value=(429, {})):
        cursor_rl = cursor_mod.run_cursor_api(timeout=1.0)
    assert cursor_rl["messageKey"] == "rate-limited"
    cursor_ok = cursor_mod._base_result(status="ok", message="Read Cursor usage", limits=[{"label": "Plan", "percent": 10}])
    assert "messageKey" not in cursor_ok

    # Antigravity local/remote messageKey & 5-hour sublabelKey
    with patch("providers.antigravity.load_antigravity_oauth_credentials", return_value=[]):
        agy_no_creds = agy_mod.run_antigravity_remote(timeout=1.0)
    assert agy_no_creds["messageKey"] == "antigravity-no-saved-sign-in"
    with patch("providers.antigravity.find_antigravity_process", return_value=None), \
         patch("providers.antigravity.antigravity_installed", return_value=False):
        agy_not_installed = agy_mod.run_antigravity_local(timeout=1.0)
    assert agy_not_installed["messageKey"] == "antigravity-not-installed"
    with patch("providers.antigravity.find_antigravity_process", return_value=None), \
         patch("providers.antigravity.antigravity_installed", return_value=True):
        agy_not_running = agy_mod.run_antigravity_local(timeout=1.0)
    assert agy_not_running["messageKey"] == "antigravity-not-running"

    summary_lanes = [{"label": "Claude · GPT", "percent": 20.0, "reset": "Resets in 2h", "unit": "%", "sublabel": "5-hour", "sublabelKey": "5-hour", "window": "5h"}]
    fake_models = {"models": {"gemini-2.5-pro": {"displayName": "Gemini 2.5 Pro", "quotaInfo": {"remainingFraction": 0.6, "resetTime": (dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)).isoformat()}}}}
    with patch("providers.antigravity.antigravity_bearer_json", return_value=(200, fake_models)):
        filled = agy_mod._fill_missing_gemini_lanes(summary_lanes, "https://example.invalid", "tok", 1.0, {})
    assert filled[0]["label"] == "Gemini"
    assert filled[0]["sublabel"] == "5-hour"
    assert filled[0]["sublabelKey"] == "5-hour"


def test_grok_local_roll_and_fold_status_message_keys(tmp_path):
    from providers.grok import _roll_ended_period, fold_grok_bot, run_grok_local

    # 1. Missing ~/.grok -> not-running with grok-not-set-up (never no-usage-data)
    missing_home = tmp_path / "missing-grok"
    res_missing = run_grok_local(grok_home=missing_home, network=False)
    assert res_missing["status"] == "not-running"
    assert res_missing["messageKey"] == "grok-not-set-up"

    # 2. billing_only + --no-network -> idle with network-skipped
    home = tmp_path / "grok-home"
    home.mkdir()
    res_offline = run_grok_local(grok_home=home, network=False, billing_only=True)
    assert res_offline["status"] == "idle"
    assert res_offline["messageKey"] == "network-skipped"

    # 3. billing_only + no auth.json -> not-running with grok-not-authenticated
    res_no_auth = run_grok_local(
        grok_home=home, network=True, billing_only=True, http=lambda *a, **kw: (500, ""),
    )
    assert res_no_auth["status"] == "not-running"
    assert res_no_auth["messageKey"] == "grok-not-authenticated"

    # 4. billing_only + expired token -> unauthorized with grok-cli-expired
    past_exp = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)).isoformat()
    (home / "auth.json").write_text(
        json.dumps({"grok::acct": {"key": "expired", "expires_at": past_exp}}),
        encoding="utf-8",
    )
    res_expired = run_grok_local(
        grok_home=home, network=True, billing_only=True, http=lambda *a, **kw: (401, ""),
    )
    assert res_expired["status"] == "unauthorized"
    assert res_expired["signInHint"] == "terminal"
    assert res_expired["messageKey"] == "grok-cli-expired"

    # 5. billing_only + valid token but live endpoint failed -> api-error with grok-live-billing-error
    future_exp = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)).isoformat()
    (home / "auth.json").write_text(
        json.dumps({"grok::acct": {"key": "live-tok", "expires_at": future_exp}}),
        encoding="utf-8",
    )
    res_live_err = run_grok_local(
        grok_home=home, network=True, billing_only=True, http=lambda *a, **kw: (503, "down"),
    )
    assert res_live_err["status"] == "api-error"
    assert res_live_err["messageKey"] == "grok-live-billing-error"

    # 6. No log event + auth.json present -> api-empty with grok-signed-in-no-usage
    res_signed_in_empty = run_grok_local(grok_home=home, network=False)
    assert res_signed_in_empty["status"] == "api-empty"
    assert res_signed_in_empty["messageKey"] == "grok-signed-in-no-usage"

    # 7. No log event + no auth.json -> not-running with grok-sign-in-required
    (home / "auth.json").unlink()
    res_sign_in_req = run_grok_local(grok_home=home, network=False)
    assert res_sign_in_req["status"] == "not-running"
    assert res_sign_in_req["messageKey"] == "grok-sign-in-required"

    # 8. Unparseable billing event -> api-empty with grok-unreadable-usage
    log_path = home / "logs" / "unified.jsonl"
    log_path.parent.mkdir(parents=True)
    now_iso = dt.datetime.now(dt.UTC).isoformat()
    end_iso = (dt.datetime.now(dt.UTC) + dt.timedelta(days=5)).isoformat()
    log_path.write_text(
        json.dumps({
            "msg": "billing: fetched credits config",
            "ts": now_iso,
            "ctx": {
                "config": {
                    "creditUsagePercent": 22.0,
                    "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": end_iso},
                },
                "subscriptionTier": "SuperGrok",
            },
        }) + "\n",
        encoding="utf-8",
    )
    with patch("providers.grok._latest_billing_event", return_value={"msg": "billing: fetched credits config", "ctx": {}}):
        res_unreadable = run_grok_local(grok_home=home, log_path=log_path, network=False)
    assert res_unreadable["status"] == "api-empty"
    assert res_unreadable["messageKey"] == "grok-unreadable-usage"

    # 9. Healthy ok reading clears messageKey
    res_ok = run_grok_local(grok_home=home, log_path=log_path, network=False)
    assert res_ok["status"] == "ok"
    assert "messageKey" not in res_ok

    # 10. _roll_ended_period clears any stale messageKey
    ended_res = {
        "status": "ok",
        "message": "Grok Build usage",
        "messageKey": "no-usage-data",
        "limits": [{"label": "Weekly", "percent": 50.0}],
    }
    _roll_ended_period(
        ended_res,
        {"start": "2026-01-01T00:00:00+00:00", "end": "2026-01-08T00:00:00+00:00", "type": "weekly"},
        dt.datetime(2026, 1, 10, tzinfo=dt.UTC),
    )
    assert "messageKey" not in ended_res

    # 11. fold_grok_bot clears stale messageKey across stale replacement, bot stand-in, and remedy forwarding
    stale_grok = {**_fold_grok(stale=True), "messageKey": "no-usage-data"}
    newer_bot = _fold_bot(fetchedAt="2026-11-10T12:00:00+00:00")
    out_replaced = fold_grok_bot(stale_grok, newer_bot)
    assert out_replaced["status"] == "ok"
    assert "messageKey" not in out_replaced

    cli_less = {"label": "Grok", "status": "not-running", "message": "no cli", "messageKey": "grok-not-set-up", "limits": []}
    out_standin = fold_grok_bot(cli_less, newer_bot)
    assert out_standin["status"] == "ok"
    assert "messageKey" not in out_standin

    out_remedy_keyed = fold_grok_bot(cli_less, {"status": "wallet-locked", "message": "locked", "messageKey": "wallet-locked", "limits": []})
    assert out_remedy_keyed["status"] == "wallet-locked"
    assert out_remedy_keyed["messageKey"] == "wallet-locked"

    out_remedy_unkeyed = fold_grok_bot(cli_less, {"status": "api-error", "message": "boom", "limits": []})
    assert out_remedy_unkeyed["status"] == "api-error"
    assert "messageKey" not in out_remedy_unkeyed

