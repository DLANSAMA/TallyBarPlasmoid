import pytest
import datetime as dt
import json
import re
import os
import time
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"))

import accounting

def test_compact_token_count():
    assert accounting.compact_token_count(0) == "0"
    assert accounting.compact_token_count(150) == "150"
    assert accounting.compact_token_count(1000) == "1K"
    assert accounting.compact_token_count(15400) == "15K"
    assert accounting.compact_token_count(99999) == "100K"
    assert accounting.compact_token_count(1200000) == "1.2M"
    assert accounting.compact_token_count(15400000) == "15.4M"
    assert accounting.compact_token_count(1500000000) == "1.5B"
    for tier, suffix in ((10**6, "M"), (10**9, "B"), (10**12, "T")):
        assert accounting.compact_token_count(tier * 1125 // 1000) == f"1.13{suffix}"
        assert accounting.compact_token_count(tier * 12250 // 1000) == f"12.3{suffix}"


def test_compact_token_count_fixed_point_at_1e12_does_not_recurse():
    """999_500_000_000 rounds to n=1000 at the "B" tier and carries into "T", the largest
    unit. Past it there is nowhere to carry: 1000T would round-trip to the SAME value (a
    numeric fixed point), so the top tier formats directly instead of recursing."""
    assert accounting.compact_token_count(999_500_000_000) == "1T"
    assert accounting.compact_token_count(10**12) == "1T"
    assert accounting.compact_token_count(5_000_000_000_000) == "5T"
    assert accounting.compact_token_count(10**18) == "1000000T"

def test_exact_usd():
    assert accounting.exact_usd(0.0) == "$0.00"
    assert accounting.exact_usd(123.456) == "$123.46"
    assert accounting.exact_usd(1234.56) == "$1,234.56"
    assert accounting.exact_usd(-10.0) == "$0.00"

def test_compact_usd():
    assert accounting.compact_usd(0.0) == "$0.00"
    assert accounting.compact_usd(0.0015) == "$0.0015"
    assert accounting.compact_usd(0.15) == "$0.15"
    assert accounting.compact_usd(5.5) == "$5.50"
    assert accounting.compact_usd(150.0) == "$150"
    assert accounting.compact_usd(1234.56) == "$1,235"
    assert accounting.compact_usd(-5.0) == "$0.00"

def test_usage_cost_usd_anthropic():
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = {"input": 3.00, "output": 15.00, "cache_write": 3.75, "cache_read": 0.30}
        usage = {
            "input_tokens": 100000,
            "output_tokens": 5000,
            "cache_read_input_tokens": 50000,
            "cache_creation_input_tokens": 20000
        }
        cost = accounting.usage_cost_usd(usage, "claude-sonnet-4")
        # Anthropic reports input_tokens, cache_creation_input_tokens and
        # cache_read_input_tokens as SEPARATE, additive buckets (input_tokens
        # already EXCLUDES the cache tokens), so each is billed at its own rate:
        #   100000*3.00 + 5000*15.00 + 20000*3.75 + 50000*0.30 = 465000 -> $0.465.
        assert pytest.approx(cost, 1e-6) == 0.465

def test_usage_cost_usd_anthropic_1h_cache_write():
    # Anthropic bills 1-HOUR cache writes at 2x input ($10/MTok for Opus 4.8) and
    # 5-minute writes at 1.25x ($6.25). The flat cache_creation_input_tokens count is
    # split by the nested cache_creation.ephemeral_1h/5m breakdown and each portion
    # billed at its own rate.
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = {"input": 5.00, "output": 25.00,
                                     "cache_write": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50}
        usage = {
            "input_tokens": 10000, "output_tokens": 2000,
            "cache_read_input_tokens": 40000,
            "cache_creation_input_tokens": 30000,
            "cache_creation": {"ephemeral_1h_input_tokens": 18000,
                               "ephemeral_5m_input_tokens": 12000},
        }
        cost = accounting.usage_cost_usd(usage, "claude-opus-4-8")
        # 10000*5 + 2000*25 + 18000*10 + 12000*6.25 + 40000*0.50
        #  = 50000 + 50000 + 180000 + 75000 + 20000 = 375000 -> $0.375.
        assert pytest.approx(cost, 1e-6) == 0.375

def test_usage_cost_usd_cache_write_flat_without_breakdown():
    # No cache_creation breakdown (older logs / non-Anthropic) -> all cache-creation
    # billed at the flat 5m rate. Guards that the 1h split is inert without the field.
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = {"input": 5.00, "output": 25.00,
                                     "cache_write": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50}
        usage = {"input_tokens": 10000, "output_tokens": 2000,
                 "cache_creation_input_tokens": 30000}
        cost = accounting.usage_cost_usd(usage, "claude-opus-4-8")
        # 10000*5 + 2000*25 + 30000*6.25 = 50000 + 50000 + 187500 = 287500 -> $0.2875
        assert pytest.approx(cost, 1e-6) == 0.2875

def test_usage_cost_usd_1h_breakdown_clamped_to_cache_create():
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = {"input": 5.00, "output": 25.00,
                                     "cache_write": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50}
        usage = {"input_tokens": 0, "output_tokens": 0,
                 "cache_creation_input_tokens": 1000,
                 "cache_creation": {"ephemeral_1h_input_tokens": 999999}}
        cost = accounting.usage_cost_usd(usage, "claude-opus-4-8")
        # all 1000 (clamped) @ 10.00 -> $0.01, never 999999 @ 10.00.
        assert pytest.approx(cost, 1e-6) == 0.01

def test_usage_cost_usd_1h_breakdown_without_flat_field_is_derived():
    # Defensive: a record carrying ONLY the nested breakdown (no flat
    # cache_creation_input_tokens) must still bill — the volume is derived from
    # ephemeral_1h + ephemeral_5m so the cache-write tokens aren't silently dropped to $0.
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = {"input": 5.00, "output": 25.00,
                                     "cache_write": 6.25, "cache_write_1h": 10.00, "cache_read": 0.50}
        usage = {"input_tokens": 0, "output_tokens": 0,
                 "cache_creation": {"ephemeral_1h_input_tokens": 18000,
                                    "ephemeral_5m_input_tokens": 12000}}
        cost = accounting.usage_cost_usd(usage, "claude-opus-4-8")
        # 18000 @ 10.00 (1h) + 12000 @ 6.25 (5m) = 180000 + 75000 = 255000 -> $0.255.
        # Without the fallback this would be $0 (cache_create == 0).
        assert pytest.approx(cost, 1e-6) == 0.255

_HAIKU_5_5_PRICES = {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_write_1h": 0.20,
                     "cache_read": 0.01, "long_context_threshold": 100_000.0, "long_input": 0.50,
                     "long_output": 2.50, "long_cache_write": 0.625, "long_cache_write_1h": 1.00,
                     "long_cache_read": 0.05}

def test_usage_cost_usd_long_prompt_bills_the_whole_request_at_the_tier_rates():
    # Claude Haiku 5.5 bills 5x once the prompt passes 100K tokens; the prompt is fresh
    # input + cache writes + cache reads: 1_000 + 30_000 + 70_000 = 101_000 here, so
    # every component, output included, bills at its long-context rate.
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = dict(_HAIKU_5_5_PRICES)
        usage = {"input_tokens": 1_000, "output_tokens": 2_000,
                 "cache_read_input_tokens": 70_000,
                 "cache_creation_input_tokens": 30_000,
                 "cache_creation": {"ephemeral_1h_input_tokens": 10_000,
                                    "ephemeral_5m_input_tokens": 20_000}}
        cost = accounting.usage_cost_usd(usage, "claude-haiku-5-5")
        # 1000*0.50 + 2000*2.50 + 10000*1.00 + 20000*0.625 + 70000*0.05
        #  = 500 + 5000 + 10000 + 12500 + 3500 = 31500 -> $0.0315
        assert pytest.approx(cost, 1e-6) == 0.0315
        # The memoized catalog entry must not be rewritten in place.
        assert mock_pricing.return_value == _HAIKU_5_5_PRICES

def test_usage_cost_usd_prompt_at_the_threshold_stays_on_the_base_rates():
    # "Over 100,000 tokens": a prompt of exactly 100_000 still bills the base tier.
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = dict(_HAIKU_5_5_PRICES)
        usage = {"input_tokens": 1_000, "output_tokens": 2_000,
                 "cache_read_input_tokens": 69_000,
                 "cache_creation_input_tokens": 30_000}
        cost = accounting.usage_cost_usd(usage, "claude-haiku-5-5")
        # 1000*0.10 + 2000*0.50 + 30000*0.125 + 69000*0.01
        #  = 100 + 1000 + 3750 + 690 = 5540 -> $0.00554
        assert pytest.approx(cost, 1e-6) == 0.00554

def test_usage_cost_usd_long_prompt_counts_breakdown_only_cache_writes():
    # A record with only the nested cache_creation breakdown still counts those writes
    # toward the prompt size: 1_000 + 40_000 + 60_000 = 101_000 -> long tier.
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = dict(_HAIKU_5_5_PRICES)
        usage = {"input_tokens": 1_000, "output_tokens": 0,
                 "cache_creation": {"ephemeral_1h_input_tokens": 40_000,
                                    "ephemeral_5m_input_tokens": 60_000}}
        cost = accounting.usage_cost_usd(usage, "claude-haiku-5-5")
        # 1000*0.50 + 40000*1.00 + 60000*0.625 = 500 + 40000 + 37500 = 78000 -> $0.078
        assert pytest.approx(cost, 1e-6) == 0.078

def test_usage_cost_usd_openai():
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = {"input": 2.50, "output": 15.00, "cache_read": 0.25}
        usage = {
            "input_tokens": 100000,
            "cached_input_tokens": 40000,
            "output_tokens": 5000
        }
        cost = accounting.usage_cost_usd(usage, "gpt-5")
        assert pytest.approx(cost, 1e-6) == 0.235

def test_usage_token_total_and_breakdown():
    usage = {
        "input_tokens": 100000,
        "cached_input_tokens": 40000,
        "output_tokens": 5000,
        "thoughts": 1000,
        "cache_creation_input_tokens": 10000,
        "cache_read_input_tokens": 20000
    }
    uncached, output, cached = accounting.usage_token_breakdown(usage)
    assert uncached == 60000   # input_tokens(100000) - cached subset(40000)
    assert output == 6000      # Gemini "thoughts" are SEPARATE from output: 5000 + 1000
    assert cached == 70000     # cached_input_tokens(40000) + cache_creation(10000) + cache_read(20000)

    total = accounting.usage_token_total(usage)
    assert total == 136000

def test_usage_cost_and_breakdown_with_tool_tokens():
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = {
            "input": 2.00,
            "output": 10.00,
            "cache_read": 0.20
        }
        usage = {
            "input_tokens": 100000,
            "cached_input_tokens": 30000,
            "output_tokens": 4000,
            "tool": 5000,
            "thoughts": 1000
        }
        uncached, output, cached = accounting.usage_token_breakdown(usage)
        assert uncached == 75000   # (input 100000 - cached 30000) + tool 5000
        assert output == 5000      # output 4000 + separate thoughts 1000
        assert cached == 30000

        cost = accounting.usage_cost_usd(usage, "mock-model")
        # Gemini: tool tokens are SEPARATE (additive, input-rate) and thoughts are
        # SEPARATE (additive, output-rate) — neither is a subset of input/output:
        #   70000*2.00 + (4000+1000)*10.00 + 5000*2.00 + 30000*0.20 = 206000 -> $0.206.
        assert pytest.approx(cost, 1e-6) == 0.206

        total = accounting.usage_token_total(usage)
        assert total == 110000

def test_usage_token_total_and_breakdown_helper_matches_separate_calls():
    # The combined helper must be behaviour-identical to calling usage_token_total()
    # and usage_token_breakdown() separately, INCLUDING the case where an explicit
    # total field is present and does NOT equal the breakdown sum (OpenAI-style records
    # carry total_tokens where cached ⊂ prompt, so the sum can legitimately differ).
    explicit_mismatch = {
        "total_tokens": 99999,   # deliberately inconsistent with the breakdown below
        "input_tokens": 10000,
        "output_tokens": 2000,
    }
    total, breakdown = accounting.usage_token_total_and_breakdown(explicit_mismatch)
    assert total == 99999                      # explicit field wins over the breakdown sum
    assert breakdown == (10000, 2000, 0)
    assert total == accounting.usage_token_total(explicit_mismatch)
    assert breakdown == accounting.usage_token_breakdown(explicit_mismatch)

    # No explicit total (Anthropic-style) -> total falls back to the breakdown sum.
    no_total = {"input_tokens": 100000, "output_tokens": 5000, "cache_read_input_tokens": 20000}
    total, breakdown = accounting.usage_token_total_and_breakdown(no_total)
    assert breakdown == (100000, 5000, 20000)
    assert total == 125000
    assert total == accounting.usage_token_total(no_total)
    assert breakdown == accounting.usage_token_breakdown(no_total)

    assert accounting.usage_token_total_and_breakdown(None) == (0, (0, 0, 0))
    assert accounting.usage_token_total(None) == 0
    assert accounting.usage_token_breakdown(None) == (0, 0, 0)


def test_empty_weekly_and_monthly_buckets():
    current = dt.datetime(2026, 5, 27, 12, 0, 0, tzinfo=dt.UTC)
    weekly = accounting.empty_weekly_token_buckets(current)
    assert len(weekly) == 7
    assert "2026-05-27" in weekly
    assert weekly["2026-05-27"]["day"] == "Wed"

    monthly = accounting.empty_monthly_token_buckets(current)
    assert len(monthly) == 42
    assert monthly["2026-05-01"]["inMonth"] is True
    assert monthly["2026-06-01"]["inMonth"] is False

def test_codex_credit_balance():
    rate_limits = {
        "credits": {
            "balance": 1500.0,
            "currency": "credits"
        }
    }
    res = accounting.codex_credit_balance(rate_limits)
    assert res is not None
    assert res["label"] == "Credits"
    assert res["amount"] == 1500.0
    assert res["currency"] == "credits"
    assert "Credits: 2K available" in res["detail"]

def test_antigravity_user_tier():
    data = {
        "userStatus": {
            "userTier": {
                "name": "Google AI Ultra Premium",
                "id": "g1-ultra-tier"
            }
        }
    }
    assert accounting.antigravity_user_tier(data) == "Google AI Ultra Premium"
    assert accounting.antigravity_user_tier({"userStatus": {"userTier": {"id": "g1-ultra-tier"}}}) == "Google AI Ultra"
    assert accounting.antigravity_user_tier({"userStatus": {"userTier": {"id": "g1-plus-tier"}}}) == "Google AI Plus"
    assert accounting.antigravity_user_tier({"userStatus": {"userTier": {"id": "g1-pro-tier"}}}) == "Google AI Pro"
    assert accounting.antigravity_user_tier(None) == ""

def test_antigravity_credit_state():
    data = {
        "userStatus": {
            "planStatus": {
                "availablePromptCredits": 50000,
                "availableFlowCredits": 10000,
                "planInfo": {
                    "monthlyPromptCredits": 100000,
                    "monthlyFlowCredits": 20000
                }
            }
        }
    }
    balance, limit = accounting.antigravity_credit_state(data)
    assert balance is not None
    assert balance["amount"] == 60000
    assert limit is not None
    assert limit["percent"] == 50.0


def test_antigravity_credit_state_orphan_available_excluded():
    # flow_limit=None → flow pool excluded from limit math; only prompt pool contributes.
    # prompt_avail=500, prompt_limit=50000 → used=49500, pct≈99.0%.
    # flow_avail=100 is NOT netted against prompt_limit (that would give 98.8%).
    data = {
        "userStatus": {
            "planStatus": {
                "availablePromptCredits": 500,
                "availableFlowCredits": 100,
                "planInfo": {
                    "monthlyPromptCredits": 50000,
                    # monthlyFlowCredits intentionally absent → flow_limit=None
                }
            }
        }
    }
    balance, limit = accounting.antigravity_credit_state(data)
    assert balance is not None
    # Balance shows all available credits for display purposes.
    assert balance["amount"] == 600  # 500 + 100
    assert limit is not None
    assert limit["percent"] == pytest.approx(99.0, rel=1e-3)   # 49500/50000
    assert limit["used"] == pytest.approx(49500.0, rel=1e-6)
    assert limit["limit"] == pytest.approx(50000.0, rel=1e-6)


def test_antigravity_credit_state_both_pools_complete():
    # Both pools have valid available + limit — blended math unchanged.
    data = {
        "userStatus": {
            "planStatus": {
                "availablePromptCredits": 50000,
                "availableFlowCredits": 10000,
                "planInfo": {
                    "monthlyPromptCredits": 100000,
                    "monthlyFlowCredits": 20000,
                }
            }
        }
    }
    balance, limit = accounting.antigravity_credit_state(data)
    assert balance is not None
    assert balance["amount"] == 60000
    assert limit is not None
    assert limit["percent"] == pytest.approx(50.0, rel=1e-3)   # 60000 used of 120000


def test_enrich_ui_formatting():
    providers = {
        "claude": {
            "limits": [
                {
                    "label": "Session",
                    "percent": 45.54,
                    "detailText": "Raw detail"
                },
                {
                    "label": "Credits",
                    "unit": "USD",
                    "used": 10.0,
                    "limit": 100.0,
                    "percent": 10.0
                }
            ],
            "creditBalance": {
                "amount": 25.0,
                "currency": "USD",
                "detail": "Credits: $25.00 available"
            }
        }
    }
    accounting.enrich_ui_formatting(providers)

    claude = providers["claude"]
    assert claude["formattedExtraUsageDetail"] == "Credits: $25.00 available"

    limits = claude["limits"]
    assert limits[0]["isExtraUsage"] is False
    assert limits[0]["formattedUsedText"] == "46% used"

    assert limits[1]["isExtraUsage"] is True
    assert limits[1]["formattedUsedText"] == "10% used"


# Pricing is patched to a flat $10/MTok so each expected dollar value pins one
# per-provider accounting rule.

_FLAT_PRICES = {"input": 10.0, "output": 10.0, "cache_write": 10.0, "cache_read": 10.0}
_NOW = dt.datetime(2026, 5, 28, 12, 0, 0, tzinfo=dt.UTC)


def test_local_claude_token_summary(tmp_path):
    # Anthropic shape: input_tokens EXCLUDES the cache buckets (they are additive).
    rec = {
        "type": "assistant",
        "timestamp": _NOW.isoformat(),
        "requestId": "r1",
        "message": {"model": "claude-sonnet-4", "usage": {
            "input_tokens": 100000, "output_tokens": 5000,
            "cache_creation_input_tokens": 20000, "cache_read_input_tokens": 50000}},
    }
    proj = tmp_path / "proj"
    proj.mkdir()
    # The SAME requestId twice must be de-duplicated (counted once).
    (proj / "session.jsonl").write_text(json.dumps(rec) + "\n" + json.dumps(rec) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW)

    assert summary is not None
    assert summary["source"] == "local-claude-logs"
    # (100000 + 5000 + 20000 + 50000) * 10 / 1e6 = $1.75.
    assert "Today: $1.75" in summary["today"]
    assert "175K tok" in summary["today"]
    # The single record is today, so "Last 7 days" (sum of the daily buckets) matches it.
    assert "Last 7 days: $1.75" in summary["last7Days"]
    assert "175K tok" in summary["last7Days"]


def test_local_claude_summary_uses_final_streamed_output(tmp_path):
    # Claude streams one jsonl line per content block: same requestId, CONSTANT
    # input/cache, but output_tokens grows from a partial first value to the final
    # (stop_reason-bearing) line. The summary must bill the FINAL (largest) output,
    # not the first-seen partial — else output (and volume) is undercounted ~20%.
    base_usage = {"input_tokens": 100000, "cache_creation_input_tokens": 20000,
                  "cache_read_input_tokens": 50000}
    partial = {"type": "assistant", "timestamp": _NOW.isoformat(), "requestId": "r1",
               "message": {"model": "claude-sonnet-4",
                           "usage": {**base_usage, "output_tokens": 5}}}
    final = {"type": "assistant", "timestamp": _NOW.isoformat(), "requestId": "r1",
             "stop_reason": "end_turn",
             "message": {"model": "claude-sonnet-4",
                         "usage": {**base_usage, "output_tokens": 5000}}}
    proj = tmp_path / "proj"
    proj.mkdir()
    # Partial line FIRST, final line second (real streaming order).
    (proj / "session.jsonl").write_text(
        json.dumps(partial) + "\n" + json.dumps(final) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW)

    assert summary is not None
    # Final output 5000 billed (input/cache counted once):
    #   (100000 + 5000 + 20000 + 50000) * 10 / 1e6 = $1.75 ; 175K tok.
    assert "Today: $1.75" in summary["today"]
    assert "175K tok" in summary["today"]


def _cc_line(request_id, uuid, out, content, stop_reason=None, details=False):
    """One Claude Code transcript line: one content block of one streamed message."""
    usage = {"input_tokens": 10, "cache_read_input_tokens": 1000, "output_tokens": out}
    if details:
        usage["output_tokens_details"] = {"thinking_tokens": 0}
    return json.dumps({
        "type": "assistant", "timestamp": _NOW.isoformat(), "requestId": request_id,
        "uuid": uuid, "version": "2.1.284",
        "message": {"model": "claude-opus-5-5", "stop_reason": stop_reason,
                    "usage": usage, "content": content},
    }) + "\n"


def _write_subagent_fixture(root):
    """A main session plus two subagent transcripts (one nested under workflows/).

    stale (subagent): a tool-call message Claude Code 2.1.284 logged with only its
      start-of-message usage — every line has stop_reason null, no output_tokens_details
      and output_tokens 5. Visible output: 600 chars of text + a 400-char tool input
      (compact JSON) = 1000 chars -> estimated at 250 output tokens. Its text line is
      written twice (same uuid) and must count once.
    final (subagent): a partial line, then the end_turn line with real usage (50). Its
      4000 visible chars must NOT replace the logged figure.
    main: a main-session message shaped exactly like the stale one (4000 visible chars,
      output 7). Main-session transcripts are never estimated.
    """
    text_block = [{"type": "text", "text": "t" * 600}]
    tool_block = [{"type": "tool_use", "id": "toolu_1", "name": "Bash",
                   "input": {"command": "a" * 386}}]          # '{"command":"' + 386 + '"}' = 400
    session = root / "proj" / "sess-1"
    workflow = session / "subagents" / "workflows" / "wf-1"
    workflow.mkdir(parents=True)
    (workflow / "agent-a1.jsonl").write_text(
        _cc_line("req_stale", "u-text", 5, text_block)
        + _cc_line("req_stale", "u-text", 5, text_block)
        + _cc_line("req_stale", "u-tool", 5, tool_block), encoding="utf-8")
    (session / "subagents" / "agent-b1.jsonl").write_text(
        _cc_line("req_final", "u-b1", 3, [{"type": "text", "text": "b" * 4000}])
        + _cc_line("req_final", "u-b2", 50, [], stop_reason="end_turn", details=True),
        encoding="utf-8")
    (root / "proj" / "sess-1.jsonl").write_text(
        _cc_line("req_main", "u-m1", 7, [{"type": "text", "text": "m" * 4000}]), encoding="utf-8")


def test_subagent_output_estimated_when_no_line_carries_final_usage(tmp_path):
    _write_subagent_fixture(tmp_path)
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW,
                                                        cache_dir=None)
    assert summary is not None
    # main 10+1000+7 + stale 10+1000+250 (estimated) + final 10+1000+50 = 3337 tokens.
    # Without the estimate the stale message bills output 5: 3092 tokens.
    assert summary["tokens30d"] == 3337
    assert summary["cost30d"] == pytest.approx(3337 * 10 / 1e6)
    assert summary["breakdown"] == "Input 30 · Output 307 · Cached 3K"
    # Only the estimated part is flagged: 250 estimated - 5 logged.
    assert summary["estimatedOutputTokens"] == 245


def test_subagent_estimate_survives_the_incremental_parse_cache(tmp_path):
    _write_subagent_fixture(tmp_path)
    cache = tmp_path / "cache"
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        truth = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW, cache_dir=None)
        cold = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW, cache_dir=cache)
        warm = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW, cache_dir=cache)
    assert cold == truth and warm == truth


