"""Fetchable model pricing data with disk cache and embedded fallback.

Fetches per-token pricing from the LiteLLM community-maintained model catalog
(https://github.com/BerriAI/litellm) and caches it locally. Falls back to
embedded defaults if the network is unavailable and no cache exists.

All prices are stored as USD per million tokens (MTok) to match the convention
used throughout the rest of the codebase.
"""
from __future__ import annotations

import json
import math
import re
import sys
import threading
import time
from pathlib import Path

SSL_AVAILABLE = True
try:
    import ssl
    import urllib.request
except ImportError as e:
    SSL_AVAILABLE = False
    print(f"Warning: SSL/networking unavailable ({e}). Cost-tracking features may degrade gracefully.", file=sys.stderr)
from typing import Any, NamedTuple



LITELLM_PRICING_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)

from http_helpers import _HttpsOnlyRedirects, _require_https
from io_helpers import atomic_write_text, to_daemon_thread

PRICING_CACHE_PATH = Path.home() / ".tallybar" / "pricing_cache.json"
CUSTOM_PRICING_PATH = Path.home() / ".tallybar" / "custom_pricing.json"
PRICING_CACHE_TTL = 86400.0
# A catalog this many days old is reported. The TTL makes every online run retry the fetch, so
# one day of age only means an offline day; a week is a long absence or a persistent failure,
# while rates change on model-release timescales.
PRICING_STALE_AFTER_DAYS = 7
# Format of pricing_cache.json: converted entries, not LiteLLM's raw fields, so an older one
# can't be upgraded in place. Both loaders refuse any other version (even as the stale
# fallback) and build_snapshot refetches.
# → tests/test_pricing_data.py::test_pricing_cache_version_tracks_converter_output,
#   ::test_pre_tier_price_cache_is_never_served
PRICING_CACHE_VERSION = 4

# Ingest chat and responses-API models from direct-API providers, OpenRouter, and major
# routed upstream providers (skip Bedrock/Vertex duplicates which carry the same prices
# with cloud-specific keys). Direct-API providers can ship provider-prefixed raw model_ids
# (e.g. "gemini/gemini-3.5-flash", "xai/grok-4", "deepseek/deepseek-r1");
# _litellm_to_tallybar registers both the raw key and the un-prefixed bare name for direct
# providers while keeping openrouter/* keys strictly prefixed so they never shadow direct
# provider rates.
_RELEVANT_PROVIDERS = frozenset((
    "anthropic",
    "openai",
    "gemini",
    "xai",
    "openrouter",
    "deepseek",
    "mistral",
    "cohere",
    "qwen",
    "dashscope",
    "perplexity",
    "meta_llama",
    "moonshot",
    "minimax",
    "zhipu",
))
# LiteLLM lists the OpenAI codex, codex-mini and pro models (and some xAI ones) as mode
# "responses", not "chat"; they bill local-log usage like any chat model.
# → tests/test_pricing_lookup.py::test_litellm_ingests_responses_mode_models
_BILLED_MODES = frozenset(("chat", "responses"))


# Introductory Gemini rates and the list rate each moves to (ai.google.dev/gemini-api/docs/pricing):
# model -> (first day of the list rate, list rates). get_pricing(model, usage_date) bills a usage
# on or after that day at the list rate and an earlier one at the intro rate, for the offline row
# and for a fetched catalog entry still carrying the intro input rate (LiteLLM can lag).
# → tests/test_pricing_data.py::test_intro_rate_moves_to_list_rate_on_its_date
LIST_RATE_FROM: dict[str, tuple[str, dict[str, float]]] = {
    "gemini-4-argon":   ("2026-12-01", {"input": 4.00, "output": 20.00, "cache_read": 0.20}),
    "gemini-4-carbon":  ("2026-12-01", {"input": 4.00, "output": 20.00, "cache_read": 0.20}),
    "gemini-carbon":    ("2026-12-01", {"input": 4.00, "output": 20.00, "cache_read": 0.20}),
    "gemini-3.6-flash": ("2027-01-01", {"input": 1.50, "output":  7.50, "cache_read": 0.15}),
    "gemini-3.7-flash": ("2027-01-01", {"input": 1.50, "output":  7.50, "cache_read": 0.15}),
    "gemini-3.8-flash": ("2027-01-01", {"input": 1.50, "output":  7.50, "cache_read": 0.15}),
}


def _list_rates_for(key: str, prices: dict[str, float], day: str) -> dict[str, float]:
    """``prices`` of model ``key`` on ISO date ``day``: the list rate once its intro rate has
    ended, but only while the row still carries the intro input rate. A catalog row that
    already moved off it is left alone."""
    scheduled = LIST_RATE_FROM.get(key)
    if scheduled and day >= scheduled[0] and prices.get("input") == _INTRO_INPUT.get(key):
        return scheduled[1]
    return prices


