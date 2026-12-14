from __future__ import annotations

from typing import Any, NamedTuple

from pricing_data import get_long_tier_prices as _get_long_tier_prices
from pricing_data import get_pricing as _get_pricing
from pricing_data import resolve_pricing as _resolve_pricing
from .formatting import compact_token_count

DEFAULT_MODEL_FOR_PROVIDER = {
    "claude": "claude-sonnet-4",
    "codex":  "gpt-5",
    "gemini": "gemini-2.5-pro",
    "grok":   "grok-build",
    "opencode": "claude-sonnet-4",
}


def model_pricing(model: str | None, usage_date: str | None = None) -> dict[str, float]:
    """Look up per-MTok pricing for a model (case-insensitive substring match).

    ``usage_date`` is the ISO ``YYYY-MM-DD`` local day of the usage (None = today); it
    picks the intro or list rate of a model whose introductory price ends on a date.

    Pricing data is fetched from the LiteLLM community-maintained catalog,
    cached locally for 24h, and falls back to embedded defaults when offline.
    See pricing_data.py for the fetch/cache/fallback chain.
    """
    return _get_pricing(model, usage_date)


def _provider_family_for_model(model: str | None) -> str | None:
    """Infer the provider family (claude/codex/gemini/grok) from a model-name string,
    so an unrecognised-but-non-empty model can fall back to its family's default
    pricing instead of billing $0."""
    m = (model or "").lower()
    if not m:
        return None
    if any(t in m for t in ("claude", "opus", "sonnet", "haiku", "anthropic")):
        return "claude"
    if "gemini" in m:
        return "gemini"
    if any(t in m for t in ("gpt", "codex", "openai", "davinci")) or \
            (len(m) >= 2 and m[0] == "o" and m[1].isdigit()):
        return "codex"
    if any(t in m for t in ("grok", "xai")):
        return "grok"
    return None


def _dated_pricing(model: str | None, usage_date: str | None) -> dict[str, float]:
    """model_pricing, passing the date only when there is one."""
    if usage_date is None:
        return model_pricing(model)
    return model_pricing(model, usage_date)


def _family_default_pricing(model: str | None, usage_date: str | None = None) -> dict[str, float]:
    family = _provider_family_for_model(model)
    if family is None:
        return {}
    return _dated_pricing(DEFAULT_MODEL_FOR_PROVIDER[family], usage_date)


def has_catalog_price(model: str | None) -> bool:
    """True when ``model`` resolves to a price of its own (live catalog or embedded
    fallback): its exact key or a pinned-date / ``[1m]`` / ``-latest`` / ``-preview``
    variant of it. False means usage_cost_usd bills it at a shorter sibling's rate
    (``claude-fable-5-2`` off ``claude-fable-5``) or its family's default instead.
    → tests/test_pricing_lookup.py::test_a_sibling_match_is_not_a_catalog_price"""
    return bool(model_pricing(model)) and _resolve_pricing(model).same_model


def prompt_tier_prices(prices: dict[str, float], prompt_tokens: float) -> dict[str, float]:
    """``prices`` switched to its prompt-length tier when ``prompt_tokens`` is OVER the
    entry's ``long_context_threshold`` (pricing_data._long_context_tier); ``prices`` itself
    otherwise, including a prompt of exactly the threshold.

    Every rate moves to its ``long_`` value, output included: the tier prices the whole
    request (Claude Haiku 5.5 bills 5x past 100K). The switched rates go into a NEW dict —
    ``prices`` is the memoized catalog entry and must never be mutated.

    ``prompt_tokens`` must be ONE request's prompt. A total summed over a day, a model or
    a session can cross the threshold when no request did (or hide one that did), so a
    caller holding only such a total can't pick a tier and bills it at the base rates."""
    threshold = prices.get("long_context_threshold")
    if not threshold or prompt_tokens <= threshold:
        return prices
    cached = _get_long_tier_prices(prices)
    if cached is not None:
        return cached
    return {key: prices.get("long_" + key, rate) for key, rate in prices.items()
            if not key.startswith("long_")}