def test_main_session_and_final_lines_carry_no_estimate_fields(tmp_path):
    _write_subagent_fixture(tmp_path)
    main = _lp._parse_claude_file(tmp_path / "proj" / "sess-1.jsonl")
    assert [set(r) for r in main] == [{"t", "m", "u", "r"}]
    sub = _lp._parse_claude_file(tmp_path / "proj" / "sess-1" / "subagents" / "agent-b1.jsonl")
    assert sub[0]["v"] == 4000 and sub[0]["i"] == "u-b1" and "f" not in sub[0]
    assert sub[1]["f"] == 1 and "v" not in sub[1]


@pytest.mark.parametrize("stop_reason, details", [("tool_use", False), (None, True)])
def test_either_final_marker_disables_the_estimate(tmp_path, stop_reason, details):
    """Older Claude Code logged stop_reason without output_tokens_details; either marker
    on any line means the logged output is real."""
    agents = tmp_path / "proj" / "sess" / "subagents"
    agents.mkdir(parents=True)
    (agents / "agent-c.jsonl").write_text(
        _cc_line("req_c", "u-c1", 4, [{"type": "text", "text": "c" * 4000}])
        + _cc_line("req_c", "u-c2", 4, [], stop_reason=stop_reason, details=details),
        encoding="utf-8")
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW, cache_dir=None)
    assert summary["tokens30d"] == 10 + 1000 + 4
    assert "estimatedOutputTokens" not in summary


def _fork_line(msg_id, uuid, cache_read, out, request_id=None):
    """A transcript line as Claude Code writes it; a forked session's copy has no requestId."""
    rec = {"type": "assistant", "timestamp": _NOW.isoformat(), "uuid": uuid,
           "message": {"id": msg_id, "model": "claude-opus-5-5", "stop_reason": None,
                       "usage": {"input_tokens": 10, "cache_read_input_tokens": cache_read,
                                 "output_tokens": out},
                       "content": [{"type": "text", "text": "x"}]}}
    if request_id:
        rec["requestId"] = request_id
    return json.dumps(rec) + "\n"


def test_requestid_less_messages_and_their_copies_count_once(tmp_path):
    """Some transcripts carry no requestId on any line, and some of them repeat another
    session's messages. Every content-block line of a
    message shares the message id, so each message must count exactly once."""
    proj = tmp_path / "proj"
    proj.mkdir()
    # Parent: message A, two content-block lines, with requestId.
    (proj / "parent.jsonl").write_text(
        _fork_line("msg_A", "u-a1", 1000, 40, request_id="req_A")
        + _fork_line("msg_A", "u-a2", 1000, 40, request_id="req_A"), encoding="utf-8")
    # No requestId anywhere: message A repeated, then message B in three lines.
    (proj / "fork.jsonl").write_text(
        _fork_line("msg_A", "u-a1", 1000, 40) + _fork_line("msg_A", "u-a2", 1000, 40)
        + _fork_line("msg_B", "u-b1", 2000, 60) + _fork_line("msg_B", "u-b2", 2000, 60)
        + _fork_line("msg_B", "u-b3", 2000, 60), encoding="utf-8")
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW, cache_dir=None)
    # A: 10 + 1000 + 40 = 1050 once; B: 10 + 2000 + 60 = 2070 once.
    assert summary["tokens30d"] == 1050 + 2070
    assert summary["cost30d"] == pytest.approx((1050 + 2070) * 10 / 1e6)


def test_unpriced_claude_model_is_named(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "s.jsonl").write_text(_cc_line("req_1", "u-1", 9, []), encoding="utf-8")
    with patch("accounting.pricing.model_pricing", return_value={}):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW, cache_dir=None)
    assert summary["unpricedModels"] == ["claude-opus-5-5"]
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW, cache_dir=None)
    assert "unpricedModels" not in summary


def test_local_codex_token_summary(tmp_path):
    # OpenAI/Codex shape: cached_input_tokens ⊂ input_tokens, reasoning ⊂ output_tokens.
    lines = [
        json.dumps({"timestamp": _NOW.isoformat(), "payload": {"model": "gpt-5-codex"}}),
        json.dumps({"timestamp": _NOW.isoformat(), "payload": {"info": {"last_token_usage": {
            "input_tokens": 100000, "cached_input_tokens": 40000,
            "output_tokens": 10000, "reasoning_output_tokens": 2000, "total_tokens": 110000}}}}),
    ]
    sess = tmp_path / "2026" / "05" / "28"
    sess.mkdir(parents=True)
    (sess / "rollout.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_codex_token_summary(sessions_dir=tmp_path, now=_NOW)

    assert summary is not None
    assert summary["source"] == "local-codex-logs"
    # (60000 uncached + 10000 output + 40000 cached) * 10 / 1e6 = $1.10. reasoning is
    # a subset of output (not added on top); cached is peeled out of input. If reasoning
    # were double-counted it would be $1.12.
    assert "Today: $1.10" in summary["today"]
    assert "110K tok" in summary["today"]


def test_local_gemini_token_summary(tmp_path):
    # Gemini short shape: thoughts + tool are SEPARATE (additive); cached ⊂ input.
    session = {"messages": [{
        "type": "gemini",
        "timestamp": _NOW.isoformat(),
        "model": "gemini-3.5-flash",
        "tokens": {"input": 100000, "output": 4000, "cached": 30000,
                   "thoughts": 1000, "tool": 5000, "total": 110000},
    }]}
    (tmp_path / "session-test.json").write_text(json.dumps(session), encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_gemini_token_summary(gemini_dir=tmp_path, now=_NOW)

    assert summary is not None
    assert summary["source"] == "local-gemini-logs"
    # (70000 uncached input + (4000+1000) output + 5000 tool + 30000 cached) * 10 / 1e6
    # = $1.10. thoughts billed as output (not subtracted/clamped); tool added at input
    # rate.
    assert "Today: $1.10" in summary["today"]
    assert "110K tok" in summary["today"]


def test_local_token_summary_returns_none_when_empty(tmp_path):
    # No matching files / no usage -> None (so the widget shows no cost row).
    assert accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW) is None
    assert accounting.local_codex_token_summary(sessions_dir=tmp_path, now=_NOW) is None
    assert accounting.local_gemini_token_summary(gemini_dir=tmp_path, now=_NOW) is None
    # Grok: a missing logs dir -> None even though a sessions dir exists.
    (tmp_path / "sessions").mkdir()
    assert accounting.local_grok_token_summary(
        logs_dir=tmp_path / "logs", sessions_dir=tmp_path / "sessions", now=_NOW) is None


def _grok_done(ts, sid, prompt, cached, completion, reasoning=0):
    """One ~/.grok/logs/unified.jsonl per-turn usage line."""
    return json.dumps({"ts": ts.isoformat(), "msg": "shell.turn.inference_done", "sid": sid,
                       "ctx": {"prompt_tokens": prompt, "cached_prompt_tokens": cached,
                               "completion_tokens": completion, "reasoning_tokens": reasoning}})


def _grok_session(sessions_dir, sid, model):
    """A ~/.grok/sessions/<urlenc-cwd>/<sid>/summary.json naming the session's model."""
    sdir = sessions_dir / "%2Fhome%2Fproj" / sid
    sdir.mkdir(parents=True)
    (sdir / "summary.json").write_text(
        json.dumps({"info": {"id": sid}, "current_model_id": model}), encoding="utf-8")


def test_local_grok_token_summary(tmp_path):
    # Grok Build CLI usage is OpenAI-shaped: cached_prompt_tokens ⊂ prompt_tokens,
    # reasoning_tokens ⊂ completion_tokens. Same billing math as the Codex case.
    logs = tmp_path / "logs"
    logs.mkdir()
    sessions = tmp_path / "sessions"
    _grok_session(sessions, "S1", "grok-composer-2.5-fast")
    lines = [
        # Noise: non-inference_done lines (even ones carrying token-like fields) are ignored.
        json.dumps({"ts": _NOW.isoformat(), "msg": "AuthManager::new", "ctx": {}}),
        json.dumps({"ts": _NOW.isoformat(), "msg": "shell.turn.first_token",
                    "ctx": {"prompt_tokens": 999999}}),
        _grok_done(_NOW, "S1", 100000, 40000, 10000, 2000),
    ]
    (logs / "unified.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_grok_token_summary(
            logs_dir=logs, sessions_dir=sessions, now=_NOW)

    assert summary is not None
    assert summary["source"] == "local-grok-logs"
    # (60000 uncached + 10000 output + 40000 cached) * 10 / 1e6 = $1.10. reasoning is a
    # subset of completion (not added); cached is peeled out of prompt. The noise lines'
    # 999999 prompt_tokens must NOT leak in (would blow the total far past 110K).
    assert "Today: $1.10" in summary["today"]
    assert "110K tok" in summary["today"]
    # Model resolved from summary.json and mapped to display name via _display_grok_model.
    models = [r["model"] for r in summary["modelBreakdown"]]
    assert "Composer 2.5" in models  # "grok-composer-2.5-fast" maps to "Composer 2.5"


def test_local_grok_summary_defaults_unmapped_sid_to_grok_build(tmp_path):
    # A turn whose sid has no summary.json falls back to the provider default model.
    logs = tmp_path / "logs"
    logs.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (logs / "unified.jsonl").write_text(
        _grok_done(_NOW, "UNKNOWN", 100000, 40000, 10000, 2000) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_grok_token_summary(
            logs_dir=logs, sessions_dir=sessions, now=_NOW)

    assert summary is not None
    # No summary.json -> falls back to grok-build default, mapped to display name.
    assert "Grok Build" in [r["model"] for r in summary["modelBreakdown"]]


# One model used today, one three days ago (inside the trailing week), one 20 days ago
# (only in the 30-day window) — oldest first, as a log is written.
_WINDOW_DAYS = (20, 3, 0)


def _claude_window_fixture(root):
    proj = root / "proj"
    proj.mkdir()
    models = ("claude-haiku-4-5", "claude-sonnet-4-5", "claude-opus-4-5")
    recs = [_claude_rec(f"r{i}", 1000, ts=_NOW - dt.timedelta(days=d), model=m)
            for i, (d, m) in enumerate(zip(_WINDOW_DAYS, models))]
    (proj / "s.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    return accounting.local_claude_token_summary(projects_dir=root, now=_NOW)


def _codex_window_fixture(root):
    for i, (d, m) in enumerate(zip(_WINDOW_DAYS, ("gpt-5-codex", "gpt-5.1-codex", "gpt-5.2-codex"))):
        ts = _NOW - dt.timedelta(days=d)
        day_dir = root / ts.strftime("%Y/%m/%d")
        day_dir.mkdir(parents=True)
        lines = [json.dumps({"timestamp": ts.isoformat(), "payload": {"model": m}}),
                 json.dumps({"timestamp": ts.isoformat(), "payload": {"info": {"last_token_usage": {
                     "input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 100,
                     "reasoning_output_tokens": 0, "total_tokens": 1100}}}})]
        (day_dir / f"rollout-{i}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return accounting.local_codex_token_summary(sessions_dir=root, now=_NOW)


def _gemini_window_fixture(root):
    msgs = [{"type": "gemini", "timestamp": (_NOW - dt.timedelta(days=d)).isoformat(), "model": m,
             "tokens": {"input": 1000, "output": 100, "cached": 0, "thoughts": 0, "tool": 0, "total": 1100}}
            for d, m in zip(_WINDOW_DAYS, ("gemini-2.5-pro", "gemini-3.5-flash", "gemini-3.8-flash"))]
    (root / "session-test.json").write_text(json.dumps({"messages": msgs}), encoding="utf-8")
    return accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW)


def _grok_window_fixture(root):
    logs = root / "logs"
    logs.mkdir()
    lines = []
    for i, (d, m) in enumerate(zip(_WINDOW_DAYS, ("grok-composer-2.5-fast", "grok-4.5", "grok-4.6"))):
        ts = _NOW - dt.timedelta(days=d)
        lines.append(json.dumps({"ts": ts.isoformat(), "sid": f"s{i}", "msg": "model changed",
                                 "ctx": {"model": m}}))
        lines.append(_grok_done(ts, f"s{i}", 1000, 0, 100))
    (logs / "unified.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return accounting.local_grok_token_summary(logs_dir=logs, sessions_dir=root / "sessions", now=_NOW)


@pytest.mark.parametrize("build", [_claude_window_fixture, _codex_window_fixture,
                                   _gemini_window_fixture, _grok_window_fixture],
                         ids=["claude", "codex", "gemini", "grok"])
def test_model_breakdown_per_window_covers_only_that_window(tmp_path, build):
    """modelBreakdown1d / modelBreakdown7d / modelBreakdown each list only the models used
    in their own window, and each list's cost adds up to that window's total."""
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = build(tmp_path)
    assert summary is not None
    names = [{row["model"] for row in summary[k]}
             for k in ("modelBreakdown1d", "modelBreakdown7d", "modelBreakdown")]
    assert [len(n) for n in names] == [1, 2, 3]
    assert names[0] < names[1] < names[2]
    assert sum(r["cost"] for r in summary["modelBreakdown1d"]) == pytest.approx(summary["costToday"], abs=1e-6)
    assert sum(r["cost"] for r in summary["modelBreakdown7d"]) == pytest.approx(summary["cost7d"], abs=1e-6)


def test_parse_cache_grok_transparent(tmp_path):
    # The single-file unified.jsonl source must be cache-transparent: cold, warm, and
    # uncached parses all agree (model resolved out-of-band each time).
    logs = tmp_path / "logs"
    logs.mkdir()
    sessions = tmp_path / "sessions"
    _grok_session(sessions, "S1", "grok-build")
    (logs / "unified.jsonl").write_text(
        _grok_done(_NOW, "S1", 100000, 40000, 10000, 2000) + "\n", encoding="utf-8")
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        fresh = accounting.local_grok_token_summary(
            logs_dir=logs, sessions_dir=sessions, now=_NOW, cache_dir=None)
        cold = accounting.local_grok_token_summary(
            logs_dir=logs, sessions_dir=sessions, now=_NOW, cache_dir=cache)
        warm = accounting.local_grok_token_summary(
            logs_dir=logs, sessions_dir=sessions, now=_NOW, cache_dir=cache)

    assert fresh is not None
    assert fresh == cold == warm
    assert "Today: $1.10" in warm["today"]


def test_parse_cache_gemini_transparent(tmp_path):
    # Gemini's walker prunes antigravity* subtrees; the cache must be transparent AND
    # keep honouring the prune (a session file inside an antigravity dir stays invisible).
    root = tmp_path / "gemini"
    (root / "chats").mkdir(parents=True)
    ag = root / "antigravity-cli" / "conversations"
    ag.mkdir(parents=True)
    session = {"messages": [{
        "type": "gemini", "timestamp": _NOW.isoformat(), "model": "gemini-3.5-flash",
        "tokens": {"input": 100000, "output": 4000, "cached": 30000,
                   "thoughts": 1000, "tool": 5000, "total": 110000},
    }]}
    (root / "chats" / "session-a.json").write_text(json.dumps(session), encoding="utf-8")
    (ag / "session-hidden.json").write_text(json.dumps(session), encoding="utf-8")  # pruned
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        fresh = accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW, cache_dir=None)
        cold = accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW, cache_dir=cache)
        warm = accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW, cache_dir=cache)

    assert fresh is not None
    assert fresh == cold == warm
    assert "Today: $1.10" in warm["today"]   # the pruned duplicate would make it $2.20
    assert (cache / "gemini_logs.hot.json").is_file()


# ---------------------------------------------------------------------------
# Per-file parse cache: the local-log summarizers reuse a (path,mtime,size)-keyed
# extract cache so a 5-minute refresh doesn't re-json.loads ~1 GB of unchanged
# logs. These guard that the cache is TRANSPARENT (same result as a fresh parse),
# correctly INVALIDATES on change/grow/delete, and SELF-HEALS a corrupt/bumped
# cache — i.e. it can never silently desync the displayed cost from the logs.
# ---------------------------------------------------------------------------

def _claude_rec(req, out, ts=None, model="claude-sonnet-4"):
    return {"type": "assistant", "timestamp": (ts or _NOW).isoformat(), "requestId": req,
            "message": {"model": model, "usage": {
                "input_tokens": 100000, "output_tokens": out,
                "cache_creation_input_tokens": 20000, "cache_read_input_tokens": 50000}}}


def test_parse_cache_is_transparent_and_warm(tmp_path):
    # A cached run must equal a no-cache run, and a second (warm) run must equal the
    # first (cold) — the cache changes speed, never the numbers.
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.jsonl").write_text(json.dumps(_claude_rec("r1", 5000)) + "\n", encoding="utf-8")
    (proj / "b.jsonl").write_text(json.dumps(_claude_rec("r2", 3000)) + "\n", encoding="utf-8")
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        fresh = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=None)
        cold = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache)
        warm = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache)

    assert fresh is not None
    assert fresh == cold == warm
    # The store was actually written (so the warm path read it, not re-parsed).
    assert (cache / "claude_logs.hot.json").is_file()


