"""Parity and regression tests for the canonical Claude usage fast path."""
from __future__ import annotations

import datetime as dt
import math
from unittest.mock import patch

import pytest

from accounting import log_parsers as lp
from accounting import pricing
from providers import cost_history


def _expected_lanes_from_usage_counts(usage: dict) -> tuple[int, int, int, int, int, int, bool]:
    n = pricing._usage_counts(usage)
    return (
        n.uncached_input,
        n.output,
        n.cache_create_1h,
        n.cache_create - n.cache_create_1h,
        n.cache_read_separate,
        n.cache_create_tokens,
        n.fast,
    )


@pytest.mark.parametrize(
    "usage",
    [
        {},
        {"input_tokens": 1200, "output_tokens": 350},
        {
            "input_tokens": 1200,
            "output_tokens": 350,
            "cache_creation_input_tokens": 4000,
            "cache_read_input_tokens": 25000,
        },
        {
            "input_tokens": 0,
            "output_tokens": -5,
            "cache_creation_input_tokens": 0.0,
            "cache_read_input_tokens": -10.5,
        },
        {
            "input_tokens": 12.9,
            "output_tokens": 0.7,
            "cache_creation_input_tokens": 100.4,
            "cache_read_input_tokens": 250.99,
        },
        {
            "input_tokens": float("nan"),
            "output_tokens": None,
            "cache_creation_input_tokens": "100",
            "cache_read_input_tokens": [50],
        },
        {
            "input_tokens": True,
            "output_tokens": False,
            "cache_creation_input_tokens": True,
            "cache_read_input_tokens": False,
        },
        {
            "input_tokens": 500,
            "output_tokens": 100,
            "cache_creation_input_tokens": 8000,
            "cache_creation": {
                "ephemeral_1h_input_tokens": 6000,
                "ephemeral_5m_input_tokens": 2000,
            },
        },
        # Nested cache_creation fallback when top-level cache_creation_input_tokens is absent or 0
        {
            "input_tokens": 500,
            "output_tokens": 100,
            "cache_creation": {
                "ephemeral_1h_input_tokens": 1500,
                "ephemeral_5m_input_tokens": 500,
            },
        },
        {
            "input_tokens": 500,
            "output_tokens": 100,
            "cache_creation_input_tokens": 0,
            "cache_creation": {
                "ephemeral_1h_input_tokens": 120.8,
                "ephemeral_5m_input_tokens": 80.6,
            },
        },
        # Clamping when ephemeral_1h_input_tokens exceeds top-level cache_creation_input_tokens
        {
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_creation_input_tokens": 300,
            "cache_creation": {
                "ephemeral_1h_input_tokens": 500,
                "ephemeral_5m_input_tokens": 100,
            },
        },
        # Invalid/non-dict nested cache_creation
        {
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_creation_input_tokens": 300,
            "cache_creation": "not-a-dict",
        },
        {
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_creation": {
                "ephemeral_1h_input_tokens": -10,
                "ephemeral_5m_input_tokens": float("nan"),
            },
        },
        # Fast mode flag variants
        {"input_tokens": 1000, "output_tokens": 200, "speed": "fast"},
        {"input_tokens": 1000, "output_tokens": 200, "speed": "standard"},
        {"input_tokens": 1000, "output_tokens": 200, "speed": None},
        # Extra non-usage metadata keys (including advisor) still take fast path
        {
            "input_tokens": 1000,
            "output_tokens": 200,
            "service_tier": "standard",
            "advisor": [["claude-opus-4-5-20251101", {"input_tokens": 50, "output_tokens": 10}]],
        },
    ],
)
def test_claude_usage_lanes_matches_usage_counts_exactly(usage):
    got = pricing._claude_usage_lanes(usage)
    assert got is not None
    expected = _expected_lanes_from_usage_counts(usage)
    assert got == expected

    # Also verify bit-exact UsageSplit parity against pricing.usage_split
    in_tok, out_tok, cc_1h, cc_5m, cr_tok, cc_tok, fast = got
    model = "claude-sonnet-4-5-20250929"
    day_key = "2026-05-28"
    rates = pricing._resolve_rates(model, day_key)
    prompt = in_tok + cc_1h + cc_5m + cr_tok
    is_long = bool(rates.threshold and prompt > rates.threshold)
    split_fast = pricing._split_from_lanes(
        rates,
        is_long=is_long,
        is_fast=fast and rates.is_claude,
        uncached_input=in_tok,
        output=out_tok,
        tool=0,
        cache_create_1h=cc_1h,
        cache_create_5m=cc_5m,
        cache_read_separate=cr_tok,
        cached_within_input=0,
        cache_create_tokens=cc_tok,
        unsplit_tokens=0,
    )
    split_ref = pricing.usage_split(usage, model, day_key)
    assert split_fast == split_ref