# The usage types every reader splits one request into, in display order:
#   input       the UNCACHED prompt: fresh input, plus Gemini's tool-use prompt
#   output      every output token, reasoning/thinking included
#   cacheRead   prompt tokens served from cache: Anthropic's cache_read_input_tokens, and
#               the cached subset of input that OpenAI (Codex), xAI (Grok) and Gemini report
#   cacheWrite  Anthropic's cache creation, 5-minute and 1-hour writes together. Only
#               Anthropic reports writes; everyone else's are 0.
# The four token counts add up to the request's volume and the four costs to
# usage_cost_usd. A provider total that is larger than its parts (a Codex record carrying
# only total_tokens) leaves the excess unsplit: see usage_split.
USAGE_TYPES = ("input", "output", "cacheRead", "cacheWrite")


class UsageSplit(NamedTuple):
    """One request's usage, whole and by type (USAGE_TYPES order)."""
    tokens: int
    cost: float
    type_tokens: tuple[int, int, int, int]
    type_costs: tuple[float, float, float, float]


class _UsageCounts(NamedTuple):
    input: int
    uncached_input: int
    output: int
    tool: int
    cache_create: int
    cache_create_tokens: int
    cache_create_1h: int
    cache_read_separate: int
    cached_within_input: int
    fast: bool
    explicit_total: int | None


# Single-pass alias map: key -> (slot, priority), lower priority wins when multiple
# aliases for the same field appear in one usage dict.
# Slots: 0=input, 1=output, 2=tool, 3=cache_create, 4=cache_read_separate,
#        5=cached_within_input, 6=thoughts_separate, 7=explicit_total,
#        8=cache_creation (nested dict), 9=speed.
_USAGE_KEY_SPEC: dict[str, tuple[int, int]] = {
    "input_tokens": (0, 0),
    "inputTokens": (0, 1),
    "promptTokenCount": (0, 2),
    "input": (0, 3),
    "output_tokens": (1, 0),
    "outputTokens": (1, 1),
    "candidatesTokenCount": (1, 2),
    "output": (1, 3),
    "tool": (2, 0),
    "tools": (2, 1),
    "toolTokens": (2, 2),
    "toolUsePromptTokenCount": (2, 3),
    "tool_use_prompt_token_count": (2, 4),
    "cache_creation_input_tokens": (3, 0),
    "cacheCreationInputTokens": (3, 1),
    "cache_read_input_tokens": (4, 0),
    "cacheReadInputTokens": (4, 1),
    "cached_input_tokens": (5, 0),
    "cachedInputTokens": (5, 1),
    "cachedContentTokenCount": (5, 2),
    "cached": (5, 3),
    "thoughtsTokenCount": (6, 0),
    "thoughts": (6, 1),
    "total_tokens": (7, 0),
    "totalTokens": (7, 1),
    "totalTokenCount": (7, 2),
    "total": (7, 3),
    "cache_creation": (8, 0),
    "speed": (9, 0),
}


def _usage_counts(usage: dict[str, Any]) -> _UsageCounts:
    """Every count the token and cost readers use, read ONCE from one usage dict."""
    input_tokens = 0
    output_tokens = 0
    tool = 0
    cache_create = 0
    cache_read_separate = 0
    cached_within_input = 0
    thoughts_separate = 0
    explicit_total: int | None = None
    in_p = out_p = tool_p = cc_p = cr_p = ci_p = th_p = tot_p = 99
    cc_detail: dict[str, Any] | None = None
    fast = False

    key_spec_get = _USAGE_KEY_SPEC.get
    for k, v in usage.items():
        spec = key_spec_get(k)
        if spec is None:
            continue
        slot, prio = spec
        if slot == 8:
            if isinstance(v, dict):
                cc_detail = v
        elif slot == 9:
            fast = v == "fast"
        elif isinstance(v, (int, float)) and v > 0:
            if slot == 0:
                if prio < in_p:
                    input_tokens = int(v)
                    in_p = prio
            elif slot == 1:
                if prio < out_p:
                    output_tokens = int(v)
                    out_p = prio
            elif slot == 2:
                if prio < tool_p:
                    tool = int(v)
                    tool_p = prio
            elif slot == 3:
                if prio < cc_p:
                    cache_create = int(v)
                    cc_p = prio
            elif slot == 4:
                if prio < cr_p:
                    cache_read_separate = int(v)
                    cr_p = prio
            elif slot == 5:
                if prio < ci_p:
                    cached_within_input = int(v)
                    ci_p = prio
            elif slot == 6:
                if prio < th_p:
                    thoughts_separate = int(v)
                    th_p = prio
            elif prio < tot_p:
                explicit_total = int(v)
                tot_p = prio

    # Counted from the top-level field only: the nested fallback below is billed, not counted
    # (the parse caches' usage_token_total > 0 filter depends on it).
    # → tests/test_type_breakdown.py::test_nested_cache_writes_bill_but_do_not_count_as_tokens
    cache_create_tokens = cache_create
    cache_create_1h = 0
    if cc_detail is not None:
        v_1h = cc_detail.get("ephemeral_1h_input_tokens")
        eph_1h = int(v_1h) if isinstance(v_1h, (int, float)) and v_1h > 0 else 0
        if cache_create == 0:
            v_5m = cc_detail.get("ephemeral_5m_input_tokens")
            eph_5m = int(v_5m) if isinstance(v_5m, (int, float)) and v_5m > 0 else 0
            cache_create = eph_1h + eph_5m
        cache_create_1h = eph_1h if eph_1h < cache_create else cache_create

    uncached_input = input_tokens - cached_within_input
    if uncached_input < 0:
        uncached_input = 0

    return _UsageCounts(
        input_tokens,
        uncached_input,
        output_tokens + thoughts_separate,
        tool,
        cache_create,
        cache_create_tokens,
        cache_create_1h,
        cache_read_separate,
        cached_within_input,
        fast,
        explicit_total,
    )