def test_parse_cache_invalidates_on_file_growth(tmp_path):
    # Appending a NEW request to a file (changing mtime+size) must be picked up on the
    # next run even though that file is already in the cache — else new usage is invisible.
    proj = tmp_path / "proj"
    proj.mkdir()
    f = proj / "s.jsonl"
    f.write_text(json.dumps(_claude_rec("r1", 5000)) + "\n", encoding="utf-8")
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        first = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache)
        # Append a second request. Bump mtime explicitly so the test can't lose to
        # same-second-write granularity (size also changes, which alone invalidates).
        with f.open("a", encoding="utf-8") as h:
            h.write(json.dumps(_claude_rec("r2", 7000)) + "\n")
        st = f.stat()
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        second = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache)
        # Ground truth: a no-cache parse of the grown file.
        truth = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=None)

    assert second == truth
    assert second != first   # the new request changed the totals


def test_parse_cache_prunes_deleted_files(tmp_path):
    # Removing a file must drop its usage from the next run (and from the cache).
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "keep.jsonl").write_text(json.dumps(_claude_rec("r1", 5000)) + "\n", encoding="utf-8")
    gone = proj / "gone.jsonl"
    gone.write_text(json.dumps(_claude_rec("r2", 9000)) + "\n", encoding="utf-8")
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache)
        gone.unlink()
        after = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache)
        truth = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=None)

    assert after == truth
    # The pruned path no longer appears anywhere in the persisted store.
    persisted = [p for f in cache.glob("claude_logs.*.json")
                 for p in json.loads(f.read_text(encoding="utf-8"))["files"]]
    assert any(p.endswith("keep.jsonl") for p in persisted)
    assert not any(p.endswith("gone.jsonl") for p in persisted)


def test_parse_cache_rebuilds_on_corruption_and_version_bump(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "s.jsonl").write_text(json.dumps(_claude_rec("r1", 5000)) + "\n", encoding="utf-8")
    cache = tmp_path / "cache"
    cache.mkdir()
    cache_file = cache / "claude_logs.hot.json"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        truth = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=None)

        # (a) Garbage cache -> ignored, full reparse, correct result, cache rewritten valid.
        cache_file.write_text("}{ not json", encoding="utf-8")
        with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
            assert accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache) == truth
        json.loads(cache_file.read_text(encoding="utf-8"))   # now valid again

        # (b) Stale parser version -> treated as empty, full reparse.
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        data["version"] = data["version"] + 999
        cache_file.write_text(json.dumps(data), encoding="utf-8")
        with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
            assert accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=cache) == truth


def test_burn_rate_is_measured_from_the_summary_now_not_the_wall_clock(tmp_path):
    # The burn rate's partial day comes from the summary's own `now`.
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "s.jsonl").write_text(json.dumps(_claude_rec("r1", 5000)) + "\n", encoding="utf-8")
    local = _NOW.astimezone()
    days = 6 + (local.hour * 3600 + local.minute * 60 + local.second) / 86400
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        s = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=None)
    assert s["cost7d"] == 1.75
    assert s["burnRatePerDay"] == round(1.75 / days, 6)
    assert accounting.trailing_week_days(local) == days


def test_parse_cache_codex_transparent(tmp_path):
    # Same transparency guarantee for the Codex summarizer (whose extractor also tracks
    # the active model per file — cached records must carry the resolved model).
    sess = tmp_path / "2026" / "05" / "28"
    sess.mkdir(parents=True)
    lines = [
        json.dumps({"timestamp": _NOW.isoformat(), "payload": {"model": "gpt-5-codex"}}),
        json.dumps({"timestamp": _NOW.isoformat(), "payload": {"info": {"last_token_usage": {
            "input_tokens": 100000, "cached_input_tokens": 40000,
            "output_tokens": 10000, "reasoning_output_tokens": 2000, "total_tokens": 110000}}}}),
    ]
    (sess / "rollout.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        fresh = accounting.local_codex_token_summary(sessions_dir=tmp_path, now=_NOW, cache_dir=None)
        cold = accounting.local_codex_token_summary(sessions_dir=tmp_path, now=_NOW, cache_dir=cache)
        warm = accounting.local_codex_token_summary(sessions_dir=tmp_path, now=_NOW, cache_dir=cache)

    assert fresh is not None
    assert fresh == cold == warm
    assert "Today: $1.10" in warm["today"]   # model resolved from cache, priced correctly


def test_local_summary_deadline_stops_walk_and_raises(tmp_path):
    # A deadline already in the past stops the file walk before it does any I/O, and the
    # summarizer RAISES rather than returning a summary built from partial records (which
    # would show understated totals as if complete). Nothing was parsed, so nothing is
    # checkpointed.
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.jsonl").write_text(json.dumps(_claude_rec("r1", 5000)) + "\n", encoding="utf-8")
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES), \
            pytest.raises(accounting.LogScanIncomplete):
        accounting.local_claude_token_summary(
            projects_dir=proj, now=_NOW, cache_dir=cache, deadline=time.time() - 1000)
    assert not list(cache.glob("claude_logs*"))              # no progress -> no cache write
    assert issubclass(accounting.LogScanIncomplete, TimeoutError)   # -> cost_summary_timeout

    # A deadline comfortably in the future must behave exactly like no deadline at all.
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        complete = accounting.local_claude_token_summary(
            projects_dir=proj, now=_NOW, cache_dir=cache, deadline=time.time() + 1000)
        truth = accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=None)
    assert complete == truth
    assert (cache / "claude_logs.hot.json").is_file()         # complete walk -> cache written


def test_local_summary_deadline_threads_through_gemini_walker(tmp_path):
    # Gemini's summarizer passes BOTH walker= and deadline= to _cached_log_records --
    # guard that the two kwargs coexist correctly (an expired deadline still short-circuits
    # the walker-driven walk, and raises) and that an ample deadline is fully transparent.
    session = {"messages": [{
        "type": "gemini", "timestamp": _NOW.isoformat(), "model": "gemini-3.5-flash",
        "tokens": {"input": 100000, "output": 4000, "cached": 30000,
                   "thoughts": 1000, "tool": 5000, "total": 110000},
    }]}
    (tmp_path / "session-a.json").write_text(json.dumps(session), encoding="utf-8")
    cache = tmp_path / "cache"

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES), \
            pytest.raises(accounting.LogScanIncomplete):
        accounting.local_gemini_token_summary(
            gemini_dir=tmp_path, now=_NOW, cache_dir=cache, deadline=time.time() - 1000)
    assert not list(cache.glob("gemini_logs*"))

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        complete = accounting.local_gemini_token_summary(
            gemini_dir=tmp_path, now=_NOW, cache_dir=cache, deadline=time.time() + 1000)
    assert complete is not None
    assert "Today: $1.10" in complete["today"]
    assert (cache / "gemini_logs.hot.json").is_file()


def test_empty_hourly_buckets():
    current = dt.datetime(2026, 5, 27, 9, 30, 0, tzinfo=dt.UTC)
    hourly = accounting.empty_hourly_token_buckets(current)
    assert len(hourly) == 24
    # 12-hour clock labels with a/p suffix (axis tags for the Day view).
    assert hourly[0]["label"] == "12a"
    assert hourly[11]["label"] == "11a"
    assert hourly[12]["label"] == "12p"
    assert hourly[23]["label"] == "11p"
    assert all(b["tokens"] == 0 and b["cost"] == 0.0 for b in hourly.values())

    serialized = accounting.hourly_token_usage(hourly)
    assert len(serialized) == 24
    assert serialized[0] == {"hour": 0, "label": "12a", "tokens": 0, "cost": 0.0, "models": []}


def test_bucket_models_breakdown_serialized():
    # Each day/hour/month bucket carries its own per-model attribution (top-4 by cost),
    # rendered by the cost popout's pinned click-tooltip.
    current = dt.datetime(2026, 5, 27, 9, 30, 0, tzinfo=dt.UTC)
    daily = accounting.empty_weekly_token_buckets(current)
    key = current.date().isoformat()
    accounting.bucket_add(daily[key], 1000, 0.50, "claude-opus-4-6")
    accounting.bucket_add(daily[key], 200, 0.10, "claude-opus-4-6")
    accounting.bucket_add(daily[key], 300, 0.90, "gemini-3-pro")
    for extra in ("m3", "m4", "m5"):  # 5 distinct models -> top-4 cap drops the cheapest
        accounting.bucket_add(daily[key], 10, 0.01, extra)

    bucket = next(b for b in accounting.weekly_token_usage(daily) if b["date"] == key)
    assert bucket["tokens"] == 1530
    rows = bucket["models"]
    assert len(rows) == 4  # capped
    assert rows[0] == {"model": "gemini-3-pro", "cost": 0.9, "tokens": 300}  # sorted by cost desc
    assert rows[1] == {"model": "claude-opus-4-6", "cost": 0.6, "tokens": 1200}  # merged per model
    # Untouched buckets serialize an empty list, not a missing key.
    other = next(b for b in accounting.weekly_token_usage(daily) if b["date"] != key)
    assert other["models"] == []


def test_local_summary_includes_hourly(tmp_path):
    # Today's usage lands in exactly one local-hour bucket, and the per-hour totals
    # reconcile with the day's total (the Day view's bars sum to "Today").
    rec = {
        "type": "assistant",
        "timestamp": _NOW.isoformat(),
        "requestId": "r1",
        "message": {"model": "claude-sonnet-4", "usage": {
            "input_tokens": 100000, "output_tokens": 5000,
            "cache_creation_input_tokens": 20000, "cache_read_input_tokens": 50000}},
    }
    (tmp_path / "session.jsonl").write_text(json.dumps(rec) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=tmp_path, now=_NOW)

    assert summary is not None
    hourly = summary["hourlyTokenUsage"]
    assert len(hourly) == 24
    # parse_timestamp localises, so bucket by the LOCAL hour of _NOW (tz-robust).
    expected_hour = _NOW.astimezone().hour
    assert hourly[expected_hour]["tokens"] == 175000
    assert sum(b["tokens"] for b in hourly) == 175000
    assert sum(1 for b in hourly if b["tokens"] > 0) == 1



def test_codex_credit_balance_zero_balance_not_dropped():
    """A real exhausted balance of 0.0 must survive; the first PRESENT key wins,
    not the first truthy one."""
    res = accounting.codex_credit_balance(
        {"credits": {"balance": 0.0, "currency": "credits"}}
    )
    assert res is not None
    assert res["amount"] == 0.0
    assert res["label"] == "Credits"
    assert res["currency"] == "credits"


def test_codex_credit_balance_no_numeric_key_returns_none():
    """When none of balance/remaining/available/amount is present, there is no
    numeric balance to report, so the helper returns None (not a 0-amount row)."""
    res = accounting.codex_credit_balance({"credits": {"currency": "credits"}})
    assert res is None



def test_provider_family_for_model_mapping():
    """An unrecognised-but-non-empty model name maps to its provider family so
    usage_cost_usd can fall back to that family's default pricing instead of $0;
    a truly unknown string maps to None (no family → no fallback)."""
    assert accounting._provider_family_for_model("claude-opus-4-6") == "claude"
    assert accounting._provider_family_for_model("gpt-6-turbo") == "codex"
    assert accounting._provider_family_for_model("o3-pro") == "codex"
    assert accounting._provider_family_for_model("gemini-9-ultra") == "gemini"
    assert accounting._provider_family_for_model("grok-5") == "grok"
    assert accounting._provider_family_for_model("xai-supreme-1") == "grok"
    assert accounting._provider_family_for_model("totally-unknown") is None


def test_usage_cost_usd_unknown_grok_model_uses_family_fallback():
    """An uncatalogued Grok model (e.g. a future grok-5 shipped before LiteLLM/the
    embedded fallback catalogue it) must still bill via the grok family default
    (DEFAULT_MODEL_FOR_PROVIDER["grok"] = "grok-build") — not silently $0."""
    def _fake_pricing(model):
        if model == "grok-5":
            return {}
        return accounting._get_pricing(model)

    with patch("accounting.pricing.model_pricing", side_effect=_fake_pricing):
        cost = accounting.usage_cost_usd(
            {"input_tokens": 1_000_000, "output_tokens": 1_000_000}, "grok-5"
        )
    assert cost > 0


def test_usage_cost_usd_unknown_model_uses_family_fallback():
    """A non-empty model the pricing catalog doesn't know (e.g. a brand-new gpt-*)
    must still bill via its family default (gpt-5) — not silently $0 while tokens count."""
    # Empty pricing for the unknown model forces the family fallback path; the
    # gpt-5 family-default lookup is left live so the magnitude assertion is robust.
    def _fake_pricing(model):
        if model == "gpt-6-turbo":
            return {}
        return accounting._get_pricing(model)

    with patch("accounting.pricing.model_pricing", side_effect=_fake_pricing):
        cost = accounting.usage_cost_usd(
            {"input_tokens": 1_000_000, "output_tokens": 1_000_000}, "gpt-6-turbo"
        )
    assert cost > 0


def test_usage_cost_usd_none_model_is_zero():
    """A None model has no family to infer, so the fallback can't fire — cost is
    exactly 0.0 (no pricing → no billing)."""
    cost = accounting.usage_cost_usd({"input_tokens": 1_000_000}, None)
    assert cost == 0.0



def test_local_grok_billing_week_window(tmp_path):
    """Billing-week window uses exact timestamps — a record on the start DAY but BEFORE the
    start TIME must be EXCLUDED; one inside the window is INCLUDED; one at/after week_end is EXCLUDED.
    A call without week args must not produce billingWeekTokens/billingWeekCost."""
    # Billing period: Fri 2026-07-04 13:20:44 UTC -> Fri 2026-07-11 13:20:44 UTC
    week_start = dt.datetime(2026, 7, 4, 13, 20, 44, tzinfo=dt.UTC)
    week_end   = dt.datetime(2026, 7, 11, 13, 20, 44, tzinfo=dt.UTC)
    now_inside = dt.datetime(2026, 7, 10, 12, 0, 0, tzinfo=dt.UTC)

    def _grok_line(ts: dt.datetime, loop: int, prompt: int = 10000, completion: int = 1000,
                   sid: str = "s1") -> str:
        return json.dumps({
            "ts": ts.isoformat(),
            "sid": sid,
            "msg": "shell.turn.inference_done",
            "ctx": {
                "loop_index": loop,
                "prompt_tokens": prompt,
                "cached_prompt_tokens": 0,
                "completion_tokens": completion,
                "reasoning_tokens": 0,
            },
        })

    before_start = dt.datetime(2026, 7, 4, 10, 0, 0, tzinfo=dt.UTC)
    inside       = dt.datetime(2026, 7, 7, 12, 0, 0, tzinfo=dt.UTC)
    at_end       = dt.datetime(2026, 7, 11, 13, 20, 44, tzinfo=dt.UTC)

    lines = [
        _grok_line(before_start, loop=0, prompt=5000, completion=500, sid="s1"),
        _grok_line(inside,       loop=1, prompt=10000, completion=1000, sid="s2"),
        _grok_line(at_end,       loop=2, prompt=3000, completion=300, sid="s3"),
    ]
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "unified.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary_with = accounting.local_grok_token_summary(
            logs_dir=logs, now=now_inside,
            week_start=week_start, week_end=week_end,
        )
        summary_without = accounting.local_grok_token_summary(
            logs_dir=logs, now=now_inside,
        )

    assert summary_with is not None
    assert summary_with["billingWeekTokens"] == 11000
    assert summary_with["billingWeekCost"] > 0

    assert summary_without is not None
    assert "billingWeekTokens" not in summary_without
    assert "billingWeekCost" not in summary_without