@pytest.mark.parametrize("alias_key", sorted(pricing._NON_CLAUDE_USAGE_SCALAR_FIELDS))
def test_claude_usage_lanes_falls_back_on_every_non_claude_alias_key(alias_key):
    usage = {"input_tokens": 100, "output_tokens": 20, alias_key: 10}
    assert pricing._claude_usage_lanes(usage) is None


@pytest.mark.parametrize("bad_usage", [None, 0, 42, "tokens", ["input_tokens"], (1, 2)])
def test_claude_usage_lanes_falls_back_on_non_dict_inputs(bad_usage):
    assert pricing._claude_usage_lanes(bad_usage) is None


def test_accumulate_claude_records_fast_path_parity_with_fallback():
    now = dt.datetime(2026, 5, 28, 12, 0, 0, tzinfo=dt.UTC)
    t_today = int((now - dt.timedelta(minutes=30)).timestamp())
    t_week = int((now - dt.timedelta(days=3)).timestamp())
    t_month = int((now - dt.timedelta(days=20)).timestamp())
    quota_reset = now + dt.timedelta(hours=2)

    model_sonnet = "claude-sonnet-4-5-20250929"
    model_opus = "claude-opus-4-5-20251101"

    records = [
        # Canonical 7-element record (today, in quota)
        [
            {
                "input_tokens": 5000,
                "output_tokens": 1200,
                "cache_creation_input_tokens": 4000,
                "cache_read_input_tokens": 30000,
                "cache_creation": {"ephemeral_1h_input_tokens": 1500, "ephemeral_5m_input_tokens": 2500},
            },
            model_sonnet,
            t_today,
            1200,
            "proj-a",
            "/work/proj-a",
            "sess-1",
        ],
        # Canonical fast-mode + long-context (>200k) record
        [
            {
                "input_tokens": 120_000,
                "output_tokens": 3000,
                "cache_read_input_tokens": 110_000,
                "speed": "fast",
            },
            model_sonnet,
            t_today + 10,
            3000,
            "proj-a",
            "/work/proj-a",
            "sess-1",
        ],
        # Canonical 4-element record (no project/session attribution) with nested cache_creation fallback
        [
            {
                "input_tokens": 2000,
                "output_tokens": 400,
                "cache_creation": {"ephemeral_1h_input_tokens": 800, "ephemeral_5m_input_tokens": 200},
            },
            model_opus,
            t_week,
            400,
        ],
        # Canonical record with advisor sub-inference
        [
            {
                "input_tokens": 8000,
                "output_tokens": 900,
                "speed": "fast",
                "advisor": [
                    [model_opus, {"input_tokens": 20_000, "output_tokens": 1500, "cache_read_input_tokens": 5000}],
                    [None, {"input_tokens": 3000, "output_tokens": 200}],
                ],
            },
            model_sonnet,
            t_today + 20,
            900,
            "proj-b",
            "/work/proj-b",
            "sess-2",
        ],
        # Non-Claude alias keys (cached_input_tokens + total_tokens with positive unsplit)
        [
            {
                "input_tokens": 1000,
                "cached_input_tokens": 400,
                "output_tokens": 200,
                "total_tokens": 1500,
            },
            model_sonnet,
            t_month,
            200,
            "proj-a",
            "/work/proj-a",
            "sess-3",
        ],
        # Non-Claude alias with negative unsplit (explicit_total < typed_total)
        [
            {
                "input_tokens": 1000,
                "output_tokens": 500,
                "total_tokens": 800,
            },
            model_sonnet,
            t_month + 5,
            500,
            "proj-a",
            "/work/proj-a",
            "sess-3",
        ],
        # Non-dict usage entry
        [
            None,
            model_sonnet,
            t_month + 10,
            0,
            "proj-a",
            "/work/proj-a",
            "sess-3",
        ],
    ]

    acc_fast = lp._SummaryAccumulator(now, quota_reset_at=quota_reset, include_block_samples=True)
    lp._accumulate_claude_records(acc_fast, records)
    summary_fast = acc_fast.build("local-claude-logs")

    acc_ref = lp._SummaryAccumulator(now, quota_reset_at=quota_reset, include_block_samples=True)
    with patch.object(lp, "_claude_usage_lanes", return_value=None):
        lp._accumulate_claude_records(acc_ref, records)
    summary_ref = acc_ref.build("local-claude-logs")

    assert summary_fast == summary_ref