# Embedded fallback — a snapshot of per-MTok pricing that ships with the code. The fetched
# LiteLLM data is the source of truth; these rows bill a first run / offline, and
# _with_fallback_supplement appends them for any key the live catalog lacks.
_FALLBACK_PRICING: tuple[tuple[str, dict[str, float]], ...] = (
    # Anthropic Claude. cache_write is the 5-minute write rate (1.25x input);
    # cache_write_1h is the 1-hour write rate (2x input). LiteLLM is the source of truth;
    # this ships for offline use.
    # cache_read is not always 0.1x input (Opus 5.5 0.05x, Fable/Mythos 5.1 0.025x): copy each
    # published rate. Every 5.x model needs its own exact key, or family matching prices it
    # off a shorter row.
    # → tests/test_pricing_data.py::test_offline_fallback_prices_every_current_claude_model_exactly
    # Every row for a model the catalog prompt-tiers (any provider) carries that tier, so a
    # first run / offline bills long prompts like the live catalog.
    # → tests/test_pricing_data.py::test_offline_fallback_carries_every_provider_prompt_tier
    # Sonnet 4.5's 200K tier is catalog-only (Anthropic's page no longer lists it).
    # Fable / Mythos 5.2: platform.claude.com/docs/en/about-claude/pricing (also the LiteLLM
    # claude-fable-5-2 row): $8 / $10 / $16 / $0.20 / $40.
    ("claude-fable-5-2",     {"input":  8.00, "output": 40.00, "cache_write": 10.00, "cache_write_1h": 16.00, "cache_read": 0.20}),
    ("claude-mythos-5-2",    {"input":  8.00, "output": 40.00, "cache_write": 10.00, "cache_write_1h": 16.00, "cache_read": 0.20}),
    ("claude-fable-5-1",     {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 0.25}),
    ("claude-fable-5",       {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 1.00}),
    ("claude-mythos-5-1",    {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 0.25}),
    ("claude-mythos-5",      {"input": 10.00, "output": 50.00, "cache_write": 12.50, "cache_write_1h": 20.00, "cache_read": 1.00}),
    ("claude-opus-5-5",      {"input":  4.00, "output": 20.00, "cache_write":  5.00, "cache_write_1h":  8.00, "cache_read": 0.20}),
    ("claude-opus-5",        {"input":  5.00, "output": 25.00, "cache_write":  6.25, "cache_write_1h": 10.00, "cache_read": 0.50}),
    ("claude-sonnet-5-5",    {"input":  2.00, "output": 10.00, "cache_write":  2.50, "cache_write_1h":  4.00, "cache_read": 0.10}),
    ("claude-sonnet-5",      {"input":  2.00, "output": 10.00, "cache_write":  2.50, "cache_write_1h":  4.00, "cache_read": 0.20}),
    ("claude-haiku-5-5",     {"input":  0.10, "output":  0.50, "cache_write":  0.125, "cache_write_1h": 0.20, "cache_read": 0.01,
                              "long_context_threshold": 100_000, "long_input": 0.50, "long_output": 2.50,
                              "long_cache_write": 0.625, "long_cache_write_1h": 1.00, "long_cache_read": 0.05}),
    ("claude-opus-4-8",      {"input":  5.00, "output": 25.00, "cache_write":  6.25, "cache_write_1h": 10.00, "cache_read": 0.50}),
    ("claude-opus-4-7",      {"input":  5.00, "output": 25.00, "cache_write":  6.25, "cache_write_1h": 10.00, "cache_read": 0.50}),
    ("claude-opus-4-6",      {"input":  5.00, "output": 25.00, "cache_write":  6.25, "cache_write_1h": 10.00, "cache_read": 0.50}),
    ("claude-opus-4-5",      {"input":  5.00, "output": 25.00, "cache_write":  6.25, "cache_write_1h": 10.00, "cache_read": 0.50}),
    ("claude-opus-4-1",      {"input": 15.00, "output": 75.00, "cache_write": 18.75, "cache_write_1h": 30.00, "cache_read": 1.50}),
    ("claude-sonnet-4-6",    {"input":  3.00, "output": 15.00, "cache_write":  3.75, "cache_write_1h":  6.00, "cache_read": 0.30}),
    ("claude-sonnet-4-5",    {"input":  3.00, "output": 15.00, "cache_write":  3.75, "cache_write_1h":  6.00, "cache_read": 0.30,
                              "long_context_threshold": 200_000, "long_input": 6.00, "long_output": 22.50,
                              "long_cache_write": 7.50, "long_cache_write_1h": 12.00, "long_cache_read": 0.60}),
    ("claude-haiku-4-5",     {"input":  1.00, "output":  5.00, "cache_write":  1.25, "cache_write_1h":  2.00, "cache_read": 0.10}),
    ("claude-3-5-sonnet",    {"input":  3.00, "output": 15.00, "cache_write":  3.75, "cache_write_1h":  6.00, "cache_read": 0.30}),
    ("claude-3-5-haiku",     {"input":  0.80, "output":  4.00, "cache_write":  1.00, "cache_write_1h":  1.60, "cache_read": 0.08}),
    ("claude-3-opus",        {"input": 15.00, "output": 75.00, "cache_write": 18.75, "cache_write_1h": 30.00, "cache_read": 1.50}),
    # The original Opus 4 (claude-opus-4-0, claude-opus-4-20250514) bills at the Opus 4.1
    # rate (platform.claude.com/docs/en/about-claude/pricing); the generic row is the $5 / $25
    # that every 4.5 and later name, dotted or not, resolves to.
    ("claude-opus-4-0",      {"input": 15.00, "output": 75.00, "cache_write": 18.75, "cache_write_1h": 30.00, "cache_read": 1.50}),
    ("claude-opus-4-20250514",{"input": 15.00, "output": 75.00, "cache_write": 18.75, "cache_write_1h": 30.00, "cache_read": 1.50}),
    ("claude-opus-4",        {"input":  5.00, "output": 25.00, "cache_write":  6.25, "cache_write_1h": 10.00, "cache_read": 0.50}),
    ("claude-sonnet-4",      {"input":  3.00, "output": 15.00, "cache_write":  3.75, "cache_write_1h":  6.00, "cache_read": 0.30}),
    ("claude-haiku-4",       {"input":  1.00, "output":  5.00, "cache_write":  1.25, "cache_write_1h":  2.00, "cache_read": 0.10}),
    # OpenAI / Codex
    # GPT-5.5 and 5.4 bill prompts over 272K tokens at their long-prompt tier (LiteLLM
    # catalog, 2026-10-07).
    # GPT-6.x and GPT-5.6 (developers.openai.com/api/docs/pricing, 2026-11-05; the LiteLLM
    # catalog agrees). Exact keys: "gpt-6" would otherwise family-match every variant.
    # → tests/test_pricing_data.py::test_offline_fallback_prices_current_gpt_and_grok_models
    ("gpt-6.1-sol",          {"input":  2.00, "output": 10.00, "cache_read":  0.10,
                              "long_context_threshold": 272_000, "long_input":  4.00,
                              "long_output": 15.00, "long_cache_read": 0.20}),
    ("gpt-6.1-terra",        {"input":  1.00, "output":  5.00, "cache_read":  0.05,
                              "long_context_threshold": 272_000, "long_input":  2.00,
                              "long_output":  7.50, "long_cache_read": 0.10}),
    ("gpt-6-astra",          {"input": 10.00, "output": 50.00, "cache_read":  1.00,
                              "long_context_threshold": 272_000, "long_input": 20.00,
                              "long_output": 75.00, "long_cache_read": 2.00}),
    ("gpt-6-sol",            {"input":  2.00, "output": 10.00, "cache_read":  0.20,
                              "long_context_threshold": 272_000, "long_input":  4.00,
                              "long_output": 15.00, "long_cache_read": 0.40}),
    ("gpt-6-luna",           {"input":  0.10, "output":  0.50, "cache_read":  0.01,
                              "long_context_threshold": 272_000, "long_input":  0.20,
                              "long_output":  0.75, "long_cache_read": 0.02}),
    ("gpt-5.6-sol",          {"input":  4.00, "output": 20.00, "cache_read":  0.40,
                              "long_context_threshold": 272_000, "long_input":  8.00,
                              "long_output": 30.00, "long_cache_read": 0.80}),
    ("gpt-5.6-terra",        {"input":  2.00, "output": 12.00, "cache_read":  0.20,
                              "long_context_threshold": 272_000, "long_input":  4.00,
                              "long_output": 18.00, "long_cache_read": 0.40}),
    ("gpt-5.6-luna",         {"input":  0.20, "output":  1.20, "cache_read":  0.02,
                              "long_context_threshold": 272_000, "long_input":  0.40,
                              "long_output":  1.80, "long_cache_read": 0.04}),
    ("gpt-5.6",              {"input":  4.00, "output": 20.00, "cache_read":  0.40,
                              "long_context_threshold": 272_000, "long_input":  8.00,
                              "long_output": 30.00, "long_cache_read": 0.80}),
    ("gpt-5.6-cyber",        {"input": 12.50, "output": 75.00, "cache_read":  1.25,
                              "long_context_threshold": 272_000, "long_input": 25.00,
                              "long_output": 112.50, "long_cache_read": 2.50}),
    ("gpt-5.5-cyber",        {"input": 12.50, "output": 75.00, "cache_read":  1.25}),
    ("gpt-5.5-pro",          {"input": 30.00, "output": 180.00,
                              "long_context_threshold": 272_000, "long_input": 60.00,
                              "long_output": 270.00}),
    ("gpt-5.4-pro",          {"input": 30.00, "output": 180.00,
                              "long_context_threshold": 272_000, "long_input": 60.00,
                              "long_output": 270.00}),
    ("gpt-5.5",              {"input":  5.00, "output": 30.00, "cache_read":  0.50,
                              "long_context_threshold": 272_000, "long_input": 10.00,
                              "long_output": 45.00, "long_cache_read": 1.00}),
    ("gpt-5.4-mini",         {"input":  0.75, "output":  4.50, "cache_read":  0.075}),
    ("gpt-5.4-nano",         {"input":  0.20, "output":  1.25, "cache_read":  0.02}),
    ("gpt-5.4",              {"input":  2.50, "output": 15.00, "cache_read":  0.25,
                              "long_context_threshold": 272_000, "long_input":  5.00,
                              "long_output": 22.50, "long_cache_read": 0.50}),
    # GPT-5.1 to 5.3, their codex variants and the pro models: the LiteLLM catalog's
    # "responses"-mode rows (platform.openai.com/docs/pricing agrees). gpt-5.3 has no
    # catalog row of its own; it bills like gpt-5.3-codex and gpt-5.3-chat-latest.
    ("gpt-5.3-codex",        {"input":  1.75, "output": 14.00, "cache_read":  0.175}),
    ("gpt-5.3",              {"input":  1.75, "output": 14.00, "cache_read":  0.175}),
    ("gpt-5.2-pro",          {"input": 21.00, "output": 168.00}),
    ("gpt-5.2-codex",        {"input":  1.75, "output": 14.00, "cache_read":  0.175}),
    ("gpt-5.2",              {"input":  1.75, "output": 14.00, "cache_read":  0.175}),
    ("gpt-5.1-codex-mini",   {"input":  0.25, "output":  2.00, "cache_read":  0.025}),
    ("gpt-5.1-codex-max",    {"input":  1.25, "output": 10.00, "cache_read":  0.125}),
    ("gpt-5.1-codex",        {"input":  1.25, "output": 10.00, "cache_read":  0.125}),
    ("gpt-5.1",              {"input":  1.25, "output": 10.00, "cache_read":  0.125}),
    ("gpt-5-pro",            {"input": 15.00, "output": 120.00}),
    ("gpt-5-codex",          {"input":  1.25, "output": 10.00, "cache_read":  0.125}),
    ("gpt-5-mini",           {"input":  0.25, "output":  2.00, "cache_read":  0.025}),
    ("gpt-5-nano",           {"input":  0.05, "output":  0.40, "cache_read":  0.005}),
    ("gpt-5",                {"input":  1.25, "output": 10.00, "cache_read":  0.125}),
    ("o4-mini",              {"input":  1.10, "output":  4.40, "cache_read":  0.275}),
    ("o3-mini",              {"input":  1.10, "output":  4.40, "cache_read":  0.55}),
    ("o3",                   {"input":  2.00, "output":  8.00, "cache_read":  0.50}),
    ("gpt-4.1-mini",         {"input":  0.40, "output":  1.60, "cache_read":  0.10}),
    ("gpt-4.1-nano",         {"input":  0.10, "output":  0.40, "cache_read":  0.025}),
    ("gpt-4.1",              {"input":  2.00, "output":  8.00, "cache_read":  0.50}),
    ("gpt-4o-mini",          {"input":  0.15, "output":  0.60, "cache_read":  0.075}),
    ("gpt-4o",               {"input":  2.50, "output": 10.00, "cache_read":  1.25}),
    # Google Gemini
    # Introductory rates: LIST_RATE_FROM switches each row to its list rate on the date.
    # Rates from ai.google.dev/gemini-api/docs/pricing (2026-10-01). Every Flash version
    # needs its own exact key ("gemini-3.5-flash" would otherwise family-match
    # "gemini-3.5-flash-lite"). 3.6/3.7/3.8 Flash are on an introductory rate through
    # 2026-12-31 and list at $1.50 / $7.50 / $0.15 from 2027-01-01.
    # Gemini 4 Argon (same page, 2026-10-14): $2 / $10 / $0.10 through 2026-11-30, then
    # $4 / $20 / $0.20 from 2026-12-01. No prompt-length tier.
    ("gemini-4-argon",       {"input":  2.00, "output": 10.00, "cache_read":  0.10}),
    # Gemini Helium drops the generation prefix; flat across the 1M context window.
    ("gemini-helium",        {"input":  1.50, "output":  7.50, "cache_read":  0.075}),
    # Gemini 4 Carbon / Neon / Hydrogen carry numbered API keys (LiteLLM) and un-numbered
    # keys matching Antigravity's picker displayNames; flat across 1M (no prompt-length tier).
    # Carbon shares Argon's intro window via LIST_RATE_FROM.
    ("gemini-4-carbon",      {"input":  2.00, "output": 10.00, "cache_read":  0.10}),
    ("gemini-carbon",        {"input":  2.00, "output": 10.00, "cache_read":  0.10}),
    ("gemini-4-neon",        {"input":  3.00, "output": 15.00, "cache_read":  0.15}),
    ("gemini-neon",          {"input":  3.00, "output": 15.00, "cache_read":  0.15}),
    ("gemini-4-hydrogen",    {"input":  1.50, "output":  7.50, "cache_read":  0.075}),
    ("gemini-hydrogen",      {"input":  1.50, "output":  7.50, "cache_read":  0.075}),
    # Image models exposed by Antigravity carry text-token rates; image-output tokens are
    # indistinguishable from text output in the trajectory ledger.
    ("gemini-3.1-flash-image", {"input": 0.50, "output": 3.00, "cache_read": 0.05}),
    ("nano-banana-3",          {"input": 1.50, "output": 7.50, "cache_read": 0.15}),
    # 3.1 Pro and 2.5 Pro bill prompts over 200K tokens at their long-prompt tier (LiteLLM
    # catalog, 2026-10-07). The catalog only has "gemini-3.1-pro-preview", so this row is
    # what Antigravity's Gemini 3.1 Pro bills from even online.
    ("gemini-3.1-pro",      {"input":  2.00, "output": 12.00, "cache_read":  0.20,
                              "long_context_threshold": 200_000, "long_input": 4.00,
                              "long_output": 18.00, "long_cache_read": 0.40}),
    # Gemini 3 Flash preview: the LiteLLM catalog (ai.google.dev/gemini-api/docs/pricing agrees).
    ("gemini-3-flash-preview", {"input": 0.50, "output": 3.00, "cache_read": 0.05}),
    ("gemini-3.8-flash",     {"input":  0.75, "output":  3.75, "cache_read":  0.075}),
    ("gemini-3.7-flash",     {"input":  0.75, "output":  3.75, "cache_read":  0.075}),
    ("gemini-3.6-flash",     {"input":  0.75, "output":  3.75, "cache_read":  0.075}),
    ("gemini-3.5-flash-lite",{"input":  0.30, "output":  2.50, "cache_read":  0.03}),
    ("gemini-3.5-flash",     {"input":  1.50, "output":  9.00, "cache_read":  0.15}),
    ("gemini-3.1-flash-lite",{"input":  0.25, "output":  1.50, "cache_read":  0.025}),
    ("gemini-2.5-pro",       {"input":  1.25, "output": 10.00, "cache_read":  0.125,
                              "long_context_threshold": 200_000, "long_input": 2.50,
                              "long_output": 15.00, "long_cache_read": 0.25}),
    ("gemini-2.5-flash-lite",{"input":  0.10, "output":  0.40, "cache_read":  0.01}),
    ("gemini-2.5-flash",     {"input":  0.30, "output":  2.50, "cache_read":  0.03}),
    ("gemini-1.5-pro",       {"input":  1.25, "output":  5.00, "cache_read":  0.31}),
    ("gemini-1.5-flash",     {"input":  0.075, "output": 0.30, "cache_read":  0.019}),
    # xAI / Grok. The CLI's grok-build / grok-composer are subscription/credit models
    # proxied through cli-chat-proxy.grok.com, so the "Cost (if pay-per-use)" figure
    # prices them at xAI's published coding-model API rate — grok-build-0.1 /
    # grok-code-fast-1 ($1.00/$2.00 per MTok, $0.20 cache-read; docs.x.ai/docs/models,
    # 2026-09-11, and the same figures LiteLLM carries for both keys). Real grok-N
    # models price from LiteLLM when online; these rows are the offline fallback and
    # MUST match the live catalog: a machine with no pricing cache yet (first run, CI)
    # bills straight off this table.
    # _grok_pricing_model() normalizes grok-build → grok-build-0.1 so both keys needed.
    # xAI bills a prompt of 200K tokens OR MORE at the long-prompt tier ("under 200K" is
    # the base), unlike the "over N" of Anthropic, OpenAI and Google, so every xAI row
    # stores the threshold as 199_999 (see _long_context_tier): usage_cost_usd's strict
    # ">" then takes the tier at exactly 200,000. The proxied build/composer rows carry
    # the tier of the coding-model rate they borrow (LiteLLM catalog, 2026-10-07).
    ("grok-build-0.1",            {"input":  1.00, "output":  2.00, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.00,
                                   "long_output":  4.00, "long_cache_read": 0.40}),
    ("grok-build",                {"input":  1.00, "output":  2.00, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.00,
                                   "long_output":  4.00, "long_cache_read": 0.40}),
    ("grok-composer-2.5-fast",    {"input":  1.00, "output":  2.00, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.00,
                                   "long_output":  4.00, "long_cache_read": 0.40}),
    ("grok-composer",             {"input":  1.00, "output":  2.00, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.00,
                                   "long_output":  4.00, "long_cache_read": 0.40}),
    ("grok-code-fast-1",          {"input":  1.00, "output":  2.00, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.00,
                                   "long_output":  4.00, "long_cache_read": 0.40}),
    ("grok-code-fast",            {"input":  1.00, "output":  2.00, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.00,
                                   "long_output":  4.00, "long_cache_read": 0.40}),
    # Named Grok API models (pay-per-use rates from xAI price sheet).
    # grok-4.7 / grok-4.6 need their own exact keys: get_pricing family-matches "grok-4" in them and
    # would bill grok-4's $3/$15 instead of $2/$6/$0.50 cache.
    # → tests/test_pricing_data.py::test_embedded_exact_match_grok_46_not_grok_4
    # 4.7 (docs.x.ai/developers/models, 2026-11-05) / 4.6 / 4.5 / 4.20 / 4.3 rates and long-prompt tiers: the LiteLLM catalog.
    ("grok-4.7",                  {"input":  2.00, "output":  6.00, "cache_read":  0.50,
                                   "long_context_threshold": 199_999, "long_input": 4.00,
                                   "long_output": 12.00, "long_cache_read": 1.00}),
    ("grok-4.6",                  {"input":  2.00, "output":  6.00, "cache_read":  0.50,
                                   "long_context_threshold": 199_999, "long_input": 4.00,
                                   "long_output": 12.00, "long_cache_read": 1.00}),
    ("grok-4.5",                  {"input":  2.00, "output":  6.00, "cache_read":  0.30,
                                   "long_context_threshold": 199_999, "long_input": 4.00,
                                   "long_output": 12.00, "long_cache_read": 0.60}),
    ("grok-4.20",                 {"input":  1.25, "output":  2.50, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.50,
                                   "long_output":  5.00, "long_cache_read": 0.40}),
    ("grok-4.3",                  {"input":  1.25, "output":  2.50, "cache_read":  0.20,
                                   "long_context_threshold": 199_999, "long_input": 2.50,
                                   "long_output":  5.00, "long_cache_read": 0.40}),
    ("grok-4",                    {"input":  3.00, "output": 15.00, "cache_read":  0.75}),
    ("grok-3",                    {"input":  3.00, "output": 15.00, "cache_read":  0.75}),
)
# The intro input rate of every scheduled model: _list_rates_for leaves a row alone once it
# carries any other input rate.
_INTRO_INPUT: dict[str, float] = {key: prices["input"] for key, prices in _FALLBACK_PRICING
                                  if key in LIST_RATE_FROM}