def test_enrich_ui_formatting_grok_billing_week_detail(tmp_path):
    """enrich_ui_formatting injects 'This week (Grok Build): N tokens · $ X.XX' onto the Weekly limit."""
    week_tokens = 110000
    week_cost   = 3.21

    providers = {
        "grok": {
            "limits": [{"label": "Weekly", "percent": 91.0, "unit": "percent"}],
            "costSummary": {
                "billingWeekTokens": week_tokens,
                "billingWeekCost": week_cost,
            },
        }
    }
    accounting.enrich_ui_formatting(providers)
    limit = providers["grok"]["limits"][0]
    expected_tokens_str = accounting.compact_token_count(week_tokens)
    assert limit["formattedDetailText"] == f"This week (Grok Build): {expected_tokens_str} tokens · ${week_cost:.2f}"

    providers2 = {
        "grok": {
            "limits": [{"label": "Weekly", "percent": 50.0, "unit": "percent"}],
            "costSummary": {"billingWeekTokens": 0, "billingWeekCost": 0.0},
        }
    }
    accounting.enrich_ui_formatting(providers2)
    assert providers2["grok"]["limits"][0]["formattedDetailText"] == ""

    providers3 = {
        "grok": {
            "limits": [{"label": "Weekly", "percent": 50.0, "unit": "percent"}],
            "costSummary": {},
        }
    }
    accounting.enrich_ui_formatting(providers3)
    assert providers3["grok"]["limits"][0]["formattedDetailText"] == ""

    providers4 = {
        "grok": {
            "limits": [{"label": "Weekly", "percent": 50.0, "unit": "percent"}],
        }
    }
    accounting.enrich_ui_formatting(providers4)
    assert providers4["grok"]["limits"][0]["formattedDetailText"] == ""

    providers5 = {
        "grok": {
            "limits": [{"label": "Plan", "percent": 91.0, "unit": "percent"}],
            "costSummary": {"billingWeekTokens": week_tokens, "billingWeekCost": week_cost},
        }
    }
    accounting.enrich_ui_formatting(providers5)
    assert providers5["grok"]["limits"][0]["formattedDetailText"] == ""


def test_local_grok_keeps_composer_and_45_distinct(tmp_path):
    """composer and grok-4.5 must both appear as short labels — not merged into build."""
    lines = [
        json.dumps({"ts": _NOW.isoformat(), "sid": "s1", "msg": "model changed",
                    "ctx": {"model": "grok-4.5"}}),
        json.dumps({"ts": _NOW.isoformat(), "sid": "s1", "msg": "shell.turn.inference_done",
                    "ctx": {"loop_index": 0, "prompt_tokens": 1000, "cached_prompt_tokens": 0,
                            "completion_tokens": 100, "reasoning_tokens": 90}}),
        json.dumps({"ts": _NOW.isoformat(), "sid": "s1", "msg": "backend_search: model switch",
                    "ctx": {"new_model": "grok-composer-2.5-fast"}}),
        json.dumps({"ts": _NOW.isoformat(), "sid": "s1", "msg": "shell.turn.inference_done",
                    "ctx": {"loop_index": 1, "prompt_tokens": 2000, "cached_prompt_tokens": 500,
                            "completion_tokens": 50, "reasoning_tokens": 40}}),
    ]
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "unified.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_grok_token_summary(logs_dir=logs, now=_NOW)

    assert summary is not None
    models = {row["model"] for row in (summary.get("modelBreakdown") or [])}
    assert "Grok 4.5" in models
    assert "Composer 2.5" in models
    assert "grok-build-0.1" not in models
    assert "grok-composer-2.5-fast" not in models


def test_local_grok_fills_model_from_session_summary(tmp_path):
    """First turns before any model-changed line still resolve via summary.json."""
    home = tmp_path
    logs = home / "logs"
    sessions = home / "sessions" / "proj" / "sess-orphan"
    logs.mkdir()
    sessions.mkdir(parents=True)
    (logs / "unified.jsonl").write_text(
        json.dumps({
            "ts": _NOW.isoformat(),
            "sid": "sess-orphan",
            "msg": "shell.turn.inference_done",
            "ctx": {"loop_index": 0, "prompt_tokens": 500, "cached_prompt_tokens": 0,
                    "completion_tokens": 20, "reasoning_tokens": 10},
        }) + "\n",
        encoding="utf-8",
    )
    (sessions / "summary.json").write_text(json.dumps({
        "info": {"id": "sess-orphan"},
        "current_model_id": "grok-composer-2.5-fast",
    }), encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_grok_token_summary(logs_dir=logs, now=_NOW)

    assert summary is not None
    models = {row["model"] for row in (summary.get("modelBreakdown") or [])}
    assert "Composer 2.5" in models


def test_display_grok_model_short_labels():
    assert accounting._display_grok_model("grok-4.6") == "Grok 4.6"
    assert accounting._display_grok_model("grok-4.5") == "Grok 4.5"
    assert accounting._display_grok_model("grok-composer-2.5-fast") == "Composer 2.5"
    assert accounting._display_grok_model("grok-build") == "Grok Build"
    assert accounting._display_grok_model("grok-build-0.1") == "Grok Build"
    assert accounting._display_grok_model(None) == "Grok Build"
    assert accounting._grok_pricing_model("grok-4.6") == "grok-4.6"
    assert accounting._grok_pricing_model("Grok 4.6") == "grok-4.6"


def test_local_grok_keeps_45_and_46_distinct(tmp_path):
    """grok-4.6 must not collapse into the grok-4.5 breakdown bucket."""
    lines = [
        json.dumps({"ts": _NOW.isoformat(), "sid": "s45", "msg": "model changed",
                    "ctx": {"model": "grok-4.5"}}),
        json.dumps({"ts": _NOW.isoformat(), "sid": "s45", "msg": "shell.turn.inference_done",
                    "ctx": {"loop_index": 0, "prompt_tokens": 1000, "cached_prompt_tokens": 0,
                            "completion_tokens": 100, "reasoning_tokens": 90}}),
        json.dumps({"ts": _NOW.isoformat(), "sid": "s46", "msg": "model changed",
                    "ctx": {"model": "grok-4.6"}}),
        json.dumps({"ts": _NOW.isoformat(), "sid": "s46", "msg": "shell.turn.inference_done",
                    "ctx": {"loop_index": 0, "prompt_tokens": 2000, "cached_prompt_tokens": 0,
                            "completion_tokens": 200, "reasoning_tokens": 80}}),
    ]
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "unified.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        summary = accounting.local_grok_token_summary(logs_dir=logs, now=_NOW)

    assert summary is not None
    models = {row["model"] for row in (summary.get("modelBreakdown") or [])}
    assert "Grok 4.6" in models
    assert "Grok 4.5" in models


def test_grok_cli_pricing_maps_bare_versions_to_the_build_row():
    """CLI usage is build-line usage even when the on-disk model id doesn't say so.

    `grok usage <id>` reports primaryModelId as "grok-4.6-build", but unified.jsonl
    and summary.json both record the bare "grok-4.6". The bare string misses
    _grok_pricing_model's "build" branch, so CLI turns were priced on xAI's API row.
    """
    # Bare versions -> build row.
    assert accounting._grok_cli_pricing_model("grok-4.6") == "grok-build-0.1"
    assert accounting._grok_cli_pricing_model("Grok 4.6") == "grok-build-0.1"
    assert accounting._grok_cli_pricing_model("grok-4.5") == "grok-build-0.1"

    # Already-build and composer ids are untouched.
    assert accounting._grok_cli_pricing_model("grok-4.6-build") == "grok-build-0.1"
    assert accounting._grok_cli_pricing_model("grok-build-0.1") == "grok-build-0.1"
    assert accounting._grok_cli_pricing_model("grok-composer-2.5-fast") == "grok-composer-2.5-fast"
    assert accounting._grok_cli_pricing_model("Composer 2.5") == "grok-composer-2.5-fast"

    # The SHARED mapper must keep the API row for non-CLI callers — the CLI rule
    # lives only in the CLI-scoped helper.
    assert accounting._grok_pricing_model("grok-4.6") == "grok-4.6"
    assert accounting._grok_pricing_model("grok-4.5") == "grok-4.5"


def test_grok_cli_cost_uses_the_build_row_not_the_api_row(monkeypatch):
    """End-to-end: a cache-heavy CLI turn must bill at build rates.

    Published xAI rates (docs.x.ai/docs/models, 2026-09-11):
      grok-4.6       $2.00 in / $6.00 out / $0.50 cache_read per MTok
      grok-build-0.1 $1.00 in / $2.00 out / $0.20 cache_read per MTok

    Pinned to the embedded fallback table so the result does not depend on
    whether this machine has a LiteLLM pricing cache on disk (CI never does):
    the fallback rows are what a first run bills from, so they are what must
    carry the published figures.
    """
    import pricing_data
    monkeypatch.setattr(pricing_data, "_active_pricing", list(pricing_data._FALLBACK_PRICING))
    monkeypatch.setattr(pricing_data, "_resolve_memo", {})
    # ONE request, so its prompt stays under xAI's 200K long-prompt tier: a multi-million
    # token record (a session summed into one usage dict) would bill at the tier rates.
    usage = {
        "input_tokens": 128_000,      # includes the cached subset
        "cached_input_tokens": 121_000,
        "output_tokens": 800,
    }
    api_row = accounting.usage_cost_usd(usage, "grok-4.6")
    cli_row = accounting.usage_cost_usd(usage, accounting._grok_cli_pricing_model("grok-4.6"))

    # Sanity-check the API row against hand arithmetic so a pricing-table change
    # is caught here rather than silently shifting the ratio.
    uncached = (128_000 - 121_000) / 1e6
    assert api_row == pytest.approx(uncached * 2.0 + 0.121 * 0.5 + 0.0008 * 6.0, rel=1e-6)

    assert cli_row < api_row
    assert cli_row == pytest.approx(uncached * 1.0 + 0.121 * 0.2 + 0.0008 * 2.0, rel=1e-6)
    # ~2.4x on this cache-dominated shape; pin the magnitude, not the exact float.
    assert 2.3 < api_row / cli_row < 2.5


def test_codex_lane_label_follows_window_length_not_position():
    """A free account's primary lane is a 30-day window, not a 5-hour session.

    account/rateLimits/read returns lanes positionally, but the durations vary by
    plan, so a free account's 43200-minute primary must not read as a session.
    """
    plus = {
        "primary": {"usedPercent": 68, "windowDurationMins": 300, "resetsAt": 0},
        "secondary": {"usedPercent": 70, "windowDurationMins": 10080, "resetsAt": 0},
    }
    assert [r["label"] for r in accounting.codex_rate_limit_rows(plus)] == ["Session", "Weekly"]

    free = {"primary": {"usedPercent": 0, "windowDurationMins": 43200, "resetsAt": 0},
            "secondary": None}
    assert [r["label"] for r in accounting.codex_rate_limit_rows(free)] == ["Plan"]

    # No duration reported -> keep the positional default, so previously-correct
    # payloads are untouched.
    bare = {"primary": {"usedPercent": 5, "resetsAt": 0},
            "secondary": {"usedPercent": 9, "resetsAt": 0}}
    assert [r["label"] for r in accounting.codex_rate_limit_rows(bare)] == ["Session", "Weekly"]


def test_codex_plan_window_is_not_flagged_as_extra_usage():
    """The 30-day lane must be labelled "Plan", never "Monthly".

    enrich_ui_formatting flags any label containing monthly/credits/extra/on-demand
    as isExtraUsage and renders it as a separate on-demand lane. A plan window is
    not on-demand usage, so the word choice is load-bearing.
    """
    free = {"primary": {"usedPercent": 42, "windowDurationMins": 43200, "resetsAt": 0}}
    rows = accounting.codex_rate_limit_rows(free)
    assert rows and rows[0]["label"] == "Plan"

    providers = {"codex": {"label": "Codex", "status": "ok", "limits": rows}}
    accounting.enrich_ui_formatting(providers)
    assert providers["codex"]["limits"][0]["isExtraUsage"] is False


def test_per_model_weekly_lane_gets_the_same_pace_line_as_weekly():
    """A per-model cap (Anthropic's seven_day_<model>) is a weekly WINDOW lane.

    parse_claude_usage discovers these from the payload, so the label is the model
    name ("Fable"), not "Weekly". It must still get the polished pace line and the
    left/right blanking, so internal phrasing ("3% in deficit") never reaches the UI.
    """
    def lane(label, pct, pace):
        return {"label": label, "percent": pct, "unit": "%", "windowMinutes": 10080,
                "resetAt": "2026-09-17T20:00:00+00:00", "pacePercent": pace,
                "detailLeftText": "3% in deficit", "detailRightText": "Runs out in 4d 14h"}

    providers = {"claude": {"label": "Claude", "status": "ok", "limits": [
        lane("Weekly", 17.0, 12.5),
        lane("Fable", 16.0, 12.5),
    ]}}
    accounting.enrich_ui_formatting(providers)
    weekly, fable = providers["claude"]["limits"]

    # Both render the polished line; neither leaks the raw internal phrasing.
    assert weekly["formattedDetailText"].startswith("Pace: ")
    assert fable["formattedDetailText"].startswith("Pace: ")
    assert "in deficit" not in fable["formattedDetailText"]
    assert fable["formattedDetailLeft"] == ""
    assert fable["formattedDetailRight"] == ""


def test_window_classification_bands():
    """Session/weekly bands are window-derived, with the label kept as a fallback."""
    assert accounting._is_session_window({"windowMinutes": 300}) is True
    assert accounting._is_weekly_window({"windowMinutes": 10080}) is True

    # Codex's 30-day plan window is neither — it must not inherit weekly's pace line.
    plan = {"label": "Plan", "windowMinutes": 43200}
    assert accounting._is_session_window(plan) is False
    assert accounting._is_weekly_window(plan) is False

    # Lanes with no reported window still classify by label (Grok's weekly relies
    # on this for its billing-week detail).
    assert accounting._is_weekly_window({"label": "Weekly"}) is True
    assert accounting._is_session_window({"label": "Session"}) is True

    # A money lane with no window is neither.
    assert accounting._is_weekly_window({"label": "Monthly", "unit": "USD"}) is False


# --- slim_usage: the parse caches store only what the math reads --------------------
# The caches keep one record per assistant message for ALL time and the summarizer
# re-applies its window every refresh, so a byte stored here is re-read and re-decoded on
# every 5-minute tick forever. slim_usage drops the metadata providers attach to each
# message. It is only safe while it is LOSSLESS for both readers — that is what these pin.

# Real shapes, one per provider, with the metadata each actually ships.
_USAGE_CORPUS = [
    # Anthropic: cache fields additive; the 5m/1h split drives two different write rates.
    {"input_tokens": 4231, "output_tokens": 812, "cache_creation_input_tokens": 19004,
     "cache_read_input_tokens": 145233, "service_tier": "standard", "inference_geo": "us",
     "cache_creation": {"ephemeral_5m_input_tokens": 19004, "ephemeral_1h_input_tokens": 0},
     "server_tool_use": {"web_search_requests": 0}, "iterations": 3, "speed": "fast",
     "output_tokens_details": {"reasoning_tokens": 0}},
    # Anthropic with a 1h cache write (billed at 2x input, not 1.25x).
    {"input_tokens": 900, "output_tokens": 120, "cache_creation_input_tokens": 8000,
     "cache_read_input_tokens": 0, "service_tier": "batch",
     "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 8000}},
    # OpenAI/Codex: subsets, plus an explicit total and reasoning already inside output.
    {"input_tokens": 12000, "cached_input_tokens": 9000, "output_tokens": 640,
     "reasoning_output_tokens": 512, "total_tokens": 12640},
    # Gemini: thoughts + tool are additive.
    {"input": 5000, "output": 300, "cached": 1200, "thoughts": 450, "tool": 90, "total": 5840},
    # Grok: already minimal — slimming must be a no-op on the values that matter.
    {"input_tokens": 700, "cached_input_tokens": 200, "output_tokens": 90},
    # Degenerate shapes.
    {}, {"service_tier": "standard"}, {"input_tokens": 0, "output_tokens": 0},
]


@pytest.mark.parametrize("usage", _USAGE_CORPUS)
@pytest.mark.parametrize("model", ["claude-opus-4-5", "gpt-5-codex", "gemini-3-pro",
                                   "grok-build-0.1", "", None])
def test_slim_usage_is_lossless_for_cost_and_totals(usage, model):
    slim = accounting.slim_usage(usage)
    assert accounting.usage_cost_usd(slim, model) == accounting.usage_cost_usd(usage, model)
    assert (accounting.usage_token_total_and_breakdown(slim)
            == accounting.usage_token_total_and_breakdown(usage))
    assert accounting.usage_token_total(slim) == accounting.usage_token_total(usage)


def test_slim_usage_actually_drops_the_metadata():
    """A no-op projection would pass the losslessness test above vacuously."""
    fat = _USAGE_CORPUS[0]
    slim = accounting.slim_usage(fat)
    for dropped in ("service_tier", "inference_geo", "server_tool_use", "iterations",
                    "output_tokens_details"):
        assert dropped in fat and dropped not in slim, dropped
    assert fat["speed"] == slim["speed"] == "fast"    # fast mode changes the price
    assert len(json.dumps(slim)) < len(json.dumps(fat)) / 2
    # Non-positive values are dropped too: every reader guards with `v > 0`.
    assert "cache_read_input_tokens" in slim          # 145233
    assert accounting.slim_usage({"input_tokens": 0}) == {}


def test_slim_usage_is_idempotent_and_passes_through_non_dicts():
    for usage in _USAGE_CORPUS:
        once = accounting.slim_usage(usage)
        assert accounting.slim_usage(once) == once
    for junk in (None, 42, "x", [1, 2]):
        assert accounting.slim_usage(junk) is junk


def test_slim_usage_covers_every_key_the_readers_consume():
    """Guards the cross-module drift this design is meant to prevent: a key added to
    usage_cost_usd/usage_token_breakdown/_explicit_total but not to the keep-set would be
    silently zeroed out of every cached record."""
    import inspect
    from accounting import pricing
    keep = set(pricing._USAGE_SCALAR_FIELDS) | set(pricing._USAGE_CACHE_CREATION_FIELDS)
    source = "".join(inspect.getsource(fn) for fn in
                     (pricing.usage_cost_usd, pricing.usage_token_breakdown,
                      pricing._explicit_total))
    consumed = set(re.findall(r'(?:get|usage\.get)\(\s*"([a-zA-Z_][\w]*)"', source))
    consumed |= set(re.findall(r'"([a-zA-Z_][\w]*)"(?=\s*,\s*")', source))
    missing = {k for k in consumed if k.endswith(("tokens", "Tokens", "Count", "_input_tokens"))
               or k in {"input", "output", "cached", "thoughts", "tool", "tools", "total"}} - keep
    assert not missing, (
        f"these usage keys are read by the token/cost math but slim_usage would discard "
        f"them: {sorted(missing)} — add them to _USAGE_SCALAR_FIELDS in pricing.py"
    )


# --- incremental tail parse ---------------------------------------------------------
# An active session's JSONL is appended to on essentially every refresh, so "file changed"
# is the common case and a full reparse of it was the most expensive thing a refresh did.
# Resuming is only safe if it is byte-identical to a cold parse in every case, including
# the nasty one: a trailing line the agent was still streaming when we last looked.

from accounting import log_parsers as _lp  # noqa: E402


def _claude_line(i, out_tokens=10):
    return json.dumps({
        "type": "assistant",
        "timestamp": f"2026-09-{(i % 27) + 1:02d}T10:00:00Z",
        "requestId": f"req_{i}",
        "message": {"model": "claude-opus-4-5",
                    "usage": {"input_tokens": 100 + i, "output_tokens": out_tokens}},
    })


def _keyless_line(i):
    """A usage line with no requestId, message id or uuid: it is never deduplicated."""
    return json.dumps({
        "type": "assistant", "timestamp": "2026-09-05T10:00:00Z",
        "message": {"model": "claude-opus-4-5",
                    "usage": {"input_tokens": 300 + i, "output_tokens": 7}},
    })


def _run(tmp_path, cache_dir):
    """One _cached_claude_states pass over tmp_path; the state of its one file."""
    [(_path, _off, state)] = _lp._cached_claude_states(tmp_path, cache_dir / "claude_logs.json")
    return state


def _state(path):
    """The state a cache-less parse of the whole file folds to."""
    return _lp._claude_state(_lp._parse_claude_file(path))


def _bump_mtime(path, seconds=10):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


def test_incremental_tail_parse_matches_cold_parse(tmp_path):
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    f.write_text("\n".join(_claude_line(i) for i in range(5)) + "\n")
    first = _run(logs, cache)
    assert len(first["g"]) == 5

    with f.open("a") as handle:
        handle.write("\n".join(_claude_line(i) for i in range(5, 12)) + "\n")
    _bump_mtime(f)
    incremental = _run(logs, cache)

    assert incremental == _state(f), "tail parse diverged from a cold parse"
    assert len(incremental["g"]) == 12


def test_incremental_tail_parse_counts_keyless_lines_once(tmp_path):
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    f.write_text("\n".join([_claude_line(0), _keyless_line(1), _keyless_line(2)]) + "\n")
    assert len(_run(logs, cache)["k"]) == 2

    with f.open("a") as handle:
        handle.write("\n".join([_keyless_line(3), _claude_line(4), _keyless_line(5)]) + "\n")
    _bump_mtime(f)
    out = _run(logs, cache)
    assert out == _state(f)
    assert [row[2]["input_tokens"] for row in out["k"]] == [301, 302, 303, 305]


def test_incremental_handles_a_torn_trailing_line(tmp_path):
    """The agent is mid-write: the file ends with a partial JSON line. That line must not
    be split across two parses — it is skipped now and picked up whole once completed."""
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    complete = "\n".join(_claude_line(i) for i in range(3)) + "\n"
    torn = _claude_line(99)[:40]                      # no trailing newline, invalid JSON
    f.write_text(complete + torn)
    assert len(_run(logs, cache)["g"]) == 3           # torn line contributes nothing

    # The writer finishes that line and appends another.
    with f.open("a") as handle:
        handle.write(_claude_line(99)[40:] + "\n" + _claude_line(100) + "\n")
    _bump_mtime(f)
    out = _run(logs, cache)

    assert out == _state(f), "torn trailing line was lost or double-counted"
    assert len(out["g"]) == 5
    assert list(out["g"])[-2:] == ["req_99", "req_100"]


def test_shrinking_file_forces_a_full_reparse(tmp_path):
    """Truncation/rotation invalidates the stored offset — it now points into unrelated
    bytes, so the whole file must be re-read."""
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    f.write_text("\n".join(_claude_line(i) for i in range(10)) + "\n")
    assert len(_run(logs, cache)["g"]) == 10

    f.write_text("\n".join(_claude_line(i) for i in range(2)) + "\n")   # rotated
    _bump_mtime(f)
    out = _run(logs, cache)
    assert out == _state(f)
    assert len(out["g"]) == 2, "stale records survived a truncation"


def test_same_size_rewrite_forces_a_full_reparse(tmp_path):
    """Equal size + moved mtime means the bytes BEFORE the offset may have changed, so the
    append-only assumption does not hold and _tail_parse must bail out."""
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    f.write_text("\n".join(_claude_line(i, out_tokens=10) for i in range(4)) + "\n")
    assert len(_run(logs, cache)["g"]) == 4

    f.write_text("\n".join(_claude_line(i, out_tokens=99) for i in range(4)) + "\n")
    _bump_mtime(f)
    out = _run(logs, cache)
    assert out == _state(f)
    assert all(row[2]["output_tokens"] == 99 for row in out["g"].values()), \
        "stale pre-rewrite records kept"


def test_grown_rewrite_forces_a_full_reparse(tmp_path):
    """A file REWRITTEN to a larger size passes the grew-only size check, and here the old
    offset even still lands on a line boundary (same-length lines) — only the fingerprint
    of the bytes before the offset can tell that the cached records are stale."""
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    f.write_text("\n".join(_claude_line(i, out_tokens=10) for i in range(4)) + "\n")
    assert len(_run(logs, cache)["g"]) == 4

    f.write_text("\n".join(_claude_line(i, out_tokens=99) for i in range(6)) + "\n")
    _bump_mtime(f)
    out = _run(logs, cache)
    assert out == _state(f)
    assert len(out["g"]) == 6
    assert all(row[2]["output_tokens"] == 99 for row in out["g"].values()), \
        "stale pre-rewrite records kept"


def test_unterminated_but_complete_final_line_is_counted_once(tmp_path):
    """The final line is already valid JSON but its newline has not landed. Parsing it now
    AND resuming before it next time would store the record twice (and the summarizer's
    requestId dedup does not cover keyless records), so it must wait for its newline."""
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    f.write_text(_claude_line(0) + "\n" + _claude_line(1))          # no trailing "\n"
    assert list(_run(logs, cache)["g"]) == ["req_0"]

    with f.open("a") as handle:
        handle.write("\n" + _claude_line(2) + "\n")
    _bump_mtime(f)
    out = _run(logs, cache)
    assert list(out["g"]) == ["req_0", "req_1", "req_2"]
    assert out == _state(f)


def test_append_during_the_parse_is_neither_lost_nor_doubled(tmp_path, monkeypatch):
    """The agent appends a whole line after the parse window was fixed. The cached records
    must stay exactly the parse of [0, off): the late line is picked up — once — by the
    NEXT run's tail parse, without falling back to a full reparse."""
    logs, cache = tmp_path / "logs", tmp_path / "cache"
    logs.mkdir(); cache.mkdir()
    f = logs / "session.jsonl"
    f.write_text(_claude_line(0) + "\n")
    assert len(_run(logs, cache)["g"]) == 1

    with f.open("a") as handle:
        handle.write(_claude_line(1) + "\n")
    _bump_mtime(f)
    real_offset = _lp._safe_resume_offset

    def offset_then_concurrent_append(path):
        end = real_offset(path)
        with path.open("a") as handle:
            handle.write(_claude_line(2) + "\n")
        return end

    monkeypatch.setattr(_lp, "_safe_resume_offset", offset_then_concurrent_append)
    assert list(_run(logs, cache)["g"]) == ["req_0", "req_1"]
    monkeypatch.setattr(_lp, "_safe_resume_offset", real_offset)

    starts = []
    real_parser = _lp._parse_claude_file

    def spy(path, start=0, end=None):
        starts.append(start)
        return real_parser(path, start, end)

    monkeypatch.setattr(_lp, "_parse_claude_file", spy)
    out = _run(logs, cache)
    assert list(out["g"]) == ["req_0", "req_1", "req_2"]
    assert len(starts) == 1 and starts[0] > 0, f"expected one tail parse, got starts={starts}"


def test_safe_resume_offset_stops_at_the_last_complete_line(tmp_path):
    f = tmp_path / "x.jsonl"
    f.write_text("aaa\nbbb\nccc")                 # trailing line unterminated
    assert _lp._safe_resume_offset(f) == 8        # just past the second "\n"
    f.write_text("aaa\nbbb\n")
    assert _lp._safe_resume_offset(f) == 8
    f.write_text("no newline at all")
    assert _lp._safe_resume_offset(f) == 0
    f.write_text("")
    assert _lp._safe_resume_offset(f) == 0
    assert _lp._safe_resume_offset(tmp_path / "missing.jsonl") is None   # unreadable != empty


def test_stateful_parsers_are_not_wired_for_incremental(tmp_path, monkeypatch):
    """Stateful parsers (Codex and Grok) persist end-of-file resume state (``ps``) beside
    ``off`` and ``fp`` in the sharded store, so mid-session appends resume from ``off``
    and match uncached full parses."""
    cache = tmp_path / "cache"

    # Codex: model set on line 1, token_count on line 2, then appended repeat + new turn.
    codex_dir = tmp_path / "codex"
    codex_dir.mkdir()
    cf = codex_dir / "rollout.jsonl"
    t1 = {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}
    t2 = {"input_tokens": 3000, "output_tokens": 300, "total_tokens": 3300}
    cf.write_text(
        json.dumps({"timestamp": _NOW.isoformat(), "payload": {"model": "gpt-5-codex"}}) + "\n"
        + _codex_tc(last=t1, total=t1) + "\n",
        encoding="utf-8",
    )
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        assert accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache) == (
            accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=None)
        )
    hot = json.loads((cache / "codex_logs.hot.json").read_text(encoding="utf-8"))["files"]
    assert hot[str(cf)]["ps"] == {"m": "gpt-5-codex", "pt": t1}

    codex_starts = []
    real_codex = _lp._parse_codex_file
    monkeypatch.setattr(_lp, "_parse_codex_file",
                        lambda p, start=0, end=None, state=None: (codex_starts.append(start),
                                                                  real_codex(p, start, end, state))[1])
    with cf.open("a", encoding="utf-8") as handle:
        handle.write(_codex_tc(last=t1, total=t1) + "\n")  # repeat must still be skipped
        handle.write(_codex_tc(last={"input_tokens": 2000, "output_tokens": 200, "total_tokens": 2200},
                               total=t2) + "\n")
    _bump_mtime(cf)
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        appended = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        monkeypatch.setattr(_lp, "_parse_codex_file", real_codex)
        truth = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=None)
    assert appended == truth
    assert len(codex_starts) == 1 and codex_starts[0] > 0

    # Grok: model set for sid s1 before append, then inference_done appended for s1.
    grok_dir = tmp_path / "grok" / "logs"
    grok_dir.mkdir(parents=True)
    gf = grok_dir / "unified.jsonl"
    gf.write_text(
        json.dumps({"ts": _NOW.isoformat(), "sid": "s1", "msg": "model changed",
                    "ctx": {"model": "grok-4.6"}}) + "\n"
        + json.dumps({"ts": _NOW.isoformat(), "sid": "s1", "msg": "shell.turn.inference_done",
                      "ctx": {"prompt_tokens": 1000, "completion_tokens": 100, "loop_index": 0}}) + "\n",
        encoding="utf-8",
    )
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        assert accounting.local_grok_token_summary(logs_dir=grok_dir, now=_NOW, cache_dir=cache) == (
            accounting.local_grok_token_summary(logs_dir=grok_dir, now=_NOW, cache_dir=None)
        )
    ghot = json.loads((cache / "grok_logs.hot.json").read_text(encoding="utf-8"))["files"]
    assert ghot[str(gf)]["ps"] == {"ms": {"s1": "grok-4.6"}, "lg": "grok-4.6"}

    grok_starts = []
    real_grok = _lp._parse_grok_file
    monkeypatch.setattr(_lp, "_parse_grok_file",
                        lambda p, start=0, end=None, state=None: (grok_starts.append(start),
                                                                  real_grok(p, start, end, state))[1])
    with gf.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": (_NOW + dt.timedelta(seconds=5)).isoformat(), "sid": "s1",
                                 "msg": "shell.turn.inference_done",
                                 "ctx": {"prompt_tokens": 2000, "completion_tokens": 200,
                                         "loop_index": 1}}) + "\n")
    _bump_mtime(gf)
    with patch("accounting.pricing.model_pricing", return_value=_FLAT_PRICES):
        g_appended = accounting.local_grok_token_summary(logs_dir=grok_dir, now=_NOW, cache_dir=cache)
        monkeypatch.setattr(_lp, "_parse_grok_file", real_grok)
        g_truth = accounting.local_grok_token_summary(logs_dir=grok_dir, now=_NOW, cache_dir=None)
    assert g_appended == g_truth
    assert len(grok_starts) == 1 and grok_starts[0] > 0


