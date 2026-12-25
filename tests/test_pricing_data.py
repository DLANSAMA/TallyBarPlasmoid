"""pricing_data.get_pricing bootstrap precedence (fresh cache > stale > embedded
fallback) and the bidirectional substring match. A regression here mis-prices every
cost line, so it's worth guarding even though failures degrade gracefully."""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

import pricing_data  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_pricing():
    # get_pricing caches into a module global; clear it before AND after so a fake
    # injected here can never leak into the accounting tests (and vice-versa).
    pricing_data.invalidate_cache()
    yield
    pricing_data.invalidate_cache()


def test_fresh_cache_wins_and_substring_match_is_bidirectional():
    fake = [("test-model-x", {"input": 1.0, "output": 2.0})]
    with patch.object(pricing_data, "_load_cache", return_value=fake):
        assert pricing_data.get_pricing("test-model-x") == {"input": 1.0, "output": 2.0}
        assert pricing_data.get_pricing("test-model-x-2026") == {"input": 1.0, "output": 2.0}  # pattern in name
        assert pricing_data.get_pricing("test") == {"input": 1.0, "output": 2.0}               # name in pattern
        assert pricing_data.get_pricing("totally-unrelated") == {}                              # no match -> {}


def test_stale_used_when_no_fresh_cache():
    fake_stale = [("stale-model", {"input": 9.9})]
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=fake_stale):
        assert pricing_data.get_pricing("stale-model") == {"input": 9.9}
        # Stale entries lead; embedded fallback rows are appended as a supplement.
        assert pricing_data._active_pricing[: len(fake_stale)] == fake_stale


def test_fallback_supplements_models_missing_from_live_catalog():
    """A brand-new model LiteLLM hasn't catalogued yet (e.g. claude-fable-5,
    claude-sonnet-5) must resolve to its embedded-fallback prices, not the
    provider-family default — while live-catalog entries stay authoritative for
    models present in both."""
    live = [("claude-opus-4-6", {"input": 5.55, "output": 25.55})]  # deliberately != fallback
    with patch.object(pricing_data, "_load_cache", return_value=live):
        fallback = dict(pricing_data._FALLBACK_PRICING)
        assert pricing_data.get_pricing("claude-fable-5") == fallback["claude-fable-5"]
        assert pricing_data.get_pricing("claude-sonnet-5") == fallback["claude-sonnet-5"]
        # Exact live key wins over the embedded row for the same model
        assert pricing_data.get_pricing("claude-opus-4-6") == {"input": 5.55, "output": 25.55}


def test_embedded_exact_match_claude_sonnet_5_not_sonnet_4():
    """claude-sonnet-5 must resolve to its own row (2.0/10.0), not fall through to a
    differently-versioned sonnet-4-x key (3.0/15.0) via substring matching."""
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        prices = pricing_data.get_pricing("claude-sonnet-5")
        assert prices["input"] == 2.0
        assert prices["output"] == 10.0


# Anthropic's published per-MTok rates (identical to the LiteLLM catalog).
# Note the cache reads: Opus 5.5 reads at 0.05x input and Fable/Mythos 5.1 at 0.025x, so a
# table that derived reads as 0.1x input would fail here.
# Haiku 5.5 is priced by prompt length, so its row carries the over-100K tier too.
# A usage day inside every intro window (Argon's ends 2026-12-01, 3.6-3.8 Flash's 2027-01-01):
# the assertions on intro prices pass it, so they hold on any day the suite runs.
_INTRO_DAY = "2026-11-09"