# Populated on first call to get_pricing(), then refreshed in the background.
_active_pricing: list[tuple[str, dict[str, float]]] | None = None
_base_pricing: list[tuple[str, dict[str, float]]] | None = None
_custom_keys: frozenset[str] = frozenset()
_custom_pricing_stamp: tuple[str, tuple[int, int, int] | None] | None = None
_last_fetch_time: float = 0.0
# Resolution memo: get_pricing is called once per usage record by the local-log cost
# summarizers, so an un-memoized lookup is O(records × catalog) substring scans per
# refresh. Keyed by lowercased model name; only _install_catalog resets it. It holds the
# catalog row as installed (the intro rate of a scheduled model) and _match_memo the key it
# resolved to and whether that is the same model; the usage date picks intro or list rate
# AFTER the lookup, so the two sides of a switch never share a memo entry.
# → tests/test_pricing_lookup.py::test_usage_date_picks_the_intro_or_list_rate
_resolve_memo: dict[str, dict[str, float]] = {}
_match_memo: dict[str, tuple[str, bool]] = {}
# Precomputed read-only long-context tier dicts for catalog entries, keyed by id(prices)
# with the base dict stored beside it so identity is verified (entry[0] is prices).
# Rebuilt atomically in _install_catalog so prompt_tier_prices avoids per-hit dict allocation.
_long_tier_cache: dict[int, tuple[dict[str, float], dict[str, float]]] = {}
# Bumped (under _pricing_lock) every time _active_pricing is (re)built. get_pricing scans
# the catalog OUTSIDE the lock — it runs once per usage record — and only memoizes its
# answer if the generation it scanned is still current.
_catalog_generation = 0
# Guards every mutation of _active_pricing / _resolve_memo / _last_fetch_time /
# _catalog_generation. They race across real OS threads: a daemon thread runs
# compute_local_cost_summaries -> get_pricing while the event-loop thread finishes an
# awaited refresh_pricing. A resolution computed against the pre-refresh catalog must not
# be memoized after refresh_pricing's clear() (it would serve a stale price for the rest of
# the run) — the generation check in get_pricing's memo write is what prevents that.
# → tests/test_pricing_data.py::test_memo_write_dropped_when_catalog_refreshed_mid_scan
_pricing_lock = threading.Lock()