def _codex_tc(last=None, total=None):
    info = {}
    if last is not None:
        info["last_token_usage"] = last
    if total is not None:
        info["total_token_usage"] = total
    return json.dumps({"timestamp": _NOW.isoformat(), "payload": {"type": "token_count", "info": info}})


def test_codex_repeated_token_count_events_are_counted_once(tmp_path):
    """Codex re-emits token_count with an unchanged cumulative total (no new usage) — the
    repeat must not add its last_token_usage a second time."""
    t1 = {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}
    t2 = {"input_tokens": 3000, "output_tokens": 300, "total_tokens": 3300}
    lines = [json.dumps({"timestamp": _NOW.isoformat(), "payload": {"model": "gpt-5-codex"}}),
             _codex_tc(last=t1, total=t1),
             _codex_tc(last=t1, total=t1),                       # repeat: total unchanged
             _codex_tc(last={"input_tokens": 2000, "output_tokens": 200, "total_tokens": 2200}, total=t2)]
    f = tmp_path / "rollout.jsonl"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    recs = accounting._parse_codex_file(f)
    assert [r["u"]["total_tokens"] for r in recs] == [1100, 2200]


def test_codex_total_only_events_contribute_their_increase(tmp_path):
    """An event carrying only the cumulative total adds its delta, not the running sum."""
    lines = [_codex_tc(total={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}),
             _codex_tc(total={"input_tokens": 250, "output_tokens": 30, "total_tokens": 280})]
    f = tmp_path / "rollout.jsonl"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    recs = accounting._parse_codex_file(f)
    assert [r["u"]["total_tokens"] for r in recs] == [110, 170]
    assert recs[1]["u"]["input_tokens"] == 150 and recs[1]["u"]["output_tokens"] == 20


# --- A deadline-cut walk checkpoints, so a cold cache converges across refreshes ---------
# A parse-version bump empties the cache; a cut walk must save its progress so the full
# re-parse finishes across refreshes.

class _FakeClock:
    """Stands in for log_parsers.time: the walk's deadline check is its only clock read."""

    def __init__(self, start=1000.0):
        self.now = start

    def time(self):
        return self.now


def _counting_parser(clock, seconds_per_file, parsed):
    def parse(path):
        parsed.append(path.name)
        clock.now += seconds_per_file
        return [{"f": path.name}]
    return parse


def _three_files(tmp_path):
    root = tmp_path / "logs"
    root.mkdir()
    for name in ("a.jsonl", "b.jsonl", "c.jsonl"):
        (root / name).write_text("{}\n", encoding="utf-8")
    return root, (lambda r: sorted(r.glob("*.jsonl")))


def test_cut_walk_checkpoints_and_the_next_walk_resumes(tmp_path, monkeypatch):
    root, walker = _three_files(tmp_path)
    cache = tmp_path / "cache" / "x_logs.json"
    clock = _FakeClock()
    monkeypatch.setattr(_lp, "time", clock)
    parsed: list[str] = []
    parser = _counting_parser(clock, 10.0, parsed)
    # The walk stops _CHECKPOINT_MARGIN_SECONDS before the deadline: a and b fit, c doesn't.
    deadline = clock.now + 15.0 + _lp._CHECKPOINT_MARGIN_SECONDS

    with pytest.raises(_lp.LogScanIncomplete):
        _lp._cached_log_records(root, "*.jsonl", cache, parser, 7, walker=walker, deadline=deadline)
    assert parsed == ["a.jsonl", "b.jsonl"]
    saved = json.loads(cache.read_text())
    assert saved["version"] == 7
    assert sorted(Path(k).name for k in saved["files"]) == ["a.jsonl", "b.jsonl"]   # progress kept

    # Next refresh: only c is parsed; the result equals a cache-less full parse.
    parsed.clear()
    records = _lp._cached_log_records(root, "*.jsonl", cache, parser, 7, walker=walker,
                                      deadline=clock.now + 100.0)
    assert parsed == ["c.jsonl"]
    truth = _lp._cached_log_records(root, "*.jsonl", None, _counting_parser(_FakeClock(), 0, []), 7,
                                    walker=walker)
    assert records == truth
    assert sorted(Path(k).name for k in json.loads(cache.read_text())["files"]) == ["a.jsonl", "b.jsonl", "c.jsonl"]


def test_cold_cache_converges_even_when_no_refresh_fits_a_full_parse(tmp_path, monkeypatch):
    """Each refresh has time for ONE file; checkpoints let the third
    refresh complete."""
    root, walker = _three_files(tmp_path)
    cache = tmp_path / "cache" / "x_logs.json"
    clock = _FakeClock()
    monkeypatch.setattr(_lp, "time", clock)
    parsed: list[str] = []
    parser = _counting_parser(clock, 10.0, parsed)
    outcomes = []
    for _refresh in range(3):
        deadline = clock.now + 5.0 + _lp._CHECKPOINT_MARGIN_SECONDS
        try:
            _lp._cached_log_records(root, "*.jsonl", cache, parser, 7, walker=walker, deadline=deadline)
            outcomes.append("complete")
        except _lp.LogScanIncomplete:
            outcomes.append("cut")
    assert outcomes == ["cut", "cut", "complete"]
    assert parsed == ["a.jsonl", "b.jsonl", "c.jsonl"]           # each file parsed exactly once


def test_cut_walk_keeps_unvisited_entries_of_a_same_version_cache(tmp_path, monkeypatch):
    root, walker = _three_files(tmp_path)
    cache = tmp_path / "cache" / "x_logs.json"
    clock = _FakeClock()
    monkeypatch.setattr(_lp, "time", clock)
    parsed: list[str] = []
    parser = _counting_parser(clock, 10.0, parsed)
    _lp._cached_log_records(root, "*.jsonl", cache, parser, 7, walker=walker)    # warm, complete
    _bump_mtime(root / "a.jsonl")                                              # a changed
    parsed.clear()
    with pytest.raises(_lp.LogScanIncomplete):
        _lp._cached_log_records(root, "*.jsonl", cache, parser, 7, walker=walker,
                                deadline=clock.now + 5.0 + _lp._CHECKPOINT_MARGIN_SECONDS)
    assert parsed == ["a.jsonl"]
    files = json.loads(cache.read_text())["files"]
    assert sorted(Path(k).name for k in files) == ["a.jsonl", "b.jsonl", "c.jsonl"]  # b, c kept


def test_compute_local_cost_summaries_never_archives_a_cut_scan(monkeypatch):
    """A cut walk propagates out of the cost scan, so update_cost_archive never sees a
    partial month total and build_snapshot reports cost_summary_timeout."""
    from providers import cost as costmod
    archived = []
    monkeypatch.setattr(costmod, "update_cost_archive", lambda *a, **k: archived.append(a))

    def cut(**_kw):
        raise accounting.LogScanIncomplete("cut")

    monkeypatch.setattr(accounting, "local_codex_token_summary", cut)
    with pytest.raises(TimeoutError):
        costmod.compute_local_cost_summaries(deadline=time.time() + 60)
    assert archived == []


# --- Prompt-length tiers: the boundary, each provider's prompt size, per-request paths ----
# conftest gives every test an empty home, so the cases below that don't patch
# model_pricing bill from the embedded _FALLBACK_PRICING rows.

def test_prompt_tier_prices_switches_only_over_the_threshold():
    prices = dict(_HAIKU_5_5_PRICES)
    assert accounting.prompt_tier_prices(prices, 100_000) is prices
    assert accounting.prompt_tier_prices(prices, 100_001) == {
        "input": 0.50, "output": 2.50, "cache_write": 0.625, "cache_write_1h": 1.00, "cache_read": 0.05}
    assert prices == _HAIKU_5_5_PRICES                    # the catalog entry is untouched
    untiered = {"input": 1.0, "output": 2.0}
    assert accounting.prompt_tier_prices(untiered, 10**9) is untiered