def test_accumulate_claude_records_does_not_call_usage_counts_for_canonical_records():
    now = dt.datetime(2026, 5, 28, 12, 0, 0, tzinfo=dt.UTC)
    t_now = int((now - dt.timedelta(minutes=5)).timestamp())
    records = [
        [
            {
                "input_tokens": 1500,
                "output_tokens": 400,
                "cache_creation_input_tokens": 2000,
                "cache_read_input_tokens": 10000,
                "cache_creation": {"ephemeral_1h_input_tokens": 500, "ephemeral_5m_input_tokens": 1500},
                "speed": "fast",
            },
            "claude-sonnet-4-5-20250929",
            t_now,
            400,
            "proj",
            "/work/proj",
            "sess-1",
        ],
        [
            {"input_tokens": 500, "output_tokens": 100},
            "claude-opus-4-5-20251101",
            t_now + 60,
            100,
        ],
    ]

    acc = lp._SummaryAccumulator(now)
    with patch.object(lp, "_usage_counts", side_effect=AssertionError("_usage_counts must not be called")):
        lp._accumulate_claude_records(acc, records)
    summary = acc.build("local-claude-logs")
    assert summary["tokens30d"] == 1500 + 400 + 2000 + 10000 + 500 + 100
    assert math.isfinite(summary["cost30d"]) and summary["cost30d"] > 0.0


def test_iter_claude_cached_records_fast_path_parity_and_no_usage_counts():
    t_day = int(dt.datetime(2026, 5, 28, 10, 15, 0).timestamp())
    model_sonnet = "claude-sonnet-4-5-20250929"
    model_opus = "claude-opus-4-5-20251101"

    canonical_records = [
        [
            {
                "input_tokens": 4000,
                "output_tokens": 800,
                "cache_creation_input_tokens": 3000,
                "cache_read_input_tokens": 15000,
                "cache_creation": {"ephemeral_1h_input_tokens": 1000, "ephemeral_5m_input_tokens": 2000},
                "speed": "fast",
            },
            model_sonnet,
            t_day,
            800,
        ],
        [
            {"input_tokens": 150_000, "output_tokens": 2000, "cache_read_input_tokens": 80_000},
            model_sonnet,
            t_day + 30,
            2000,
        ],
    ]

    mixed_records = [
        *canonical_records,
        [
            {
                "input_tokens": 2000,
                "output_tokens": 300,
                "advisor": [[model_opus, {"input_tokens": 5000, "output_tokens": 500}]],
            },
            model_sonnet,
            t_day + 60,
            300,
        ],
        [
            {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 700},
            model_sonnet,
            t_day + 90,
            500,
        ],
        [
            None,
            model_sonnet,
            t_day + 120,
            0,
        ],
    ]

    # Regression: canonical records do not invoke _usage_counts
    with (
        patch.object(lp, "_ClaudeLogStore"),
        patch.object(cost_history, "_iter_claude_store_states", return_value=[]),
        patch.object(lp, "_fold_claude_states", return_value=(canonical_records, 0)),
        patch.object(cost_history, "_usage_counts", side_effect=AssertionError("_usage_counts must not be called")),
    ):
        rows_canon = cost_history._iter_claude_cached_records(dt.date(2026, 5, 1), dt.date(2026, 5, 31))
    assert len(rows_canon) == 2

    # Parity: mixed records match forced fallback exactly
    with (
        patch.object(lp, "_ClaudeLogStore"),
        patch.object(cost_history, "_iter_claude_store_states", return_value=[]),
        patch.object(lp, "_fold_claude_states", return_value=(mixed_records, 0)),
    ):
        rows_fast = cost_history._iter_claude_cached_records(dt.date(2026, 5, 1), dt.date(2026, 5, 31))

    with (
        patch.object(lp, "_ClaudeLogStore"),
        patch.object(cost_history, "_iter_claude_store_states", return_value=[]),
        patch.object(lp, "_fold_claude_states", return_value=(mixed_records, 0)),
        patch.object(cost_history, "_claude_usage_lanes", return_value=None),
    ):
        rows_ref = cost_history._iter_claude_cached_records(dt.date(2026, 5, 1), dt.date(2026, 5, 31))

    assert rows_fast == rows_ref