_LONG_INPUT_FIELD = re.compile(r"^input_cost_per_token_above_(\d+)k_tokens$")


def _long_context_tier(info: dict[str, Any], prices: dict[str, float],
                       provider: str) -> dict[str, float]:
    """The prompt-length price tier of one LiteLLM entry, as TallyBar per-MTok keys.

    Every provider TallyBar prices has models billed by prompt length: Claude Haiku 5.5
    costs 5x once a prompt passes 100K tokens (Sonnet 4.5 more past 200K), GPT-5.5 and
    5.4 more past 272K, Gemini 2.5 / 3.1 Pro past 200K, xAI's Grok 4.x and coding models
    from 200K. LiteLLM carries the tier as ``*_above_<N>k_tokens`` fields. The anchored
    patterns skip the ``_batches``, ``_flex``, ``_priority`` and ``_ultrafast`` variants
    (service tiers a local log never bills at) and keep the combined 1-hour write field
    ``cache_creation_input_token_cost_above_1hr_above_<N>k_tokens``. Only the lowest N whose
    input and output rates are both positive is read. Returns ``long_context_threshold``
    plus ``long_input``, ``long_output``, ``long_cache_read``, ``long_cache_write`` and ``long_cache_write_1h`` for
    usage_cost_usd, or {} when the entry has no tier with both a positive input and a
    positive output rate (Gemini's free experimental models list all-zero tiers). A cache
    rate LiteLLM leaves out is the base rate scaled by the tier's input ratio.

    ``long_context_threshold`` is the LARGEST prompt still billed at the base rates:
    accounting.prompt_tier_prices switches when ``prompt > threshold``. Anthropic, OpenAI
    and Google bill prompts OVER N thousand tokens at the tier ("over 100,000", "more
    than 272K", "> 200k"), so their threshold is N * 1000. xAI bills prompts AT OR ABOVE
    200K at the tier ("under 200K" is the base), so an xAI threshold is N * 1000 - 1."""
    thresholds = sorted({int(m.group(1)) for field in info
                         if (m := _LONG_INPUT_FIELD.match(field))})
    for threshold in thresholds:
        suffix = f"_above_{threshold}k_tokens"
        long_input = info.get("input_cost_per_token" + suffix)
        long_output = info.get("output_cost_per_token" + suffix)
        if (isinstance(long_input, (int, float)) and long_input > 0
                and isinstance(long_output, (int, float)) and long_output > 0):
            break
    else:
        return {}
    last_base_prompt = threshold * 1000 - (1 if provider == "xai" else 0)
    tier = {
        "long_context_threshold": float(last_base_prompt),
        "long_input": float(long_input) * 1_000_000,
        "long_output": float(long_output) * 1_000_000,
    }
    scale = tier["long_input"] / prices["input"] if prices["input"] > 0 else 1.0
    for key, field in (("cache_read", "cache_read_input_token_cost"),
                       ("cache_write", "cache_creation_input_token_cost"),
                       ("cache_write_1h", "cache_creation_input_token_cost_above_1hr")):
        value = info.get(field + suffix)
        if isinstance(value, (int, float)) and value > 0:
            tier["long_" + key] = float(value) * 1_000_000
        elif key in prices:
            tier["long_" + key] = prices[key] * scale
    return tier