def test_usage_cost_usd_prompt_one_token_over_the_threshold_takes_the_tier():
    # 100_001 tokens is "over 100,000": every rate moves to the tier.
    with patch("accounting.pricing.model_pricing") as mock_pricing:
        mock_pricing.return_value = dict(_HAIKU_5_5_PRICES)
        usage = {"input_tokens": 1_001, "output_tokens": 2_000,
                 "cache_read_input_tokens": 69_000,
                 "cache_creation_input_tokens": 30_000}
        cost = accounting.usage_cost_usd(usage, "claude-haiku-5-5")
        # 1001*0.50 + 2000*2.50 + 30000*0.625 + 69000*0.05
        #  = 500.5 + 5000 + 18750 + 3450 = 27700.5 -> $0.0277005
        assert cost == pytest.approx(0.0277005)


def test_prompt_size_anthropic_counts_cache_writes_and_reads():
    # Claude: fresh input + cache writes + cache reads. 1_000 + 29_000 + 70_000 = 100_000
    # is the base tier; one more cache-read token passes Haiku 5.5's 100K.
    at = accounting.usage_cost_usd({"input_tokens": 1_000, "cache_creation_input_tokens": 29_000,
                                    "cache_read_input_tokens": 70_000}, "claude-haiku-5-5")
    over = accounting.usage_cost_usd({"input_tokens": 1_000, "cache_creation_input_tokens": 29_000,
                                      "cache_read_input_tokens": 70_001}, "claude-haiku-5-5")
    # 1_000*0.10 + 29_000*0.125 + 70_000*0.01 = 4_425
    assert at == pytest.approx(0.004425)
    # 1_000*0.50 + 29_000*0.625 + 70_001*0.05 = 22_125.05
    assert over == pytest.approx(0.02212505)


def test_prompt_size_openai_counts_cached_tokens_once():
    # Codex/OpenAI: cached_input_tokens is INSIDE input_tokens, so the prompt is input_tokens
    # alone. 272_000 with 200_000 cached is the base tier (adding cached again would read
    # 472_000 and wrongly take the tier); 272_001 is over GPT-5.5's 272K.
    at = accounting.usage_cost_usd({"input_tokens": 272_000, "cached_input_tokens": 200_000,
                                    "output_tokens": 1_000}, "gpt-5.5")
    over = accounting.usage_cost_usd({"input_tokens": 272_001, "cached_input_tokens": 200_000,
                                      "output_tokens": 1_000}, "gpt-5.5")
    # 72_000*5 + 1_000*30 + 200_000*0.5 = 490_000
    assert at == pytest.approx(0.49)
    # 72_001*10 + 1_000*45 + 200_000*1.0 = 965_010
    assert over == pytest.approx(0.96501)


def test_prompt_size_gemini_adds_the_tool_use_prompt():
    # Gemini CLI: `cached` is inside `input`; the tool-use prompt adds on top.
    # 199_000 + 1_000 = 200_000 stays on 2.5 Pro's base rates; one more tool token is over.
    at = accounting.usage_cost_usd({"input": 199_000, "cached": 100_000, "tool": 1_000,
                                    "output": 1_000}, "gemini-2.5-pro")
    over = accounting.usage_cost_usd({"input": 199_000, "cached": 100_000, "tool": 1_001,
                                      "output": 1_000}, "gemini-2.5-pro")
    # 99_000*1.25 + 1_000*1.25 + 100_000*0.125 + 1_000*10 = 147_500
    assert at == pytest.approx(0.1475)
    # 99_000*2.5 + 1_001*2.5 + 100_000*0.25 + 1_000*15 = 290_002.5
    assert over == pytest.approx(0.2900025)


def test_prompt_size_xai_takes_the_tier_at_exactly_200k():
    # xAI bills "200K or more" at the tier (stored threshold 199_999). The Grok CLI's
    # prompt_tokens include its cached tokens, and the CLI prices at grok-build-0.1.
    under = accounting.usage_cost_usd({"input_tokens": 199_999, "cached_input_tokens": 100_000,
                                       "output_tokens": 1_000}, "grok-build-0.1")
    at = accounting.usage_cost_usd({"input_tokens": 200_000, "cached_input_tokens": 100_000,
                                    "output_tokens": 1_000}, "grok-build-0.1")
    # 99_999*1 + 1_000*2 + 100_000*0.2 = 121_999
    assert under == pytest.approx(0.121999)
    # 100_000*2 + 1_000*4 + 100_000*0.4 = 244_000
    assert at == pytest.approx(0.244)


def test_claude_summary_tiers_each_request_not_the_day(tmp_path):
    """Two 60K-token Haiku 5.5 requests on one day are 120K together, but each is under
    100K: both bill at the base rate. A single 120K request bills at the tier."""
    def summary_for(*inputs):
        proj = tmp_path / f"proj{len(inputs)}"
        proj.mkdir()
        lines = [json.dumps({"type": "assistant", "timestamp": _NOW.isoformat(), "requestId": f"r{i}",
                             "message": {"id": f"msg_{i}", "model": "claude-haiku-5-5",
                                         "usage": {"input_tokens": n, "output_tokens": 100}}})
                 for i, n in enumerate(inputs)]
        (proj / "session.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return accounting.local_claude_token_summary(projects_dir=proj, now=_NOW, cache_dir=None)

    # 2 x (60_000*0.10 + 100*0.50) = 12_100 -> $0.0121
    assert summary_for(60_000, 60_000)["costToday"] == pytest.approx(0.0121)
    # 120_000*0.50 + 100*2.50 = 60_250 -> $0.06025
    assert summary_for(120_000)["costToday"] == pytest.approx(0.06025)


def test_codex_summary_tiers_each_request_not_the_day(tmp_path):
    """Two 150K-token GPT-5.5 requests are 300K together, past the 272K tier, but each
    request is priced alone at the base rate. A single 300K request bills at the tier."""
    def summary_for(*inputs):
        sess = tmp_path / f"sessions{len(inputs)}"
        sess.mkdir()
        lines = [json.dumps({"timestamp": _NOW.isoformat(), "payload": {"model": "gpt-5.5"}})]
        lines += [_codex_tc(last={"input_tokens": n, "output_tokens": 1_000, "total_tokens": n + 1_000})
                  for n in inputs]
        (sess / "rollout.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return accounting.local_codex_token_summary(sessions_dir=sess, now=_NOW, cache_dir=None)

    # 2 x (150_000*5 + 1_000*30) = 1_560_000 -> $1.56
    assert summary_for(150_000, 150_000)["costToday"] == pytest.approx(1.56)
    # 300_000*10 + 1_000*45 = 3_045_000 -> $3.045
    assert summary_for(300_000)["costToday"] == pytest.approx(3.045)


# --- Parse-cache version discipline ---------------------------------------------------
# The parse caches are keyed by *_PARSE_VERSION; an output-shape change without a bump
# serves stale records forever. Each parser's output on a fixed fixture is hashed and pinned
# next to its version.

def _fingerprint(obj):
    import hashlib
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:16]


def _fixture_claude(tmp_path):
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 7,
             "cache_creation_input_tokens": 3,
             "cache_creation": {"ephemeral_5m_input_tokens": 1, "ephemeral_1h_input_tokens": 2},
             "iterations": [
                 {"type": "message", "input_tokens": 10, "output_tokens": 5},
                 {"type": "advisor_message", "model": "claude-opus-5-5", "input_tokens": 40,
                  "output_tokens": 9, "cache_read_input_tokens": 6,
                  "cache_creation_input_tokens": 2, "service_tier": "standard",
                  "cache_creation": {"ephemeral_5m_input_tokens": 0,
                                     "ephemeral_1h_input_tokens": 2}}]}
    lines = [
        {"type": "assistant", "timestamp": "2026-01-02T03:04:05Z", "uuid": "u1",
         "requestId": "req1", "message": {"id": "msg1", "model": "claude-opus-4-8",
                                          "stop_reason": "end_turn", "usage": usage,
                                          "content": [{"type": "text", "text": "hello"}]}},
        {"type": "assistant", "timestamp": "2026-01-02T03:04:06Z", "uuid": "u2",
         "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 4, "output_tokens": 1},
                     "content": [{"type": "tool_use", "input": {"a": "bcdefgh"}}]}},
        {"type": "user", "timestamp": "2026-01-02T03:04:07Z"},
    ]
    text = "\n".join(json.dumps(x) for x in lines) + "\n"
    main = tmp_path / "p" / "s.jsonl"
    sub = tmp_path / "p" / "s" / "subagents" / "a.jsonl"
    for f in (main, sub):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return main, sub


def _fixture_codex(tmp_path):
    t1 = {"input_tokens": 1000, "cached_input_tokens": 200, "output_tokens": 100,
          "reasoning_output_tokens": 30, "total_tokens": 1100}
    t2 = {"input_tokens": 3000, "cached_input_tokens": 500, "output_tokens": 300,
          "reasoning_output_tokens": 50, "total_tokens": 3300}
    lines = [json.dumps({"timestamp": "2026-01-02T03:04:05Z", "payload": {"model": "gpt-5-codex"}}),
             _codex_tc(last=t1, total=t1), _codex_tc(last=t1, total=t1), _codex_tc(total=t2)]
    f = tmp_path / "rollout.jsonl"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f


def _fixture_grok(tmp_path):
    ts = dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC)
    lines = [json.dumps({"ts": ts.isoformat(), "msg": "model changed", "sid": "s1",
                         "ctx": {"model": "grok-build"}}),
             _grok_done(ts, "s1", 5000, 1200, 400, reasoning=100)]
    f = tmp_path / "unified.jsonl"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f


def _fixture_gemini(tmp_path):
    session = {"messages": [
        {"type": "gemini", "timestamp": "2026-01-02T03:04:05Z", "model": "gemini-2.5-pro",
         "tokens": {"input": 100, "output": 20, "cached": 10, "thoughts": 5, "tool": 3, "total": 138}},
        {"type": "user", "timestamp": "2026-01-02T03:04:04Z"}]}
    f = tmp_path / "session.json"
    f.write_text(json.dumps(session), encoding="utf-8")
    return f


# (version, fingerprint of the parser's output on the fixture above)
_PARSE_PINS = {
    "claude": (7, "7a27587609cb9edd"),
    "codex": (4, "817c53347d7add9d"),
    "grok": (3, "610763b0f302ac40"),
    "gemini": (4, "08a92be3066fcd9c"),
}


def test_parse_cache_versions_track_output_shape(tmp_path):
    from accounting import log_parsers as lp
    main, sub = _fixture_claude(tmp_path)
    got = {
        "claude": (lp._CLAUDE_PARSE_VERSION,
                   _fingerprint([lp._parse_claude_file(main), lp._parse_claude_file(sub)])),
        "codex": (lp._CODEX_PARSE_VERSION, _fingerprint(lp._parse_codex_file(_fixture_codex(tmp_path)))),
        "grok": (lp._GROK_PARSE_VERSION, _fingerprint(lp._parse_grok_file(_fixture_grok(tmp_path)))),
        "gemini": (lp._GEMINI_PARSE_VERSION, _fingerprint(lp._parse_gemini_file(_fixture_gemini(tmp_path)))),
    }
    for name, pin in _PARSE_PINS.items():
        assert got[name] == pin, (
            f"{name} parser output (or its version) changed: now {got[name]}, pinned {pin}. "
            f"If the record shape changed, bump _{name.upper()}_PARSE_VERSION in "
            f"accounting/log_parsers.py, then repin _PARSE_PINS['{name}'] to the new pair.")


@pytest.mark.parametrize("period_type", ["USAGE_PERIOD_TYPE_WEEKLY", "USAGE_PERIOD_TYPE_MONTHLY", ""])
def test_grok_billing_label_is_never_flagged_as_extra_usage(period_type):
    """parse_grok_billing_config avoids "credits"/"monthly"/"extra" in its labels because
    enrich_ui_formatting turns those words into isExtraUsage (the on-demand dollar slot)."""
    import parsers
    event = {"ctx": {"config": {
        "creditUsagePercent": 40.0,
        "currentPeriod": {"type": period_type or None, "start": "2026-07-04T13:20:44+00:00",
                          "end": "2026-07-11T13:20:44+00:00"}}}}
    parsed = parsers.parse_grok_billing_config(event)
    providers = {"grok": {"limits": parsed["limits"]}}
    accounting.enrich_ui_formatting(providers)
    row = providers["grok"]["limits"][0]
    assert row["isExtraUsage"] is False, f"label {row['label']!r} reads as extra usage"
    assert "formattedExtraUsageDetail" not in providers["grok"]


def test_usage_cost_usd_claude_fast_mode_doubles_every_lane():
    """Fast mode bills 2x on every lane (Opus 5.5 $8/$40 vs $4/$20), cache rates included;
    the flag survives slim_usage so cached records keep it, and non-Claude models ignore it."""
    from accounting import pricing
    usage = {"input_tokens": 4231, "output_tokens": 812, "cache_creation_input_tokens": 19004,
             "cache_read_input_tokens": 145233, "service_tier": "standard",
             "cache_creation": {"ephemeral_5m_input_tokens": 15004, "ephemeral_1h_input_tokens": 4000}}
    fast = dict(usage, speed="fast")
    std_cost = pricing.usage_cost_usd(usage, "claude-opus-5-5")
    assert pricing.usage_cost_usd(dict(usage, speed="standard"), "claude-opus-5-5") == std_cost
    assert pricing.usage_cost_usd(fast, "claude-opus-5-5") == 2 * std_cost
    assert pricing.usage_cost_usd(pricing.slim_usage(fast), "claude-opus-5-5") == 2 * std_cost
    split = pricing.usage_split(fast, "claude-opus-5-5")
    assert split.cost == 2 * std_cost
    assert abs(sum(split.type_costs) - split.cost) < 1e-12
    assert pricing.slim_usage(dict(usage, speed="standard")).get("speed") is None
    gpt = {"input_tokens": 1000, "output_tokens": 100}
    assert pricing.usage_cost_usd(dict(gpt, speed="fast"), "gpt-5.5") == pricing.usage_cost_usd(gpt, "gpt-5.5")


def test_session_row_shows_its_forecast_in_plain_words():
    def row(**extra):
        return {"label": "Session", "percent": 40.0, "unit": "%", "windowMinutes": 300,
                "resetAt": "2026-09-17T20:00:00+00:00", **extra}

    providers = {"claude": {"label": "Claude", "status": "ok", "limits": [
        row(forecastText="Runs out in 3h 0m", detailLeftText="3% in deficit", detailRightText="Runs out in 3h 0m"),
        row(),                                  # too early to forecast: no line
        row(forecastText="Lasts to reset", idle=True),
        row(forecastText="Lasts to reset", detailText="Own detail"),
        {"label": "Weekly", "percent": 17.0, "unit": "%", "windowMinutes": 10080,
         "forecastText": "Runs out in 4d 14h", "pacePercent": 12.5,
         "detailLeftText": "3% in deficit", "detailRightText": "Runs out in 4d 14h"},
    ]}}
    accounting.enrich_ui_formatting(providers)
    forecast, early, idle, own, weekly = providers["claude"]["limits"]
    assert forecast["formattedDetailText"] == "At this pace: runs out in 3h 0m"
    assert early["formattedDetailText"] == ""
    assert idle["formattedDetailText"] == ""
    assert own["formattedDetailText"] == "Own detail"
    assert weekly["formattedDetailText"].startswith("Pace: ")


def test_prompt_tier_prices_reuses_cached_catalog_tier_without_mutating_base():
    """Catalog entries reuse a precomputed long-context tier dict across hits while
    leaving the base catalog entry untouched; ad-hoc dicts still build a fresh dict."""
    prices = accounting.model_pricing("claude-haiku-5-5")
    before = dict(prices)
    t1 = accounting.prompt_tier_prices(prices, 100_001)
    t2 = accounting.prompt_tier_prices(prices, 250_000)
    assert t1 is t2
    assert t1 is not prices
    assert prices == before
    assert all(not k.startswith("long_") for k in t1)
    assert t1["input"] == before["long_input"]
    assert t1["output"] == before["long_output"]

    adhoc = dict(before)
    t_adhoc = accounting.prompt_tier_prices(adhoc, 100_001)
    assert t_adhoc == t1
    assert t_adhoc is not t1
    assert adhoc == before


def test_bucket_add_preserves_totals_and_reuses_model_slots():
    """bucket_add lazily initializes missing 'models' without adding stray keys, reuses
    existing model slot dicts across hits, and preserves exact token and float cost totals."""
    bucket = {"tokens": 0, "cost": 0.0}
    accounting.bucket_add(bucket, 100, 0, "claude-opus-4-6")
    assert set(bucket.keys()) == {"tokens", "cost", "models"}
    slot = bucket["models"]["claude-opus-4-6"]
    assert isinstance(slot["cost"], float)
    assert slot == {"cost": 0.0, "tokens": 100}

    accounting.bucket_add(bucket, 250, 0.25, "claude-opus-4-6")
    assert bucket["models"]["claude-opus-4-6"] is slot
    assert bucket["tokens"] == 350
    assert bucket["cost"] == pytest.approx(0.25)
    assert slot == {"cost": pytest.approx(0.25), "tokens": 350}


def test_usage_counts_preserves_alias_precedence_in_single_pass():
    """Single-pass extraction preserves exact alias precedence regardless of key order
    and ignores zero/negative higher-priority aliases."""
    from accounting import pricing
    # Higher-precedence input_tokens wins even when inserted after lower-precedence input.
    c1 = pricing._usage_counts({"input": 999, "input_tokens": 123, "output": 50, "output_tokens": 77})
    assert c1.input == 123
    assert c1.output == 77
    # Non-positive higher-precedence alias falls through to lower-precedence positive alias.
    c2 = pricing._usage_counts({"input_tokens": 0, "input": 456, "output_tokens": -5, "output": 89})
    assert c2.input == 456
    assert c2.output == 89


def test_claude_parser_prefilter_skips_json_loads_on_non_assistant_lines(tmp_path, monkeypatch):
    ts = _NOW.isoformat()
    skipped_lines = [
        json.dumps({"type": "user", "timestamp": ts, "message": {"role": "user", "content": "hi"}}),
        json.dumps({"type": "progress", "timestamp": ts, "data": {"status": "running"}}),
        json.dumps({"type": "system", "timestamp": ts, "content": "init"}),
        json.dumps({"type": "summary", "timestamp": ts, "summary": "done"}),
        json.dumps({"type": "assistant", "timestamp": ts, "message": {"id": "msg_no_usage", "content": []}}),
        '{"type": "user", "timestamp": "' + ts + '", "text": "\\u001b[32mok\\u001b[0m"}',
        '{"type": "user", "timestamp": "' + ts + '", "text": "em\\u2014dash"}',
    ]
    valid_assistant = json.dumps({
        "type": "assistant",
        "timestamp": ts,
        "requestId": "req_kept",
        "message": {
            "id": "msg_kept",
            "model": "claude-sonnet-4-5-20250929",
            "usage": {"input_tokens": 100, "output_tokens": 25},
        },
    })
    # False positives: fall through to json.loads and are discarded by record.get("type") != "assistant".
    false_positives = [
        json.dumps({"type": "user", "timestamp": ts, "role": "assistant", "usage": {"input_tokens": 1}}),
    ]
    f = tmp_path / "session.jsonl"
    f.write_text("\n".join(skipped_lines + [valid_assistant] + false_positives) + "\n", encoding="utf-8")

    decoded = []
    real_loads = _lp.json.loads

    def spy_loads(raw, *args, **kwargs):
        decoded.append(raw)
        return real_loads(raw, *args, **kwargs)

    monkeypatch.setattr(_lp.json, "loads", spy_loads)
    records = _lp._parse_claude_file(f)
    assert records is not None
    assert len(records) == 1
    assert records[0]["r"] == "msg_kept"
    assert records[0]["u"] == {"input_tokens": 100, "output_tokens": 25}
    assert len(decoded) == 1 + len(false_positives)


