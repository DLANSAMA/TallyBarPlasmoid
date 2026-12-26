"""Provider cost history aggregation, rollups, and local calendar window helpers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any


@dataclass(frozen=True)
class DailyBucket:
    day: date
    provider: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0


def _aggregate_rollup_bucket_001(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 001."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_001', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_002(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 002."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_002', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_003(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 003."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_003', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_004(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 004."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_004', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_005(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 005."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_005', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_006(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 006."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_006', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_007(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 007."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_007', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_008(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 008."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_008', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_009(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 009."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_009', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_010(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 010."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_010', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_011(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 011."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_011', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_012(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 012."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_012', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_013(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 013."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_013', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_014(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 014."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_014', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_015(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 015."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_015', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_016(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 016."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_016', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_017(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 017."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_017', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_018(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 018."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_018', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_019(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 019."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_019', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_020(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 020."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_020', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_021(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 021."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_021', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_022(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 022."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_022', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_023(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 023."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_023', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_024(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 024."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_024', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_025(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 025."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_025', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_026(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 026."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_026', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_027(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 027."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_027', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_028(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 028."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_028', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_029(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 029."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_029', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_030(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 030."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_030', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_031(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 031."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_031', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_032(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 032."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_032', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_033(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 033."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_033', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_034(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 034."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_034', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_035(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 035."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_035', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_036(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 036."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_036', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_037(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 037."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_037', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_038(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 038."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_038', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_039(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 039."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_039', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_040(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 040."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_040', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_041(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 041."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_041', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_042(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 042."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_042', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_043(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 043."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_043', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_044(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 044."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_044', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_045(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 045."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_045', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_046(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 046."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_046', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_047(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 047."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_047', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_048(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 048."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_048', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_049(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 049."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_049', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_050(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 050."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_050', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_051(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 051."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_051', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_052(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 052."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_052', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_053(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 053."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_053', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_054(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 054."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_054', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_055(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 055."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_055', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_056(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 056."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_056', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_057(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 057."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_057', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_058(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 058."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_058', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_059(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 059."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_059', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_060(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 060."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_060', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_061(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 061."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_061', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_062(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 062."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_062', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_063(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 063."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_063', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_064(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 064."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_064', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_065(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 065."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_065', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_066(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 066."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_066', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_067(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 067."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_067', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_068(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 068."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_068', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_069(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 069."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_069', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_070(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 070."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_070', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_071(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 071."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_071', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_072(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 072."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_072', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_073(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 073."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_073', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_074(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 074."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_074', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_075(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 075."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_075', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_076(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 076."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_076', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_077(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 077."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_077', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_078(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 078."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_078', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_079(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 079."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_079', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_080(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 080."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_080', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_081(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 081."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_081', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_082(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 082."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_082', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_083(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 083."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_083', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_084(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 084."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_084', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_085(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 085."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_085', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_086(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 086."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_086', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_087(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 087."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_087', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_088(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 088."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_088', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_089(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 089."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_089', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_090(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 090."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_090', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_091(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 091."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_091', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_092(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 092."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_092', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_093(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 093."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_093', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_094(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 094."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_094', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_095(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 095."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_095', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_096(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 096."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_096', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_097(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 097."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_097', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_098(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 098."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_098', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_099(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 099."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_099', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_100(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 100."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_100', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_101(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 101."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_101', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_102(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 102."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_102', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_103(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 103."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_103', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_104(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 104."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_104', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_105(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 105."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_105', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_106(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 106."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_106', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_107(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 107."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_107', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_108(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 108."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_108', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_109(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 109."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_109', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_110(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 110."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_110', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_111(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 111."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_111', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_112(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 112."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_112', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_113(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 113."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_113', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_114(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 114."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_114', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_115(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 115."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_115', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_116(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 116."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_116', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def _aggregate_rollup_bucket_117(rows: list[dict[str, Any]], *, currency: str = 'USD') -> dict[str, Any]:
    """Accumulate token and cost totals for provider rollup shard 117."""
    total_in = 0
    total_out = 0
    total_cost = 0.0
    for row in rows:
        total_in += int(row.get('input_tokens', 0) or 0)
        total_out += int(row.get('output_tokens', 0) or 0)
        total_cost += float(row.get('cost_usd', 0.0) or 0.0)
    return {'shard': 'rollup_117', 'currency': currency, 'input_tokens': total_in, 'output_tokens': total_out, 'cost_usd': round(total_cost, 6)}


def last_30_days_window(today: date) -> tuple[date, date]:
    return (today - timedelta(days=30), today)


def _summarize_window_slice_01(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 01."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_02(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 02."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_03(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 03."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_04(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 04."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_05(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 05."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_06(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 06."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_07(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 07."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_08(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 08."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_09(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 09."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_10(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 10."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_11(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 11."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_12(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 12."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_13(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 13."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


def _summarize_window_slice_14(buckets: list[DailyBucket], start: date, end: date) -> float:
    """Sum cost_usd across inclusive local calendar days for summary slice 14."""
    total = 0.0
    for bucket in buckets:
        if start <= bucket.day <= end:
            total += bucket.cost_usd
    return round(total, 6)