def _litellm_to_tallybar(raw: dict[str, Any]) -> list[tuple[str, dict[str, float]]]:
    results: list[tuple[str, dict[str, float]]] = []
    for model_id, info in raw.items():
        if model_id == "sample_spec":
            continue
        if not isinstance(info, dict):
            continue
        provider = info.get("litellm_provider", "")
        if provider not in _RELEVANT_PROVIDERS:
            continue
        if info.get("mode") not in _BILLED_MODES:
            continue
        input_cpt = info.get("input_cost_per_token")
        output_cpt = info.get("output_cost_per_token")
        if not isinstance(input_cpt, (int, float)) or not isinstance(output_cpt, (int, float)):
            continue

        prices: dict[str, float] = {
            "input": float(input_cpt) * 1_000_000,
            "output": float(output_cpt) * 1_000_000,
        }
        cache_read = info.get("cache_read_input_token_cost")
        if isinstance(cache_read, (int, float)) and cache_read > 0:
            prices["cache_read"] = float(cache_read) * 1_000_000
        cache_write = info.get("cache_creation_input_token_cost")
        if isinstance(cache_write, (int, float)) and cache_write > 0:
            prices["cache_write"] = float(cache_write) * 1_000_000
        # Anthropic prices 1-HOUR cache writes higher than the default 5-minute
        # write (2x vs 1.25x base input). LiteLLM exposes the 1h rate as a separate
        # field; capture it so usage_cost_usd can bill the 1h portion of
        # cache_creation correctly. (OpenAI/Gemini have no 1h-write tier, so the
        # field is absent and cache_write_1h simply stays unset.)
        cache_write_1h = info.get("cache_creation_input_token_cost_above_1hr")
        if isinstance(cache_write_1h, (int, float)) and cache_write_1h > 0:
            prices["cache_write_1h"] = float(cache_write_1h) * 1_000_000
        elif provider == "anthropic":
            # LiteLLM doesn't always populate the 1h-write field (e.g. claude-sonnet-4-5
            # currently omits it). Anthropic's published 1h cache-write rate is a flat
            # 2x input for EVERY Claude model, so synthesize it from input rather than
            # silently letting usage_cost_usd fall back to the 5m cache_write rate — that
            # undercounts 1h-cached Claude usage by ~8.7%. Matches the
            # embedded fallback table, which hardcodes cache_write_1h = 2x input.
            prices["cache_write_1h"] = prices["input"] * 2.0
        if provider == "anthropic" and "cache_write" not in prices:
            prices["cache_write"] = prices["input"] * 1.25
        prices.update(_long_context_tier(info, prices, provider))

        results.append((model_id, prices))
        # LiteLLM keys some direct-API providers (gemini, xai, deepseek, mistral, …) with
        # a "provider/" prefix (e.g. "gemini/gemini-3.5-flash", "xai/grok-4") while others
        # (anthropic, openai) are bare. Register both forms for direct providers so a query
        # for either resolves to the live price, but keep openrouter/* entries strictly
        # prefixed so routed pricing never overrides direct provider bare keys.
        if provider != "openrouter" and "/" in model_id:
            bare_name = model_id.split("/", 1)[1]
            if bare_name and bare_name != model_id:
                results.append((bare_name, prices))
    return results