def test_claude_parser_prefilter_preserves_whitespace_escapes_advisor_subagent_and_tail(tmp_path):
    ts = _NOW.isoformat()
    ws_line = (
        '{"type" : "assistant" , "timestamp" : "' + ts + '" , "requestId" : "req_ws" , '
        '"message" : { "id" : "msg_ws" , "model" : "claude-sonnet-4-5-20250929" , '
        '"usage" : { "input_tokens" : 10 , "output_tokens" : 5 } } }'
    )
    esc_assistant = (
        '{"type": "\\u0061ssistant", "timestamp": "' + ts + '", "requestId": "req_ea", '
        '"message": {"id": "msg_ea", "model": "claude-sonnet-4-5-20250929", '
        '"usage": {"input_tokens": 20, "output_tokens": 6}}}'
    )
    esc_usage = (
        '{"type": "assistant", "timestamp": "' + ts + '", "requestId": "req_eu", '
        '"message": {"id": "msg_eu", "model": "claude-sonnet-4-5-20250929", '
        '"\\u0075sage": {"input_tokens": 30, "output_tokens": 7}}}'
    )
    advisor_line = json.dumps({
        "type": "assistant",
        "timestamp": ts,
        "requestId": "req_adv",
        "message": {
            "id": "msg_adv",
            "model": "claude-sonnet-4-5-20250929",
            "usage": {
                "input_tokens": 40,
                "output_tokens": 8,
                "iterations": [
                    {"type": "message", "input_tokens": 40, "output_tokens": 8},
                    {"type": "advisor_message", "model": "claude-opus-4-6",
                     "input_tokens": 100, "output_tokens": 20},
                ],
            },
        },
    })
    zero_usage = json.dumps({
        "type": "assistant",
        "timestamp": ts,
        "requestId": "req_zero",
        "message": {"id": "msg_zero", "usage": {"input_tokens": 0, "output_tokens": 0}},
    })
    noise = json.dumps({"type": "user", "timestamp": ts, "content": "noise"})

    f = tmp_path / "edge.jsonl"
    part1 = "\n".join([noise, ws_line, noise, esc_assistant]) + "\n"
    part2 = "\n".join([noise, esc_usage, zero_usage, advisor_line, noise]) + "\n"
    f.write_text(part1 + part2, encoding="utf-8")

    full = _lp._parse_claude_file(f)
    assert full is not None
    assert [r["r"] for r in full] == ["msg_ws", "msg_ea", "msg_eu", "msg_adv"]
    assert full[3]["u"]["advisor"] == [["claude-opus-4-6", {"input_tokens": 100, "output_tokens": 20}]]

    # Incremental byte-range parsing with skipped lines before, inside, and after [start, end).
    split_off = len(part1.encode("utf-8"))
    total_off = len((part1 + part2).encode("utf-8"))
    head = _lp._parse_claude_file(f, 0, split_off)
    tail = _lp._parse_claude_file(f, split_off, total_off)
    assert head is not None and tail is not None
    assert head + tail == full

    # Subagent transcript keeps non-final visible output chars and final marker.
    sub_dir = tmp_path / "proj" / "sess" / "subagents"
    sub_dir.mkdir(parents=True)
    sub_file = sub_dir / "agent-1.jsonl"
    sub_file.write_text(
        noise + "\n"
        + _cc_line("req_sub", "u-sub-1", 4, [{"type": "text", "text": "a" * 400}])
        + noise + "\n"
        + _cc_line("req_sub", "u-sub-2", 40, [], stop_reason="end_turn", details=True),
        encoding="utf-8",
    )
    sub_recs = _lp._parse_claude_file(sub_file)
    assert sub_recs is not None
    assert len(sub_recs) == 2
    assert sub_recs[0]["v"] == 400 and sub_recs[0]["i"] == "u-sub-1" and "f" not in sub_recs[0]
    assert sub_recs[1]["f"] == 1 and "v" not in sub_recs[1]