_CLAUDE_5_PRICES = {
    "claude-opus-5-5":   {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_write_1h": 8.00, "cache_read": 0.20},
    "claude-opus-5":     {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_write_1h": 4.00, "cache_read": 0.10},
    "claude-sonnet-5":   {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_write_1h": 4.00, "cache_read": 0.20},
    "claude-fable-5-2":  {"input": 8.00, "output": 40.00, "cache_write": 10.00, "cache_write_1h": 16.00, "cache_read": 0.20},
    "claude-mythos-5-2": {"input": 8.00, "output": 40.00, "cache_write": 10.00, "cache_write_1h": 16.00, "cache_read": 0.20},
    "claude-fable-5-1":  {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 0.25},
    "claude-fable-5":    {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 1.00},
    "claude-mythos-5-1": {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 0.25},
    "claude-mythos-5":   {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 1.00},
    "claude-haiku-5-5":  {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_write_1h": 0.20, "cache_read": 0.01,
                          "long_context_threshold": 100_000, "long_input": 0.50, "long_output": 2.50,
                          "long_cache_write": 0.625, "long_cache_write_1h": 1.00, "long_cache_read": 0.05},
}


def test_offline_fallback_prices_every_current_claude_model_exactly(monkeypatch, tmp_path):
    """First run / offline / CI: no pricing cache on disk, so get_pricing bills straight
    off _FALLBACK_PRICING. Every current Claude model must resolve to its exact published
    rates — not {} (usage_cost_usd then bills the claude-sonnet-4 family default), and
    not a shorter family key (claude-opus-5-5 -> claude-opus-5, claude-fable-5-1 ->
    claude-fable-5's 4x cache-read rate)."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    for model, expected in _CLAUDE_5_PRICES.items():
        assert pricing_data.get_pricing(model) == expected, model
    assert pricing_data._active_pricing == list(pricing_data._FALLBACK_PRICING)
    for key, prices in pricing_data._FALLBACK_PRICING:
        if key.startswith("claude-"):
            assert pricing_data.get_pricing(key), key
            assert {"input", "output", "cache_write", "cache_write_1h", "cache_read"} <= prices.keys(), key


def test_offline_fallback_prices_gemini_at_the_published_rates(monkeypatch, tmp_path):
    """ai.google.dev/gemini-api/docs/pricing, 2026-10-14 (standard tier). Gemini 4 Argon
    has no prompt-length tier; its row was first a copy of 3.1 Pro's ($12 out, $0.20 cache
    read, a 200K tier). These are the intro rates, looked up on a day inside every intro
    window; test_intro_rate_moves_to_list_rate_on_its_date covers the list rates."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    flash = {"input": 0.75, "output": 3.75, "cache_read": 0.075}
    expected = {
        "gemini-4-argon": {"input": 2.00, "output": 10.00, "cache_read": 0.10},
        "gemini-3.6-flash": flash,
        "gemini-3.8-flash": flash,
        "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50, "cache_read": 0.03},
    }
    for model, prices in expected.items():
        assert pricing_data.get_pricing(model, _INTRO_DAY) == pytest.approx(prices), model


def test_offline_fallback_prices_gemini_helium_and_4_series_models(monkeypatch, tmp_path):
    """Offline (no catalog on disk), Gemini Helium, Carbon, Neon, Hydrogen (both numbered
    API keys and un-numbered Antigravity picker keys), and the Antigravity image models
    resolve to exact embedded rows with no prompt-length tier."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    expected_intro = {
        "gemini-helium": {"input": 1.50, "output": 7.50, "cache_read": 0.075},
        "gemini-4-hydrogen": {"input": 1.50, "output": 7.50, "cache_read": 0.075},
        "gemini-hydrogen": {"input": 1.50, "output": 7.50, "cache_read": 0.075},
        "gemini-4-neon": {"input": 3.00, "output": 15.00, "cache_read": 0.15},
        "gemini-neon": {"input": 3.00, "output": 15.00, "cache_read": 0.15},
        "gemini-4-carbon": {"input": 2.00, "output": 10.00, "cache_read": 0.10},
        "gemini-carbon": {"input": 2.00, "output": 10.00, "cache_read": 0.10},
        "gemini-3.1-flash-image": {"input": 0.50, "output": 3.00, "cache_read": 0.05},
        "nano-banana-3": {"input": 1.50, "output": 7.50, "cache_read": 0.15},
    }
    for model, prices in expected_intro.items():
        match = pricing_data.resolve_pricing(model, _INTRO_DAY)
        assert match.same_model is True, model
        assert match.prices == pytest.approx(prices), model
        assert "long_context_threshold" not in match.prices, model


def test_embedded_exact_match_grok_46_not_grok_4():
    """grok-4.6 must not inherit grok-4 via ``"grok-4" in "grok-4.6"``."""
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        fallback = dict(pricing_data._FALLBACK_PRICING)
        prices = pricing_data.get_pricing("grok-4.6")
        assert prices == fallback["grok-4.6"]
        assert prices != fallback["grok-4"]
        assert prices != fallback["grok-4.5"]
        assert prices["input"] == 2.0
        assert prices["output"] == 6.0
        assert prices["cache_read"] == 0.5


def test_grok_46_fallback_when_live_catalog_lacks_the_key():
    """LiteLLM currently ships grok-4.5 / grok-4 but not grok-4.6. The
    supplement must still exact-match 4.6 rather than family-match grok-4."""
    live = [
        ("grok-4.5", {"input": 2.0, "output": 6.0, "cache_read": 0.5}),
        ("grok-4", {"input": 3.0, "output": 15.0, "cache_read": 0.75}),
    ]
    with patch.object(pricing_data, "_load_cache", return_value=live):
        fallback = dict(pricing_data._FALLBACK_PRICING)
        prices = pricing_data.get_pricing("grok-4.6")
        assert prices == fallback["grok-4.6"]
        assert prices != fallback["grok-4"]
        # Live 4.5 stays authoritative for 4.5 queries.
        assert pricing_data.get_pricing("grok-4.5") == live[0][1]


def test_embedded_fallback_when_no_cache_at_all():
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        pricing_data.get_pricing("anything")
        assert pricing_data._active_pricing == list(pricing_data._FALLBACK_PRICING)
        assert len(pricing_data._FALLBACK_PRICING) > 0          # embedded defaults exist


# ---------------------------------------------------------------------------
# Exact-match-first against the EMBEDDED fallback table. With no cache,
# the embedded _FALLBACK_PRICING is active. A short canonical name ("gpt-5") must resolve
# to its own row, not a longer earlier-listed key ("gpt-5.5"). These guard the embedded
# table specifically (the autouse
# _reset_pricing fixture keeps the injected fallback from leaking).
# ---------------------------------------------------------------------------

def test_embedded_exact_match_gpt5_not_gpt55():
    """gpt-5 must resolve to the gpt-5 row (1.25/10.0), NOT gpt-5.5 (5.0/30.0) — the 2x-overbill bug."""
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        prices = pricing_data.get_pricing("gpt-5")
        assert prices["input"] == 1.25
        assert prices["output"] == 10.0


def test_embedded_exact_match_o3_not_o3_mini():
    """o3 must hit the o3 row (2.0/8.0), not the longer o3-mini key (1.1/4.4)."""
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        prices = pricing_data.get_pricing("o3")
        assert prices["input"] == 2.0
        assert prices["output"] == 8.0


def test_embedded_exact_match_gemini_flash_not_lite():
    """gemini-2.5-flash must hit the flash row (0.30/2.50), not flash-lite (0.10/0.40)."""
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        prices = pricing_data.get_pricing("gemini-2.5-flash")
        assert prices["input"] == 0.30
        assert prices["output"] == 2.50


def test_embedded_family_match_gpt5_codex():
    """gpt-5-codex has no exact row, so it must fall to the longest 'pattern in name'
    family key (gpt-5 → 1.25/10.0), not a shorter unrelated key."""
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        prices = pricing_data.get_pricing("gpt-5-codex")
        assert prices["input"] == 1.25
        assert prices["output"] == 10.0


def test_empty_and_none_model_return_empty_dict():
    """Empty string and None must short-circuit to {} (no spurious substring match)."""
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        assert pricing_data.get_pricing("") == {}
        assert pricing_data.get_pricing(None) == {}


# ---------------------------------------------------------------------------
# 1-hour cache-write rate. Anthropic prices 1h cache writes (2x input) higher than
# the default 5-minute write (1.25x input); LiteLLM exposes the 1h rate in a
# separate field. The converter must ingest it (per-MTok) so usage_cost_usd can
# bill the 1h portion of cache_creation correctly.
# ---------------------------------------------------------------------------

def test_litellm_converts_1h_cache_write_rate():
    raw = {
        "claude-opus-4-8": {
            "litellm_provider": "anthropic", "mode": "chat",
            "input_cost_per_token": 5e-06, "output_cost_per_token": 2.5e-05,
            "cache_read_input_token_cost": 5e-07,
            "cache_creation_input_token_cost": 6.25e-06,
            "cache_creation_input_token_cost_above_1hr": 1e-05,
        }
    }
    out = dict(pricing_data._litellm_to_tallybar(raw))
    prices = out["claude-opus-4-8"]
    assert prices["input"] == 5.0
    assert prices["cache_write"] == 6.25           # 5-minute write (1.25x)
    assert prices["cache_write_1h"] == 10.0        # 1-hour write (2x), per-MTok


def test_litellm_no_1h_field_leaves_cache_write_1h_unset():
    raw = {
        "gpt-5": {
            "litellm_provider": "openai", "mode": "chat",
            "input_cost_per_token": 2.5e-06, "output_cost_per_token": 1.5e-05,
            "cache_read_input_token_cost": 2.5e-07,
        }
    }
    out = dict(pricing_data._litellm_to_tallybar(raw))
    assert "cache_write_1h" not in out["gpt-5"]     # OpenAI has no 1h-write tier


def test_litellm_synthesizes_5m_cache_write_when_absent():
    """A catalog entry with only input/output gets cache_write=1.25x AND cache_write_1h=2x
    synthesized so usage_cost_usd can bill both write tiers even when LiteLLM omits them."""
    raw = {
        "claude-new-model": {
            "litellm_provider": "anthropic", "mode": "chat",
            "input_cost_per_token": 4e-06, "output_cost_per_token": 1.6e-05,
        }
    }
    out = dict(pricing_data._litellm_to_tallybar(raw))
    prices = out["claude-new-model"]
    assert prices["input"] == pytest.approx(4.0)
    assert prices["cache_write"] == pytest.approx(5.0)       # 1.25x input
    assert prices["cache_write_1h"] == pytest.approx(8.0)    # 2x input


def test_litellm_reads_the_combined_1h_write_tier_field():
    """The combined cache_creation_input_token_cost_above_1hr_above_<N>k_tokens field is the
    long 1h write rate. It is read as given — not scaled from the base 1h rate by the input
    ratio, which would give 1.0 here — so a catalog that prices it differently wins."""
    raw = {"claude-haiku-5-5": {
        "litellm_provider": "anthropic", "mode": "chat",
        "input_cost_per_token": 1e-07, "output_cost_per_token": 5e-07,
        "cache_read_input_token_cost": 1e-08,
        "cache_creation_input_token_cost": 1.25e-07,
        "cache_creation_input_token_cost_above_1hr": 2e-07,
        "input_cost_per_token_above_100k_tokens": 5e-07,
        "output_cost_per_token_above_100k_tokens": 2.5e-06,
        "cache_creation_input_token_cost_above_1hr_above_100k_tokens": 1.5e-06,
    }}
    prices = dict(pricing_data._litellm_to_tallybar(raw))["claude-haiku-5-5"]
    assert prices["long_cache_write_1h"] == pytest.approx(1.50)


def test_litellm_converts_anthropic_long_context_tier():
    """Claude Haiku 5.5 bills 5x once a prompt passes 100K tokens. LiteLLM carries that
    tier as *_above_100k_tokens fields; the converter keeps it (and ignores the _batches
    variants) so usage_cost_usd can bill a long prompt at the tier rates."""
    raw = {
        "claude-haiku-5-5": {
            "litellm_provider": "anthropic", "mode": "chat",
            "input_cost_per_token": 1e-07, "output_cost_per_token": 5e-07,
            "cache_read_input_token_cost": 1e-08,
            "cache_creation_input_token_cost": 1.25e-07,
            "cache_creation_input_token_cost_above_1hr": 2e-07,
            "input_cost_per_token_above_100k_tokens": 5e-07,
            "output_cost_per_token_above_100k_tokens": 2.5e-06,
            "cache_creation_input_token_cost_above_100k_tokens": 6.25e-07,
            "cache_creation_input_token_cost_above_1hr_above_100k_tokens": 1e-06,
            "cache_read_input_token_cost_above_100k_tokens": 5e-08,
            "input_cost_per_token_above_100k_tokens_batches": 2.5e-07,
        }
    }
    prices = dict(pricing_data._litellm_to_tallybar(raw))["claude-haiku-5-5"]
    assert prices["input"] == pytest.approx(0.10)
    assert prices["long_context_threshold"] == 100_000
    assert prices["long_input"] == pytest.approx(0.50)
    assert prices["long_output"] == pytest.approx(2.50)
    assert prices["long_cache_write"] == pytest.approx(0.625)
    assert prices["long_cache_write_1h"] == pytest.approx(1.00)
    assert prices["long_cache_read"] == pytest.approx(0.05)


def test_litellm_long_context_tier_scales_missing_cache_rates():
    raw = {
        "claude-new-long": {
            "litellm_provider": "anthropic", "mode": "chat",
            "input_cost_per_token": 1e-06, "output_cost_per_token": 5e-06,
            "cache_read_input_token_cost": 1e-07,
            "input_cost_per_token_above_200k_tokens": 2e-06,
            "output_cost_per_token_above_200k_tokens": 7.5e-06,
        },
        "gemini/gemini-2.5-pro": {
            "litellm_provider": "gemini", "mode": "chat",
            "input_cost_per_token": 1.25e-06, "output_cost_per_token": 1e-05,
            "input_cost_per_token_above_200k_tokens": 2.5e-06,
            "output_cost_per_token_above_200k_tokens": 1.5e-05,
        },
    }
    out = dict(pricing_data._litellm_to_tallybar(raw))
    claude = out["claude-new-long"]
    assert claude["long_context_threshold"] == 200_000
    assert claude["long_input"] == pytest.approx(2.0)
    assert claude["long_output"] == pytest.approx(7.5)
    # No cache fields above the threshold: each base cache rate scales with input (2x),
    # including the synthesized 1.25x / 2x write rates.
    assert claude["long_cache_read"] == pytest.approx(0.2)
    assert claude["long_cache_write"] == pytest.approx(2.5)
    assert claude["long_cache_write_1h"] == pytest.approx(4.0)
    # Every provider's tier is read; this Gemini entry has no cache rate to scale.
    assert out["gemini-2.5-pro"]["long_context_threshold"] == 200_000
    assert out["gemini-2.5-pro"]["long_input"] == pytest.approx(2.5)
    assert out["gemini-2.5-pro"]["long_output"] == pytest.approx(15.0)


def test_embedded_fallback_anthropic_has_1h_write_at_2x_input():
    """Every embedded Anthropic entry must carry cache_write_1h == 2x input, so the
    1h premium still applies when fully offline."""
    for pattern, prices in pricing_data._FALLBACK_PRICING:
        if not pattern.startswith("claude"):
            continue
        assert "cache_write_1h" in prices, pattern
        assert prices["cache_write_1h"] == pytest.approx(2.0 * prices["input"]), pattern


# ---------------------------------------------------------------------------
# Provider-prefixed raw LiteLLM model_ids (gemini/*, xai/*) must resolve against their
# OWN live-fetched price, not the embedded _FALLBACK_PRICING row for the same bare name.
# ---------------------------------------------------------------------------

def test_litellm_prefixed_model_id_resolves_to_live_price_not_fallback():
    raw = {
        "gemini/gemini-3.5-flash": {  # deliberately != the embedded fallback row
            "litellm_provider": "gemini", "mode": "chat",
            "input_cost_per_token": 1.25e-06, "output_cost_per_token": 8.0e-06,
            "cache_read_input_token_cost": 1.25e-07,
        },
        "xai/grok-4": {
            "litellm_provider": "xai", "mode": "chat",
            "input_cost_per_token": 4.0e-06, "output_cost_per_token": 20.0e-06,
        },
    }
    converted = pricing_data._litellm_to_tallybar(raw)
    active = pricing_data._with_fallback_supplement(converted)
    with patch.object(pricing_data, "_load_cache", return_value=active):
        # Bare (un-prefixed) query form -> live rate, not the embedded fallback.
        gemini_prices = pricing_data.get_pricing("gemini-3.5-flash")
        assert gemini_prices["input"] == pytest.approx(1.25)
        assert gemini_prices["output"] == pytest.approx(8.0)
        assert gemini_prices["cache_read"] == pytest.approx(0.125)
        fallback = dict(pricing_data._FALLBACK_PRICING)
        assert gemini_prices != fallback["gemini-3.5-flash"]

        # Prefixed raw-id query form resolves to the SAME live rate.
        assert pricing_data.get_pricing("gemini/gemini-3.5-flash") == gemini_prices

        grok_prices = pricing_data.get_pricing("grok-4")
        assert grok_prices["input"] == pytest.approx(4.0)
        assert grok_prices["output"] == pytest.approx(20.0)
        assert grok_prices != fallback["grok-4"]
        assert pricing_data.get_pricing("xai/grok-4") == grok_prices


def test_get_pricing_memoizes_resolution_until_invalidated():
    # get_pricing runs once per usage record, so resolution is memoized per model name.
    fake = [("memo-model", {"input": 1.0})]
    with patch.object(pricing_data, "_load_cache", return_value=fake):
        assert pricing_data.get_pricing("memo-model-variant") == {"input": 1.0}
    # Poke the catalog away: a memoized name must keep resolving without a rescan...
    pricing_data._active_pricing = []
    assert pricing_data.get_pricing("memo-model-variant") == {"input": 1.0}
    # ...and invalidate_cache must clear the memo along with the catalog (a stale memo
    # would otherwise survive a pricing refresh).
    pricing_data.invalidate_cache()
    with patch.object(pricing_data, "_load_cache", return_value=[]), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        assert pricing_data.get_pricing("memo-model-variant") == {}


# --- real _load_cache TTL boundary + refresh_pricing fetch chain -----------
# The existing tests patch _load_cache/_load_cache_stale. These drive the REAL disk
# functions and the fetch→convert→cache path so a TTL or fetch-failure regression is caught.

import json as _json  # noqa: E402
import time as _time  # noqa: E402
import pytest  # noqa: E402


def _write_cache(path, fetched_at, pricing, version=pricing_data.PRICING_CACHE_VERSION):
    payload = {"fetchedAt": fetched_at, "pricing": pricing}
    if version is not None:  # None: a cache saved before the format was versioned
        payload["version"] = version
    path.write_text(_json.dumps(payload), encoding="utf-8")


def test_load_cache_ttl_boundary(tmp_path, monkeypatch):
    cache = tmp_path / "pricing_cache.json"
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", cache)
    # Fresh (just written): _load_cache returns the entries.
    _write_cache(cache, _time.time(), [["fresh-model", {"input": 1.0}]])
    assert pricing_data._load_cache() == [("fresh-model", {"input": 1.0})]
    # Older than the 24h TTL: _load_cache returns None, but _load_cache_stale still serves it.
    _write_cache(cache, _time.time() - pricing_data.PRICING_CACHE_TTL - 10, [["old-model", {"input": 2.0}]])
    assert pricing_data._load_cache() is None
    assert pricing_data._load_cache_stale() == [("old-model", {"input": 2.0})]


@pytest.mark.asyncio
async def test_refresh_pricing_fetch_failure_returns_false(monkeypatch):
    # A network blip (fetch -> None) must return False WITHOUT raising or clobbering
    # whatever pricing is already active.
    pricing_data._active_pricing = [("keep-me", {"input": 9.0})]
    monkeypatch.setattr(pricing_data, "_fetch_litellm_pricing", lambda timeout=10.0: None)
    ok = await pricing_data.refresh_pricing(timeout=0.5)
    assert ok is False
    assert pricing_data._active_pricing == [("keep-me", {"input": 9.0})]


@pytest.mark.asyncio
async def test_refresh_pricing_success_updates_and_clears_memo(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "pricing_cache.json")
    # Poison the resolution memo to prove refresh clears it.
    pricing_data._resolve_memo["claude-neo"] = {"input": 0.0}
    raw = {"claude-neo": {"litellm_provider": "anthropic", "mode": "chat",
                          "input_cost_per_token": 3e-6, "output_cost_per_token": 15e-6}}
    monkeypatch.setattr(pricing_data, "_fetch_litellm_pricing", lambda timeout=10.0: raw)
    ok = await pricing_data.refresh_pricing(timeout=0.5)
    assert ok is True
    assert pricing_data.get_pricing("claude-neo")["input"] == 3.0   # $/MTok, memo rebuilt
    assert (tmp_path / "pricing_cache.json").is_file()              # disk cache written


def test_memo_write_dropped_when_catalog_refreshed_mid_scan():
    """get_pricing scans the catalog outside the lock. If refresh_pricing swaps the catalog
    in mid-scan (another OS thread), the answer computed against the OLD catalog may be
    returned for that one call but must NOT be memoized — else it outlives the refresh
    and every later lookup serves the stale price."""
    old_prices = {"input": 1.0, "output": 1.0}
    new_prices = {"input": 9.0, "output": 9.0}

    class RefreshingCatalog(list):
        def __iter__(self):
            # Simulate the concurrent refresh landing while this scan is in progress.
            with pricing_data._pricing_lock:
                pricing_data._active_pricing = [("race-model", new_prices)]
                pricing_data._resolve_memo.clear()
                pricing_data._catalog_generation += 1
            return super().__iter__()

    pricing_data._active_pricing = RefreshingCatalog([("race-model", old_prices)])
    pricing_data._resolve_memo.clear()
    assert pricing_data.get_pricing("race-model") == old_prices   # this call's snapshot
    assert "race-model" not in pricing_data._resolve_memo          # ...but not memoized
    assert pricing_data.get_pricing("race-model") == new_prices   # next call sees the refresh


def test_memo_written_when_catalog_unchanged():
    pricing_data._active_pricing = [("steady-model", {"input": 2.0, "output": 3.0})]
    pricing_data._resolve_memo.clear()
    assert pricing_data.get_pricing("steady-model")["input"] == 2.0
    assert "steady-model" in pricing_data._resolve_memo


# Google's published per-MTok rates (ai.google.dev/gemini-api/docs/pricing, 2026-10-01;
# 3.6-3.8 Flash at the introductory rate that runs through 2026-12-31).
_GEMINI_FLASH_PRICES = {
    "gemini-3.8-flash":      {"input": 0.75, "output": 3.75, "cache_read": 0.075},
    "gemini-3.7-flash":      {"input": 0.75, "output": 3.75, "cache_read": 0.075},
    "gemini-3.6-flash":      {"input": 0.75, "output": 3.75, "cache_read": 0.075},
    "gemini-3.5-flash":      {"input": 1.50, "output": 9.00, "cache_read": 0.15},
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50, "cache_read": 0.03},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50, "cache_read": 0.025},
}


def test_offline_fallback_prices_current_gemini_flash_models_exactly(monkeypatch, tmp_path):
    """Antigravity usage is mostly Gemini Flash. Offline, 3.6-3.8 Flash resolved to {} (so
    the Antigravity summary billed them at the Pro default), and the 3.5 Flash row held
    3.5 Flash-Lite's rate."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    for model, expected in _GEMINI_FLASH_PRICES.items():
        assert pricing_data.get_pricing(model, _INTRO_DAY) == expected, model


# --- Prompt-length tiers for every provider, and the versioned disk cache --------------

def test_litellm_converts_prompt_tiers_for_every_provider():
    """Every provider TallyBar prices has models billed by prompt length. The converter
    keeps each tier, skips the _batches/_flex/_priority/_ultrafast service-tier variants,
    drops all-zero tiers, and stores the largest prompt still on the base rates: N*1000
    for OpenAI / Google ("over N K"), N*1000 - 1 for xAI ("at or above 200K")."""
    raw = {
        "gpt-5.5": {
            "litellm_provider": "openai", "mode": "chat",
            "input_cost_per_token": 5e-06, "output_cost_per_token": 3e-05,
            "cache_read_input_token_cost": 5e-07,
            "input_cost_per_token_above_272k_tokens": 1e-05,
            "output_cost_per_token_above_272k_tokens": 4.5e-05,
            "cache_read_input_token_cost_above_272k_tokens": 1e-06,
            "input_cost_per_token_above_272k_tokens_priority": 2e-05,
            "output_cost_per_token_above_272k_tokens_flex": 2e-05,
            "cache_read_input_token_cost_above_272k_tokens_batches": 5e-07,
            "input_cost_per_token_above_272k_tokens_ultrafast": 9e-05,
        },
        "gemini/gemini-2.5-pro": {
            "litellm_provider": "gemini", "mode": "chat",
            "input_cost_per_token": 1.25e-06, "output_cost_per_token": 1e-05,
            "cache_read_input_token_cost": 1.25e-07,
            "input_cost_per_token_above_200k_tokens": 2.5e-06,
            "output_cost_per_token_above_200k_tokens": 1.5e-05,
            "cache_read_input_token_cost_above_200k_tokens": 2.5e-07,
            "input_cost_per_token_above_200k_tokens_priority": 4.5e-06,
        },
        "xai/grok-4.6": {
            "litellm_provider": "xai", "mode": "chat",
            "input_cost_per_token": 2e-06, "output_cost_per_token": 6e-06,
            "cache_read_input_token_cost": 5e-07,
            "input_cost_per_token_above_200k_tokens": 4e-06,
            "output_cost_per_token_above_200k_tokens": 1.2e-05,
            "cache_read_input_token_cost_above_200k_tokens": 1e-06,
            "input_cost_per_token_above_200k_tokens_batches": 2e-06,
        },
        "gemini/gemini-exp-1206": {
            "litellm_provider": "gemini", "mode": "chat",
            "input_cost_per_token": 0, "output_cost_per_token": 0,
            "input_cost_per_token_above_128k_tokens": 0,
            "output_cost_per_token_above_128k_tokens": 0,
        },
    }
    out = dict(pricing_data._litellm_to_tallybar(raw))
    assert out["gpt-5.5"] == pytest.approx({
        "input": 5.0, "output": 30.0, "cache_read": 0.5, "long_context_threshold": 272_000,
        "long_input": 10.0, "long_output": 45.0, "long_cache_read": 1.0})
    assert out["gemini-2.5-pro"] == pytest.approx({
        "input": 1.25, "output": 10.0, "cache_read": 0.125, "long_context_threshold": 200_000,
        "long_input": 2.5, "long_output": 15.0, "long_cache_read": 0.25})
    assert out["grok-4.6"] == pytest.approx({
        "input": 2.0, "output": 6.0, "cache_read": 0.5, "long_context_threshold": 199_999,
        "long_input": 4.0, "long_output": 12.0, "long_cache_read": 1.0})
    assert not any(key.startswith("long_") for key in out["gemini-exp-1206"])


# Long-prompt tiers the embedded table carries beyond Claude's (LiteLLM catalog,
# 2026-10-07). xAI's "at or above 200K" is stored as 199_999 (see _long_context_tier).
_TIERED_FALLBACK = {
    "gpt-5.5":        (272_000, {"long_input": 10.00, "long_output": 45.00, "long_cache_read": 1.00}),
    "gpt-5.4":        (272_000, {"long_input":  5.00, "long_output": 22.50, "long_cache_read": 0.50}),
    "gemini-3.1-pro": (200_000, {"long_input":  4.00, "long_output": 18.00, "long_cache_read": 0.40}),
    "gemini-2.5-pro": (200_000, {"long_input":  2.50, "long_output": 15.00, "long_cache_read": 0.25}),
    "grok-4.6":       (199_999, {"long_input":  4.00, "long_output": 12.00, "long_cache_read": 1.00}),
    "grok-build-0.1": (199_999, {"long_input":  2.00, "long_output":  4.00, "long_cache_read": 0.40}),
    "grok-build":     (199_999, {"long_input":  2.00, "long_output":  4.00, "long_cache_read": 0.40}),
    "grok-composer":  (199_999, {"long_input":  2.00, "long_output":  4.00, "long_cache_read": 0.40}),
    "grok-composer-2.5-fast": (199_999, {"long_input": 2.00, "long_output": 4.00, "long_cache_read": 0.40}),
    "grok-code-fast": (199_999, {"long_input":  2.00, "long_output":  4.00, "long_cache_read": 0.40}),
    "grok-code-fast-1": (199_999, {"long_input": 2.00, "long_output": 4.00, "long_cache_read": 0.40}),
    "grok-4.5":       (199_999, {"input": 2.00, "output": 6.00, "cache_read": 0.30,
                                 "long_input": 4.00, "long_output": 12.00, "long_cache_read": 0.60}),
    "grok-4.3":       (199_999, {"input": 1.25, "output": 2.50, "cache_read": 0.20,
                                 "long_input": 2.50, "long_output": 5.00, "long_cache_read": 0.40}),
    "grok-4.20":      (199_999, {"input": 1.25, "output": 2.50, "cache_read": 0.20,
                                 "long_input": 2.50, "long_output": 5.00, "long_cache_read": 0.40}),
}


def test_offline_fallback_carries_every_provider_prompt_tier(monkeypatch, tmp_path):
    """First run / offline: the embedded rows of tiered OpenAI, Gemini and xAI models carry
    the catalog's tier, and every tiered row has a long rate for each base rate it lists."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    for model, (threshold, rates) in _TIERED_FALLBACK.items():
        prices = pricing_data.get_pricing(model)
        assert prices["long_context_threshold"] == threshold, model
        for key, rate in rates.items():
            assert prices[key] == pytest.approx(rate), (model, key)
    for key, prices in pricing_data._FALLBACK_PRICING:
        if "long_context_threshold" in prices:
            for base in ("input", "output", "cache_read", "cache_write", "cache_write_1h"):
                assert (base in prices) == ("long_" + base in prices), (key, base)


def test_pricing_cache_round_trips_prompt_tiers(tmp_path, monkeypatch):
    """A cache saved by this converter carries its version and reloads with the tiers
    intact, fresh and stale alike, and get_pricing serves the tier from it."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "pricing_cache.json")
    raw = {"claude-tier-roundtrip-test": {
        "litellm_provider": "anthropic", "mode": "chat",
        "input_cost_per_token": 1e-07, "output_cost_per_token": 5e-07,
        "cache_read_input_token_cost": 1e-08,
        "input_cost_per_token_above_100k_tokens": 5e-07,
        "output_cost_per_token_above_100k_tokens": 2.5e-06,
        "cache_read_input_token_cost_above_100k_tokens": 5e-08}}
    converted = pricing_data._litellm_to_tallybar(raw)
    pricing_data._save_cache(converted)
    saved = _json.loads((tmp_path / "pricing_cache.json").read_text(encoding="utf-8"))
    assert saved["version"] == pricing_data.PRICING_CACHE_VERSION
    assert pricing_data._load_cache() == converted
    assert pricing_data._load_cache_stale() == converted
    assert pricing_data.cache_is_current()
    prices = pricing_data.get_pricing("claude-tier-roundtrip-test")
    assert prices["long_context_threshold"] == 100_000
    assert prices["long_input"] == pytest.approx(0.50)
    assert prices["long_cache_read"] == pytest.approx(0.05)


def test_pre_tier_price_cache_is_never_served(tmp_path, monkeypatch):
    """A cache saved before prompt tiers existed (no "version") holds entries with no
    tiers. Neither loader serves it — not even as the stale fallback — so get_pricing
    bills from the embedded table (which has the tier) and cache_is_current() is False,
    which makes build_snapshot refetch."""
    cache = tmp_path / "pricing_cache.json"
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", cache)
    _write_cache(cache, _time.time(), [["claude-haiku-5-5", {"input": 0.1, "output": 0.5}]], version=None)
    assert pricing_data._load_cache() is None
    assert pricing_data._load_cache_stale() is None
    assert not pricing_data.cache_is_current()
    assert pricing_data.get_pricing("claude-haiku-5-5") == dict(pricing_data._FALLBACK_PRICING)["claude-haiku-5-5"]
    # Expired or missing caches are not current either.
    _write_cache(cache, _time.time() - pricing_data.PRICING_CACHE_TTL - 10, [["m", {"input": 1.0}]])
    assert not pricing_data.cache_is_current()
    cache.unlink()
    assert not pricing_data.cache_is_current()


# --- Price-cache version discipline ---------------------------------------------------
# pricing_cache.json is keyed by PRICING_CACHE_VERSION; a change to what
# _litellm_to_tallybar emits without a bump serves old-shaped prices from disk.

_CATALOG_FIXTURE = {
    "claude-opus-4-8": {
        "litellm_provider": "anthropic", "mode": "chat",
        "input_cost_per_token": 5e-06, "output_cost_per_token": 2.5e-05,
        "cache_read_input_token_cost": 5e-07, "cache_creation_input_token_cost": 6.25e-06,
        "cache_creation_input_token_cost_above_1hr": 1e-05},
    "claude-haiku-5-5": {
        "litellm_provider": "anthropic", "mode": "chat",
        "input_cost_per_token": 1e-06, "output_cost_per_token": 5e-06,
        "input_cost_per_token_above_100k_tokens": 5e-06,
        "output_cost_per_token_above_100k_tokens": 2.5e-05},
    "claude-new-model": {
        "litellm_provider": "anthropic", "mode": "chat",
        "input_cost_per_token": 4e-06, "output_cost_per_token": 1.6e-05},
    "gpt-5": {
        "litellm_provider": "openai", "mode": "chat",
        "input_cost_per_token": 2.5e-06, "output_cost_per_token": 1.5e-05,
        "cache_read_input_token_cost": 2.5e-07,
        "input_cost_per_token_above_272k_tokens": 5e-06,
        "output_cost_per_token_above_272k_tokens": 2.25e-05},
    "gemini-2.5-pro": {
        "litellm_provider": "gemini", "mode": "chat",
        "input_cost_per_token": 1.25e-06, "output_cost_per_token": 1e-05,
        "cache_read_input_token_cost": 1.25e-07,
        "input_cost_per_token_above_200k_tokens": 2.5e-06,
        "output_cost_per_token_above_200k_tokens": 1.5e-05},
    "xai/grok-4": {
        "litellm_provider": "xai", "mode": "chat",
        "input_cost_per_token": 3e-06, "output_cost_per_token": 1.5e-05,
        "input_cost_per_token_above_200k_tokens": 6e-06,
        "output_cost_per_token_above_200k_tokens": 3e-05},
}

_CATALOG_PIN = (4, "a6119f95c10e49bc")


def test_pricing_cache_version_tracks_converter_output():
    import hashlib
    import json
    out = json.dumps(pricing_data._litellm_to_tallybar(_CATALOG_FIXTURE), sort_keys=True)
    got = (pricing_data.PRICING_CACHE_VERSION, hashlib.sha256(out.encode()).hexdigest()[:16])
    assert got == _CATALOG_PIN, (
        f"_litellm_to_tallybar output (or PRICING_CACHE_VERSION) changed: now {got}, pinned "
        f"{_CATALOG_PIN}. If the output changed, bump PRICING_CACHE_VERSION in pricing_data.py, "
        f"then repin _CATALOG_PIN.")


def test_openrouter_and_routed_upstream_models_do_not_shadow_direct_providers():
    raw = {
        "claude-sonnet-4": {
            "litellm_provider": "anthropic",
            "mode": "chat",
            "input_cost_per_token": 3e-06,
            "output_cost_per_token": 1.5e-05,
        },
        "gpt-5": {
            "litellm_provider": "openai",
            "mode": "chat",
            "input_cost_per_token": 2.5e-06,
            "output_cost_per_token": 1.5e-05,
        },
        "gemini/gemini-2.5-pro": {
            "litellm_provider": "gemini",
            "mode": "chat",
            "input_cost_per_token": 1.25e-06,
            "output_cost_per_token": 1e-05,
        },
        "xai/grok-4": {
            "litellm_provider": "xai",
            "mode": "chat",
            "input_cost_per_token": 3e-06,
            "output_cost_per_token": 1.5e-05,
        },
        "openrouter/anthropic/claude-sonnet-4": {
            "litellm_provider": "openrouter",
            "mode": "chat",
            "input_cost_per_token": 3.3e-06,
            "output_cost_per_token": 1.65e-05,
        },
        "openrouter/deepseek/deepseek-r1": {
            "litellm_provider": "openrouter",
            "mode": "chat",
            "input_cost_per_token": 5.5e-07,
            "output_cost_per_token": 2.19e-06,
        },
        "deepseek/deepseek-r1": {
            "litellm_provider": "deepseek",
            "mode": "chat",
            "input_cost_per_token": 5e-07,
            "output_cost_per_token": 2e-06,
        },
        "mistral/mistral-large-latest": {
            "litellm_provider": "mistral",
            "mode": "chat",
            "input_cost_per_token": 2e-06,
            "output_cost_per_token": 6e-06,
        },
        "dashscope/qwen-max": {
            "litellm_provider": "dashscope",
            "mode": "chat",
            "input_cost_per_token": 1.6e-06,
            "output_cost_per_token": 6.4e-06,
        },
    }
    converted = pricing_data._litellm_to_tallybar(raw)
    keys = [k for k, _ in converted]
    assert "openrouter/anthropic/claude-sonnet-4" in keys
    assert "anthropic/claude-sonnet-4" not in keys
    assert "openrouter/deepseek/deepseek-r1" in keys
    assert "deepseek-r1" in keys
    assert "mistral-large-latest" in keys
    assert "qwen-max" in keys

    with patch.object(pricing_data, "_load_cache", return_value=converted), \
            patch.object(pricing_data, "_load_cache_stale", return_value=None):
        pricing_data.invalidate_cache()
        assert pricing_data.get_pricing("claude-sonnet-4")["input"] == pytest.approx(3.0)
        assert pricing_data.get_pricing("gpt-5")["input"] == pytest.approx(2.5)
        assert pricing_data.get_pricing("gemini-2.5-pro")["input"] == pytest.approx(1.25)
        assert pricing_data.get_pricing("grok-4")["input"] == pytest.approx(3.0)
        assert pricing_data.get_pricing("openrouter/anthropic/claude-sonnet-4")["input"] == pytest.approx(3.3)
        assert pricing_data.get_pricing("openrouter/deepseek/deepseek-r1")["input"] == pytest.approx(0.55)
        assert pricing_data.get_pricing("deepseek-r1")["input"] == pytest.approx(0.50)
        assert pricing_data.get_pricing("mistral-large-latest")["input"] == pytest.approx(2.0)
        assert pricing_data.get_pricing("qwen-max")["input"] == pytest.approx(1.6)
        # Non-openrouter queries must match direct provider pricing, never openrouter/* rows.
        assert pricing_data.get_pricing("claude-sonnet-4-20250514")["input"] == pytest.approx(3.0)
        assert pricing_data.get_pricing("anthropic/claude-sonnet-4")["input"] == pytest.approx(3.0)


@pytest.mark.parametrize("model, inp, out, cached", [
    ("gpt-6.1-sol", 2.0, 10.0, 0.10), ("gpt-6.1-terra", 1.0, 5.0, 0.05),
    ("gpt-6-sol", 2.0, 10.0, 0.20), ("gpt-6-luna", 0.10, 0.50, 0.01),
    ("gpt-6-astra", 10.0, 50.0, 1.0), ("gpt-5.6-sol", 4.0, 20.0, 0.40),
    ("gpt-5.6-terra", 2.0, 12.0, 0.20), ("gpt-5.6-luna", 0.20, 1.20, 0.02),
    ("grok-4.7", 2.0, 6.0, 0.50),
])
def test_offline_fallback_prices_current_gpt_and_grok_models(model, inp, out, cached):
    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        prices = pricing_data.get_pricing(model)
    assert (prices["input"], prices["output"], prices["cache_read"]) == (inp, out, cached)
    assert "long_context_threshold" in prices


def test_intro_rate_moves_to_list_rate_on_its_date():
    fb = dict(pricing_data._FALLBACK_PRICING)
    argon = fb["gemini-4-argon"]
    flash = fb["gemini-3.8-flash"]
    assert pricing_data._list_rates_for("gemini-4-argon", argon, "2026-11-30")["input"] == 2.00
    assert pricing_data._list_rates_for("gemini-4-argon", argon, "2026-12-01") == {
        "input": 4.00, "output": 20.00, "cache_read": 0.20,
    }
    for key in ("gemini-4-carbon", "gemini-carbon"):
        carbon = fb[key]
        assert pricing_data._list_rates_for(key, carbon, "2026-11-30")["input"] == 2.00
        assert pricing_data._list_rates_for(key, carbon, "2026-12-01") == {
            "input": 4.00, "output": 20.00, "cache_read": 0.20,
        }
    assert pricing_data._list_rates_for("gemini-3.8-flash", flash, "2026-12-01")["input"] == 0.75  # its list rate starts 2027-01-01
    assert pricing_data._list_rates_for("gemini-3.8-flash", flash, "2027-01-01")["input"] == 1.50
    # A fetched catalog that already moved to a different rate is left alone.
    moved = {"input": 3.00, "output": 15.00, "cache_read": 0.30}
    assert pricing_data._list_rates_for("gemini-4-argon", moved, "2027-02-01") == moved


def test_usage_day_validates_iso_dates_and_falls_back_to_today(monkeypatch):
    monkeypatch.setattr(pricing_data, "_today", lambda: "2026-12-09")
    assert pricing_data._usage_day("2026-11-30") == "2026-11-30"
    assert pricing_data._usage_day("2026-12-01T14:30:00Z") == "2026-12-01"
    assert pricing_data._usage_day("2027-01-05 extra") == "2027-01-05"
    for invalid in (
        None,
        "",
        "2026-1-01",
        "2026/12/01",
        "abcd-12-01",
        "2026-ab-01",
        "2026-12-xy",
        "20261201--",
        "\u0662\u0660\u0662\u0666-12-01",
        12345,
    ):
        assert pricing_data._usage_day(invalid) == "2026-12-09", f"expected fallback for {invalid!r}"


def test_fetch_litellm_pricing_refuses_plaintext_redirect_downgrade(monkeypatch, tmp_path):
    """A 302 from HTTPS to plaintext HTTP must fail closed with ValueError and never hit the HTTP target."""
    import http.server
    import shutil
    import ssl
    import subprocess
    import threading

    if shutil.which("openssl") is None:
        pytest.skip("openssl CLI not available")

    cert = tmp_path / "loopback.crt"
    key = tmp_path / "loopback.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    http_hits: list[str] = []

    class _PlaintextTarget(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            http_hits.append(self.path)
            body = b'{"gpt-5": {"litellm_provider": "openai", "mode": "chat", "input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    http_server = http.server.HTTPServer(("127.0.0.1", 0), _PlaintextTarget)
    http_port = http_server.server_port

    class _HttpsRedirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{http_port}/pricing.json")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    https_server = http.server.HTTPServer(("127.0.0.1", 0), _HttpsRedirector)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    https_server.socket = server_ctx.wrap_socket(https_server.socket, server_side=True)
    https_port = https_server.server_port

    threads = [
        threading.Thread(target=s.serve_forever, daemon=True)
        for s in (http_server, https_server)
    ]
    for t in threads:
        t.start()

    real_create_default_context = ssl.create_default_context
    monkeypatch.setattr(
        pricing_data.ssl,
        "create_default_context",
        lambda *a, **k: real_create_default_context(cafile=str(cert)),
    )
    monkeypatch.setattr(
        pricing_data,
        "LITELLM_PRICING_URL",
        f"https://127.0.0.1:{https_port}/model_prices_and_context_window.json",
    )

    try:
        result = pricing_data._fetch_litellm_pricing(timeout=5.0)
    finally:
        for s in (https_server, http_server):
            s.shutdown()
            s.server_close()

    assert result is None
    assert http_hits == []
    assert pricing_data.last_fetch_error is not None
    assert "ValueError" in pricing_data.last_fetch_error
    assert "refusing non-https" in pricing_data.last_fetch_error


def test_fetch_litellm_pricing_rejects_non_https_url_and_missing_ssl(monkeypatch):
    import urllib.request

    def _must_not_open(*a, **k):
        raise AssertionError("build_opener must not be called for non-https URL")

    monkeypatch.setattr(urllib.request, "build_opener", _must_not_open)
    monkeypatch.setattr(pricing_data, "LITELLM_PRICING_URL", "http://example.com/pricing.json")
    assert pricing_data._fetch_litellm_pricing(timeout=1.0) is None
    assert "ValueError" in (pricing_data.last_fetch_error or "")
    assert "refusing non-https" in (pricing_data.last_fetch_error or "")

    monkeypatch.setattr(pricing_data, "SSL_AVAILABLE", False)
    assert pricing_data._fetch_litellm_pricing(timeout=1.0) is None
    assert pricing_data.last_fetch_error == "TLS unavailable"


def test_custom_pricing_precedence_over_cache_and_fallback(tmp_path, monkeypatch):
    import json

    custom_path = tmp_path / "custom_pricing.json"
    custom_path.write_text(json.dumps({
        "claude-sonnet-4": {"input": 1.25, "output": 6.0, "cache_read": 0.1},
        "my-local-llama": {"input": 0.0, "output": 0.0},
    }), encoding="utf-8")
    monkeypatch.setattr(pricing_data, "CUSTOM_PRICING_PATH", custom_path)

    live = [("claude-sonnet-4", {"input": 3.0, "output": 15.0}), ("gpt-5", {"input": 1.25, "output": 10.0})]
    with patch.object(pricing_data, "_load_cache", return_value=live):
        assert pricing_data.get_pricing("claude-sonnet-4") == {"input": 1.25, "output": 6.0, "cache_read": 0.1}
        assert pricing_data.get_pricing("my-local-llama") == {"input": 0.0, "output": 0.0}
        # Non-overridden models keep cached/fallback rates
        assert pricing_data.get_pricing("gpt-5") == {"input": 1.25, "output": 10.0}


def test_custom_pricing_skips_list_rate_from_override(tmp_path, monkeypatch):
    import json

    custom_path = tmp_path / "custom_pricing.json"
    # Even when input matches _INTRO_INPUT (2.00), custom override must NOT switch to LIST_RATE_FROM (4.00).
    custom_path.write_text(json.dumps({
        "gemini-4-argon": {"input": 2.00, "output": 9.00, "cache_read": 0.05},
    }), encoding="utf-8")
    monkeypatch.setattr(pricing_data, "CUSTOM_PRICING_PATH", custom_path)

    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        assert pricing_data.get_pricing("gemini-4-argon", "2026-12-15") == {
            "input": 2.00, "output": 9.00, "cache_read": 0.05,
        }


def test_custom_pricing_reloads_when_mtime_changes(tmp_path, monkeypatch):
    import json
    import os

    custom_path = tmp_path / "custom_pricing.json"
    monkeypatch.setattr(pricing_data, "CUSTOM_PRICING_PATH", custom_path)

    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        assert pricing_data.get_pricing("custom-edge-model") == {}

        custom_path.write_text(json.dumps({"custom-edge-model": {"input": 1.5, "output": 3.0}}), encoding="utf-8")
        assert pricing_data.get_pricing("custom-edge-model") == {"input": 1.5, "output": 3.0}

        # Update file and bump mtime explicitly so reload is deterministic on any filesystem
        custom_path.write_text(json.dumps({"custom-edge-model": {"input": 2.5, "output": 5.0}}), encoding="utf-8")
        st = custom_path.stat()
        os.utime(custom_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        assert pricing_data.get_pricing("custom-edge-model") == {"input": 2.5, "output": 5.0}

        # Deleting the file clears the custom override without invalidate_cache()
        custom_path.unlink()
        assert pricing_data.get_pricing("custom-edge-model") == {}


def test_custom_pricing_ignores_malformed_file_and_drops_invalid_entries(tmp_path, monkeypatch):
    custom_path = tmp_path / "custom_pricing.json"
    monkeypatch.setattr(pricing_data, "CUSTOM_PRICING_PATH", custom_path)

    with patch.object(pricing_data, "_load_cache", return_value=None), \
         patch.object(pricing_data, "_load_cache_stale", return_value=None):
        # Malformed JSON
        custom_path.write_text("{not valid json", encoding="utf-8")
        assert pricing_data.get_pricing("claude-sonnet-5")["input"] == 2.0

        # Non-dict top-level
        custom_path.write_text("[1, 2, 3]", encoding="utf-8")
        assert pricing_data.get_pricing("claude-sonnet-5")["input"] == 2.0

        # Mix of valid and invalid model entries (non-dict, empty, negative, NaN, Infinity, bool, string)
        custom_path.write_text(
            '{"good-model": {"input": 1.0, "output": 2.0}, '
            '"zero-model": {"input": 0, "output": 0}, '
            '"bad-nondict": 42, '
            '"bad-empty": {}, '
            '"bad-neg": {"input": -1.0, "output": 2.0}, '
            '"bad-nan": {"input": NaN, "output": 1.0}, '
            '"bad-inf": {"input": Infinity, "output": 1.0}, '
            '"bad-bool": {"input": true, "output": 1.0}, '
            '"bad-str": {"input": "free"}}',
            encoding="utf-8",
        )
        assert pricing_data.get_pricing("good-model") == {"input": 1.0, "output": 2.0}
        assert pricing_data.get_pricing("zero-model") == {"input": 0.0, "output": 0.0}
        for bad in ("bad-nondict", "bad-empty", "bad-neg", "bad-nan", "bad-inf", "bad-bool", "bad-str"):
            assert pricing_data.get_pricing(bad) == {}, bad


@pytest.mark.asyncio
async def test_refresh_pricing_keeps_custom_overrides_active_without_saving_them_to_cache(tmp_path, monkeypatch):
    import json

    cache_path = tmp_path / "pricing_cache.json"
    custom_path = tmp_path / "custom_pricing.json"
    custom_path.write_text(json.dumps({
        "my-private-model": {"input": 0.5, "output": 1.5},
        "gpt-5": {"input": 0.99, "output": 4.99},
    }), encoding="utf-8")
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", cache_path)
    monkeypatch.setattr(pricing_data, "CUSTOM_PRICING_PATH", custom_path)

    fake_raw = {
        "gpt-5": {
            "litellm_provider": "openai",
            "mode": "chat",
            "input_cost_per_token": 1.25e-6,
            "output_cost_per_token": 1e-5,
        },
    }
    with patch.object(pricing_data, "_fetch_litellm_pricing", return_value=fake_raw):
        assert await pricing_data.refresh_pricing(timeout=1.0) is True

    # In-memory lookup honors custom overrides
    assert pricing_data.get_pricing("my-private-model") == {"input": 0.5, "output": 1.5}
    assert pricing_data.get_pricing("gpt-5") == {"input": 0.99, "output": 4.99}

    # Disk cache stays pure LiteLLM fetched data (no custom entries)
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    saved_map = dict(saved["pricing"])
    assert "my-private-model" not in saved_map
    assert saved_map["gpt-5"]["input"] == pytest.approx(1.25)