# Why the last fetch returned None: refresh_pricing's bool cannot carry it to the diagnostics.
last_fetch_error: str | None = None


def _fetch_litellm_pricing(timeout: float = 10.0) -> dict[str, Any] | None:
    """Download the LiteLLM model catalog JSON. Returns None on any failure and leaves the
    reason in ``last_fetch_error``."""
    global last_fetch_error
    last_fetch_error = None
    if not SSL_AVAILABLE:
        last_fetch_error = "TLS unavailable"
        return None
    try:
        _require_https(LITELLM_PRICING_URL)
        request = urllib.request.Request(
            LITELLM_PRICING_URL,
            headers={"Accept": "application/json", "User-Agent": "tallybar-plasmoid/1.0"},
        )
        context = ssl.create_default_context()
        opener = urllib.request.build_opener(
            _HttpsOnlyRedirects(),
            urllib.request.HTTPSHandler(context=context),
        )
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                last_fetch_error = f"HTTP {response.status}"
                return None
            return json.loads(response.read(20_000_000).decode("utf-8", errors="replace"))
    except Exception as exc:
        last_fetch_error = f"{exc.__class__.__name__}: {exc}"
        return None


def _load_cache() -> list[tuple[str, dict[str, float]]] | None:
    """Load the cached pricing from disk. Returns None if missing/corrupt/expired, or
    written by another converter version (PRICING_CACHE_VERSION)."""
    try:
        data = json.loads(PRICING_CACHE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != PRICING_CACHE_VERSION:
            return None
        age = _age_days(data.get("fetchedAt"))
        if age is None or age * 86400.0 > PRICING_CACHE_TTL:
            return None
        entries = data.get("pricing")
        if not isinstance(entries, list):
            return None
        # Require the price value to be a dict too: a corrupt/truncated entry whose
        # value isn't a price map would otherwise flow into get_pricing and crash
        # every cost caller (usage_cost_usd / _prices_for). Drop bad entries instead.
        return [(str(e[0]), e[1]) for e in entries
                if isinstance(e, list) and len(e) == 2 and isinstance(e[1], dict)]
    except Exception:
        return None


def _load_cache_stale() -> list[tuple[str, dict[str, float]]] | None:
    """Load cached pricing regardless of TTL — better stale than nothing. A cache from
    another converter version is not: it is refused like a corrupt one, and get_pricing
    falls through to the embedded table (see PRICING_CACHE_VERSION). So is one whose
    fetch time is unreadable: its age is unknowable, and catalog_age_days reports the
    embedded table for it."""
    try:
        data = json.loads(PRICING_CACHE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != PRICING_CACHE_VERSION:
            return None
        if _age_days(data.get("fetchedAt")) is None:
            return None
        entries = data.get("pricing")
        if not isinstance(entries, list):
            return None
        return [(str(e[0]), e[1]) for e in entries
                if isinstance(e, list) and len(e) == 2 and isinstance(e[1], dict)]
    except Exception:
        return None


def _save_cache(pricing: list[tuple[str, dict[str, float]]]) -> None:
    """Persist pricing to disk as JSON via the shared io_helpers atomic-0600 recipe
    (unique mkstemp, fsync, replace, dir-fsync). Best-effort: the cache is
    regenerable, so any write failure is swallowed."""
    try:
        payload = json.dumps({"version": PRICING_CACHE_VERSION, "fetchedAt": time.time(),
                              "pricing": pricing})
        atomic_write_text(PRICING_CACHE_PATH, payload)
    except OSError:
        pass



def _with_fallback_supplement(entries: list[tuple[str, dict[str, float]]]) -> list[tuple[str, dict[str, float]]]:
    """Append embedded-fallback rows for models the live catalog doesn't have an
    exact key for. LiteLLM can lag a model launch by days (e.g. claude-fable-5);
    without the supplement, a brand-new model misses the catalog entirely and
    usage_cost_usd bills it at the provider-family DEFAULT rate (claude-sonnet-4
    for Claude — a ~70% undercount for Fable 5). Appending (not prepending) keeps
    the live catalog authoritative: exact keys win outright, and family matching
    picks the longest pattern regardless of position."""
    known = {key for key, _ in entries}
    supplement = [(key, prices) for key, prices in _FALLBACK_PRICING if key not in known]
    return list(entries) + supplement


def _custom_pricing_stat() -> tuple[str, tuple[int, int, int] | None]:
    """Identity and mtime/size/inode stamp of CUSTOM_PRICING_PATH for memo invalidation."""
    try:
        st = CUSTOM_PRICING_PATH.stat()
        return (str(CUSTOM_PRICING_PATH), (st.st_mtime_ns, st.st_size, st.st_ino))
    except OSError:
        return (str(CUSTOM_PRICING_PATH), None)


def _load_custom_pricing() -> list[tuple[str, dict[str, float]]]:
    """Load and validate per-MTok model rate overrides from CUSTOM_PRICING_PATH.
    Returns [] when the file is missing, unreadable, malformed, or not a JSON object.
    Individual invalid model entries (non-dict, empty, bool/non-numeric, negative, or
    non-finite rates) are dropped without failing the rest of the file."""
    try:
        data = json.loads(CUSTOM_PRICING_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    results: list[tuple[str, dict[str, float]]] = []
    for raw_key, raw_rates in data.items():
        if not isinstance(raw_key, str) or not isinstance(raw_rates, dict) or not raw_rates:
            continue
        key = raw_key.strip().lower()
        if not key:
            continue
        cleaned: dict[str, float] = {}
        valid = True
        for rate_key, raw_val in raw_rates.items():
            if not isinstance(rate_key, str) or not rate_key:
                valid = False
                break
            if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
                valid = False
                break
            val = float(raw_val)
            if not math.isfinite(val) or val < 0.0:
                valid = False
                break
            cleaned[rate_key] = val
        if valid and cleaned:
            results.append((key, cleaned))
    return results


def _with_custom_overrides(
    entries: list[tuple[str, dict[str, float]]],
    custom: list[tuple[str, dict[str, float]]],
) -> list[tuple[str, dict[str, float]]]:
    """Prepend validated custom entries ahead of catalog/fallback rows so custom exact
    keys win outright and shadow any matching catalog or fallback row."""
    if not custom:
        return entries
    custom_keys = {key for key, _ in custom}
    return list(custom) + [(k, p) for k, p in entries if k not in custom_keys]


def _install_catalog(
    entries: list[tuple[str, dict[str, float]]] | None, fetched_at: float
) -> None:
    """Swap in a catalog (None = unloaded), dropping memoized resolutions and bumping the
    generation. ``fetched_at`` is the time of a fetch made this run, 0.0 for a catalog read
    from disk (its age is the cache file's own fetchedAt). The caller holds _pricing_lock."""
    global _active_pricing, _base_pricing, _custom_keys, _custom_pricing_stamp
    global _last_fetch_time, _catalog_generation, _long_tier_cache
    new_long_tiers: dict[int, tuple[dict[str, float], dict[str, float]]] = {}
    if entries is None:
        _base_pricing = None
        _custom_keys = frozenset()
        _custom_pricing_stamp = None
        active: list[tuple[str, dict[str, float]]] | None = None
    else:
        _base_pricing = entries
        _custom_pricing_stamp = _custom_pricing_stat()
        custom = _load_custom_pricing()
        _custom_keys = frozenset(key for key, _ in custom)
        active = _with_custom_overrides(entries, custom)
        for _, prices in active:
            if prices.get("long_context_threshold") and id(prices) not in new_long_tiers:
                new_long_tiers[id(prices)] = (
                    prices,
                    {key: prices.get("long_" + key, rate)
                     for key, rate in prices.items()
                     if not key.startswith("long_")},
                )
    _active_pricing = active
    _long_tier_cache = new_long_tiers
    _last_fetch_time = fetched_at
    _resolve_memo.clear()
    _match_memo.clear()
    _catalog_generation += 1


def get_long_tier_prices(prices: dict[str, float]) -> dict[str, float] | None:
    """Return the precomputed long-context tier dict for a catalog entry, or None."""
    entry = _long_tier_cache.get(id(prices))
    if entry is not None and entry[0] is prices:
        return entry[1]
    return None


async def refresh_pricing(timeout: float = 10.0) -> bool:
    """Fetch latest pricing from LiteLLM and update the in-memory + disk cache.
    Returns True if successful, False if the fetch failed (stale data retained)."""
    raw = await to_daemon_thread(_fetch_litellm_pricing, timeout)
    if raw is None:
        return False

    converted = _litellm_to_tallybar(raw)
    if not converted:
        globals()["last_fetch_error"] = "price list held no usable rates"
        return False

    with _pricing_lock:
        _install_catalog(_with_fallback_supplement(converted), time.time())
    _save_cache(converted)  # disk cache stays pure fetched data
    return True


class PriceMatch(NamedTuple):
    """What a model name resolved to. ``same_model`` is False when the name only reached a
    shorter sibling or a family default (``prices`` is then that row's, an estimate) or
    nothing at all (``prices`` is empty)."""
    prices: dict[str, float]
    same_model: bool


# Trailing parts that name a variant of the SAME model: a pinned date, a context-window tag,
# an alias suffix. Anything else after a catalog key ("-codex", "-mini", "-2", "-pro")
# names a different model.
_VARIANT_SUFFIX = re.compile(
    r"(\[[^\]]*\]|-latest|-preview|-exp|[-@]\d{8}|-\d{4}-\d{2}-\d{2}|-\d{2}-(?:\d{2}|\d{4}))$")


def _model_base(name: str) -> str:
    """``name`` without its provider prefix and variant suffixes."""
    name = name.rsplit("/", 1)[-1]
    while (stripped := _VARIANT_SUFFIX.sub("", name)) != name:
        name = stripped
    return name


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _usage_day(usage_date: str | None) -> str:
    """The ISO ``YYYY-MM-DD`` day a usage falls on; today for None or anything unreadable."""
    if isinstance(usage_date, str) and len(usage_date) >= 10:
        day = usage_date if len(usage_date) == 10 else usage_date[:10]
        if (day[4] == "-" and day[7] == "-" and day.isascii()
                and day[:4].isdigit() and day[5:7].isdigit() and day[8:10].isdigit()):
            return day
    return _today()


def _scan_catalog(catalog: list[tuple[str, dict[str, float]]],
                  name: str) -> tuple[str, dict[str, float], bool] | None:
    """``(key, prices, same_model)`` for the best catalog row of lowercased ``name``: the
    exact key; else, preferring rows of the same model, the longest ``pattern in name``,
    then the longest ``name in pattern``. None when nothing matches."""
    base = _model_base(name)
    is_openrouter_query = name.startswith("openrouter/")
    best: tuple[tuple[bool, bool, int], str, dict[str, float]] | None = None
    for pattern, prices in catalog:
        if pattern == name:
            return pattern, prices, True
        # Routed openrouter/* rows must never hijack non-OpenRouter queries via substring match.
        if not is_openrouter_query and pattern.startswith("openrouter/"):
            continue
        in_name = pattern in name
        if not in_name and name not in pattern:
            continue
        rank = (_model_base(pattern) == base, in_name, len(pattern))
        if best is None or rank > best[0]:
            best = (rank, pattern, prices)
    if best is None:
        return None
    return best[1], best[2], best[0][0]


def resolve_pricing(model: str | None, usage_date: str | None = None) -> PriceMatch:
    """Per-MTok pricing for ``model`` and whether it is the model's own row.

    ``usage_date`` (ISO ``YYYY-MM-DD``, local; None = today) picks between a scheduled
    model's intro and list rate (LIST_RATE_FROM)."""
    prices, same_model = _resolve(model, usage_date)
    return PriceMatch(prices, same_model)


def _resolve(model: str | None, usage_date: str | None) -> tuple[dict[str, float], bool]:
    if _active_pricing is None:
        with _pricing_lock:
            if _active_pricing is None:
                cached = _load_cache()
                if cached:
                    _install_catalog(_with_fallback_supplement(cached), 0.0)
                else:
                    stale = _load_cache_stale()
                    if stale:
                        _install_catalog(_with_fallback_supplement(stale), 0.0)
                    else:
                        _install_catalog(list(_FALLBACK_PRICING), 0.0)
    elif _custom_pricing_stamp is not None and _custom_pricing_stat() != _custom_pricing_stamp:
        with _pricing_lock:
            if _active_pricing is not None and _custom_pricing_stamp is not None and _custom_pricing_stat() != _custom_pricing_stamp:
                _install_catalog(_base_pricing if _base_pricing is not None else list(_FALLBACK_PRICING), _last_fetch_time)

    name = (model or "").lower()
    if not name:
        return {}, False
    prices = _resolve_memo.get(name)  # dict.get is atomic under the GIL; no lock on the hot path
    meta = _match_memo.get(name)
    if prices is None or meta is None:
        with _pricing_lock:
            catalog = _active_pricing or []
            generation = _catalog_generation
        found = _scan_catalog(catalog, name)
        key, prices, same_model = found if found else ("", {}, False)
        meta = (key, same_model)
        with _pricing_lock:
            if generation == _catalog_generation:
                _resolve_memo[name] = prices
                _match_memo[name] = meta
    key, same_model = meta
    if key in LIST_RATE_FROM and key not in _custom_keys:
        prices = _list_rates_for(key, prices, _usage_day(usage_date))
    return prices, same_model


def get_pricing(model: str | None, usage_date: str | None = None) -> dict[str, float]:
    """Look up per-MTok pricing for a model name (case-insensitive: exact key, then
    longest ``pattern in name``, then longest ``name in pattern``). ``usage_date`` is the
    ISO ``YYYY-MM-DD`` local day the usage happened (None = today): a model on an
    introductory rate bills the intro rate before its LIST_RATE_FROM date and the list
    rate from it.

    ONLY does fast in-memory or stale disk-cache reads, and never calls
    refresh_pricing synchronously."""
    return _resolve(model, usage_date)[0]


def invalidate_cache() -> None:
    """Clear in-memory pricing so the next get_pricing() call re-bootstraps."""
    with _pricing_lock:
        _install_catalog(None, 0.0)


def cache_is_current() -> bool:
    """True when the disk cache is within its TTL and was written by this converter
    version (PRICING_CACHE_VERSION). build_snapshot refetches the catalog whenever it is
    not, so the first online refresh after an upgrade replaces a cache the loaders now
    refuse, instead of billing from the embedded table until the old file ages past the
    TTL."""
    return _load_cache() is not None


_MAX_CATALOG_AGE_DAYS = 36500.0
_FUTURE_STAMP_TOLERANCE_DAYS = 1.0


def _age_days(fetched_at: Any) -> float | None:
    """Days since a fetch timestamp; None for anything that is not a plausible past time. A
    stamp more than a day ahead of the clock is corrupt or from a skewed clock: read as fresh it
    would never expire, so it counts as no cache and is fetched again.
    → tests/test_backend.py::test_future_catalog_stamp_is_not_a_fresh_catalog"""
    if isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float)):
        return None
    if not math.isfinite(fetched_at):
        return None
    age = (time.time() - fetched_at) / 86400.0
    if age < -_FUTURE_STAMP_TOLERANCE_DAYS or age > _MAX_CATALOG_AGE_DAYS:
        return None
    return max(0.0, age)


def catalog_age_days() -> float | None:
    """Days since the price catalog was fetched, whatever its TTL; None when no cache this
    converter version accepts exists (the embedded table is what bills then). A fetch this
    run counts even when its disk write failed; an unreadable timestamp reads as no cache."""
    disk: float | None = None
    try:
        data = json.loads(PRICING_CACHE_PATH.read_text(encoding="utf-8"))
        if (isinstance(data, dict) and data.get("version") == PRICING_CACHE_VERSION
                and isinstance(data.get("pricing"), list)):
            disk = _age_days(data.get("fetchedAt"))
    except Exception:
        disk = None
    with _pricing_lock:
        fetched = _last_fetch_time
    live = _age_days(fetched) if fetched > 0 else None
    ages = [a for a in (disk, live) if a is not None]
    return min(ages) if ages else None