FAST_MODE_MULTIPLIER = 2.0

_RateTuple = tuple[float, float, float, float, float]


class _ResolvedRates(NamedTuple):
    """Per-MTok rates resolved once for a ``(model, usage_date)`` pair:
    ``(input, output, cache_read, cache_write, cache_write_1h)`` for base and long-prompt
    tiers, the prompt threshold that selects the long tier, and whether Anthropic fast-mode
    multiplication applies."""
    base: _RateTuple | None
    long: _RateTuple | None
    threshold: float
    is_claude: bool


def _extract_rates(prices: dict[str, float]) -> _RateTuple:
    input_rate = prices.get("input", 0.0)
    output_rate = prices.get("output", 0.0)
    cache_read_rate = prices.get("cache_read", input_rate)
    cache_write_rate = prices.get("cache_write", input_rate)
    cache_write_1h_rate = prices.get("cache_write_1h", cache_write_rate)
    return (input_rate, output_rate, cache_read_rate, cache_write_rate, cache_write_1h_rate)


def _lookup_prices(model: str | None, usage_date: str | None = None) -> dict[str, float]:
    """Look up per-MTok pricing for ``model``, falling back to its provider family default."""
    prices = _dated_pricing(model, usage_date)
    if not prices and model:
        prices = _family_default_pricing(model, usage_date)
    return prices


def _resolve_rates(model: str | None, usage_date: str | None = None) -> _ResolvedRates:
    """Resolve per-MTok base and long-context rates once for a ``(model, usage_date)`` pair."""
    prices = _lookup_prices(model, usage_date)
    if not prices:
        return _ResolvedRates(None, None, 0.0, False)
    base = _extract_rates(prices)
    threshold = float(prices.get("long_context_threshold") or 0.0)
    if threshold > 0.0:
        long_rates: _RateTuple | None = _extract_rates(prompt_tier_prices(prices, threshold + 1.0))
    else:
        long_rates = None
    return _ResolvedRates(base, long_rates, threshold, _provider_family_for_model(model) == "claude")


def _price_lanes(
    tier: _RateTuple,
    fast_claude: bool,
    uncached_input: int,
    output: int,
    tool: int,
    cache_create_1h: int,
    cache_create_5m: int,
    cache_read_separate: int,
    cached_within_input: int,
) -> tuple[float, float, float, float, float]:
    """Price the seven billed integer token lanes and return
    ``(total_cost, input_cost, output_cost, cache_read_cost, cache_write_cost)`` in USD.

    The seven lanes are added left-to-right in their exact historical order (never
    ``sum()``, which Python 3.12+ compensates by an ulp)."""
    input_rate, output_rate, cache_read_rate, cache_write_rate, cache_write_1h_rate = tier
    c0 = uncached_input * input_rate
    c1 = output * output_rate
    c2 = tool * input_rate
    c3 = cache_create_1h * cache_write_1h_rate
    c4 = cache_create_5m * cache_write_rate
    c5 = cache_read_separate * cache_read_rate
    c6 = cached_within_input * cache_read_rate

    # Anthropic fast mode (usage "speed": "fast") bills every lane at FAST_MODE_MULTIPLIER x
    # the standard rate, cache multipliers stacking on top (platform.claude.com pricing).
    # → tests/test_accounting.py::test_usage_cost_usd_claude_fast_mode_doubles_every_lane
    if fast_claude:
        c0 *= FAST_MODE_MULTIPLIER
        c1 *= FAST_MODE_MULTIPLIER
        c2 *= FAST_MODE_MULTIPLIER
        c3 *= FAST_MODE_MULTIPLIER
        c4 *= FAST_MODE_MULTIPLIER
        c5 *= FAST_MODE_MULTIPLIER
        c6 *= FAST_MODE_MULTIPLIER

    # Left-to-right addition in exact lane order — never sum() (Python 3.12+ compensates).
    total_scaled = c0 + c1 + c2 + c3 + c4 + c5 + c6
    return (
        total_scaled / 1_000_000.0,
        (c0 + c2) / 1_000_000.0,
        c1 / 1_000_000.0,
        (c5 + c6) / 1_000_000.0,
        (c3 + c4) / 1_000_000.0,
    )