def test_claude_summary_caches_model_pricing_per_model_and_day(tmp_path):
    """local_claude_token_summary resolves model_pricing once per distinct (model, day_key)
    pair per refresh, even across many requests, tiers, fast mode, and advisor calls."""
    now = dt.datetime(2026, 12, 1, 15, 0).astimezone()
    day1 = dt.datetime(2026, 11, 30, 10, 0).astimezone()
    day2_h10 = dt.datetime(2026, 12, 1, 10, 0).astimezone()
    day2_h14 = dt.datetime(2026, 12, 1, 14, 0).astimezone()

    lines = []
    idx = 0
    for ts in (day1, day2_h10, day2_h14):
        for i in range(4):
            idx += 1
            usage: dict = {
                "input_tokens": 60_000 if i % 2 == 0 else 120_000,
                "output_tokens": 500,
                "cache_read_input_tokens": 1_000,
                "cache_creation_input_tokens": 2_000,
            }
            if i == 1:
                usage["speed"] = "fast"
            if i == 2:
                usage["iterations"] = [
                    {"type": "advisor_message", "model": "claude-opus-4-6",
                     "input_tokens": 3_000, "output_tokens": 400},
                ]
            lines.append(json.dumps({
                "type": "assistant",
                "timestamp": ts.isoformat(),
                "requestId": f"req_{idx}",
                "message": {"id": f"msg_{idx}", "model": "claude-haiku-5-5", "usage": usage},
            }))
        for i in range(3):
            idx += 1
            lines.append(json.dumps({
                "type": "assistant",
                "timestamp": ts.isoformat(),
                "requestId": f"req_{idx}",
                "message": {
                    "id": f"msg_{idx}",
                    "model": "gemini-4-argon",
                    "usage": {"input_tokens": 10_000, "output_tokens": 200},
                },
            }))

    (tmp_path / "session.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    from accounting import pricing

    real_model_pricing = pricing.model_pricing
    dated_calls: list[tuple[str | None, str]] = []

    def spy_model_pricing(model, usage_date=None):
        if usage_date is not None:
            dated_calls.append((model, usage_date))
        return real_model_pricing(model, usage_date)

    with patch("accounting.pricing.model_pricing", side_effect=spy_model_pricing):
        summary = accounting.local_claude_token_summary(
            projects_dir=tmp_path, now=now, cache_dir=None
        )

    assert summary is not None
    # 3 models x 2 distinct days = 6 distinct (model, day_key) pairs.
    expected_pairs = {
        ("claude-haiku-5-5", "2026-11-30"),
        ("claude-haiku-5-5", "2026-12-01"),
        ("claude-opus-4-6", "2026-11-30"),
        ("claude-opus-4-6", "2026-12-01"),
        ("gemini-4-argon", "2026-11-30"),
        ("gemini-4-argon", "2026-12-01"),
    }
    assert set(dated_calls) == expected_pairs
    assert len(dated_calls) == len(expected_pairs)


def test_claude_summary_lane_aggregation_matches_per_request_pricing(tmp_path, monkeypatch):
    """Aggregated lane pricing in local_claude_token_summary matches per-request usage_split
    across mixed base/long prompt tiers, dated intro-to-list transitions, fast mode, 5m/1h
    cache writes, and advisor sub-inferences."""
    import pricing_data
    from accounting import pricing

    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    monkeypatch.setattr(pricing_data, "_today", lambda: "2026-12-15")
    pricing_data.invalidate_cache()
    try:
        now = dt.datetime(2026, 12, 2, 16, 30).astimezone()
        timestamps = [
            dt.datetime(2026, 11, 20, 9, 15).astimezone(),   # in 30d, outside 7d & month
            dt.datetime(2026, 11, 30, 11, 0).astimezone(),   # intro rate day (in 7d)
            dt.datetime(2026, 12, 1, 14, 0).astimezone(),    # list rate day (in 7d & month)
            dt.datetime(2026, 12, 2, 9, 10).astimezone(),    # today hour 9
            dt.datetime(2026, 12, 2, 15, 45).astimezone(),   # today hour 15
        ]
        entries = [
            # Base-tier Haiku 5.5 (60K <= 100K) with 5m+1h cache writes
            (timestamps[3], "claude-haiku-5-5", {
                "input_tokens": 50_000, "output_tokens": 1_200,
                "cache_read_input_tokens": 5_000, "cache_creation_input_tokens": 5_000,
                "cache_creation": {"ephemeral_1h_input_tokens": 2_000, "ephemeral_5m_input_tokens": 3_000},
            }),
            # Second base-tier Haiku 5.5 in same hour (sum > 100K, each <= 100K -> both base)
            (timestamps[3], "claude-haiku-5-5", {
                "input_tokens": 55_000, "output_tokens": 800,
                "cache_read_input_tokens": 4_000,
            }),
            # Long-tier Haiku 5.5 (120K > 100K) in same hour
            (timestamps[3], "claude-haiku-5-5", {
                "input_tokens": 110_000, "output_tokens": 900,
                "cache_read_input_tokens": 10_000,
            }),
            # Fast-mode Opus 4.6 + advisor sub-inference (advisor must NOT carry fast mode)
            (timestamps[4], "claude-opus-4-6", {
                "input_tokens": 12_000, "output_tokens": 2_500,
                "cache_read_input_tokens": 40_000,
                "speed": "fast",
                "iterations": [
                    {"type": "message", "input_tokens": 12_000, "output_tokens": 2_500},
                    {"type": "advisor_message", "model": "claude-haiku-5-5",
                     "input_tokens": 105_000, "output_tokens": 600},
                    {"type": "advisor_message", "model": "claude-haiku-5-5",
                     "input_tokens": 40_000, "output_tokens": 300},
                ],
            }),
            # Standard-mode Opus 4.6 in same hour
            (timestamps[4], "claude-opus-4-6", {
                "input_tokens": 8_000, "output_tokens": 1_100,
            }),
            # Dated intro-to-list transition: gemini-4-argon before and on 2026-12-01
            (timestamps[1], "gemini-4-argon", {"input_tokens": 250_000, "output_tokens": 5_000}),
            (timestamps[1], "gemini-4-argon", {"input_tokens": 150_000, "output_tokens": 3_000}),
            (timestamps[2], "gemini-4-argon", {"input_tokens": 250_000, "output_tokens": 5_000}),
            (timestamps[2], "gemini-4-argon", {"input_tokens": 150_000, "output_tokens": 3_000}),
            # Older 30d entry outside 7d and current calendar month
            (timestamps[0], "claude-sonnet-4-5", {
                "input_tokens": 30_000, "output_tokens": 4_000,
                "cache_creation": {"ephemeral_1h_input_tokens": 10_000},
            }),
        ]

        jsonl_lines = [
            json.dumps({
                "type": "assistant",
                "timestamp": ts.isoformat(),
                "requestId": f"req_{i}",
                "message": {"id": f"msg_{i}", "model": model, "usage": usage},
            })
            for i, (ts, model, usage) in enumerate(entries)
        ]
        f = tmp_path / "session.jsonl"
        f.write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")

        actual = accounting.local_claude_token_summary(
            projects_dir=tmp_path, now=now, cache_dir=None
        )
        assert actual is not None

        # Reference: per-request usage_split + _SummaryAccumulator.add_split
        ref_acc = _lp._SummaryAccumulator(now)
        project_name, project_path, session_id = _lp._claude_path_attribution(f, (tmp_path,))
        parsed = _lp._parse_claude_file(f)
        assert parsed is not None
        for rec in parsed:
            local = accounting.parse_timestamp(rec["t"])
            assert local is not None
            day_key = local.date().isoformat()
            hour = local.hour
            is_today = local.date() == ref_acc.today
            in_30d = int(local.timestamp()) >= ref_acc.month_window_start
            u = rec["u"]
            m = rec["m"] or pricing.DEFAULT_MODEL_FOR_PROVIDER["claude"]
            parts = [(u, m)]
            if isinstance(u, dict) and "advisor" in u:
                parts += _lp._advisor_parts(u, m)
            for pu, pm in parts:
                ref_acc.add_split(
                    pricing.usage_split(pu, pm, day_key),
                    pm, day_key, hour, in_30d=in_30d, is_today=is_today,
                    project=project_name, project_path=project_path, session=session_id,
                    timestamp=int(local.timestamp()),
                )
        expected = ref_acc.build("local-claude-logs")
        assert actual == expected
    finally:
        pricing_data.invalidate_cache()


def test_claude_summary_explicit_total_edge_cases(tmp_path):
    """Records with explicit total_tokens both smaller and larger than their typed sum
    preserve exact per-request usage_split and unsplit accounting."""
    now = dt.datetime(2026, 12, 2, 12, 0).astimezone()
    ts = now.isoformat()
    records = [
        # explicit_total > typed sum -> unsplit = 500
        {"input_tokens": 1_000, "output_tokens": 200, "total_tokens": 1_700},
        # explicit_total < typed sum -> routed directly through usage_split
        {"input_tokens": 1_000, "output_tokens": 200, "total_tokens": 900},
        # normal record in same group
        {"input_tokens": 500, "output_tokens": 100},
    ]
    lines = [
        json.dumps({
            "type": "assistant",
            "timestamp": ts,
            "requestId": f"r_{i}",
            "message": {"id": f"m_{i}", "model": "claude-sonnet-4", "usage": u},
        })
        for i, u in enumerate(records)
    ]
    f = tmp_path / "edge.jsonl"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")

    actual = accounting.local_claude_token_summary(projects_dir=tmp_path, now=now, cache_dir=None)
    assert actual is not None

    from accounting import pricing

    ref_acc = _lp._SummaryAccumulator(now)
    project_name, project_path, session_id = _lp._claude_path_attribution(f, (tmp_path,))
    day_key = now.date().isoformat()
    for u in records:
        ref_acc.add_split(
            pricing.usage_split(u, "claude-sonnet-4", day_key),
            "claude-sonnet-4", day_key, now.hour, in_30d=True, is_today=True,
            project=project_name, project_path=project_path, session=session_id,
            timestamp=int(now.timestamp()),
        )
    expected = ref_acc.build("local-claude-logs")
    assert actual == expected


def test_slim_usage_if_nonzero_matches_total_and_slim():
    import accounting.pricing as pricing

    cases = [
        None,
        "bad",
        {},
        {"input_tokens": 0, "output_tokens": -3},
        {"input_tokens": 100, "output_tokens": 25, "service_tier": "standard"},
        {
            "input_tokens": 10,
            "cache_creation_input_tokens": 500,
            "cache_creation": {
                "ephemeral_1h_input_tokens": 300,
                "ephemeral_5m_input_tokens": 200,
                "ignored": 99,
            },
            "speed": "fast",
        },
        {"input_tokens": 10, "speed": "standard"},
        {"total_tokens": 42},
        # Nested-only cache_creation must return None (matches usage_token_total == 0).
        {"cache_creation": {"ephemeral_5m_input_tokens": 1000}},
        {"input_tokens": 0, "cache_creation": {"ephemeral_1h_input_tokens": 400}},
        # Fractional floats below 1 truncate to 0 in usage_token_total, so must return None.
        {"input_tokens": 0.5},
        {"input_tokens": 0.99, "output_tokens": 0.1},
        # Mixed fractional + >= 1 scalar keeps all positive scalar fields like slim_usage.
        {"input_tokens": 0.5, "output_tokens": 2},
    ]
    for usage in cases:
        expected = pricing.slim_usage(usage) if pricing.usage_token_total(usage) > 0 else None
        assert pricing.slim_usage_if_nonzero(usage) == expected, f"mismatch for {usage!r}"


def test_claude_parser_handles_utf8_bom(tmp_path):
    ts = _NOW.isoformat()
    line = json.dumps({
        "type": "assistant",
        "timestamp": ts,
        "requestId": "req_bom",
        "message": {
            "id": "msg_bom",
            "model": "claude-sonnet-4-5-20250929",
            "usage": {"input_tokens": 50, "output_tokens": 12},
        },
    })
    f = tmp_path / "bom.jsonl"
    f.write_bytes(b"\xef\xbb\xbf" + line.encode("utf-8") + b"\n")
    records = _lp._parse_claude_file(f)
    assert records is not None
    assert len(records) == 1
    assert records[0]["r"] == "msg_bom"
    assert records[0]["u"] == {"input_tokens": 50, "output_tokens": 12}


def test_epoch_seconds_parity_with_parse_timestamp():
    samples = [
        None,
        "",
        12345,
        "not-a-timestamp",
        "2026-04-01T12:34:56Z",
        "2026-04-01T12:34:56.789123Z",
        "2026-04-01T12:34:56+05:30",
        "2026-04-01T12:34:56-07:00",
        "2026-04-01T12:34:56",
        "1970-01-01T00:00:00Z",
        "1969-12-31T23:59:59.500000Z",
        "1969-12-31T23:59:59Z",
    ]
    for value in samples:
        parsed = accounting.parse_timestamp(value)
        if parsed is None:
            expected = None
        else:
            delta = parsed - _lp._EPOCH
            expected = delta.days * 86400 + delta.seconds
        assert _lp._epoch_seconds(value) == expected, f"mismatch for {value!r}"
    # Explicitly confirm pre-1970 sub-second timestamps round down to -1, not 0.
    assert _lp._epoch_seconds("1969-12-31T23:59:59.500000Z") == -1


def test_slim_claude_usage_if_nonzero_parity():
    import accounting.pricing as pricing

    cases = [
        None,
        "bad",
        {},
        {"input_tokens": 0, "output_tokens": -3},
        {"input_tokens": 100, "output_tokens": 25, "service_tier": "standard"},
        {
            "input_tokens": 10,
            "cache_creation_input_tokens": 500,
            "cache_read_input_tokens": 1200,
            "cache_creation": {
                "ephemeral_1h_input_tokens": 300,
                "ephemeral_5m_input_tokens": 200,
                "ignored": 99,
            },
            "speed": "fast",
        },
        {"input_tokens": 10, "speed": "standard"},
        {"total_tokens": 42},
        {"cached_input_tokens": 100, "input_tokens": 200},
        {"promptTokenCount": 50, "candidatesTokenCount": 10},
        {"cache_creation": {"ephemeral_5m_input_tokens": 1000}},
        {"input_tokens": 0, "cache_creation": {"ephemeral_1h_input_tokens": 400}},
        {"input_tokens": 0.5},
        {"input_tokens": 0.99, "output_tokens": 0.1},
        {"input_tokens": 0.5, "output_tokens": 2},
    ]
    for usage in cases:
        assert pricing.slim_claude_usage_if_nonzero(usage) == pricing.slim_usage_if_nonzero(usage), (
            f"mismatch for {usage!r}"
        )


def test_claude_bytes_fast_path_matches_full_json_across_edge_cases(tmp_path, monkeypatch):
    ts1 = _NOW.isoformat().replace("+00:00", "Z")
    ts2 = (_NOW + dt.timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
    ts3 = (_NOW + dt.timedelta(seconds=10)).isoformat().replace("+00:00", "Z")

    lines = [
        # 1. Standard compact main-session line with large content
        json.dumps({
            "parentUuid": "p1",
            "type": "assistant",
            "message": {
                "model": "claude-sonnet-4-5-20250929",
                "id": "msg_std",
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": "hello " * 500}],
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 40,
                    "cache_creation_input_tokens": 200,
                    "cache_creation": {"ephemeral_5m_input_tokens": 200},
                },
            },
            "requestId": "req_std",
            "uuid": "u_std",
            "timestamp": ts1,
        }, separators=(",", ":")).encode("utf-8"),
        # 2. UTF-8 BOM prefix
        b"\xef\xbb\xbf" + json.dumps({
            "type": "assistant",
            "timestamp": ts1,
            "message": {
                "id": "msg_bom",
                "model": "claude-sonnet-4-5-20250929",
                "content": [{"type": "text", "text": "bom body"}],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        }, separators=(",", ":")).encode("utf-8"),
        # 3. Escaped string values and \u00 Unicode escapes
        (
            '{"type":"\\u0061ssistant","timestamp":"' + ts2 + '",'
            '"message":{"id":"msg_\\u0065sc","model":"claude-opus-4",'
            '"usage":{"input_tokens":30,"output_tokens":12}}}'
        ).encode("utf-8"),
        # 4. Escaped quote inside model/id
        json.dumps({
            "type": "assistant",
            "timestamp": ts2,
            "message": {
                "id": 'msg_"quoted"',
                "model": "claude-sonnet-4",
                "usage": {"input_tokens": 20, "output_tokens": 8},
            },
        }, separators=(",", ":")).encode("utf-8"),
        # 5. Nested "usage" text and tool_use object inside message.content (with real usage)
        json.dumps({
            "type": "assistant",
            "timestamp": ts2,
            "message": {
                "id": "msg_nested_real",
                "model": "claude-sonnet-4",
                "content": [
                    {"type": "text", "text": 'raw "usage":{"input_tokens":999999}'},
                    {"type": "tool_use", "id": "toolu_1", "name": "Write",
                     "input": {"usage": {"input_tokens": 888888}}},
                ],
                "usage": {"input_tokens": 45, "output_tokens": 15},
            },
        }, separators=(",", ":")).encode("utf-8"),
        # 6. Fake "usage" inside message.content tool_use input with NO real message.usage
        json.dumps({
            "type": "assistant",
            "timestamp": ts2,
            "message": {
                "id": "msg_fake_only",
                "model": "claude-sonnet-4",
                "content": [
                    {"type": "tool_use", "id": "toolu_2", "name": "Write",
                     "input": {"usage": {"input_tokens": 777777}}},
                ],
            },
        }, separators=(",", ":")).encode("utf-8"),
        # 7. Top-level usage and top-level model
        json.dumps({
            "type": "assistant",
            "timestamp": ts3,
            "requestId": "req_top",
            "model": "claude-haiku-4-5",
            "usage": {"input_tokens": 60, "output_tokens": 20},
        }, separators=(",", ":")).encode("utf-8"),
        # 8. message.id and message.model placed AFTER message.content
        json.dumps({
            "type": "assistant",
            "timestamp": ts3,
            "message": {
                "content": [{"type": "text", "text": "body first"}],
                "id": "msg_after_content",
                "model": "claude-sonnet-4",
                "usage": {"input_tokens": 70, "output_tokens": 25},
            },
        }, separators=(",", ":")).encode("utf-8"),
        # 9. Keyless record (no id, requestId, or uuid)
        json.dumps({
            "type": "assistant",
            "timestamp": ts3,
            "message": {
                "model": "claude-sonnet-4",
                "usage": {"input_tokens": 15, "output_tokens": 5},
            },
        }, separators=(",", ":")).encode("utf-8"),
        # 10. Advisor iterations inside usage
        json.dumps({
            "type": "assistant",
            "timestamp": ts3,
            "message": {
                "id": "msg_adv",
                "model": "claude-sonnet-4",
                "content": [{"type": "text", "text": "with advisor"}],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "iterations": [
                        {"type": "message", "input_tokens": 100, "output_tokens": 20},
                        {"type": "advisor_message", "model": "claude-opus-4",
                         "input_tokens": 50, "output_tokens": 10},
                    ],
                },
            },
        }, separators=(",", ":")).encode("utf-8"),
        # 11. User line mentioning "assistant" and "usage" inside content
        json.dumps({
            "type": "user",
            "timestamp": ts3,
            "message": {
                "role": "user",
                "content": 'assistant said "usage":{"input_tokens":1}',
            },
        }, separators=(",", ":")).encode("utf-8"),
    ]

    main_file = tmp_path / "proj" / "session.jsonl"
    main_file.parent.mkdir(parents=True)
    main_file.write_bytes(b"\n".join(lines) + b"\n")

    sub_file = tmp_path / "proj" / "session" / "subagents" / "agent-1.jsonl"
    sub_file.parent.mkdir(parents=True)
    sub_lines = [
        json.dumps({
            "type": "assistant",
            "timestamp": ts1,
            "uuid": "sub_u1",
            "message": {
                "id": "sub_msg_1",
                "model": "claude-sonnet-4",
                "content": [{"type": "text", "text": "visible subagent output"}],
                "stop_reason": None,
                "usage": {"input_tokens": 100, "output_tokens": 1},
            },
        }, separators=(",", ":")),
        json.dumps({
            "type": "assistant",
            "timestamp": ts2,
            "uuid": "sub_u2",
            "message": {
                "id": "sub_msg_2",
                "model": "claude-sonnet-4",
                "content": [{"type": "text", "text": "final subagent output"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 120, "output_tokens": 30},
            },
        }, separators=(",", ":")),
    ]
    sub_file.write_text("\n".join(sub_lines) + "\n", encoding="utf-8")

    for path in (main_file, sub_file):
        fast_records = _lp._parse_claude_file(path)
        fast_state = _lp._claude_state(fast_records)
        direct_state = _lp._parse_claude_file_to_state(path)

        # Compare against forcing full-line json.loads for every line.
        monkeypatch.setattr(_lp, "_extract_claude_main_bytes",
                            lambda *_a, **_k: _lp._CLAUDE_FALLBACK)
        full_records = _lp._parse_claude_file(path)
        full_state = _lp._claude_state(full_records)
        monkeypatch.undo()

        assert fast_records == full_records, f"record parity mismatch for {path.name}"
        assert fast_state == full_state, f"state parity mismatch for {path.name}"
        assert direct_state == full_state, f"direct-fold parity mismatch for {path.name}"

        # Also verify window_start direct folding matches _claude_state filtered by window.
        win_start = _lp._epoch_seconds(ts2)
        assert win_start is not None
        direct_win = _lp._parse_claude_file_to_state(path, window_start=win_start)
        expected_win = _lp._claude_state([
            r for r in full_records
            if (t := _lp._epoch_seconds(r["t"])) is not None and t >= win_start
        ])
        assert direct_win == expected_win


def test_claude_bytes_fast_path_avoids_full_line_json_loads(tmp_path, monkeypatch):
    ts = _NOW.isoformat().replace("+00:00", "Z")
    big_marker = "LARGE_CONTENT_PAYLOAD_" + ("A" * 16384)
    line = json.dumps({
        "parentUuid": "p0",
        "type": "assistant",
        "message": {
            "model": "claude-sonnet-4-5-20250929",
            "id": "msg_fast_01",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": big_marker}],
            "stop_reason": "end_turn",
            "usage": {
                "input_tokens": 500,
                "output_tokens": 120,
                "cache_read_input_tokens": 2000,
                "cache_creation_input_tokens": 300,
                "cache_creation": {"ephemeral_5m_input_tokens": 300},
                "service_tier": "standard",
            },
        },
        "requestId": "req_fast_01",
        "uuid": "uuid_fast_01",
        "timestamp": ts,
    }, separators=(",", ":"))
    f = tmp_path / "proj" / "fast.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text(line + "\n", encoding="utf-8")

    loaded_payloads: list[str] = []
    real_loads = _lp.json.loads

    def spy_loads(raw, *args, **kwargs):
        loaded_payloads.append(raw if isinstance(raw, str) else raw.decode("utf-8", "replace"))
        return real_loads(raw, *args, **kwargs)

    monkeypatch.setattr(_lp.json, "loads", spy_loads)
    records = _lp._parse_claude_file(f)
    assert records is not None and len(records) == 1
    assert records[0]["r"] == "msg_fast_01"
    assert records[0]["m"] == "claude-sonnet-4-5-20250929"
    assert records[0]["u"] == {
        "input_tokens": 500,
        "output_tokens": 120,
        "cache_read_input_tokens": 2000,
        "cache_creation_input_tokens": 300,
        "cache_creation": {"ephemeral_5m_input_tokens": 300},
    }
    assert loaded_payloads == []

    # Direct state folding must also perform zero json.loads calls on standard compact lines.
    loaded_payloads.clear()
    state = _lp._parse_claude_file_to_state(f)
    assert state == _lp._claude_state(records)
    assert loaded_payloads == []

    # Verify exact parity against full-line json.loads.
    monkeypatch.setattr(_lp, "_extract_claude_main_bytes",
                        lambda *_a, **_k: _lp._CLAUDE_FALLBACK)
    full_records = _lp._parse_claude_file(f)
    assert records == full_records


def test_claude_bytes_usage_parser_edge_cases_parity(tmp_path, monkeypatch):
    ts = _NOW.isoformat().replace("+00:00", "Z")

    def _wrap_usage_raw(msg_id: str, usage_json: str) -> bytes:
        return (
            '{"parentUuid":"p1","type":"assistant","message":{'
            f'"model":"claude-sonnet-4-5-20250929","id":"{msg_id}",'
            '"type":"message","role":"assistant",'
            '"content":[{"type":"text","text":"body"}],'
            f'"usage":{usage_json}'
            f'}},"requestId":"req_{msg_id}","uuid":"u_{msg_id}","timestamp":"{ts}"}}'
        ).encode("utf-8")

    # Standard compact lines that should stay on the zero-json.loads bytes path.
    zero_loads_lines = [
        # Canonical order with both cache_creation subfields and speed=fast
        _wrap_usage_raw(
            "m_canon_fast",
            '{"input_tokens":100,"cache_creation_input_tokens":500,'
            '"cache_read_input_tokens":1200,'
            '"cache_creation":{"ephemeral_5m_input_tokens":200,"ephemeral_1h_input_tokens":300},'
            '"output_tokens":40,"service_tier":"standard","speed":"fast"}',
        ),
        # Canonical order with ephemeral_1h before ephemeral_5m and speed=standard
        _wrap_usage_raw(
            "m_canon_std",
            '{"input_tokens":15,"cache_creation_input_tokens":0,"cache_read_input_tokens":0,'
            '"cache_creation":{"ephemeral_1h_input_tokens":100,"ephemeral_5m_input_tokens":0},'
            '"output_tokens":25,"service_tier":"standard","speed":"standard"}',
        ),
        # Non-canonical key order with extra ignored nested dicts and extra cache_creation key
        _wrap_usage_raw(
            "m_general_nested",
            '{"output_tokens":30,"input_tokens":10,"speed":"fast",'
            '"server_tool_use":{"web_search_requests":2,"web_fetch_requests":0},'
            '"cache_creation":{"ephemeral_1h_input_tokens":50,"ignored":99},'
            '"inference_geo":"us"}',
        ),
        # Empty cache_creation dict
        _wrap_usage_raw(
            "m_empty_cc",
            '{"input_tokens":20,"output_tokens":5,"cache_creation":{},"speed":"standard"}',
        ),
        # Zero-token usage (must return _CLAUDE_SKIP even with cache_creation and speed=fast)
        _wrap_usage_raw(
            "m_zero_tokens",
            '{"input_tokens":0,"output_tokens":0,'
            '"cache_creation":{"ephemeral_5m_input_tokens":500},"speed":"fast"}',
        ),
        # Empty usage dict {}
        _wrap_usage_raw("m_empty_usage", "{}"),
    ]

    # Edge-case lines that must fall back cleanly and match _parse_claude_line_full exactly.
    fallback_lines = [
        # Negative scalar token value
        _wrap_usage_raw("m_neg", '{"input_tokens":-3,"output_tokens":10}'),
        # All-zero / negative tokens
        _wrap_usage_raw("m_all_neg", '{"input_tokens":0,"output_tokens":-5}'),
        # Fractional float below 1 alone (must be skipped)
        _wrap_usage_raw("m_float_sub1", '{"input_tokens":0.5,"output_tokens":0.25}'),
        # Fractional float alongside >= 1 scalar (keeps both, matching slim_usage_if_nonzero)
        _wrap_usage_raw("m_float_mixed", '{"input_tokens":0.5,"output_tokens":2}'),
        # Non-Claude scalar aliases
        _wrap_usage_raw("m_alias_total", '{"total_tokens":42}'),
        _wrap_usage_raw("m_alias_cached", '{"cached_input_tokens":100,"input_tokens":200}'),
        _wrap_usage_raw("m_alias_gemini", '{"promptTokenCount":50,"candidatesTokenCount":10}'),
        # Advisor iterations payload
        _wrap_usage_raw(
            "m_iterations",
            '{"input_tokens":100,"output_tokens":20,"iterations":['
            '{"type":"message","input_tokens":100,"output_tokens":20},'
            '{"type":"advisor_message","model":"claude-opus-4","input_tokens":50,"output_tokens":10}]}',
        ),
        # Duplicate keys in usage and inside cache_creation
        _wrap_usage_raw("m_dup_key", '{"input_tokens":10,"input_tokens":99,"output_tokens":5}'),
        _wrap_usage_raw(
            "m_dup_cc",
            '{"input_tokens":10,"output_tokens":5,'
            '"cache_creation":{"ephemeral_5m_input_tokens":10,"ephemeral_5m_input_tokens":77}}',
        ),
        # Escape sequence inside usage
        _wrap_usage_raw("m_esc_usage", '{"input_tokens":12,"output_tokens":4,"speed":"f\\u0061st"}'),
        # Malformed usage JSON (trailing comma, leading zero, truncated)
        _wrap_usage_raw("m_trailing_comma", '{"input_tokens":10,"output_tokens":5,}'),
        _wrap_usage_raw("m_leading_zero", '{"input_tokens":01,"output_tokens":5}'),
        _wrap_usage_raw("m_malformed_val", '{"input_tokens":bad,"output_tokens":5}'),
    ]

    # 1. Zero-json.loads lines must perform 0 json.loads calls and match full-line json.loads.
    f_fast = tmp_path / "proj" / "usage_fast.jsonl"
    f_fast.parent.mkdir(parents=True)
    f_fast.write_bytes(b"\n".join(zero_loads_lines) + b"\n")

    calls = []
    real_loads = _lp.json.loads

    def spy_loads(raw, *args, **kwargs):
        calls.append(raw)
        return real_loads(raw, *args, **kwargs)

    monkeypatch.setattr(_lp.json, "loads", spy_loads)
    fast_records = _lp._parse_claude_file(f_fast)
    fast_state = _lp._parse_claude_file_to_state(f_fast)
    assert calls == [], f"expected zero json.loads calls on compact usage lines, got {len(calls)}"
    monkeypatch.undo()

    monkeypatch.setattr(_lp, "_extract_claude_main_bytes",
                        lambda *_a, **_k: _lp._CLAUDE_FALLBACK)
    full_fast_records = _lp._parse_claude_file(f_fast)
    full_fast_state = _lp._claude_state(full_fast_records)
    monkeypatch.undo()

    assert fast_records == full_fast_records
    assert fast_state == full_fast_state

    # 2. All edge-case fallback lines must match full-line json.loads exactly.
    f_edge = tmp_path / "proj" / "usage_edge.jsonl"
    f_edge.write_bytes(b"\n".join(fallback_lines) + b"\n")

    edge_records = _lp._parse_claude_file(f_edge)
    edge_state = _lp._parse_claude_file_to_state(f_edge)

    monkeypatch.setattr(_lp, "_extract_claude_main_bytes",
                        lambda *_a, **_k: _lp._CLAUDE_FALLBACK)
    full_edge_records = _lp._parse_claude_file(f_edge)
    full_edge_state = _lp._claude_state(full_edge_records)
    monkeypatch.undo()

    assert edge_records == full_edge_records
    assert edge_state == full_edge_state


def test_claude_escaped_unicode_and_bom_parity(tmp_path):
    ts1 = (_NOW - dt.timedelta(minutes=3)).isoformat().replace("+00:00", "Z")
    ts2 = (_NOW - dt.timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
    ts3 = (_NOW - dt.timedelta(minutes=1)).isoformat().replace("+00:00", "Z")

    lines = [
        # Escaped "assistant" (\u0061) with UTF-8 BOM prefix
        b"\xef\xbb\xbf" + (
            '{"type":"\\u0061ssistant","timestamp":"' + ts1 + '",'
            '"message":{"id":"msg_esc_a","model":"claude-sonnet-4",'
            '"usage":{"input_tokens":11,"output_tokens":4}}}'
        ).encode("utf-8"),
        # Literal "assistant" + escaped "usage" (\u0075) with UTF-8 BOM prefix
        b"\xef\xbb\xbf" + (
            '{"type":"assistant","timestamp":"' + ts2 + '",'
            '"message":{"id":"msg_esc_u","model":"claude-opus-4",'
            '"\\u0075sage":{"input_tokens":22,"output_tokens":9}}}'
        ).encode("utf-8"),
        # Fast-path line with UTF-8 BOM prefix (exercises u_pos -= 3)
        b"\xef\xbb\xbf" + json.dumps({
            "type": "assistant",
            "timestamp": ts3,
            "message": {
                "id": "msg_bom_fast",
                "model": "claude-haiku-4-5",
                "content": [{"type": "text", "text": "hello bom"}],
                "usage": {"input_tokens": 33, "output_tokens": 12},
            },
        }, separators=(",", ":")).encode("utf-8"),
    ]

    main_file = tmp_path / "proj" / "bom_esc.jsonl"
    main_file.parent.mkdir(parents=True)
    raw = b"\n".join(lines) + b"\n"
    main_file.write_bytes(raw)

    sub_file = tmp_path / "proj" / "bom_esc" / "subagents" / "agent-bom.jsonl"
    sub_file.parent.mkdir(parents=True)
    sub_file.write_bytes(raw)

    line0_end = len(lines[0]) + 1
    line1_end = line0_end + len(lines[1]) + 1

    for path in (main_file, sub_file):
        records = _lp._parse_claude_file(path)
        assert records is not None
        assert [r["r"] for r in records] == ["msg_esc_a", "msg_esc_u", "msg_bom_fast"]
        assert _lp._parse_claude_file_to_state(path) == _lp._claude_state(records)

        # Byte-range slicing parity across BOM and escaped-Unicode lines
        mid_records = _lp._parse_claude_file(path, start=line0_end, end=line1_end)
        assert mid_records is not None
        assert [r["r"] for r in mid_records] == ["msg_esc_u"]
        assert _lp._parse_claude_file_to_state(path, start=line0_end, end=line1_end) == _lp._claude_state(mid_records)

    missing = tmp_path / "proj" / "does_not_exist.jsonl"
    assert _lp._parse_claude_file(missing) is None
    assert _lp._parse_claude_file_to_state(missing) is None




