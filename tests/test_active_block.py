"""Tests for active 5-hour billing-block aggregation, CLI --blocks/export, and UI helpers."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO_ROOT = Path(__file__).parent.parent
CODE_DIR = REPO_ROOT / "io.github.dlansama.tallybar" / "contents" / "code"
UI_DIR = REPO_ROOT / "io.github.dlansama.tallybar" / "contents" / "ui"
UI_HELPERS_JS = UI_DIR / "lib" / "ui_helpers.js"

sys.path.insert(0, str(CODE_DIR))

import accounting  # noqa: E402
import backend  # noqa: E402
import cli_format  # noqa: E402
from providers import cost as cost_mod  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


# ---------------------------------------------------------------------------
# Core 5-hour block window math: quota-anchored, inferred, midnight, DST
# ---------------------------------------------------------------------------


def test_quota_anchored_active_block_metrics_and_models():
    now = dt.datetime(2026, 5, 10, 14, 30, 0, tzinfo=dt.UTC)
    reset_at = dt.datetime(2026, 5, 10, 17, 0, 0, tzinfo=dt.UTC)  # 2h30m elapsed, 2h30m left
    # Block window is [12:00, 17:00)
    samples = [
        {
            "ts": int(dt.datetime(2026, 5, 10, 11, 55, 0, tzinfo=dt.UTC).timestamp()),
            "tokens": 999_000,
            "cost": 99.0,
            "models": {"claude-opus-4-6": {"cost": 99.0, "tokens": 999_000}},
        },
        {
            "ts": int(dt.datetime(2026, 5, 10, 12, 15, 0, tzinfo=dt.UTC).timestamp()),
            "tokens": 100_000,
            "cost": 5.0,
            "models": {"claude-opus-4-6": {"cost": 5.0, "tokens": 100_000}},
        },
        {
            "ts": int(dt.datetime(2026, 5, 10, 14, 10, 0, tzinfo=dt.UTC).timestamp()),
            "tokens": 50_000,
            "cost": 2.5,
            "models": {"claude-sonnet-4-6": {"cost": 2.5, "tokens": 50_000}},
        },
    ]
    block = accounting.active_block_from_samples(
        samples,
        active_hours=[int(s["ts"]) // 3600 for s in samples],
        now=now,
        quota_reset_at=reset_at.isoformat(),
    )
    assert block is not None
    assert block["windowSource"] == "quota"
    assert block["startTime"] == "2026-05-10T12:00:00+00:00"
    assert block["endTime"] == "2026-05-10T17:00:00+00:00"
    assert block["remainingMinutes"] == 150
    assert block["tokens"] == 150_000
    assert block["cost"] == pytest.approx(7.5)
    # 7.5 / 2.5 hours = 3.0 $/hr; 3.0 * 5 = 15.0 projected
    assert block["burnRatePerHour"] == pytest.approx(3.0)
    assert block["projectedCost"] == pytest.approx(15.0)
    assert [m["model"] for m in block["models"]] == ["claude-opus-4-6", "claude-sonnet-4-6"]


def test_inferred_block_rolls_forward_after_five_hour_gap():
    now = dt.datetime(2026, 5, 10, 16, 30, 0, tzinfo=dt.UTC)
    # First block: 08:15 -> [08:00, 13:00). Gap -> second block: 14:20 -> [14:00, 19:00).
    t1 = int(dt.datetime(2026, 5, 10, 8, 15, 0, tzinfo=dt.UTC).timestamp())
    t2 = int(dt.datetime(2026, 5, 10, 14, 20, 0, tzinfo=dt.UTC).timestamp())
    window = accounting.infer_active_block_window([t1 // 3600, t2 // 3600], now)
    assert window is not None
    start_ts, end_ts = window
    assert start_ts == int(dt.datetime(2026, 5, 10, 14, 0, 0, tzinfo=dt.UTC).timestamp())
    assert end_ts == int(dt.datetime(2026, 5, 10, 19, 0, 0, tzinfo=dt.UTC).timestamp())


def test_inferred_block_expired_returns_none():
    now = dt.datetime(2026, 5, 10, 19, 0, 0, tzinfo=dt.UTC)
    t1 = int(dt.datetime(2026, 5, 10, 13, 30, 0, tzinfo=dt.UTC).timestamp())
    # Block was [13:00, 18:00), now is 19:00 -> expired
    assert accounting.infer_active_block_window([t1 // 3600], now) is None


def test_inferred_block_spans_midnight():
    tz = ZoneInfo("America/New_York")
    t1 = dt.datetime(2026, 5, 10, 22, 30, 0, tzinfo=tz)
    t2 = dt.datetime(2026, 5, 11, 1, 15, 0, tzinfo=tz)
    now = dt.datetime(2026, 5, 11, 1, 30, 0, tzinfo=tz)
    samples = [
        {"ts": int(t1.timestamp()) // 60 * 60, "tokens": 10_000, "cost": 1.0, "models": {"m": {"cost": 1.0, "tokens": 10_000}}},
        {"ts": int(t2.timestamp()) // 60 * 60, "tokens": 20_000, "cost": 2.0, "models": {"m": {"cost": 2.0, "tokens": 20_000}}},
    ]
    block = accounting.active_block_from_samples(
        samples,
        active_hours=[int(t1.timestamp()) // 3600, int(t2.timestamp()) // 3600],
        now=now,
    )
    assert block is not None
    assert block["windowSource"] == "inferred"
    assert block["startTime"].startswith("2026-05-10T22:00:00")
    assert block["endTime"].startswith("2026-05-11T03:00:00")
    assert block["remainingMinutes"] == 90
    assert block["tokens"] == 30_000
    assert block["cost"] == pytest.approx(3.0)


def test_inferred_block_spans_dst_spring_forward_and_fall_back():
    tz = ZoneInfo("America/New_York")

    # Spring-forward: 2026-03-08 02:00 EST jumps to 03:00 EDT.
    # Activity at 00:30 EST (05:30 UTC) -> floored to 00:00 EST (05:00 UTC).
    # +5 elapsed hours = 10:00 UTC = 06:00 EDT.
    t_spring = dt.datetime(2026, 3, 8, 0, 30, 0, tzinfo=tz)
    now_spring = dt.datetime(2026, 3, 8, 4, 30, 0, tzinfo=tz)  # 08:30 UTC -> 3.5h elapsed, 1.5h left
    block_spring = accounting.active_block_from_samples(
        [{"ts": int(t_spring.timestamp()) // 60 * 60, "tokens": 1000, "cost": 3.5, "models": {"m": {"cost": 3.5, "tokens": 1000}}}],
        active_hours=[int(t_spring.timestamp()) // 3600],
        now=now_spring,
    )
    assert block_spring is not None
    assert block_spring["startTime"] == "2026-03-08T00:00:00-05:00"
    assert block_spring["endTime"] == "2026-03-08T06:00:00-04:00"
    assert block_spring["remainingMinutes"] == 90
    assert block_spring["burnRatePerHour"] == pytest.approx(1.0)
    assert block_spring["projectedCost"] == pytest.approx(5.0)

    # Fall-back: 2026-11-01 02:00 EDT repeats 01:00 EST.
    # Activity at 00:30 EDT (04:30 UTC) -> floored to 00:00 EDT (04:00 UTC).
    # +5 elapsed hours = 09:00 UTC = 04:00 EST.
    t_fall = dt.datetime(2026, 11, 1, 0, 30, 0, tzinfo=tz)
    now_fall = dt.datetime(2026, 11, 1, 3, 0, 0, tzinfo=tz)  # 08:00 UTC -> 4h elapsed, 1h left
    block_fall = accounting.active_block_from_samples(
        [{"ts": int(t_fall.timestamp()) // 60 * 60, "tokens": 1000, "cost": 4.0, "models": {"m": {"cost": 4.0, "tokens": 1000}}}],
        active_hours=[int(t_fall.timestamp()) // 3600],
        now=now_fall,
    )
    assert block_fall is not None
    assert block_fall["startTime"] == "2026-11-01T00:00:00-04:00"
    assert block_fall["endTime"] == "2026-11-01T04:00:00-05:00"
    assert block_fall["remainingMinutes"] == 60
    assert block_fall["burnRatePerHour"] == pytest.approx(1.0)
    assert block_fall["projectedCost"] == pytest.approx(5.0)


def test_early_block_suppresses_projected_cost_under_15_minutes():
    start_ts = int(dt.datetime(2026, 5, 10, 12, 0, 0, tzinfo=dt.UTC).timestamp())
    end_ts = start_ts + 5 * 3600

    # 14 minutes elapsed -> projectedCost must be None
    now_early = dt.datetime(2026, 5, 10, 12, 14, 0, tzinfo=dt.UTC)
    early = accounting.build_active_block_summary(
        start_ts, end_ts, now_early, 10_000, 2.0, {"m": {"cost": 2.0, "tokens": 10_000}}, "inferred"
    )
    assert early is not None
    assert early["burnRatePerHour"] > 0
    assert early["projectedCost"] is None

    # 15 minutes elapsed -> projectedCost must be populated
    now_ready = dt.datetime(2026, 5, 10, 12, 15, 0, tzinfo=dt.UTC)
    ready = accounting.build_active_block_summary(
        start_ts, end_ts, now_ready, 10_000, 2.0, {"m": {"cost": 2.0, "tokens": 10_000}}, "inferred"
    )
    assert ready is not None
    assert ready["burnRatePerHour"] == pytest.approx(8.0)
    assert ready["projectedCost"] == pytest.approx(40.0)


# ---------------------------------------------------------------------------
# Local log summarizers & Antigravity hour-granularity fallback
# ---------------------------------------------------------------------------


def test_local_claude_summary_inferred_and_quota_anchored(tmp_path):
    proj_dir = tmp_path / "projects" / "my-proj"
    proj_dir.mkdir(parents=True)
    log_file = proj_dir / "session-1.jsonl"
    now = dt.datetime(2026, 5, 10, 15, 0, 0, tzinfo=dt.UTC)
    records = [
        {
            "type": "assistant",
            "timestamp": "2026-05-10T07:30:00Z",  # older block [07:00, 12:00)
            "message": {
                "id": "msg_old",
                "model": "claude-sonnet-4-6",
                "usage": {"input_tokens": 500_000, "output_tokens": 10_000},
            },
        },
        {
            "type": "assistant",
            "timestamp": "2026-05-10T13:20:00Z",  # active block [13:00, 18:00)
            "message": {
                "id": "msg_cur",
                "model": "claude-sonnet-4-6",
                "usage": {"input_tokens": 200_000, "output_tokens": 20_000},
            },
        },
    ]
    log_file.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    summary_inf = accounting.local_claude_token_summary(projects_dir=tmp_path / "projects", now=now, cache_dir=None)
    assert summary_inf is not None
    blk = summary_inf["activeBlock"]
    assert blk["windowSource"] == "inferred"
    assert blk["tokens"] == 220_000
    assert blk["remainingMinutes"] == 180
    assert blk["burnRatePerHour"] > 0
    assert blk["projectedCost"] == pytest.approx(blk["burnRatePerHour"] * 5.0, rel=1e-4)
    assert "_activeBlockContext" not in summary_inf

    # Anchor to a remote quota resetAt at 16:30 UTC -> window [11:30, 16:30)
    summary_quota = accounting.local_claude_token_summary(
        projects_dir=tmp_path / "projects",
        now=now,
        cache_dir=None,
        quota_reset_at="2026-05-10T16:30:00Z",
    )
    assert summary_quota is not None
    qblk = summary_quota["activeBlock"]
    assert qblk["windowSource"] == "quota"
    assert qblk["remainingMinutes"] == 90
    assert qblk["tokens"] == 220_000


def test_local_codex_summary_active_block(tmp_path):
    sess_dir = tmp_path / "sessions"
    sess_dir.mkdir(parents=True)
    log_file = sess_dir / "rollout-1.jsonl"
    now = dt.datetime(2026, 5, 10, 14, 30, 0, tzinfo=dt.UTC)
    lines = [
        {"type": "session_meta", "timestamp": "2026-05-10T13:05:00Z", "payload": {"id": "s1", "cwd": "/repo"}},
        {"type": "turn_context", "timestamp": "2026-05-10T13:05:00Z", "payload": {"model": "gpt-5.2-codex"}},
        {
            "type": "event_msg",
            "timestamp": "2026-05-10T13:10:00Z",
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {"input_tokens": 100_000, "output_tokens": 5_000},
                    "total_token_usage": {"input_tokens": 100_000, "output_tokens": 5_000},
                },
            },
        },
    ]
    log_file.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    summary = accounting.local_codex_token_summary(sessions_dir=sess_dir, now=now, cache_dir=None)
    assert summary is not None
    blk = summary["activeBlock"]
    assert blk["windowSource"] == "inferred"
    assert blk["tokens"] == 105_000
    assert blk["remainingMinutes"] == 210
    assert blk["projectedCost"] is not None


def test_antigravity_hour_granularity_active_block_fallback(monkeypatch):
    now = dt.datetime(2026, 5, 10, 14, 30, 0).astimezone()
    today_iso = now.date().isoformat()
    fake_ledger = {
        "entries": {
            "g1": {"d": today_iso, "h": 6, "u": 50_000, "c": 0, "o": 5_000, "model": "gemini-3.1-pro"},
            "g2": {"d": today_iso, "h": 12, "u": 100_000, "c": 0, "o": 10_000, "model": "gemini-3.1-pro"},
            "g3": {"d": today_iso, "u": 40_000, "c": 0, "o": 4_000, "model": "gemini-3.1-pro"},  # hourless -> current.hour (14)
        },
        "models": {},
    }
    monkeypatch.setattr(cost_mod, "update_antigravity_token_ledger", lambda *a, **kw: fake_ledger)

    summary = cost_mod.antigravity_ledger_cost_summary(now=now)
    assert summary is not None
    blk = summary["activeBlock"]
    assert blk["windowSource"] == "inferred"
    # Entry at h=6 is in [06:00, 11:00); h=12 and hourless(h=14) are in [12:00, 17:00)
    assert blk["tokens"] == 154_000
    assert blk["remainingMinutes"] == 150
    assert blk["burnRatePerHour"] > 0
    assert blk["projectedCost"] is not None


def test_apply_cost_summaries_reanchors_to_live_reset_at_and_strips_context(tmp_path):
    proj_dir = tmp_path / "projects" / "p"
    proj_dir.mkdir(parents=True)
    now = dt.datetime(2026, 5, 10, 15, 0, 0, tzinfo=dt.UTC)
    (proj_dir / "s.jsonl").write_text(
        json.dumps({
            "type": "assistant",
            "timestamp": "2026-05-10T13:20:00Z",
            "message": {"id": "m1", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 100_000, "output_tokens": 10_000}},
        }) + "\n",
        encoding="utf-8",
    )
    raw_summary = accounting.local_claude_token_summary(
        projects_dir=tmp_path / "projects",
        now=now,
        cache_dir=None,
        include_block_samples=True,
    )
    assert raw_summary is not None
    assert "_activeBlockContext" in raw_summary
    assert raw_summary["activeBlock"]["windowSource"] == "inferred"

    providers = {
        "claude": {
            "label": "Claude",
            "status": "ok",
            "limits": [
                {
                    "label": "Session",
                    "labelKey": "session",
                    "percent": 40.0,
                    "windowMinutes": 300,
                    "resetAt": "2026-05-10T16:45:00Z",
                }
            ],
        }
    }
    cost_mod.apply_cost_summaries(providers, {"claude": raw_summary})
    attached = providers["claude"]["costSummary"]
    assert "_activeBlockContext" not in attached
    assert attached["activeBlock"]["windowSource"] == "quota"
    assert attached["activeBlock"]["remainingMinutes"] == 105
    assert attached["activeBlock"]["tokens"] == 110_000


# ---------------------------------------------------------------------------
# CLI --cost export, --blocks, format_table, format_statusline
# ---------------------------------------------------------------------------


def _sample_snapshot_with_blocks() -> dict:
    return {
        "ok": True,
        "timestamp": "2026-05-10T14:30:00+00:00",
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "tier": "Max",
                "limits": [{"label": "Session", "percent": 42.0, "reset": "Resets in 2h 15m"}],
                "costSummary": {
                    "costToday": 41.24,
                    "cost7d": 291.31,
                    "cost30d": 1106.40,
                    "tokensToday": 55_500_000,
                    "tokens7d": 359_000_000,
                    "tokens30d": 1_320_000_000,
                    "burnRatePerDay": 41.62,
                    "projectedMonthlyCost": 1248.60,
                    "activeBlock": {
                        "startTime": "2026-05-10T12:00:00+00:00",
                        "endTime": "2026-05-10T17:00:00+00:00",
                        "remainingMinutes": 135,
                        "tokens": 24_800_000,
                        "cost": 18.40,
                        "burnRatePerHour": 6.70,
                        "projectedCost": 33.50,
                        "models": [{"model": "claude-opus-4-6", "cost": 18.40, "tokens": 24_800_000}],
                        "windowSource": "quota",
                    },
                },
            },
            "codex": {
                "label": "Codex",
                "status": "ok",
                "tier": "Plus",
                "limits": [{"label": "Session", "percent": 15.0, "reset": "Resets in 3h 10m"}],
                "costSummary": {
                    "costToday": 5.00,
                    "cost30d": 50.00,
                    "tokensToday": 2_000_000,
                    "tokens30d": 20_000_000,
                    "burnRatePerDay": 5.00,
                    "projectedMonthlyCost": 150.00,
                },
            },
        },
    }


def test_cost_export_includes_active_block():
    snap = _sample_snapshot_with_blocks()
    exported = backend.cost_export(snap)
    assert "activeBlock" in exported["providers"]["claude"]
    assert exported["providers"]["claude"]["activeBlock"]["cost"] == pytest.approx(18.40)
    assert "activeBlock" not in exported["providers"]["codex"]


def test_format_table_and_statusline_surface_active_block():
    snap = _sample_snapshot_with_blocks()
    now = dt.datetime(2026, 5, 10, 14, 45, 0, tzinfo=dt.UTC)

    table_plain = cli_format.format_table(snap, color=False, now=now)
    table_color = cli_format.format_table(snap, color=True, now=now)
    assert "5h Block" in table_plain
    assert "$18.40 ($6.70/hr)" in table_plain
    assert ANSI_RE.sub("", table_color) == table_plain

    status = cli_format.format_statusline(snap, color=False, now=now)
    assert "\n" not in status
    assert "5h $18.40 ($6.70/hr)" in status


def test_cli_blocks_cached_formats(monkeypatch, capsys):
    snap = _sample_snapshot_with_blocks()
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    snap["timestamp"] = now.isoformat()
    blk = snap["providers"]["claude"]["costSummary"]["activeBlock"]
    blk["startTime"] = (now - dt.timedelta(hours=2, minutes=45)).isoformat()
    blk["endTime"] = (now + dt.timedelta(hours=2, minutes=15)).isoformat()
    blk["remainingMinutes"] = 135
    backend.save_snapshot(snap)

    # Default backend.py --blocks -> JSON (wrapper tools/tallybar injects --format table)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached"])
    assert backend.main() == 0
    default_data = json.loads(capsys.readouterr().out)
    assert "claude" in default_data["providers"]
    assert "codex" not in default_data["providers"]
    assert default_data["totals"]["cost"] == pytest.approx(18.40)

    # --blocks --format table -> formatted table
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached", "--format", "table", "--no-color"])
    assert backend.main() == 0
    out = capsys.readouterr().out
    assert "Claude" in out
    assert "$18.40" in out
    assert "$6.70/hr" in out
    assert "~$33.50" in out
    assert "quota" in out

    # --blocks --format json
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached", "--format", "json"])
    assert backend.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert "claude" in data["providers"]
    assert "codex" not in data["providers"]
    assert data["totals"]["cost"] == pytest.approx(18.40)
    assert data["totals"]["projectedCost"] == pytest.approx(33.50)

    # --blocks --format statusline
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached", "--format", "statusline", "--no-color"])
    assert backend.main() == 0
    line = capsys.readouterr().out.strip()
    assert "\n" not in line
    assert "Claude 5h $18.40" in line


def test_expired_blocks_hidden_across_cli_formatters_and_blocks_export():
    snap = _sample_snapshot_with_blocks()
    for ref_now in (
        dt.datetime(2026, 5, 10, 17, 0, 0, tzinfo=dt.UTC),  # exact endTime boundary
        dt.datetime(2026, 5, 10, 19, 30, 0, tzinfo=dt.UTC),  # well past endTime
    ):
        table = cli_format.format_table(snap, color=False, now=ref_now)
        assert "5h Block" not in table
        assert "$18.40" not in table

        status = cli_format.format_statusline(snap, color=False, now=ref_now)
        assert "5h " not in status

        blocks_table = cli_format.format_blocks(snap, color=False, now=ref_now)
        assert "No active 5-hour billing blocks." in blocks_table

        blocks_status = cli_format.format_blocks_statusline(snap, color=False, now=ref_now)
        assert blocks_status == "tallybar: no active 5h blocks"

        exported = backend.blocks_export(snap, now=ref_now)
        assert exported["providers"] == {}
        assert exported["totals"] == {
            "cost": 0.0,
            "tokens": 0,
            "burnRatePerHour": 0.0,
            "projectedCost": None,
        }


def test_cached_blocks_recompute_remaining_minutes_without_mutating_snapshot():
    snap = _sample_snapshot_with_blocks()
    # Snapshot has endTime=17:00:00Z and frozen remainingMinutes=135 (from 14:45).
    # Evaluate 20 minutes later at 15:05 -> 115 minutes (1h 55m) remaining.
    later = dt.datetime(2026, 5, 10, 15, 5, 0, tzinfo=dt.UTC)

    exported = backend.blocks_export(snap, now=later)
    assert exported["providers"]["claude"]["remainingMinutes"] == 115
    assert snap["providers"]["claude"]["costSummary"]["activeBlock"]["remainingMinutes"] == 135

    blocks_table = cli_format.format_blocks(snap, color=False, now=later)
    assert "1h 55m" in blocks_table
    assert "2h 15m" not in blocks_table

    blocks_status = cli_format.format_blocks_statusline(snap, color=False, now=later)
    assert "1h 55m left" in blocks_status
    assert snap["providers"]["claude"]["costSummary"]["activeBlock"]["remainingMinutes"] == 135


def test_cli_blocks_cached_expired_snapshot_and_disk_immutability(monkeypatch, capsys):
    snap = _sample_snapshot_with_blocks()
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    snap["timestamp"] = (now - dt.timedelta(hours=3)).isoformat()
    blk = snap["providers"]["claude"]["costSummary"]["activeBlock"]
    blk["startTime"] = (now - dt.timedelta(hours=6)).isoformat()
    blk["endTime"] = (now - dt.timedelta(hours=1)).isoformat()
    blk["remainingMinutes"] = 120  # stale snapshot value
    backend.save_snapshot(snap)
    snap_path = backend.SNAPSHOT_PATH
    before_bytes = snap_path.read_bytes()

    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached", "--format", "table", "--no-color"])
    assert backend.main() == 0
    assert "No active 5-hour billing blocks." in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached", "--format", "statusline", "--no-color"])
    assert backend.main() == 0
    assert capsys.readouterr().out.strip() == "tallybar: no active 5h blocks"

    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached", "--format", "json"])
    assert backend.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert data["providers"] == {}
    assert data["totals"] == {
        "cost": 0.0,
        "tokens": 0,
        "burnRatePerHour": 0.0,
        "projectedCost": None,
    }

    assert snap_path.read_bytes() == before_bytes


def test_malformed_or_missing_end_time_falls_back_to_remaining_minutes():
    now = dt.datetime(2026, 5, 10, 19, 0, 0, tzinfo=dt.UTC)
    for bad_end in (None, "", "not-a-timestamp"):
        snap_pos = _sample_snapshot_with_blocks()
        blk_pos = snap_pos["providers"]["claude"]["costSummary"]["activeBlock"]
        blk_pos["endTime"] = bad_end
        blk_pos["remainingMinutes"] = 45

        assert cli_format._provider_active_block(snap_pos["providers"]["claude"], now=now) is not None
        exported_pos = backend.blocks_export(snap_pos, now=now)
        assert "claude" in exported_pos["providers"]
        assert exported_pos["providers"]["claude"]["remainingMinutes"] == 45

        snap_zero = _sample_snapshot_with_blocks()
        blk_zero = snap_zero["providers"]["claude"]["costSummary"]["activeBlock"]
        blk_zero["endTime"] = bad_end
        blk_zero["remainingMinutes"] = 0

        assert cli_format._provider_active_block(snap_zero["providers"]["claude"], now=now) is None
        exported_zero = backend.blocks_export(snap_zero, now=now)
        assert exported_zero["providers"] == {}


def test_cli_blocks_no_network_uses_inferred_window(monkeypatch, tmp_path, capsys):
    claude_dir = tmp_path / ".claude" / "projects" / "demo"
    claude_dir.mkdir(parents=True)
    now = dt.datetime.now(dt.UTC)
    recent_ts = (now - dt.timedelta(minutes=45)).isoformat().replace("+00:00", "Z")
    (claude_dir / "s.jsonl").write_text(
        json.dumps({
            "type": "assistant",
            "timestamp": recent_ts,
            "message": {"id": "m_live", "model": "claude-sonnet-4-6", "usage": {"input_tokens": 120_000, "output_tokens": 15_000}},
        }) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(backend, "COST_SCAN_IN_PROCESS", True)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--no-network", "--provider", "claude", "--format", "json"])
    rc = backend.main()
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "claude" in data["providers"]
    assert data["providers"]["claude"]["windowSource"] == "inferred"
    assert data["providers"]["claude"]["tokens"] == 135_000


def _live_blocks_snapshot(*, cost: float = 18.40, include_codex_block: bool = False) -> dict:
    snap = _sample_snapshot_with_blocks()
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    snap["timestamp"] = now.isoformat()
    blk = snap["providers"]["claude"]["costSummary"]["activeBlock"]
    blk["startTime"] = (now - dt.timedelta(hours=2, minutes=45)).isoformat()
    blk["endTime"] = (now + dt.timedelta(hours=2, minutes=15)).isoformat()
    blk["remainingMinutes"] = 135
    blk["cost"] = cost
    if include_codex_block:
        snap["providers"]["codex"]["costSummary"]["activeBlock"] = {
            "startTime": (now - dt.timedelta(hours=1)).isoformat(),
            "endTime": (now + dt.timedelta(hours=4)).isoformat(),
            "remainingMinutes": 240,
            "tokens": 1_500_000,
            "cost": 4.20,
            "burnRatePerHour": 4.20,
            "projectedCost": 21.00,
            "windowSource": "inferred",
        }
    return snap


def test_cli_blocks_watch_table_tty_and_non_tty(monkeypatch, capsys):
    snaps = [_live_blocks_snapshot(cost=18.40), _live_blocks_snapshot(cost=19.25)]
    calls = 0

    async def _fake_build(args):
        nonlocal calls
        snap = snaps[min(calls, len(snaps) - 1)]
        calls += 1
        return snap

    sleeps: list[float] = []

    def _fake_sleep(secs: float) -> None:
        sleeps.append(secs)
        if len(sleeps) >= 2:
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(backend.time, "sleep", _fake_sleep)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--watch", "15", "--format", "table", "--no-color"])

    prev_sigint = signal.getsignal(signal.SIGINT)
    assert backend.main() == 0
    assert signal.getsignal(signal.SIGINT) == prev_sigint
    assert calls == 2
    assert sleeps == [15.0, 15.0]
    tty_out = capsys.readouterr().out
    assert tty_out.count("\x1b[2J\x1b[H") == 2
    assert not ANSI_RE.search(tty_out)
    assert "$18.40" in tty_out and "$19.25" in tty_out

    # Non-TTY table output must not emit screen-clear sequences
    calls = 0
    sleeps.clear()
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--watch", "15", "--format", "table", "--no-color"])
    assert backend.main() == 0
    non_tty_out = capsys.readouterr().out
    assert "\x1b[2J\x1b[H" not in non_tty_out
    assert "$18.40" in non_tty_out and "$19.25" in non_tty_out


def test_cli_blocks_watch_json_pretty_provider_and_notify_state_immutability(monkeypatch, capsys):
    snap = _live_blocks_snapshot(cost=18.40, include_codex_block=True)
    snap["providers"]["claude"]["limits"] = [{"label": "Session", "percent": 95.0, "reset": "Resets in 1h"}]
    snap["config"] = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    async def _fake_build(args):
        return snap

    sleeps: list[float] = []

    def _fake_sleep(secs: float) -> None:
        sleeps.append(secs)
        if len(sleeps) >= 2:
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(backend.time, "sleep", _fake_sleep)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    notify_path = backend.NOTIFY_STATE_PATH
    assert not notify_path.exists()

    # Compact JSON (one record per line, no TTY screen clear, filtered to claude)
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--blocks", "--watch", "12", "--format", "json", "--provider", "claude"],
    )
    assert backend.main() == 0
    out = capsys.readouterr().out
    assert "\x1b[2J\x1b[H" not in out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 2
    for line in lines:
        payload = json.loads(line)
        assert list(payload["providers"].keys()) == ["claude"]
        assert payload["totals"]["cost"] == pytest.approx(18.40)
    assert not notify_path.exists()

    # --pretty JSON (no TTY screen clear, indented output)
    sleeps.clear()

    def _fake_sleep_once(secs: float) -> None:
        sleeps.append(secs)
        os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(backend.time, "sleep", _fake_sleep_once)
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--blocks", "--watch", "12", "--format", "json", "--pretty", "--provider", "codex"],
    )
    assert backend.main() == 0
    pretty_out = capsys.readouterr().out
    assert "\x1b[2J\x1b[H" not in pretty_out
    assert '\n  "providers": {' in pretty_out
    pretty_payload = json.loads(pretty_out)
    assert list(pretty_payload["providers"].keys()) == ["codex"]
    assert pretty_payload["totals"]["cost"] == pytest.approx(4.20)
    assert not notify_path.exists()


def test_cli_blocks_watch_statusline_and_sigterm(monkeypatch, capsys):
    snap = _live_blocks_snapshot(cost=18.40)

    async def _fake_build(args):
        return snap

    sleeps: list[float] = []

    def _fake_sleep(secs: float) -> None:
        sleeps.append(secs)
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(backend.time, "sleep", _fake_sleep)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--blocks", "--watch", "--format", "statusline", "--no-color"],
    )

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    assert backend.main() == 0
    assert signal.getsignal(signal.SIGTERM) == prev_sigterm
    assert sleeps == [60.0]
    out = capsys.readouterr().out
    assert "\x1b[2J\x1b[H" not in out
    assert not ANSI_RE.search(out)
    assert "Claude 5h $18.40" in out.strip()


def test_cli_blocks_watch_validation_and_transient_error_recovery(monkeypatch, capsys):
    for bad_fmt in ("csv", "waybar"):
        monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--watch", "15", "--format", bad_fmt])
        assert backend.main() == 2
        assert "--blocks supports only --format json, table, or statusline" in capsys.readouterr().err

    for bad_interval in ("5", "9.9", "nan", "inf"):
        monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--watch", bad_interval])
        with pytest.raises(SystemExit) as excinfo:
            backend.main()
        assert excinfo.value.code == 2
        assert "at least 10 seconds" in capsys.readouterr().err

    # Transient build_snapshot failure on first tick degrades cleanly and continues to tick 2
    snap = _live_blocks_snapshot(cost=22.50)
    calls = 0

    async def _flaky_build(args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient upstream timeout")
        return snap

    sleeps: list[float] = []

    def _fake_sleep(secs: float) -> None:
        sleeps.append(secs)
        if len(sleeps) >= 2:
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(backend, "build_snapshot", _flaky_build)
    monkeypatch.setattr(backend.time, "sleep", _fake_sleep)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--watch", "10", "--format", "json"])

    assert backend.main() == 0
    assert calls == 2
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 2
    first = json.loads(lines[0])
    second = json.loads(lines[1])
    assert first["providers"] == {}
    assert second["providers"]["claude"]["cost"] == pytest.approx(22.50)


# ---------------------------------------------------------------------------
# QML/JS UI helper parity & static height mirror contract
# ---------------------------------------------------------------------------


def _node_js(fn: str, *args):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    proc = subprocess.run(
        [
            node,
            "-e",
            f"const m=require(process.argv[1]);const a=process.argv.slice(2).map(JSON.parse);"
            f"console.log(JSON.stringify(m['{fn}'](...a)))",
            str(UI_HELPERS_JS),
            *[json.dumps(a) for a in args],
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout)


def test_ui_helpers_active_block_countdown_and_progress():
    block = {
        "startTime": "2026-05-10T12:00:00Z",
        "endTime": "2026-05-10T17:00:00Z",
        "remainingMinutes": 135,
    }
    now_ms = int(dt.datetime(2026, 5, 10, 14, 45, 0, tzinfo=dt.UTC).timestamp() * 1000)
    assert _node_js("activeBlockRemainingMinutes", block, now_ms) == 135
    assert _node_js("activeBlockProgress", block, now_ms) == pytest.approx(0.55)
    assert _node_js("activeBlockRemainingParts", block, now_ms) == {"kind": "hm", "hours": 2, "minutes": 15}

    near_end_ms = int(dt.datetime(2026, 5, 10, 16, 59, 30, tzinfo=dt.UTC).timestamp() * 1000)
    assert _node_js("activeBlockRemainingParts", block, near_end_ms) == {"kind": "lt1m", "hours": 0, "minutes": 0}


def test_ui_helpers_is_active_block_current():
    block = {
        "startTime": "2026-05-10T12:00:00Z",
        "endTime": "2026-05-10T17:00:00Z",
        "remainingMinutes": 135,
        "tokens": 24_800_000,
        "cost": 18.40,
    }
    active_ms = int(dt.datetime(2026, 5, 10, 14, 45, 0, tzinfo=dt.UTC).timestamp() * 1000)
    near_end_ms = int(dt.datetime(2026, 5, 10, 16, 59, 30, tzinfo=dt.UTC).timestamp() * 1000)
    exact_end_ms = int(dt.datetime(2026, 5, 10, 17, 0, 0, tzinfo=dt.UTC).timestamp() * 1000)
    expired_ms = int(dt.datetime(2026, 5, 10, 17, 0, 30, tzinfo=dt.UTC).timestamp() * 1000)

    assert _node_js("isActiveBlockCurrent", block, active_ms) is True
    assert _node_js("isActiveBlockCurrent", block, near_end_ms) is True
    assert _node_js("isActiveBlockCurrent", block, exact_end_ms) is False
    assert _node_js("isActiveBlockCurrent", block, expired_ms) is False

    # Zero usage is never active even before endTime
    empty_usage = {**block, "tokens": 0, "cost": 0}
    assert _node_js("isActiveBlockCurrent", empty_usage, active_ms) is False
    assert _node_js("isActiveBlockCurrent", None, active_ms) is False

    # Missing or malformed endTime falls back safely to positive remainingMinutes
    bad_end_pos = {**block, "endTime": "not-an-iso", "remainingMinutes": 10}
    bad_end_zero = {**block, "endTime": "", "remainingMinutes": 0}
    assert _node_js("isActiveBlockCurrent", bad_end_pos, expired_ms) is True
    assert _node_js("isActiveBlockCurrent", bad_end_zero, active_ms) is False


def test_qml_active_block_height_is_single_sourced_and_mirrored():
    full = (UI_DIR / "FullRepresentation.qml").read_text(encoding="utf-8")
    popout = (UI_DIR / "CostPopout.qml").read_text(encoding="utf-8")
    assert "readonly property int costActiveBlockRowHeight:" in full
    assert "root.hasActiveBlock(cost)" in full
    assert "h += root.costActiveBlockRowHeight + root.costFooterSpacing;" in full
    assert "UIHelpers.isActiveBlockCurrent(block, Date.now())" in full
    assert "Layout.preferredHeight: root.costActiveBlockRowHeight" in popout
    assert 'i18n("Active 5h block")' in popout