def _split_from_lanes(
    rates: _ResolvedRates,
    *,
    is_long: bool,
    is_fast: bool,
    uncached_input: int,
    output: int,
    tool: int,
    cache_create_1h: int,
    cache_create_5m: int,
    cache_read_separate: int,
    cached_within_input: int,
    cache_create_tokens: int,
    unsplit_tokens: int = 0,
) -> UsageSplit:
    """Price pre-aggregated integer token lanes for one rate-and-bucket group.

    The seven billed lanes are added left-to-right in their exact historical order (never
    ``sum()``, which Python 3.12+ compensates by an ulp)."""
    in_tok = uncached_input + tool
    out_tok = output
    cr_tok = cache_read_separate + cached_within_input
    cw_tok = cache_create_tokens
    total_tokens = in_tok + out_tok + cr_tok + cw_tok + unsplit_tokens

    tier = rates.long if is_long and rates.long is not None else rates.base
    if tier is None:
        return UsageSplit(
            total_tokens,
            0.0,
            (in_tok, out_tok, cr_tok, cw_tok),
            (0.0, 0.0, 0.0, 0.0),
        )

    total_cost, in_cost, out_cost, cr_cost, cw_cost = _price_lanes(
        tier,
        is_fast and rates.is_claude,
        uncached_input,
        output,
        tool,
        cache_create_1h,
        cache_create_5m,
        cache_read_separate,
        cached_within_input,
    )
    return UsageSplit(
        total_tokens,
        total_cost,
        (in_tok, out_tok, cr_tok, cw_tok),
        (in_cost, out_cost, cr_cost, cw_cost),
    )


def _compute_costs(n: _UsageCounts, model: str | None,
                   usage_date: str | None = None) -> tuple[float, float, float, float, float]:
    """Compute ``(total_cost, input_cost, output_cost, cache_read_cost, cache_write_cost)``
    in USD for one request. The seven billed lanes are added left-to-right in their exact
    historical order (never ``sum()``, which Python 3.12+ compensates by an ulp) so
    ``usage_cost_usd`` and ``usage_split.cost`` stay bit-identical."""
    prices = _lookup_prices(model, usage_date)
    if not prices:
        return (0.0, 0.0, 0.0, 0.0, 0.0)

    # Prompt-length pricing (prompt_tier_prices): this ONE request's prompt is everything
    # it sent the model — fresh input + tool-use prompt + cache writes (breakdown-derived
    # too) + cache reads. Every provider's usage shape reduces to that sum:
    #   Anthropic (Claude): input_tokens, cache writes and cache reads are separate,
    #     additive counts.
    #   OpenAI (Codex) and xAI (Grok): input_tokens / prompt_tokens already include the
    #     cached tokens (cached_within_input), which are not added again.
    #   Gemini: `input` includes `cached`; the tool-use prompt adds on top.
    # Cached tokens count toward the prompt for every provider, Gemini and xAI included
    # (their pricing pages don't say): they are part of the prompt size each API reports.
    prices = prompt_tier_prices(prices, n.input + n.tool + n.cache_create + n.cache_read_separate)

    return _price_lanes(
        _extract_rates(prices),
        n.fast and _provider_family_for_model(model) == "claude",
        n.uncached_input,
        n.output,
        n.tool,
        n.cache_create_1h,
        n.cache_create - n.cache_create_1h,
        n.cache_read_separate,
        n.cached_within_input,
    )


def _type_tokens(n: _UsageCounts) -> tuple[int, int, int, int]:
    return (n.uncached_input + n.tool, n.output,
            n.cache_read_separate + n.cached_within_input, n.cache_create_tokens)


def usage_cost_usd(usage: Any, model: str | None, usage_date: str | None = None) -> float:
    """Compute USD cost for one assistant message's usage dict. ``usage_date`` is the
    message's ISO ``YYYY-MM-DD`` local day (None = today): a model on an introductory
    rate that has since ended bills the rate in force on that day.

    Recognises Anthropic-style (input_tokens/cache_creation/cache_read/output_tokens)
    and OpenAI/Gemini-style (input_tokens/cached_input_tokens/output_tokens/reasoning_output_tokens)
    breakdowns. Reasoning tokens are billed as output. Cache-read tokens are billed at the
    discounted cache-read rate; cache-creation/write at the higher write rate (Anthropic only).
    """
    if not isinstance(usage, dict):
        return 0.0
    return _compute_costs(_usage_counts(usage), model, usage_date)[0]


def usage_split(usage: Any, model: str | None, usage_date: str | None = None) -> UsageSplit:
    """One request's total tokens and cost, and both split by USAGE_TYPES — what the
    per-window summaries accumulate. ``cost`` equals usage_cost_usd and ``type_costs``
    add up to it; ``tokens`` equals usage_token_total.

    ``type_tokens`` add up to ``tokens`` unless the record's own total field is larger
    than its parts (observed: Codex events carrying only total_tokens); the summaries
    report that excess as unsplit rather than guess its type."""
    if not isinstance(usage, dict):
        return UsageSplit(0, 0.0, (0, 0, 0, 0), (0.0, 0.0, 0.0, 0.0))
    n = _usage_counts(usage)
    total_cost, in_cost, out_cost, cr_cost, cw_cost = _compute_costs(n, model, usage_date)
    in_tok = n.uncached_input + n.tool
    out_tok = n.output
    cr_tok = n.cache_read_separate + n.cached_within_input
    cw_tok = n.cache_create_tokens
    total = n.explicit_total
    if total is None:
        total = in_tok + out_tok + cr_tok + cw_tok
    return UsageSplit(
        total,
        total_cost,
        (in_tok, out_tok, cr_tok, cw_tok),
        (in_cost, out_cost, cr_cost, cw_cost),
    )


# Every usage key the readers look at (_usage_counts, _explicit_total); the rest of a usage
# dict is metadata the math skips (OpenAI's reasoning_output_tokens is already inside
# output_tokens). Kept beside its consumers.
# → tests/test_accounting.py::test_slim_usage_covers_every_key_the_readers_consume
_USAGE_SCALAR_FIELDS = frozenset({
    "input_tokens", "inputTokens", "promptTokenCount", "input",
    "output_tokens", "outputTokens", "candidatesTokenCount", "output",
    "tool", "tools", "toolTokens", "toolUsePromptTokenCount", "tool_use_prompt_token_count",
    "cache_creation_input_tokens", "cacheCreationInputTokens",
    "cache_read_input_tokens", "cacheReadInputTokens",
    "cached_input_tokens", "cachedInputTokens", "cachedContentTokenCount", "cached",
    "thoughtsTokenCount", "thoughts",
    "total_tokens", "totalTokens", "totalTokenCount", "total",
})
# usage_cost_usd reads the Anthropic 5m/1h split out of this nested dict.
_USAGE_CACHE_CREATION_FIELDS = frozenset({
    "ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens",
})
_CLAUDE_USAGE_SCALAR_FIELDS = frozenset({
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
})
_NON_CLAUDE_USAGE_SCALAR_FIELDS = _USAGE_SCALAR_FIELDS - _CLAUDE_USAGE_SCALAR_FIELDS
_NON_CLAUDE_USAGE_SCALAR_DISJOINT = _NON_CLAUDE_USAGE_SCALAR_FIELDS.isdisjoint


def _claude_usage_lanes(usage: Any) -> tuple[int, int, int, int, int, int, bool] | None:
    """Direct lane extraction for canonical Claude usage dicts.

    Returns ``(input_tokens, output_tokens, cache_create_1h, cache_create_5m,
    cache_read_separate, cache_create_tokens, fast)`` when ``usage`` is a dict
    carrying no non-Claude scalar aliases (shared ``_NON_CLAUDE_USAGE_SCALAR_FIELDS``
    guard), or ``None`` so callers fall back to ``_usage_counts`` / ``usage_split``.
    """
    if type(usage) is not dict and not isinstance(usage, dict):
        return None
    if not _NON_CLAUDE_USAGE_SCALAR_DISJOINT(usage):
        return None

    get = usage.get

    v = get("input_tokens")
    if type(v) is int:
        in_tok = v if v > 0 else 0
    elif v and isinstance(v, (int, float)) and v > 0:
        in_tok = int(v)
    else:
        in_tok = 0

    v = get("output_tokens")
    if type(v) is int:
        out_tok = v if v > 0 else 0
    elif v and isinstance(v, (int, float)) and v > 0:
        out_tok = int(v)
    else:
        out_tok = 0

    v = get("cache_creation_input_tokens")
    if type(v) is int:
        cc_tok = v if v > 0 else 0
    elif v and isinstance(v, (int, float)) and v > 0:
        cc_tok = int(v)
    else:
        cc_tok = 0

    v = get("cache_read_input_tokens")
    if type(v) is int:
        cr_tok = v if v > 0 else 0
    elif v and isinstance(v, (int, float)) and v > 0:
        cr_tok = int(v)
    else:
        cr_tok = 0

    cc_detail = get("cache_creation")
    if cc_detail is None:
        cc_1h = 0
        cc_5m = cc_tok
    elif type(cc_detail) is dict or isinstance(cc_detail, dict):
        v1 = cc_detail.get("ephemeral_1h_input_tokens")
        if type(v1) is int:
            eph_1h = v1 if v1 > 0 else 0
        elif v1 and isinstance(v1, (int, float)) and v1 > 0:
            eph_1h = int(v1)
        else:
            eph_1h = 0
        cc_total = cc_tok
        if cc_total == 0:
            v5 = cc_detail.get("ephemeral_5m_input_tokens")
            if type(v5) is int:
                eph_5m = v5 if v5 > 0 else 0
            elif v5 and isinstance(v5, (int, float)) and v5 > 0:
                eph_5m = int(v5)
            else:
                eph_5m = 0
            cc_total = eph_1h + eph_5m
        cc_1h = eph_1h if eph_1h < cc_total else cc_total
        cc_5m = cc_total - cc_1h
    else:
        cc_1h = 0
        cc_5m = cc_tok

    return (in_tok, out_tok, cc_1h, cc_5m, cr_tok, cc_tok, get("speed") == "fast")


def _copy_usage_extras(usage: dict[str, Any], out: dict[str, Any]) -> None:
    """Copy positive nested ``cache_creation`` fields and fast-mode flag into ``out``."""
    detail = usage.get("cache_creation")
    if isinstance(detail, dict):
        kept = {
            k: v for k, v in detail.items()
            if k in _USAGE_CACHE_CREATION_FIELDS and isinstance(v, (int, float)) and v > 0
        }
        if kept:
            out["cache_creation"] = kept
    if usage.get("speed") == "fast":
        out["speed"] = "fast"


def slim_usage(usage: Any) -> Any:
    """Project a provider usage dict onto only the fields the token/cost math reads.

    The parse caches under ~/.tallybar/cache/ store one record per assistant message for
    ALL time, and the summarizer re-applies its window on every refresh. Keeping the raw
    usage dict meant ~55% of a 52 MB claude_logs.json was metadata that is loaded, decoded
    into Python objects and re-serialised on every 5-minute refresh, and never read.

    Every consumer treats a missing key and a zero/negative key identically (each uses a
    ``v > 0`` guard), so non-positive values are dropped rather than stored. Non-dict input
    is returned unchanged.
    """
    if not isinstance(usage, dict):
        return usage
    out: dict[str, Any] = {
        k: v for k, v in usage.items()
        if k in _USAGE_SCALAR_FIELDS and isinstance(v, (int, float)) and v > 0
    }
    _copy_usage_extras(usage, out)
    return out


def slim_usage_if_nonzero(usage: Any) -> dict[str, Any] | None:
    """Single-pass ``slim_usage`` that returns ``None`` when no scalar token field is >= 1.

    Equivalent to checking ``usage_token_total(usage) <= 0`` before calling ``slim_usage``,
    without traversing ``usage.items()`` twice. Nested ``cache_creation`` fields alone and
    fractional floats below ``1`` do not count as nonzero tokens.
    """
    if not isinstance(usage, dict):
        return None
    out: dict[str, Any] = {}
    has_tokens = False
    scalar_fields = _USAGE_SCALAR_FIELDS
    for k, v in usage.items():
        if k in scalar_fields and isinstance(v, (int, float)) and v > 0:
            out[k] = v
            if v >= 1:
                has_tokens = True
    if not has_tokens:
        return None
    _copy_usage_extras(usage, out)
    return out


def slim_claude_usage_if_nonzero(usage: Any) -> dict[str, Any] | None:
    """Anthropic-specialized ``slim_usage_if_nonzero`` checking the four Claude scalar
    keys, ``cache_creation`` and ``speed`` directly; delegates to ``slim_usage_if_nonzero``
    if any non-Claude scalar alias is present."""
    if type(usage) is not dict and not isinstance(usage, dict):
        return None
    if not _NON_CLAUDE_USAGE_SCALAR_FIELDS.isdisjoint(usage):
        return slim_usage_if_nonzero(usage)
    out: dict[str, Any] = {}
    has_tokens = False
    v = usage.get("input_tokens")
    if v and (type(v) is int or isinstance(v, (int, float))) and v > 0:
        out["input_tokens"] = v
        if v >= 1:
            has_tokens = True
    v = usage.get("output_tokens")
    if v and (type(v) is int or isinstance(v, (int, float))) and v > 0:
        out["output_tokens"] = v
        if v >= 1:
            has_tokens = True
    v = usage.get("cache_creation_input_tokens")
    if v and (type(v) is int or isinstance(v, (int, float))) and v > 0:
        out["cache_creation_input_tokens"] = v
        if v >= 1:
            has_tokens = True
    v = usage.get("cache_read_input_tokens")
    if v and (type(v) is int or isinstance(v, (int, float))) and v > 0:
        out["cache_read_input_tokens"] = v
        if v >= 1:
            has_tokens = True
    if not has_tokens:
        return None
    detail = usage.get("cache_creation")
    if detail and (type(detail) is dict or isinstance(detail, dict)):
        kept: dict[str, Any] = {}
        e1 = detail.get("ephemeral_1h_input_tokens")
        if e1 and (type(e1) is int or isinstance(e1, (int, float))) and e1 > 0:
            kept["ephemeral_1h_input_tokens"] = e1
        e5 = detail.get("ephemeral_5m_input_tokens")
        if e5 and (type(e5) is int or isinstance(e5, (int, float))) and e5 > 0:
            kept["ephemeral_5m_input_tokens"] = e5
        if kept:
            out["cache_creation"] = kept
    if usage.get("speed") == "fast":
        out["speed"] = "fast"
    return out


def _explicit_total(usage: Any) -> int | None:
    if not isinstance(usage, dict):
        return None
    for key in ("total_tokens", "totalTokens", "totalTokenCount", "total"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    return None


def usage_token_total(usage: Any) -> int:
    total = _explicit_total(usage)
    if total is not None:
        return total
    in_val, out_val, cached_val = usage_token_breakdown(usage)
    return in_val + out_val + cached_val


def usage_token_total_and_breakdown(usage: Any) -> tuple[int, tuple[int, int, int]]:
    """``(total, (uncached_input, output, cached))`` computing the breakdown ONCE."""
    breakdown = usage_token_breakdown(usage)
    total = _explicit_total(usage)
    if total is None:
        total = breakdown[0] + breakdown[1] + breakdown[2]
    return total, breakdown


def usage_token_breakdown(usage: Any) -> tuple[int, int, int]:
    """(billable input, output incl. reasoning, cached) token counts for one
    message — mirrors how usage_cost_usd categorises tokens so the breakdown
    lanes add up to the cost. "cached" is cache reads + cache writes together;
    usage_split keeps the two apart."""
    if not isinstance(usage, dict):
        return (0, 0, 0)
    uncached_input, output, cache_read, cache_write = _type_tokens(_usage_counts(usage))
    return (uncached_input, output, cache_read + cache_write)


def cost_breakdown_line(month_in: int, month_out: int, month_cached: int) -> str:
    parts = []
    if month_in > 0:
        parts.append(f"Input {compact_token_count(month_in)}")
    if month_out > 0:
        parts.append(f"Output {compact_token_count(month_out)}")
    if month_cached > 0:
        parts.append(f"Cached {compact_token_count(month_cached)}")
    return " · ".join(parts)
