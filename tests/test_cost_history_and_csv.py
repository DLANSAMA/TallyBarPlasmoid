"""Tests for on-demand historical cost navigation, archive fallback, and RFC 4180 CSV export."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
APPLET = REPO / "io.github.dlansama.tallybar" / "contents"
CODE_DIR = APPLET / "code"
UI = APPLET / "ui"
sys.path.insert(0, str(CODE_DIR))

from accounting import buckets as bucketsmod  # noqa: E402
from accounting import log_parsers as lpmod  # noqa: E402
import backend  # noqa: E402
from providers import cost as costmod  # noqa: E402
from providers import cost_history as chmod  # noqa: E402


# ---------------------------------------------------------------------------
# Requirement 1: explicit target dates in accounting/buckets.py
# ---------------------------------------------------------------------------


def test_empty_buckets_accept_explicit_target_date():
    anchor = dt.datetime(2026, 9, 17, 15, 0, tzinfo=dt.UTC)
    target = dt.date(2026, 2, 15)

    week = bucketsmod.empty_weekly_token_buckets(anchor, target_date=target)
    assert list(week.keys()) == [
        "2026-02-09",
        "2026-02-10",
        "2026-02-11",
        "2026-02-12",
        "2026-02-13",
        "2026-02-14",
        "2026-02-15",
    ]

    # Also accepts a bare dt.date as first argument.
    month = bucketsmod.empty_monthly_token_buckets(dt.date(2024, 2, 10))
    assert len(month) == 42
    in_month = [k for k, v in month.items() if v["inMonth"]]
    assert in_month[0] == "2024-02-01"
    assert in_month[-1] == "2024-02-29"  # leap year

    hourly = bucketsmod.empty_hourly_token_buckets(target)
    assert len(hourly) == 24
    assert hourly[0]["label"] == "12a"
    assert hourly[12]["label"] == "12p"


# ---------------------------------------------------------------------------
# Requirement 2 & 3: local-only history queries & Antigravity >35d archive fallback
# ---------------------------------------------------------------------------


def test_query_cost_history_reads_codex_parse_cache_without_network(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")

    ts1 = dt.datetime(2026, 2, 10, 9, 30, tzinfo=dt.UTC).astimezone().isoformat()
    ts2 = dt.datetime(2026, 2, 10, 14, 15, tzinfo=dt.UTC).astimezone().isoformat()
    cache_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._CODEX_PARSE_VERSION,
        "files": {
            "/fake/session.jsonl": {
                "mtime": 1,
                "size": 100,
                "r": [
                    {"t": ts1, "m": "gpt-5", "u": {"input_tokens": 1000, "output_tokens": 500}},
                    {"t": ts2, "m": "gpt-5", "u": {"input_tokens": 2000, "output_tokens": 500}},
                ],
            }
        },
    }
    (cache_dir / "codex_logs.json").write_text(json.dumps(cache_payload))

    res_day = chmod.query_cost_history("codex", "day", dt.date(2026, 2, 10))
    assert res_day["ok"] is True
    assert res_day["provider"] == "codex"
    assert res_day["mode"] == "day"
    assert res_day["totalTokens"] == 4000
    assert res_day["totalCost"] > 0
    assert len(res_day["buckets"]) == 24
    assert res_day["fromArchive"] is False

    res_week = chmod.query_cost_history("codex", "week", dt.date(2026, 2, 12))
    assert res_week["periodStart"] == "2026-02-06"
    assert res_week["periodEnd"] == "2026-02-12"
    assert res_week["totalTokens"] == 4000
    day_bucket = next(b for b in res_week["buckets"] if b["date"] == "2026-02-10")
    assert day_bucket["tokens"] == 4000
    assert day_bucket["models"][0]["model"] == "gpt-5"


def test_query_cost_history_claude_live_cache_advisor_and_subagent(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")

    t1 = int(dt.datetime(2026, 2, 10, 10, 15, tzinfo=dt.UTC).astimezone().timestamp())
    t2 = int(dt.datetime(2026, 2, 10, 11, 20, tzinfo=dt.UTC).astimezone().timestamp())
    t3 = int(dt.datetime(2026, 2, 10, 12, 5, tzinfo=dt.UTC).astimezone().timestamp())
    day_target = dt.datetime.fromtimestamp(t1).date()

    # Two files in Claude's hot cache:
    # - req-dup appears in both files; higher output_tokens (300) wins over lower (100),
    #   and carries an advisor sub-inference on claude-opus-4-6.
    # - req-sub is a non-final subagent request with visible_chars = 2000 -> estimate 500 > logged 50.
    # - keyless entry adds 400 tokens.
    hot_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._CLAUDE_PARSE_VERSION,
        "state": lpmod._CLAUDE_STATE_VERSION,
        "files": {
            "/fake/proj/a.jsonl": {
                "mtime": 1,
                "size": 100,
                "off": 100,
                "fp": 1,
                "s": {
                    "lo": t1,
                    "hi": t2,
                    "g": {
                        "req-dup": [
                            t1,
                            "claude-sonnet-4-6",
                            {"input_tokens": 1000, "output_tokens": 100},
                            t1,
                            t1,
                            False,
                            {},
                        ],
                        "req-sub": [
                            t2,
                            "claude-haiku-4-5",
                            {"input_tokens": 500, "output_tokens": 50},
                            t2,
                            t2,
                            False,
                            {"uuid-1": 1200, "uuid-2": 800},
                        ],
                    },
                    "k": [
                        [t3, "claude-sonnet-4-6", {"input_tokens": 300, "output_tokens": 100}],
                    ],
                },
            },
            "/fake/proj/b.jsonl": {
                "mtime": 2,
                "size": 100,
                "off": 100,
                "fp": 2,
                "s": {
                    "lo": t1,
                    "hi": t1,
                    "g": {
                        "req-dup": [
                            t1,
                            "claude-sonnet-4-6",
                            {
                                "input_tokens": 1000,
                                "output_tokens": 300,
                                "advisor": [
                                    ["claude-opus-4-6", {"input_tokens": 200, "output_tokens": 100}],
                                ],
                            },
                            t1,
                            t1,
                            True,
                            {},
                        ],
                    },
                    "k": [],
                },
            },
        },
    }
    hot_path = cache_dir / "claude_logs.hot.json"
    hot_path.write_text(json.dumps(hot_payload))
    before_files = sorted(p.name for p in cache_dir.iterdir())

    res = chmod.query_cost_history("claude", "day", day_target)
    assert res["ok"] is True
    assert res["fromArchive"] is False
    # req-dup (1000+300=1300) + advisor (200+100=300) + req-sub (500+500=1000) + keyless (300+100=400) = 3000
    assert res["totalTokens"] == 3000
    assert res["totalCost"] > 0
    model_tokens = {m["model"]: m["tokens"] for m in res["models"]}
    assert model_tokens == {
        "claude-sonnet-4-6": 1700,
        "claude-haiku-4-5": 1000,
        "claude-opus-4-6": 300,
    }
    # Strictly read-only: no shards or index files created.
    assert sorted(p.name for p in cache_dir.iterdir()) == before_files


def test_query_cost_history_gemini_live_cache_dedupes_before_date_filter(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")

    ts_prev = dt.datetime(2026, 2, 9, 22, 0, tzinfo=dt.UTC).astimezone()
    ts_in = dt.datetime(2026, 2, 10, 10, 0, tzinfo=dt.UTC).astimezone()
    target_day = ts_in.date()

    cache_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._GEMINI_PARSE_VERSION,
        "files": {
            "/fake/session-1.jsonl": {
                "mtime": 1,
                "size": 100,
                "r": [
                    # Seen outside the target date range first; must still suppress the duplicate on target_day.
                    {"t": ts_prev.isoformat(), "r": "msg-dup", "m": "gemini-2.5-pro", "u": {"input": 900, "output": 100}},
                ],
            },
            "/fake/session-2.jsonl": {
                "mtime": 2,
                "size": 100,
                "r": [
                    {"t": ts_in.isoformat(), "r": "msg-dup", "m": "gemini-2.5-pro", "u": {"input": 900, "output": 100}},
                    {"t": ts_in.isoformat(), "r": "msg-bad-u", "m": "gemini-2.5-pro", "u": "not-a-dict"},
                    {"t": ts_in.isoformat(), "r": "msg-ok", "m": "gemini-2.5-pro", "u": {"input": 1500, "output": 500}},
                ],
            },
        },
    }
    (cache_dir / "gemini_logs.json").write_text(json.dumps(cache_payload))

    res = chmod.query_cost_history("gemini", "day", target_day)
    assert res["ok"] is True
    assert res["fromArchive"] is False
    assert res["totalTokens"] == 2000
    assert res["totalCost"] > 0
    assert res["models"][0]["model"] == "gemini-2.5-pro"


def test_query_cost_history_grok_live_cache_dedupes_and_merges_archive(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    monkeypatch.setattr(lpmod, "_load_grok_session_models", lambda: {"sess1": "grok-4"})
    monkeypatch.setattr(
        lpmod,
        "_load_grok_archive",
        lambda: {
            "version": 1,
            "days": {
                "2026-02-09": {
                    "tokens": 5000,
                    "cost": 0.25,
                    "models": {"Grok 4": {"tokens": 5000, "cost": 0.25}},
                }
            },
        },
    )

    ts_early = dt.datetime(2026, 2, 8, 12, 0, tzinfo=dt.UTC).astimezone()
    ts_live = dt.datetime(2026, 2, 10, 12, 0, tzinfo=dt.UTC).astimezone()
    target_day = ts_live.date()

    cache_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._GROK_PARSE_VERSION,
        "files": {
            "/fake/unified.jsonl": {
                "mtime": 1,
                "size": 100,
                "r": [
                    # Outside week-end filter or earlier day; dedupes before date filter.
                    {"t": ts_early.isoformat(), "r": "sess1:req-dup", "m": "", "u": {"input_tokens": 500, "output_tokens": 100}},
                    {"t": ts_live.isoformat(), "r": "sess1:req-dup", "m": "", "u": {"input_tokens": 500, "output_tokens": 100}},
                    {"t": ts_live.isoformat(), "r": "sess1:req-ok", "m": "", "u": {"input_tokens": 1000, "output_tokens": 200}},
                ],
            }
        },
    }
    (cache_dir / "grok_logs.json").write_text(json.dumps(cache_payload))

    res = chmod.query_cost_history("grok", "week", target_day)
    assert res["ok"] is True
    assert res["fromArchive"] is False
    # 2026-02-09 from grok_archive (5000) + 2026-02-10 live non-dup (1200) + 2026-02-08 live (600)
    by_date = {b["date"]: b["tokens"] for b in res["buckets"]}
    assert by_date["2026-02-09"] == 5000
    assert by_date[target_day.isoformat()] == 1200
    # Day query for target_day excludes ts_early from buckets while still suppressing sess1:req-dup.
    res_day = chmod.query_cost_history("grok", "day", target_day)
    assert res_day["totalTokens"] == 1200
    assert res_day["models"][0]["model"] == "Grok 4"


def test_query_cost_history_antigravity_live_ledger_and_cli_dedup(monkeypatch, tmp_path):
    ledger_path = tmp_path / "antigravity_token_ledger.json"
    cli_path = tmp_path / "antigravity_cli_usage.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger_path)
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", cli_path)

    ledger_payload = {
        "learnedModelNames": {"1999": "Gemini 3.1 Pro (High)"},
        "entries": {
            # Covered stem "stem-covered": supersedes cli:stem-covered.
            "stem-covered:0": {"d": "2026-02-10", "h": 9, "u": 1000, "c": 500, "o": 200, "me": 1999},
        },
    }
    cli_payload = {
        "entries": {
            # Must be dropped because stem-covered is already in the ledger.
            "cli:stem-covered": {"d": "2026-02-10", "u": 9999, "c": 0, "o": 1},
            # Uncovered CLI stem must be retained and billed at base rates.
            "cli:stem-only": {"d": "2026-02-10", "u": 250_000, "c": 0, "o": 1000, "model": "Gemini 3.1 Pro (High)"},
        },
    }
    ledger_path.write_text(json.dumps(ledger_payload))
    cli_path.write_text(json.dumps(cli_payload))
    before_files = sorted(p.name for p in tmp_path.iterdir())

    res = chmod.query_cost_history("antigravity", "day", dt.date(2026, 2, 10))
    assert res["ok"] is True
    assert res["fromArchive"] is False
    # stem-covered:0 (1700) + cli:stem-only (251000) = 252700; cli:stem-covered (10000) dropped.
    assert res["totalTokens"] == 252_700
    assert res["totalCost"] > 0
    assert res["models"][0]["model"] == "Gemini 3.1 Pro"
    # Strictly read-only: no .bak or extra files written.
    assert sorted(p.name for p in tmp_path.iterdir()) == before_files


def test_query_cost_history_antigravity_past_35d_reads_v2_archive_and_partial(monkeypatch, tmp_path):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "antigravity_token_ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "antigravity_cli_usage.json")

    # Archive has a frozen January month (older than 35-day retention) with partial=True.
    archive = {
        "version": 2,
        "months": {
            "2026-01": {
                "partial": True,
                "antigravity": {
                    "cost": 4.5,
                    "tokens": 50000,
                    "days": {
                        "2026-01-18": {
                            "cost": 3.0,
                            "tokens": 30000,
                            "models": [{"model": "Gemini 3.1 Pro", "cost": 3.0, "tokens": 30000}],
                        },
                        "2026-01-25": {
                            "cost": 1.5,
                            "tokens": 20000,
                            "models": [{"model": "Claude Opus 4.6", "cost": 1.5, "tokens": 20000}],
                        },
                    },
                    "models": [
                        {"model": "Gemini 3.1 Pro", "cost": 3.0, "tokens": 30000},
                        {"model": "Claude Opus 4.6", "cost": 1.5, "tokens": 20000},
                    ],
                },
            }
        },
    }
    arc_path.write_text(json.dumps(archive))

    res = chmod.query_cost_history(
        "antigravity",
        "month",
        dt.date(2026, 1, 15),
        now=dt.datetime(2026, 4, 1, 12, 0, tzinfo=dt.UTC),
    )
    assert res["ok"] is True
    assert res["fromArchive"] is True
    assert res["partial"] is True
    assert res["totalTokens"] == 50000
    assert res["totalCost"] == 4.5
    assert len(res["buckets"]) == 42
    d18 = next(b for b in res["buckets"] if b["date"] == "2026-01-18")
    assert d18["inMonth"] is True
    assert d18["tokens"] == 30000
    assert d18["models"][0]["model"] == "Gemini 3.1 Pro"
    assert res["models"][0]["model"] == "Gemini 3.1 Pro"


def test_cli_cost_history_prints_valid_json_without_network(monkeypatch, tmp_path, capsys):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(
        backend,
        "build_snapshot",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("build_snapshot must not run")),
    )
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-03": {
                "claude": {
                    "cost": 2.25,
                    "tokens": 12000,
                    "days": {"2026-03-05": {"cost": 2.25, "tokens": 12000}},
                }
            }
        },
    }))

    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost-history", "--provider", "claude", "--mode", "month", "--date", "2026-03-10"],
    )
    rc = backend.main()
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["totalTokens"] == 12000
    assert payload["totalCost"] == 2.25
    assert payload["fromArchive"] is True


# ---------------------------------------------------------------------------
# Requirement 4: --cost --format csv & date/granularity/provider filtering
# ---------------------------------------------------------------------------


def test_cli_cost_csv_export_daily_and_monthly(monkeypatch, tmp_path, capsys):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "last_snapshot.json")
    monkeypatch.setattr(
        backend,
        "build_snapshot",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("build_snapshot must not run for CSV")),
    )

    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-01": {
                "claude": {
                    "cost": 3.5,
                    "tokens": 10000,
                    "days": {
                        "2026-01-10": {"cost": 1.5, "tokens": 4000},
                        "2026-01-20": {"cost": 2.0, "tokens": 6000},
                    },
                },
                "codex": {
                    "cost": 1.0,
                    "tokens": 2500,
                    "days": {"2026-01-15": {"cost": 1.0, "tokens": 2500}},
                },
            },
            "2026-02": {
                "claude": {
                    "cost": 4.0,
                    "tokens": 15000,
                    "days": {"2026-02-05": {"cost": 4.0, "tokens": 15000}},
                },
            },
        },
    }))

    # Daily CSV filtered to Jan 12 .. Feb 10.
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--from", "2026-01-12", "--to", "2026-02-10"],
    )
    rc = backend.main()
    assert rc == 0
    out = capsys.readouterr().out
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[0] == ["date", "provider", "tokens", "cost_usd"]
    assert rows[1:] == [
        ["2026-01-15", "codex", "2500", "1.000000"],
        ["2026-01-20", "claude", "6000", "2.000000"],
        ["2026-02-05", "claude", "15000", "4.000000"],
    ]

    # Monthly CSV filtered to provider claude.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backend.py", "--cost", "--format", "csv",
            "--from", "2026-01-01", "--to", "2026-03-31",
            "--granularity", "month", "--provider", "claude",
        ],
    )
    rc = backend.main()
    assert rc == 0
    out = capsys.readouterr().out
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[0] == ["date", "provider", "tokens", "cost_usd"]
    assert rows[1:] == [
        ["2026-01", "claude", "10000", "3.500000"],
        ["2026-02", "claude", "15000", "4.000000"],
    ]


def test_cli_cost_invalid_date_range_exits_2(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--from", "2026-03-01", "--to", "2026-02-01"],
    )
    rc = backend.main()
    assert rc == 2
    assert "--from must be on or before --to" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Requirement 5 & 6: JS helpers + QML structural & accessibility contracts
# ---------------------------------------------------------------------------


def test_ui_helpers_period_stepping_and_csv_formatting():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    helpers_js = UI / "lib" / "ui_helpers.js"
    script = (
        "const h = require(process.argv[1]);"
        "const out = {"
        "  prevDay: h.stepPeriodDate('2026-03-01', 'day', -1),"
        "  prevWeek: h.stepPeriodDate('2026-03-10', 'week', -1),"
        "  prevMonthFrom31: h.stepPeriodDate('2026-03-31', 'month', -1),"
        "  nextMonth: h.stepPeriodDate('2026-01-31', 'month', 1),"
        "  isCurMonthSame: h.isPeriodCurrent('2026-03-01', '2026-03-15', 'month'),"
        "  isCurMonthPast: h.isPeriodCurrent('2026-02-28', '2026-03-15', 'month'),"
        "  weekCsv: h.formatPeriodCsv('claude', 'week', ["
        "    {date: '2026-03-01', tokens: 1200, cost: 0.25},"
        "    {date: '2026-03-02', tokens: 0, cost: 0}"
        "  ], '2026-03-02'),"
        "  monthCsv: h.formatPeriodCsv('antigravity', 'month', ["
        "    {date: '2026-02-28', inMonth: false, tokens: 99, cost: 9},"
        "    {date: '2026-03-01', inMonth: true, tokens: 500, cost: 0.125}"
        "  ], '2026-03-01'),"
        "  dayCsv: h.formatPeriodCsv('codex', 'day', ["
        "    {hour: 9, tokens: 300, cost: 0.05}"
        "  ], '2026-03-05'),"
        "  emptyCsv: h.formatPeriodCsv('codex', 'week', [], '2026-03-05'),"
        "  emptyMonthCsv: h.formatPeriodCsv('codex', 'month', ["
        "    {date: '2026-02-28', inMonth: false, tokens: 100, cost: 0.1}"
        "  ], '2026-03-01'),"
        "  archiveDayCsv: h.formatPeriodCsv('claude', 'day', [], '2026-01-18', {totalTokens: 30000, totalCost: 3.0}),"
        "  archiveMonthCsv: h.formatPeriodCsv('antigravity', 'month', [], '2026-01-15', {totalTokens: 50000, totalCost: 4.5})"
        "};"
        "console.log(JSON.stringify(out));"
    )
    proc = subprocess.run([node, "-e", script, str(helpers_js)], capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout)

    assert data["prevDay"] == "2026-02-28"
    assert data["prevWeek"] == "2026-03-03"
    assert data["prevMonthFrom31"] == "2026-02-01"
    assert data["nextMonth"] == "2026-02-01"
    assert data["isCurMonthSame"] is True
    assert data["isCurMonthPast"] is False

    week_rows = list(csv.reader(io.StringIO(data["weekCsv"])))
    assert week_rows == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-03-01", "claude", "1200", "0.250000"],
        ["2026-03-02", "claude", "0", "0.000000"],
    ]
    month_rows = list(csv.reader(io.StringIO(data["monthCsv"])))
    assert month_rows == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-03-01", "antigravity", "500", "0.125000"],
    ]
    day_rows = list(csv.reader(io.StringIO(data["dayCsv"])))
    assert day_rows == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-03-05T09:00", "codex", "300", "0.050000"],
    ]
    assert data["emptyCsv"] == ""
    assert data["emptyMonthCsv"] == ""
    assert list(csv.reader(io.StringIO(data["archiveDayCsv"]))) == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-01-18", "claude", "30000", "3.000000"],
    ]
    assert list(csv.reader(io.StringIO(data["archiveMonthCsv"]))) == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-01", "antigravity", "50000", "4.500000"],
    ]


def test_qml_history_datasource_controls_and_mode_persistence():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    cost_qml = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # main.qml: dedicated historyExecutable DataSource with watchdog, stale-response guard,
    # and stdout JSON error parsing before falling back to stderr on non-zero exits.
    assert "id: historyExecutable" in main_qml
    assert "id: historyWatchdog" in main_qml
    assert "--cost-history" in main_qml
    assert "sourceName !== root.costHistoryActiveSource" in main_qml
    hist_ds = main_qml[main_qml.index("id: historyExecutable"):main_qml.index("id: configExecutable")]
    exit_branch = hist_ds[hist_ds.index("if (exitCode !== 0)"):hist_ds.index("return;", hist_ds.index("if (exitCode !== 0)"))]
    assert "root.extractExitError(" in exit_branch
    extract_fn = re.search(r"function\s+extractExitError\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert extract_fn is not None
    extract_body = extract_fn.group(1)
    assert "JSON.parse(" in extract_body
    assert extract_body.index("JSON.parse(") < extract_body.index("UIHelpers.sanitizeStderr(stderr)")

    # FullRepresentation.qml: toggleCostPopout preserves costGraphMode (does not reset to week).
    toggle_fn = re.search(r"function\s+toggleCostPopout\s*\([^)]*\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert toggle_fn is not None
    assert 'costGraphMode = "week"' not in toggle_fn.group(1)

    # FullRepresentation.qml: costPeriodControlHeight mirrored and model count cached during loading.
    assert re.search(r"readonly\s+property\s+int\s+costPeriodControlHeight\s*:\s*(?:root\.scaledPx\()?\d+\)?", full_qml)
    drawer_fn = re.search(r"function\s+drawerHeightFor\s*\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert drawer_fn is not None
    assert "root.costPeriodControlHeight + 10" in drawer_fn.group(1)
    assert "root.costHistoryLoading" in drawer_fn.group(1)
    assert "root.lastCostModelCount" in drawer_fn.group(1)

    # FullRepresentation.qml: retryCostHistory, isHistoryAggregateOnly, canCopyCostCsv, concise subtitle.
    assert "function retryCostHistory()" in full_qml
    assert "function isHistoryAggregateOnly()" in full_qml
    assert "function canCopyCostCsv()" in full_qml
    subtitle_fn = re.search(r"function\s+costGraphSubtitle\s*\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert subtitle_fn is not None
    assert 'i18n("Query failed")' in subtitle_fn.group(1)
    assert "archived" in subtitle_fn.group(1)

    # CostPopout.qml: periodControlRow + ActivateArea controls + inline chart overlays + CSV gating.
    assert "id: periodControlRow" in cost_qml
    assert "Layout.preferredHeight: root.costPeriodControlHeight" in cost_qml
    for btn_id in ("prevPeriodButton", "currentPeriodButton", "nextPeriodButton", "copyCsvButton"):
        assert f"id: {btn_id}" in cost_qml
    assert "active: root.canCopyCostCsv()" in cost_qml
    assert "enabled: controlBtn.active" in cost_qml
    for overlay_id in ("historyLoadingOverlay", "historyErrorOverlay", "historyArchivedOverlay", "retryHistoryButton", "retryHistoryMouse"):
        assert f"id: {overlay_id}" in cost_qml
    assert "onActivated: root.isViewingHistory() ? root.retryCostHistory() : root.retryChartHistory()" in cost_qml
    assert 'i18n("Previous period")' in cost_qml
    assert 'i18n("Current period")' in cost_qml
    assert 'i18n("Next period")' in cost_qml
    assert 'i18n("Copy CSV")' in cost_qml
    assert 'i18n("Retry")' in cost_qml
    assert "tokenCard.copyBucketText(root.costCsvForCurrentPeriod())" in cost_qml


def test_qml_history_debounce_lru_cache_and_loading_retention():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # 1. Single-shot debounce timer (150-180 ms) and bounded 32-entry LRU cache in main.qml.
    debounce_ms = re.search(r"readonly\s+property\s+int\s+historyDebounceMs\s*:\s*(\d+)", main_qml)
    assert debounce_ms is not None
    assert 150 <= int(debounce_ms.group(1)) <= 180
    assert "id: historyDebounceTimer" in main_qml
    assert "UIHelpers.createCostHistoryCache(32)" in main_qml

    # cancelPendingCostHistory stops debounce/watchdog, clears pending fields, and disconnects active source.
    cancel_fn = re.search(r"function\s+cancelPendingCostHistory\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert cancel_fn is not None
    cancel_body = cancel_fn.group(1)
    assert "historyDebounceTimer.stop()" in cancel_body
    assert 'root.costHistoryPendingDate = ""' in cancel_body
    assert "historyWatchdog.stop()" in cancel_body
    assert "historyExecutable.disconnectSource(root.costHistoryActiveSource)" in cancel_body

    # requestCostHistory checks cache first, restarts debounce on miss, and never spawns directly.
    req_fn = re.search(r"function\s+requestCostHistory\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert req_fn is not None
    req_body = req_fn.group(1)
    assert "UIHelpers.costHistoryCacheGet(" in req_body
    assert "root.cancelPendingCostHistory()" in req_body
    assert req_body.index("root.cancelPendingCostHistory()") < req_body.index("++root.costHistorySeq")
    assert "historyDebounceTimer.restart()" in req_body
    assert "historyExecutable.exec(" not in req_body
    # On cache hit, data is assigned before loading flips to false.
    assert req_body.index("root.costHistoryData = cached") < req_body.index("root.costHistoryLoading = false")

    # clearCostHistory cancels debounce and pending fields while preserving costHistoryCache.
    clear_fn = re.search(r"function\s+clearCostHistory\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert clear_fn is not None
    clear_body = clear_fn.group(1)
    assert "root.cancelPendingCostHistory()" in clear_body
    assert clear_body.index("++root.costHistorySeq") < clear_body.index("root.cancelPendingCostHistory()")
    assert "costHistoryCache =" not in clear_body

    # historyDebounceTimer.onTriggered dispatches historyExecutable.exec after bumping seq & watchdog.
    debounce_block = re.search(r"Timer\s*\{\s*id:\s*historyDebounceTimer(.*?)\n    \}", main_qml, re.S)
    assert debounce_block is not None
    db_body = debounce_block.group(1)
    assert "repeat: false" in db_body
    assert "++root.costHistorySeq" in db_body
    assert "historyWatchdog.restart()" in db_body
    assert "historyExecutable.exec(cmd)" in db_body

    # historyExecutable.onNewData caches only completed past periods and assigns data before clearing loading.
    exec_block = re.search(r"id:\s*historyExecutable(.*?)\n    \}", main_qml, re.S)
    assert exec_block is not None
    exec_body = exec_block.group(1)
    assert "!UIHelpers.isPeriodCurrent(" in exec_body
    assert "UIHelpers.costHistoryCacheSet(" in exec_body
    assert exec_body.index("root.costHistoryData = parsed") < exec_body.rindex("root.costHistoryLoading = false")

    # 2. FullRepresentation.qml retains displayed buckets while costHistoryLoading is true.
    for fn_name in ("costWeekHistory", "costMonthHistory", "costHourHistory"):
        fn = re.search(rf"function\s+{fn_name}\s*\([^)]*\)\s*\{{(.*?)\n    \}}", full_qml, re.S)
        assert fn is not None
        assert "root.costHistoryLoading" in fn.group(1)
        assert "root.retainedHistoryBuckets(" in fn.group(1)

    # 3. costCsvForCurrentPeriod guards history export with activeHistoryMatch().
    csv_fn = re.search(r"function\s+costCsvForCurrentPeriod\s*\([^)]*\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert csv_fn is not None
    csv_body = csv_fn.group(1)
    assert "if (root.isViewingHistory())" in csv_body
    assert "root.activeHistoryMatch()" in csv_body


def test_cost_history_debounce_coalescing_cache_revisit_and_cancel_via_node():
    """Exercise the debounce, cache hit, and cancel state machine with real ui_helpers.js."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    helpers_js = UI / "lib" / "ui_helpers.js"
    script = """
    const UIHelpers = require(process.argv[1]);
    const today = "2026-06-15";
    const execCalls = [];
    const disconnected = [];
    let debounceTimer = null;
    let watchdogRunning = false;

    const root = {
        providerOrder: ["claude", "codex"],
        costHistoryLoading: false,
        costHistoryError: "",
        costHistoryData: null,
        costHistorySeq: 0,
        costHistoryActiveSource: "",
        costHistoryPendingProvider: "",
        costHistoryPendingMode: "",
        costHistoryPendingDate: "",
        costHistoryCache: UIHelpers.createCostHistoryCache(32),
    };

    const historyDebounceTimer = {
        running: false,
        restart() {
            this.running = true;
            debounceTimer = () => {
                this.running = false;
                const provider = root.costHistoryPendingProvider;
                const mode = root.costHistoryPendingMode;
                const dateIso = root.costHistoryPendingDate;
                root.costHistoryPendingProvider = "";
                root.costHistoryPendingMode = "";
                root.costHistoryPendingDate = "";
                if (!provider || !mode || !dateIso) return;
                if (root.costHistoryActiveSource) {
                    disconnected.push(root.costHistoryActiveSource);
                    root.costHistoryActiveSource = "";
                }
                const seq = ++root.costHistorySeq;
                const cmd = `seq=${seq} ${provider} ${mode} ${dateIso}`;
                root.costHistoryActiveSource = cmd;
                watchdogRunning = true;
                execCalls.push({ provider, mode, dateIso, cmd });
            };
        },
        stop() {
            this.running = false;
            debounceTimer = null;
        },
        fire() {
            if (debounceTimer) {
                const fn = debounceTimer;
                debounceTimer = null;
                fn();
            }
        }
    };

    function requestCostHistory(provider, mode, dateIso) {
        const cached = UIHelpers.costHistoryCacheGet(root.costHistoryCache, provider, mode, dateIso, today);
        if (cached !== null) {
            historyDebounceTimer.stop();
            root.costHistoryPendingProvider = "";
            root.costHistoryPendingMode = "";
            root.costHistoryPendingDate = "";
            watchdogRunning = false;
            if (root.costHistoryActiveSource) {
                disconnected.push(root.costHistoryActiveSource);
                root.costHistoryActiveSource = "";
            }
            ++root.costHistorySeq;
            root.costHistoryData = cached;
            root.costHistoryError = "";
            root.costHistoryLoading = false;
            return;
        }
        root.costHistoryLoading = true;
        root.costHistoryError = "";
        root.costHistoryPendingProvider = provider;
        root.costHistoryPendingMode = mode;
        root.costHistoryPendingDate = dateIso;
        historyDebounceTimer.restart();
    }

    function clearCostHistory() {
        ++root.costHistorySeq;
        historyDebounceTimer.stop();
        root.costHistoryPendingProvider = "";
        root.costHistoryPendingMode = "";
        root.costHistoryPendingDate = "";
        watchdogRunning = false;
        if (root.costHistoryActiveSource) {
            disconnected.push(root.costHistoryActiveSource);
            root.costHistoryActiveSource = "";
        }
        root.costHistoryLoading = false;
        root.costHistoryError = "";
        root.costHistoryData = null;
    }

    function completeActive(payload) {
        const src = root.costHistoryActiveSource;
        watchdogRunning = false;
        root.costHistoryActiveSource = "";
        if (!UIHelpers.isPeriodCurrent(payload.date, today, payload.mode)) {
            UIHelpers.costHistoryCacheSet(root.costHistoryCache, payload, today);
        }
        root.costHistoryData = payload;
        root.costHistoryError = "";
        root.costHistoryLoading = false;
        return src;
    }

    // 1. Rapid 5-step backward navigation coalesces into 1 exec for the final period.
    const dates = ["2026-05-01", "2026-04-01", "2026-03-01", "2026-02-01", "2026-01-01"];
    for (const d of dates) requestCostHistory("claude", "month", d);
    const loadingBeforeFire = root.costHistoryLoading;
    const execCountBeforeFire = execCalls.length;
    historyDebounceTimer.fire();
    const execCountAfterBurst = execCalls.length;
    const burstTarget = execCalls[0].dateIso;

    completeActive({ ok: true, provider: "claude", mode: "month", date: "2026-01-01", buckets: [{ date: "2026-01-01", tokens: 42 }] });

    // 2. Returning to Current (clearCostHistory) preserves cache; revisiting serves synchronously with 0 execs.
    clearCostHistory();
    requestCostHistory("claude", "month", "2026-01-01");
    const revisitLoading = root.costHistoryLoading;
    const revisitDate = root.costHistoryData && root.costHistoryData.date;
    const execCountAfterRevisit = execCalls.length;

    // 3. Stepping then clicking Current cancels pending debounce so 0 new subprocesses launch.
    requestCostHistory("claude", "month", "2025-12-01");
    clearCostHistory();
    historyDebounceTimer.fire();
    const execCountAfterCancel = execCalls.length;

    console.log(JSON.stringify({
        loadingBeforeFire,
        execCountBeforeFire,
        execCountAfterBurst,
        burstTarget,
        revisitLoading,
        revisitDate,
        execCountAfterRevisit,
        execCountAfterCancel,
        watchdogRunning,
    }));
    """
    proc = subprocess.run([node, "-e", script, str(helpers_js)], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout.strip())
    assert res["loadingBeforeFire"] is True
    assert res["execCountBeforeFire"] == 0
    assert res["execCountAfterBurst"] == 1
    assert res["burstTarget"] == "2026-01-01"
    assert res["revisitLoading"] is False
    assert res["revisitDate"] == "2026-01-01"
    assert res["execCountAfterRevisit"] == 1
    assert res["execCountAfterCancel"] == 1
    assert res["watchdogRunning"] is False


# ---------------------------------------------------------------------------
# Bounded Claude shard pruning, sealed archive fast path, and live summary reuse
# ---------------------------------------------------------------------------


def _build_claude_compacted_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  sessions: list[tuple[str, list[tuple[dt.datetime, str, int, int]]]]) -> Path:
    """Write synthetic Claude JSONL transcripts and compact them into monthly shards + 5-element idx."""
    root = tmp_path / "projects"
    cache = tmp_path / "cache"
    for rel_name, records in sessions:
        path = root / rel_name
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for idx, (ts, req_key, inp, out) in enumerate(records):
            lines.append(json.dumps({
                "type": "assistant",
                "timestamp": ts.astimezone(dt.UTC).isoformat().replace("+00:00", "Z"),
                "uuid": f"{req_key}-{idx}",
                "requestId": req_key,
                "message": {
                    "id": req_key,
                    "model": "claude-sonnet-4-5-20250929",
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": inp, "output_tokens": out},
                },
            }))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache)
    monkeypatch.setattr(lpmod, "_CLAUDE_HOT_LIMIT", 1)
    lpmod._cached_claude_states(root, cache / "claude_logs.json")
    assert (cache / "claude_logs.idx.json").exists()
    return cache


def test_claude_shard_pruning_opens_only_overlapping_shards_and_keeps_resumed_session(monkeypatch, tmp_path):
    # 6 monthly sessions (2025-10 .. 2026-03) plus a resumed session starting in 2025-11 and ending in 2026-02.
    sessions: list[tuple[str, list[tuple[dt.datetime, str, int, int]]]] = []
    for month_idx, (yr, mo) in enumerate([(2025, 10), (2025, 11), (2025, 12), (2026, 1), (2026, 2), (2026, 3)]):
        ts = dt.datetime(yr, mo, 15, 12, 0, tzinfo=dt.UTC)
        sessions.append((f"proj/m{month_idx}.jsonl", [(ts, f"req-m{month_idx}", 1000, 500)]))
    sessions.append((
        "proj/resumed.jsonl",
        [
            (dt.datetime(2025, 11, 20, 12, 0, tzinfo=dt.UTC), "req-resumed-nov", 2000, 1000),
            (dt.datetime(2026, 2, 10, 12, 0, tzinfo=dt.UTC), "req-resumed-feb", 4000, 1000),
        ],
    ))
    _build_claude_compacted_store(tmp_path, monkeypatch, sessions)

    opened: list[str] = []
    real_read = lpmod._ClaudeLogStore._read
    monkeypatch.setattr(
        lpmod._ClaudeLogStore,
        "_read",
        staticmethod(lambda path: (opened.append(Path(path).name), real_read(path))[1]),
    )

    # Query 2025-10 (no straddling session): only m2025-10 shard is opened.
    rows_oct = chmod._iter_claude_cached_records(dt.date(2025, 10, 1), dt.date(2025, 10, 31))
    assert sum(r[2] for r in rows_oct) == 1500
    shard_reads_oct = {n for n in opened if n.startswith("claude_logs.m")}
    assert shard_reads_oct == {"claude_logs.m2025-10.json"}

    # Query single day 2025-10-15: still only 1 shard opened.
    opened.clear()
    rows_day = chmod._iter_claude_cached_records(dt.date(2025, 10, 15), dt.date(2025, 10, 15))
    assert sum(r[2] for r in rows_day) == 1500
    assert {n for n in opened if n.startswith("claude_logs.m")} == {"claude_logs.m2025-10.json"}

    # Query 2025-11: opens m2025-11 AND m2026-02 (resumed session has lo in Nov, hi in Feb), skipping all others.
    opened.clear()
    rows_nov = chmod._iter_claude_cached_records(dt.date(2025, 11, 1), dt.date(2025, 11, 30))
    assert sum(r[2] for r in rows_nov) == 1500 + 3000
    shard_reads_nov = {n for n in opened if n.startswith("claude_logs.m")}
    assert shard_reads_nov == {"claude_logs.m2025-11.json", "claude_logs.m2026-02.json"}


def test_query_cost_history_sealed_archive_skips_live_scan_and_unsealed_falls_back(monkeypatch, tmp_path):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    now = dt.datetime(2026, 6, 15, 12, 0, tzinfo=dt.UTC)

    # Create a Claude store with live data in 2026-01 (1500 tokens) and 2026-02 (1500 tokens).
    _build_claude_compacted_store(
        tmp_path,
        monkeypatch,
        [
            ("proj/jan.jsonl", [(dt.datetime(2026, 1, 10, 12, 0, tzinfo=dt.UTC), "r-jan", 1000, 500)]),
            ("proj/feb.jsonl", [(dt.datetime(2026, 2, 10, 12, 0, tzinfo=dt.UTC), "r-feb", 1000, 500)]),
        ],
    )

    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            # Sealed completed past month -> must skip _iter_provider_cached_records entirely.
            "2026-01": {
                "sealed": True,
                "claude": {
                    "cost": 1.25,
                    "tokens": 9000,
                    "days": {
                        "2026-01-10": {
                            "cost": 1.25,
                            "tokens": 9000,
                            "models": [{"model": "claude-sonnet-4-5-20250929", "cost": 1.25, "tokens": 9000}],
                        }
                    },
                    "models": [{"model": "claude-sonnet-4-5-20250929", "cost": 1.25, "tokens": 9000}],
                },
            },
            # Unsealed past month where live (1500) > archive (500) -> live must win.
            "2026-02": {
                "partial": True,
                "claude": {
                    "cost": 0.10,
                    "tokens": 500,
                    "days": {"2026-02-10": {"cost": 0.10, "tokens": 500}},
                },
            },
            # Unsealed past month with ZERO live overlap in Claude index -> fast path skips live scan.
            "2025-11": {
                "claude": {
                    "cost": 2.0,
                    "tokens": 7000,
                    "days": {"2025-11-05": {"cost": 2.0, "tokens": 7000}},
                },
            },
        },
    }))

    calls: list[tuple[str, dt.date | None, dt.date | None]] = []
    real_iter = chmod._iter_provider_cached_records
    monkeypatch.setattr(
        chmod,
        "_iter_provider_cached_records",
        lambda prov, s, e: (calls.append((prov, s, e)), real_iter(prov, s, e))[1],
    )

    # 1) Sealed completed past month: 0 live scan calls.
    res_sealed = chmod.query_cost_history("claude", "month", dt.date(2026, 1, 15), now=now)
    assert calls == []
    assert res_sealed["fromArchive"] is True
    assert res_sealed["partial"] is False
    assert res_sealed["totalTokens"] == 9000
    assert res_sealed["totalCost"] == 1.25
    assert res_sealed["models"][0]["model"] == "claude-sonnet-4-5-20250929"

    # 2) Unsealed past month with zero live overlap: 0 live scan calls.
    res_zero_overlap = chmod.query_cost_history("claude", "month", dt.date(2025, 11, 15), now=now)
    assert calls == []
    assert res_zero_overlap["fromArchive"] is True
    assert res_zero_overlap["totalTokens"] == 7000

    # 3) Partial past month with overlapping live data: runs live scan, live (1500) beats archive (500).
    res_partial = chmod.query_cost_history("claude", "month", dt.date(2026, 2, 15), now=now)
    assert len(calls) == 1
    assert res_partial["fromArchive"] is False
    assert res_partial["partial"] is True
    assert res_partial["totalTokens"] == 1500

    # 4) Day mode still performs hourly live scan (even when the month is sealed).
    calls.clear()
    res_day = chmod.query_cost_history("claude", "day", dt.date(2026, 1, 10), now=now)
    assert len(calls) == 1
    assert res_day["fromArchive"] is False
    assert res_day["totalTokens"] == 1500


def test_cli_cost_json_reuses_authoritative_live_summaries_and_sealed_archives(monkeypatch, tmp_path, capsys):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", tmp_path / "cache")

    # Sealed April 2026 + unsealed March 2026 in archive.
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-04": {
                "sealed": True,
                "claude": {
                    "cost": 4.0,
                    "tokens": 40000,
                    "days": {"2026-04-12": {"cost": 4.0, "tokens": 40000}},
                },
            },
        },
    }))

    # Fresh non-degraded build_snapshot covering all of May 2026 (2026-05-01..2026-05-31).
    may_buckets = [
        {"date": f"2026-05-{d:02d}", "inMonth": True, "tokens": 5000 if d == 5 else 0, "cost": 0.5 if d == 5 else 0.0}
        for d in range(1, 32)
    ]
    fresh_snapshot = {
        "timestamp": "2026-05-20T12:00:00Z",
        "providers": {
            "claude": {
                "costSummary": {
                    "cost30d": 0.5,
                    "burnRatePerDay": 0.02,
                    "monthlyTokenUsage": may_buckets,
                }
            }
        },
        "diagnostics": {},
    }

    async def fake_build_snapshot(_args):
        return fresh_snapshot

    monkeypatch.setattr(backend, "build_snapshot", fake_build_snapshot)

    scan_calls: list[tuple[str, dt.date | None, dt.date | None]] = []

    def fake_iter(prov, s, e):
        scan_calls.append((prov, s, e))
        if prov == "claude" and s is not None and e is not None and s <= dt.date(2026, 3, 20) <= e:
            return [("2026-03-20", 10, 2000, 0.25, "claude-sonnet-4-5-20250929")]
        return []

    monkeypatch.setattr(chmod, "_iter_provider_cached_records", fake_iter)

    # Query fully covered by sealed April + authoritative May -> 0 parse-cache scans!
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--provider", "claude", "--from", "2026-04-01", "--to", "2026-05-20"],
    )
    assert backend.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert scan_calls == []
    assert payload["history"] == [
        {"date": "2026-04-12", "provider": "claude", "tokens": 40000, "cost_usd": 4.0},
        {"date": "2026-05-05", "provider": "claude", "tokens": 5000, "cost_usd": 0.5},
    ]

    # Query starting in uncovered March -> scans ONLY the uncovered March gap (2026-03-15..2026-03-31) once!
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--provider", "claude", "--from", "2026-03-15", "--to", "2026-05-20"],
    )
    assert backend.main() == 0
    payload2 = json.loads(capsys.readouterr().out)
    assert scan_calls == [("claude", dt.date(2026, 3, 15), dt.date(2026, 3, 31))]
    assert [r["date"] for r in payload2["history"]] == ["2026-03-20", "2026-04-12", "2026-05-05"]

    # Degraded snapshot must NOT treat live_summaries as authoritative (re-scans May).
    scan_calls.clear()
    degraded = {**fresh_snapshot, "diagnostics": {"cost_summary_timeout": True}}
    out_deg = backend.cost_export(
        degraded,
        provider="claude",
        date_from=dt.date(2026, 5, 1),
        date_to=dt.date(2026, 5, 20),
        live_summaries_authoritative=True,
    )
    assert out_deg.get("degraded") is True
    assert scan_calls == [("claude", dt.date(2026, 5, 1), dt.date(2026, 5, 20))]

    # CSV mode reads potentially stale last_snapshot.json and must keep live_summaries_authoritative=False.
    scan_calls.clear()
    snap_path = tmp_path / "last_snapshot.json"
    snap_path.write_text(json.dumps(fresh_snapshot))
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--provider", "claude", "--from", "2026-05-01", "--to", "2026-05-20"],
    )
    assert backend.main() == 0
    capsys.readouterr()
    assert scan_calls == [("claude", dt.date(2026, 5, 1), dt.date(2026, 5, 20))]


def test_claude_cached_records_lane_aggregation_matches_per_request_usage_split(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)

    base_ts = int(dt.datetime(2026, 3, 15, 14, 10, tzinfo=dt.UTC).timestamp())
    # Folded state with multiple requests sharing (day, hour, model) across standard,
    # long-context (>200K prompt), fast-mode, advisor, malformed non-dict, and negative-unsplit records.
    grouped: dict[str, list] = {
        "std-1": [base_ts, "claude-sonnet-4-5-20250929", {"input_tokens": 1200, "output_tokens": 400, "cache_read_input_tokens": 500}, base_ts, base_ts, 1, None],
        "std-2": [base_ts + 10, "claude-sonnet-4-5-20250929", {"input_tokens": 2300, "output_tokens": 600, "cache_creation_input_tokens": 800}, base_ts + 10, base_ts + 10, 1, None],
        "std-3": [base_ts + 20, "claude-sonnet-4-5-20250929", {"input_tokens": 900, "output_tokens": 300, "cache_creation_input_tokens": 1000, "cache_creation": {"ephemeral_1h_input_tokens": 400, "ephemeral_5m_input_tokens": 600}}, base_ts + 20, base_ts + 20, 1, None],
        "long-1": [base_ts + 30, "claude-sonnet-4-5-20250929", {"input_tokens": 150_000, "cache_read_input_tokens": 80_000, "output_tokens": 1200}, base_ts + 30, base_ts + 30, 1, None],
        "long-2": [base_ts + 40, "claude-sonnet-4-5-20250929", {"input_tokens": 160_000, "cache_read_input_tokens": 70_000, "output_tokens": 900}, base_ts + 40, base_ts + 40, 1, None],
        "fast-1": [base_ts + 50, "claude-opus-4-6", {"input_tokens": 1500, "output_tokens": 500, "speed": "fast"}, base_ts + 50, base_ts + 50, 1, None],
        "fast-2": [base_ts + 60, "claude-opus-4-6", {"input_tokens": 2500, "output_tokens": 700, "speed": "fast"}, base_ts + 60, base_ts + 60, 1, None],
        "adv-1": [base_ts + 70, "claude-sonnet-4-5-20250929", {"input_tokens": 1000, "output_tokens": 200, "advisor": [["claude-opus-4-6", {"input_tokens": 4000, "output_tokens": 350}]]}, base_ts + 70, base_ts + 70, 1, None],
        "adv-2": [base_ts + 80, "claude-sonnet-4-5-20250929", {"input_tokens": 1100, "output_tokens": 250, "advisor": [["claude-opus-4-6", {"input_tokens": 3000, "output_tokens": 250}]]}, base_ts + 80, base_ts + 80, 1, None],
        "malformed-1": [base_ts + 90, "claude-sonnet-4-5-20250929", "not-a-dict", base_ts + 90, base_ts + 90, 1, None],
        "neg-unsplit-1": [base_ts + 100, "claude-sonnet-4-5-20250929", {"input_tokens": 500, "output_tokens": 200, "total_tokens": 100}, base_ts + 100, base_ts + 100, 1, None],
    }
    state = {"g": grouped, "k": [], "lo": base_ts, "hi": base_ts + 100}
    hot_path = cache_dir / "claude_logs.hot.json"
    hot_path.write_text(
        lpmod._ClaudeLogStore._dump({
            str(tmp_path / "projects" / "demo" / "sess.jsonl"): {
                "mtime": 1,
                "size": 1,
                "off": 1,
                "fp": 0,
                "s": state,
            }
        }),
        encoding="utf-8",
    )

    got_rows = chmod._iter_claude_cached_records(dt.date(2026, 3, 1), dt.date(2026, 3, 31))

    # Reference: per-request usage_split via _iter_claude_attributed_priced_parts.
    folded_records, _ = lpmod._fold_claude_states([state])
    expected_rows = [
        (day_key, hour, split.tokens, split.cost, str(part_model))
        for _t, day_key, hour, part_model, split, _proj, _ppath, _sid in lpmod._iter_claude_attributed_priced_parts(
            folded_records, start_iso="2026-03-01", end_iso="2026-03-31"
        )
        if split.tokens > 0 or split.cost > 0.0
    ]

    assert len(got_rows) < len(expected_rows)
    assert sum(r[2] for r in got_rows) == sum(r[2] for r in expected_rows)
    assert abs(sum(r[3] for r in got_rows) - sum(r[3] for r in expected_rows)) < 1e-9

    got_by_bucket: dict[tuple[str, int, str], list[float]] = {}
    for d, h, tok, c, m in got_rows:
        slot = got_by_bucket.setdefault((d, h, m), [0, 0.0])
        slot[0] += tok
        slot[1] += c
    exp_by_bucket: dict[tuple[str, int, str], list[float]] = {}
    for d, h, tok, c, m in expected_rows:
        slot = exp_by_bucket.setdefault((d, h, m), [0, 0.0])
        slot[0] += tok
        slot[1] += c

    assert set(got_by_bucket.keys()) == set(exp_by_bucket.keys())
    for key in exp_by_bucket:
        assert got_by_bucket[key][0] == exp_by_bucket[key][0]
        assert abs(got_by_bucket[key][1] - exp_by_bucket[key][1]) < 1e-9


def test_collect_cost_history_rows_claude_multi_gap_loads_store_once_and_skips_sealed_shard(monkeypatch, tmp_path):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    _build_claude_compacted_store(
        tmp_path,
        monkeypatch,
        [
            ("proj/jan.jsonl", [(dt.datetime(2026, 1, 15, 12, 0, tzinfo=dt.UTC), "r-jan", 1000, 500)]),
            ("proj/feb.jsonl", [(dt.datetime(2026, 2, 15, 12, 0, tzinfo=dt.UTC), "r-feb", 2000, 500)]),
            ("proj/mar.jsonl", [(dt.datetime(2026, 3, 15, 12, 0, tzinfo=dt.UTC), "r-mar", 3000, 500)]),
        ],
    )
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-02": {
                "sealed": True,
                "claude": {
                    "cost": 2.5,
                    "tokens": 9999,
                    "days": {"2026-02-15": {"cost": 2.5, "tokens": 9999}},
                },
            },
        },
    }))

    load_calls = 0
    real_load = lpmod._ClaudeLogStore.load

    def tracked_load(self):
        nonlocal load_calls
        load_calls += 1
        return real_load(self)

    opened: list[str] = []
    real_read = lpmod._ClaudeLogStore._read
    monkeypatch.setattr(lpmod._ClaudeLogStore, "load", tracked_load)
    monkeypatch.setattr(
        lpmod._ClaudeLogStore,
        "_read",
        staticmethod(lambda path: (opened.append(Path(path).name), real_read(path))[1]),
    )

    rows = chmod.collect_cost_history_rows(
        ["claude"],
        date_from=dt.date(2026, 1, 1),
        date_to=dt.date(2026, 3, 31),
        now=dt.datetime(2026, 4, 15, 12, 0, tzinfo=dt.UTC),
    )

    assert load_calls == 1
    shard_reads = {n for n in opened if n.startswith("claude_logs.m")}
    assert shard_reads == {"claude_logs.m2026-01.json", "claude_logs.m2026-03.json"}
    assert [(r["date"], r["tokens"]) for r in rows] == [
        ("2026-01-15", 1500),
        ("2026-02-15", 9999),
        ("2026-03-15", 3500),
    ]


def test_query_cost_history_unsealed_claude_month_with_live_overlap_loads_store_once(monkeypatch, tmp_path):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    _build_claude_compacted_store(
        tmp_path,
        monkeypatch,
        [
            ("proj/feb.jsonl", [(dt.datetime(2026, 2, 10, 12, 0, tzinfo=dt.UTC), "r-feb", 1000, 500)]),
        ],
    )
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-02": {
                "partial": True,
                "claude": {
                    "cost": 0.10,
                    "tokens": 500,
                    "days": {"2026-02-10": {"cost": 0.10, "tokens": 500}},
                },
            },
        },
    }))

    load_calls = 0
    real_load = lpmod._ClaudeLogStore.load

    def tracked_load(self):
        nonlocal load_calls
        load_calls += 1
        return real_load(self)

    monkeypatch.setattr(lpmod._ClaudeLogStore, "load", tracked_load)

    res = chmod.query_cost_history(
        "claude",
        "month",
        dt.date(2026, 2, 15),
        now=dt.datetime(2026, 6, 15, 12, 0, tzinfo=dt.UTC),
    )

    assert load_calls == 1
    assert res["fromArchive"] is False
    assert res["partial"] is True
    assert res["totalTokens"] == 1500


def test_claude_attributed_records_prunes_non_overlapping_shards(monkeypatch, tmp_path):
    _build_claude_compacted_store(
        tmp_path,
        monkeypatch,
        [
            ("-home-alice-code-alpha/jan-sess.jsonl", [(dt.datetime(2026, 1, 15, 12, 0, tzinfo=dt.timezone.utc), "r-jan", 1000, 500)]),
            ("-home-alice-code-beta/feb-sess.jsonl", [(dt.datetime(2026, 2, 15, 12, 0, tzinfo=dt.timezone.utc), "r-feb", 2000, 500)]),
            ("-home-alice-code-alpha/mar-sess.jsonl", [(dt.datetime(2026, 3, 15, 12, 0, tzinfo=dt.timezone.utc), "r-mar", 3000, 500)]),
        ],
    )
    monkeypatch.setattr(lpmod, "_claude_extra_roots", lambda _primary: (tmp_path / "projects",))

    opened: list[str] = []
    real_read = lpmod._ClaudeLogStore._read
    monkeypatch.setattr(
        lpmod._ClaudeLogStore,
        "_read",
        staticmethod(lambda path: (opened.append(Path(path).name), real_read(path))[1]),
    )

    rows = chmod._iter_claude_attributed_records(dt.date(2026, 2, 1), dt.date(2026, 2, 28))

    shard_reads = {n for n in opened if n.startswith("claude_logs.m")}
    assert shard_reads == {"claude_logs.m2026-02.json"}
    assert len(rows) == 1
    day_key, _hour, tokens, _cost, _model, project_name, _project_path, session_id = rows[0]
    assert day_key == "2026-02-15"
    assert tokens == 2500
    assert project_name == "beta"
    assert session_id == "feb-sess"


def test_qml_live_chart_loader_watchdog_error_sanitization_and_retry():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    cost_qml = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # 1. main.qml declares live chart loader state, sequence prefix, and watchdog.
    for prop in (
        "property bool chartHistoryLoading: false",
        'property string chartHistoryError: ""',
        "property int chartHistorySeq: 0",
        'property string chartHistoryActiveSource: ""',
        "id: chartWatchdog",
    ):
        assert prop in main_qml

    cmd_fn = re.search(r"function\s+chartHistoryCommand\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert cmd_fn is not None
    assert "TALLYBAR_CSEQ=" in cmd_fn.group(1)
    assert "--chart-history" in cmd_fn.group(1)

    load_fn = re.search(r"function\s+loadChartHistory\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert load_fn is not None
    load_body = load_fn.group(1)
    assert "++root.chartHistorySeq" in load_body
    assert "root.chartHistoryLoading = true" in load_body
    assert 'root.chartHistoryError = ""' in load_body
    assert "chartWatchdog.restart()" in load_body

    # 2. chartLoader ignores stale sources, stops watchdog, sanitizes stderr via extractExitError, and stores errors.
    chart_ds = main_qml[main_qml.index("id: chartLoader"):main_qml.index("id: notifier")]
    assert "sourceName !== root.chartHistoryActiveSource" in chart_ds
    assert "chartWatchdog.stop()" in chart_ds
    assert "root.extractExitError(" in chart_ds
    assert "root.chartHistoryLoading = false" in chart_ds
    extract_fn = re.search(r"function\s+extractExitError\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert extract_fn is not None
    assert "UIHelpers.sanitizeStderr(stderr)" in extract_fn.group(1)

    # 3. main.qml wires chartHistoryLoading, chartHistoryError, and retry signal into FullRepresentation.
    full_block = main_qml[main_qml.index("fullRepresentation: FullRepresentation"):]
    assert "chartHistoryLoading: root.chartHistoryLoading" in full_block
    assert "chartHistoryError: root.chartHistoryError" in full_block
    assert "onChartHistoryRetryRequested:" in full_block
    assert "root.loadChartHistory()" in full_block

    # 4. FullRepresentation & CostPopout expose unified loading/error state and preserve live footer.
    assert "property bool chartHistoryLoading: false" in full_qml
    assert 'property string chartHistoryError: ""' in full_qml
    assert "signal chartHistoryRetryRequested()" in full_qml
    assert "function retryChartHistory()" in full_qml
    assert "readonly property bool showChartLoading:" in cost_qml
    assert "readonly property bool showChartError:" in cost_qml
    assert "readonly property string activeChartError:" in cost_qml
    assert "visible: chartArea.showChartLoading" in cost_qml
    assert "visible: chartArea.showChartError" in cost_qml
    assert "text: chartArea.activeChartError" in cost_qml
    assert "visible: !root.isViewingHistory()" in cost_qml

    # 5. Periodic IPC still passes --omit-charts on backendCommand and lastSnapshotCommand.
    backend_fn = re.search(r"function\s+backendCommand\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    snap_fn = re.search(r"function\s+lastSnapshotCommand\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert backend_fn is not None and "--omit-charts" in backend_fn.group(1)
    assert snap_fn is not None and "--omit-charts" in snap_fn.group(1)


def test_query_cost_history_timezone_order_and_breakdown(monkeypatch, tmp_path):
    import zoneinfo

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")

    # 2026-02-10T01:30:00Z -> 2026-02-10 01:30 UTC, 2026-02-09 17:30 America/Los_Angeles.
    t_utc = int(dt.datetime(2026, 2, 10, 1, 30, tzinfo=dt.UTC).timestamp())
    claude_hot = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._CLAUDE_PARSE_VERSION,
        "state": lpmod._CLAUDE_STATE_VERSION,
        "files": {
            "/fake/proj/a.jsonl": {
                "mtime": 1,
                "size": 100,
                "off": 100,
                "fp": 1,
                "s": {
                    "lo": t_utc,
                    "hi": t_utc,
                    "g": {
                        "req-1": [
                            t_utc,
                            "claude-sonnet-4-6",
                            {
                                "input_tokens": 1000,
                                "output_tokens": 500,
                                "cache_read_input_tokens": 2000,
                                "cache_creation_input_tokens": 300,
                            },
                            t_utc,
                            t_utc,
                            False,
                            {},
                        ],
                    },
                    "k": [],
                },
            }
        },
    }
    (cache_dir / "claude_logs.hot.json").write_text(json.dumps(claude_hot))

    tz_utc = zoneinfo.ZoneInfo("UTC")
    tz_la = zoneinfo.ZoneInfo("America/Los_Angeles")

    res_utc = chmod.query_cost_history(
        "claude", "day", dt.date(2026, 2, 10), tz=tz_utc, include_breakdown=True
    )
    assert res_utc["totalTokens"] == 3800
    assert res_utc["buckets"][1]["hour"] == 1
    assert res_utc["buckets"][1]["tokens"] == 3800
    assert res_utc["buckets"][1]["typeBreakdown"]["input"]["tokens"] == 1000
    assert res_utc["buckets"][1]["typeBreakdown"]["output"]["tokens"] == 500
    assert res_utc["buckets"][1]["typeBreakdown"]["cacheRead"]["tokens"] == 2000
    assert res_utc["buckets"][1]["typeBreakdown"]["cacheWrite"]["tokens"] == 300
    assert res_utc["typeBreakdown"]["input"]["tokens"] == 1000

    # Same timestamp lands on 2026-02-09 hour 17 in America/Los_Angeles.
    res_la = chmod.query_cost_history(
        "claude", "day", dt.date(2026, 2, 9), tz=tz_la, order="desc", include_breakdown=False
    )
    assert res_la["totalTokens"] == 3800
    assert res_la["buckets"][0]["hour"] == 23
    assert res_la["buckets"][-1]["hour"] == 0
    h17 = next(b for b in res_la["buckets"] if b["hour"] == 17)
    assert h17["tokens"] == 3800
    assert "typeBreakdown" not in res_la
    assert "typeBreakdown" not in h17

    # Archived month without token-type splits falls back cleanly.
    archive = {
        "schema": 2,
        "months": {
            "2025-11": {
                "sealed": True,
                "partial": False,
                "claude": {
                    "tokens": 5000,
                    "cost": 0.15,
                    "days": {"2025-11-10": {"tokens": 5000, "cost": 0.15}},
                },
            }
        },
    }
    (tmp_path / "cost_archive.json").write_text(json.dumps(archive))
    res_arc = chmod.query_cost_history(
        "claude", "month", dt.date(2025, 11, 15), include_breakdown=True
    )
    assert res_arc["fromArchive"] is True
    assert res_arc["totalTokens"] == 5000
    assert "typeBreakdown" not in res_arc


def test_collect_cost_history_rows_timezone_order_and_breakdown(monkeypatch, tmp_path):
    import zoneinfo

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")

    codex_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._CODEX_PARSE_VERSION,
        "files": {
            "/fake/session1.jsonl": {
                "mtime": 1,
                "size": 100,
                "r": [
                    {
                        "t": "2026-02-10T01:30:00+00:00",
                        "m": "gpt-5",
                        "p": "/work/alpha",
                        "s": "sess-1",
                        "u": {"input_tokens": 1000, "output_tokens": 200},
                    },
                    {
                        "t": "2026-02-11T12:00:00+00:00",
                        "m": "gpt-5-mini",
                        "p": "/work/beta",
                        "s": "sess-2",
                        "u": {"input_tokens": 5000, "output_tokens": 1000},
                    },
                ],
            }
        },
    }
    (cache_dir / "codex_logs.json").write_text(json.dumps(codex_payload))

    tz_utc = zoneinfo.ZoneInfo("UTC")
    tz_la = zoneinfo.ZoneInfo("America/Los_Angeles")

    # UTC vs America/Los_Angeles shifts 2026-02-10T01:30Z -> 2026-02-09.
    rows_utc = chmod.collect_cost_history_rows(
        ["codex"], tz=tz_utc, order="desc", include_breakdown=True
    )
    assert [r["date"] for r in rows_utc] == ["2026-02-11", "2026-02-10"]
    assert rows_utc[0]["models"][0]["model"] == "gpt-5-mini"
    assert rows_utc[0]["typeBreakdown"]["input"]["tokens"] == 5000
    assert rows_utc[1]["models"][0]["model"] == "gpt-5"

    rows_la = chmod.collect_cost_history_rows(["codex"], tz=tz_la, order="asc")
    assert [r["date"] for r in rows_la] == ["2026-02-09", "2026-02-11"]
    assert set(rows_la[0].keys()) == {"date", "provider", "tokens", "cost_usd"}

    # Monthly rollup aggregates models and typeBreakdown.
    monthly_bd = chmod.collect_cost_history_rows(
        ["codex"], granularity="month", tz=tz_utc, include_breakdown=True
    )
    assert len(monthly_bd) == 1
    assert monthly_bd[0]["date"] == "2026-02"
    assert monthly_bd[0]["typeBreakdown"]["input"]["tokens"] == 6000
    assert {m["model"] for m in monthly_bd[0]["models"]} == {"gpt-5", "gpt-5-mini"}

    # Project grouping supports order='asc' and breakdown.
    proj_asc = chmod.collect_cost_history_rows(
        ["codex"], group_by="project", tz=tz_utc, order="asc", include_breakdown=True
    )
    proj_desc = chmod.collect_cost_history_rows(
        ["codex"], group_by="project", tz=tz_utc, order="desc"
    )
    assert len(proj_asc) == 2
    assert proj_asc[0]["cost_usd"] <= proj_asc[1]["cost_usd"]
    assert proj_desc[0]["cost_usd"] >= proj_desc[1]["cost_usd"]
    assert "models" in proj_asc[0] and "typeBreakdown" in proj_asc[0]
    assert "models" not in proj_desc[0]


# ---------------------------------------------------------------------------
# Non-Claude sharded log stores: shard pruning, lane parity, attribution skip
# ---------------------------------------------------------------------------


def _save_sharded_entries(
    store: lpmod._ShardedLogStore,
    monkeypatch: pytest.MonkeyPatch,
    entries: dict[str, dict],
) -> None:
    monkeypatch.setattr(lpmod, "_LOG_HOT_LIMIT", 1)
    store.save(set(entries), entries, complete=True, changed=True)


def _build_non_claude_compacted_stores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Create compacted monthly-sharded stores for Codex, Gemini, and Grok across Jan, Feb, Mar 2026."""
    cache = tmp_path / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    monkeypatch.setattr(lpmod, "GROK_ARCHIVE_PATH", tmp_path / "grok_archive.json")

    months = [
        (2026, 1, 1000, 200),
        (2026, 2, 2000, 300),
        (2026, 3, 3000, 400),
    ]

    codex_entries: dict[str, dict] = {}
    gemini_entries: dict[str, dict] = {}
    grok_entries: dict[str, dict] = {}
    for yr, mo, inp, out in months:
        t = int(dt.datetime(yr, mo, 15, 12, 0, tzinfo=dt.UTC).timestamp())
        codex_entries[f"/home/alice/.codex/sessions/{yr}/{mo:02d}/rollout-{mo:02d}.jsonl"] = {
            "mtime": 1,
            "size": 100,
            "off": 100,
            "fp": mo,
            "s": {
                "r": [
                    [t, "gpt-5-codex", {"input_tokens": inp, "output_tokens": out}, f"/work/proj-{mo:02d}", f"csess-{mo:02d}"],
                    [t + 60, "gpt-5-codex", {"input_tokens": 500, "output_tokens": 100}, f"/work/proj-{mo:02d}", f"csess-{mo:02d}"],
                ],
                "lo": t,
                "hi": t + 60,
            },
            "cold": None,
            "delta": None,
            "hot": True,
        }
        gemini_entries[f"/home/alice/.gemini/tmp/gproj-{mo:02d}/chats/session-{yr}-{mo:02d}-15-s{mo}.jsonl"] = {
            "mtime": 1,
            "size": 100,
            "off": 100,
            "fp": mo,
            "s": {
                "r": [
                    [t, "gemini-2.5-pro", {"input": inp, "output": out}, f"gm-{mo}-1"],
                    [t + 60, "gemini-2.5-pro", {"input": 500, "output": 100}, f"gm-{mo}-2"],
                ],
                "lo": t,
                "hi": t + 60,
            },
            "cold": None,
            "delta": None,
            "hot": True,
        }
        grok_entries[f"/home/alice/.grok/logs/unified-{mo:02d}.jsonl"] = {
            "mtime": 1,
            "size": 100,
            "off": 100,
            "fp": mo,
            "s": {
                "r": [
                    [t, "grok-4", {"input_tokens": inp, "output_tokens": out}, f"gsess-{mo:02d}:req-1"],
                    [t + 60, "grok-4", {"input_tokens": 500, "output_tokens": 100}, f"gsess-{mo:02d}:req-2"],
                ],
                "lo": t,
                "hi": t + 60,
            },
            "cold": None,
            "delta": None,
            "hot": True,
        }

    _save_sharded_entries(
        lpmod._ShardedLogStore(
            cache / "codex_logs.json", lpmod._CODEX_PARSE_VERSION, lpmod._RECORD_STATE_VERSION,
            lpmod._valid_record_state, lpmod._merge_list_state, lpmod._codex_state,
            valid_ps=lpmod._valid_codex_ps,
        ),
        monkeypatch,
        codex_entries,
    )
    _save_sharded_entries(
        lpmod._ShardedLogStore(
            cache / "gemini_logs.json", lpmod._GEMINI_PARSE_VERSION, lpmod._RECORD_STATE_VERSION,
            lpmod._valid_record_state, lpmod._merge_gemini_state, lpmod._gemini_state,
        ),
        monkeypatch,
        gemini_entries,
    )
    _save_sharded_entries(
        lpmod._ShardedLogStore(
            cache / "grok_logs.json", lpmod._GROK_PARSE_VERSION, lpmod._RECORD_STATE_VERSION,
            lpmod._valid_record_state, lpmod._merge_list_state, lpmod._grok_state,
            valid_ps=lpmod._valid_grok_ps,
        ),
        monkeypatch,
        grok_entries,
    )
    return cache


@pytest.mark.parametrize("provider,stem", [
    ("codex", "codex_logs"),
    ("gemini", "gemini_logs"),
    ("grok", "grok_logs"),
])
def test_non_claude_sharded_pruning_and_read_only_for_query_and_collect(monkeypatch, tmp_path, provider, stem):
    cache = _build_non_claude_compacted_stores(tmp_path, monkeypatch)
    before_files = sorted(p.name for p in cache.iterdir())

    opened: list[str] = []
    real_read_file = lpmod._ShardedLogStore._read_file

    def tracked_read_file(self, path: Path):
        opened.append(Path(path).name)
        return real_read_file(self, path)

    monkeypatch.setattr(lpmod._ShardedLogStore, "_read_file", tracked_read_file)

    # 1) Single-month query_cost_history opens ONLY the matching monthly shard.
    res_feb = chmod.query_cost_history(
        provider, "month", dt.date(2026, 2, 15), now=dt.datetime(2026, 4, 15, 12, 0, tzinfo=dt.UTC)
    )
    assert res_feb["ok"] is True
    assert res_feb["totalTokens"] == 2900
    assert {n for n in opened if n.startswith(f"{stem}.m")} == {f"{stem}.m2026-02.json"}
    assert sorted(p.name for p in cache.iterdir()) == before_files

    # 2) Multi-gap collect_cost_history_rows skips sealed Feb shard and loads store once.
    arc_path = tmp_path / "cost_archive.json"
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-02": {
                "sealed": True,
                provider: {
                    "cost": 2.5,
                    "tokens": 9999,
                    "days": {"2026-02-15": {"cost": 2.5, "tokens": 9999}},
                },
            },
        },
    }))
    opened.clear()
    load_calls = 0
    real_load = lpmod._ShardedLogStore.load

    def tracked_load(self):
        nonlocal load_calls
        load_calls += 1
        return real_load(self)

    monkeypatch.setattr(lpmod._ShardedLogStore, "load", tracked_load)

    rows = chmod.collect_cost_history_rows(
        [provider],
        date_from=dt.date(2026, 1, 1),
        date_to=dt.date(2026, 3, 31),
        now=dt.datetime(2026, 4, 15, 12, 0, tzinfo=dt.UTC),
    )
    assert load_calls == 1
    assert {n for n in opened if n.startswith(f"{stem}.m")} == {
        f"{stem}.m2026-01.json",
        f"{stem}.m2026-03.json",
    }
    assert [(r["date"], r["tokens"]) for r in rows] == [
        ("2026-01-15", 1800),
        ("2026-02-15", 9999),
        ("2026-03-15", 4000),
    ]
    assert sorted(p.name for p in cache.iterdir()) == before_files

    # 3) Zero-live-overlap unsealed past month short-circuits without opening any monthly shard.
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2025-11": {
                provider: {
                    "cost": 1.75,
                    "tokens": 7777,
                    "days": {"2025-11-10": {"cost": 1.75, "tokens": 7777}},
                },
            },
        },
    }))
    opened.clear()
    res_nov = chmod.query_cost_history(
        provider, "month", dt.date(2025, 11, 15), now=dt.datetime(2026, 4, 15, 12, 0, tzinfo=dt.UTC)
    )
    assert res_nov["fromArchive"] is True
    assert res_nov["totalTokens"] == 7777
    assert {n for n in opened if n.startswith(f"{stem}.m")} == set()
    assert sorted(p.name for p in cache.iterdir()) == before_files


@pytest.mark.parametrize("provider,stem", [
    ("codex", "codex_logs"),
    ("gemini", "gemini_logs"),
    ("grok", "grok_logs"),
])
def test_non_claude_attributed_records_prune_shards_and_hoist_attribution(monkeypatch, tmp_path, provider, stem):
    _build_non_claude_compacted_stores(tmp_path, monkeypatch)

    opened: list[str] = []
    real_read_file = lpmod._ShardedLogStore._read_file

    def tracked_read_file(self, path: Path):
        opened.append(Path(path).name)
        return real_read_file(self, path)

    monkeypatch.setattr(lpmod._ShardedLogStore, "_read_file", tracked_read_file)

    gemini_attr_calls = 0
    real_gem_attr = lpmod._gemini_path_attribution

    def tracked_gem_attr(path: Path, root: Path):
        nonlocal gemini_attr_calls
        gemini_attr_calls += 1
        return real_gem_attr(path, root)

    monkeypatch.setattr(lpmod, "_gemini_path_attribution", tracked_gem_attr)

    rows = chmod._iter_provider_attributed_records(provider, dt.date(2026, 2, 1), dt.date(2026, 2, 28))
    assert {n for n in opened if n.startswith(f"{stem}.m")} == {f"{stem}.m2026-02.json"}
    assert sum(r[2] for r in rows) == 2900
    if provider == "gemini":
        # Two records in one Feb file -> _gemini_path_attribution called once for the file.
        assert gemini_attr_calls == 1


def test_unattributed_queries_skip_attribution_and_load_grok_models_lazily(monkeypatch, tmp_path):
    cache = _build_non_claude_compacted_stores(tmp_path, monkeypatch)

    monkeypatch.setattr(
        lpmod, "_gemini_path_attribution",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("_gemini_path_attribution must not be called")),
    )
    monkeypatch.setattr(
        lpmod, "_project_display_name",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("_project_display_name must not be called")),
    )
    monkeypatch.setattr(
        lpmod, "_load_grok_session_projects",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("_load_grok_session_projects must not be called")),
    )

    grok_model_loads = 0

    def tracked_grok_models():
        nonlocal grok_model_loads
        grok_model_loads += 1
        return {"gsess-missing": "grok-4"}

    monkeypatch.setattr(lpmod, "_load_grok_session_models", tracked_grok_models)

    now = dt.datetime(2026, 4, 15, 12, 0, tzinfo=dt.UTC)
    assert chmod.query_cost_history("codex", "month", dt.date(2026, 2, 15), now=now)["totalTokens"] == 2900
    assert chmod.query_cost_history("gemini", "month", dt.date(2026, 2, 15), now=now)["totalTokens"] == 2900
    assert chmod.query_cost_history("grok", "month", dt.date(2026, 2, 15), now=now)["totalTokens"] == 2900
    # All Grok records in Feb carried explicit 'm' -> _load_grok_session_models was never called.
    assert grok_model_loads == 0

    # Add a Grok record omitting 'm' in April -> _load_grok_session_models is called once.
    t_apr = int(dt.datetime(2026, 4, 10, 12, 0, tzinfo=dt.UTC).timestamp())
    hot_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._GROK_PARSE_VERSION,
        "state": lpmod._RECORD_STATE_VERSION,
        "files": {
            "/home/alice/.grok/logs/unified-apr.jsonl": {
                "mtime": 1,
                "size": 50,
                "off": 50,
                "fp": 99,
                "s": {
                    "r": [[t_apr, "", {"input_tokens": 1000, "output_tokens": 200}, "gsess-missing:req-1"]],
                    "lo": t_apr,
                    "hi": t_apr,
                },
            }
        },
    }
    (cache / "grok_logs.hot.json").write_text(json.dumps(hot_payload), encoding="utf-8")

    res_apr = chmod.query_cost_history("grok", "month", dt.date(2026, 4, 15), now=now)
    assert res_apr["totalTokens"] == 1200
    assert res_apr["models"][0]["model"] == "Grok 4"
    assert grok_model_loads == 1


def test_non_claude_lane_aggregation_parity_dated_long_context_and_explicit_total(monkeypatch, tmp_path):
    """Lane-aggregated totals for Codex, Gemini, and Grok match per-record usage_split within 1e-9."""
    from accounting import pricing as pricingmod

    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    monkeypatch.setattr(lpmod, "GROK_ARCHIVE_PATH", tmp_path / "grok_archive.json")

    # Two dates to exercise dated pricing (intro vs list rate) and same-hour normal + long-context + explicit_total.
    t_d1 = int(dt.datetime(2026, 3, 15, 14, 10, tzinfo=dt.UTC).timestamp())
    t_d2 = int(dt.datetime(2026, 5, 15, 14, 10, tzinfo=dt.UTC).timestamp())

    codex_usages = [
        (t_d1, "gpt-5.4", {"input_tokens": 1200, "cached_input_tokens": 300, "output_tokens": 400}),
        (t_d1 + 10, "gpt-5.4", {"input_tokens": 300_000, "cached_input_tokens": 20_000, "output_tokens": 1500}),
        (t_d1 + 20, "gpt-5.4", {"total_tokens": 5000}),  # explicit_total > typed_total (positive unsplit)
        (t_d1 + 30, "gpt-5.4", {"input_tokens": 500, "output_tokens": 200, "total_tokens": 100}),  # negative unsplit fallback
        (t_d2, "gpt-5.4", {"input_tokens": 1800, "cached_input_tokens": 400, "output_tokens": 600}),
    ]
    gemini_usages = [
        (t_d1, "gemini-2.5-pro", {"input": 1500, "cached": 300, "output": 400, "thoughts": 200, "tool": 100}),
        (t_d1 + 10, "gemini-2.5-pro", {"input": 220_000, "cached": 10_000, "output": 1000, "thoughts": 300, "tool": 500}),
        (t_d1 + 20, "gemini-2.5-pro", {"input": 1000, "output": 200, "total": 1500}),
        (t_d1 + 30, "gemini-2.5-pro", {"input": 1000, "output": 200, "total": 500}),
        (t_d2, "gemini-2.5-pro", {"input": 2500, "cached": 500, "output": 700, "thoughts": 100, "tool": 50}),
    ]
    grok_usages = [
        (t_d1, "grok-4", {"input_tokens": 1000, "cached_input_tokens": 200, "output_tokens": 300}),
        (t_d1 + 10, "grok-4", {"input_tokens": 210_000, "cached_input_tokens": 10_000, "output_tokens": 1200}),
        (t_d1 + 20, "grok-4", {"total_tokens": 4000}),
        (t_d1 + 30, "grok-4", {"input_tokens": 800, "output_tokens": 300, "total_tokens": 200}),
        (t_d2, "grok-4", {"input_tokens": 2000, "cached_input_tokens": 500, "output_tokens": 600}),
    ]

    _save_sharded_entries(
        lpmod._ShardedLogStore(
            cache / "codex_logs.json", lpmod._CODEX_PARSE_VERSION, lpmod._RECORD_STATE_VERSION,
            lpmod._valid_record_state, lpmod._merge_list_state, lpmod._codex_state,
            valid_ps=lpmod._valid_codex_ps,
        ),
        monkeypatch,
        {
            "/codex/s.jsonl": {
                "mtime": 1, "size": 100, "off": 100, "fp": 1,
                "s": {"r": [[t, m, u, "/work/p", "s1"] for t, m, u in codex_usages], "lo": t_d1, "hi": t_d2},
                "cold": None, "delta": None, "hot": True,
            }
        },
    )
    _save_sharded_entries(
        lpmod._ShardedLogStore(
            cache / "gemini_logs.json", lpmod._GEMINI_PARSE_VERSION, lpmod._RECORD_STATE_VERSION,
            lpmod._valid_record_state, lpmod._merge_gemini_state, lpmod._gemini_state,
        ),
        monkeypatch,
        {
            "/gemini/tmp/p/chats/session-1.jsonl": {
                "mtime": 1, "size": 100, "off": 100, "fp": 1,
                "s": {"r": [[t, m, u, f"g-{i}"] for i, (t, m, u) in enumerate(gemini_usages)], "lo": t_d1, "hi": t_d2},
                "cold": None, "delta": None, "hot": True,
            }
        },
    )
    _save_sharded_entries(
        lpmod._ShardedLogStore(
            cache / "grok_logs.json", lpmod._GROK_PARSE_VERSION, lpmod._RECORD_STATE_VERSION,
            lpmod._valid_record_state, lpmod._merge_list_state, lpmod._grok_state,
            valid_ps=lpmod._valid_grok_ps,
        ),
        monkeypatch,
        {
            "/grok/unified.jsonl": {
                "mtime": 1, "size": 100, "off": 100, "fp": 1,
                "s": {"r": [[t, m, u, f"s1:r-{i}"] for i, (t, m, u) in enumerate(grok_usages)], "lo": t_d1, "hi": t_d2},
                "cold": None, "delta": None, "hot": True,
            }
        },
    )

    for prov, raw_records in (
        ("codex", codex_usages),
        ("gemini", gemini_usages),
        ("grok", grok_usages),
    ):
        exp_tokens = 0
        exp_cost = 0.0
        for t, m, u in raw_records:
            day_key = dt.datetime.fromtimestamp(t).date().isoformat()
            pricing_model = lpmod._grok_cli_pricing_model(m) if prov == "grok" else m
            split = pricingmod.usage_split(u, pricing_model, day_key)
            exp_tokens += split.tokens
            exp_cost += split.cost

        cached_rows = chmod._iter_provider_cached_records(prov, dt.date(2026, 3, 1), dt.date(2026, 5, 31))
        attr_rows = chmod._iter_provider_attributed_records(prov, dt.date(2026, 3, 1), dt.date(2026, 5, 31))

        assert sum(r[2] for r in cached_rows) == exp_tokens
        assert abs(sum(r[3] for r in cached_rows) - exp_cost) < 1e-9
        assert sum(r[2] for r in attr_rows) == exp_tokens
        assert abs(sum(r[3] for r in attr_rows) - exp_cost) < 1e-9


def test_sharded_log_store_from_legacy_reads_both_records_and_r_keys(tmp_path):
    cache_path = tmp_path / "codex_logs.json"
    ts = dt.datetime(2026, 2, 10, 12, 0, tzinfo=dt.UTC).isoformat()
    payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._CODEX_PARSE_VERSION,
        "files": {
            "/a.jsonl": {
                "mtime": 1,
                "size": 10,
                "records": [{"t": ts, "m": "gpt-5", "u": {"input_tokens": 100, "output_tokens": 50}}],
            },
            "/b.jsonl": {
                "mtime": 2,
                "size": 20,
                "r": [{"t": ts, "m": "gpt-5", "u": {"input_tokens": 200, "output_tokens": 50}}],
            },
        },
    }
    cache_path.write_text(json.dumps(payload), encoding="utf-8")
    before = sorted(p.name for p in tmp_path.iterdir())

    store = lpmod._ShardedLogStore(
        cache_path, lpmod._CODEX_PARSE_VERSION, lpmod._RECORD_STATE_VERSION,
        lpmod._valid_record_state, lpmod._merge_list_state, lpmod._codex_state,
        valid_ps=lpmod._valid_codex_ps,
    )
    store.load()
    entry_a = store.from_legacy("/a.jsonl")
    entry_b = store.from_legacy("/b.jsonl")
    assert entry_a is not None and len(entry_a["s"]["r"]) == 1
    assert entry_b is not None and len(entry_b["s"]["r"]) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_format_cost_csv_neutralizes_spreadsheet_formula_prefixes():
    project_rows = [
        {"provider": "=codex", "project": "=1+1", "path": "@SUM(1,2)", "tokens": 1200, "cost_usd": 0.125},
        {"provider": "codex", "project": "+2+2", "path": "-3+4", "tokens": 500, "cost_usd": 0.05},
        {"provider": "codex", "project": "\tcmd", "path": "\r/tmp/cr", "tokens": 100, "cost_usd": 0.01},
        {"provider": "codex", "project": " =1+1", "path": "\n@SUM(1,2)", "tokens": 250, "cost_usd": 0.025},
        {"provider": "claude", "project": "alpha-repo", "path": "/work/a+b@v1", "tokens": 3000, "cost_usd": 1.5},
        {"provider": "", "project": "", "path": "", "tokens": 0, "cost_usd": 0.0},
    ]
    parsed_project = list(csv.reader(io.StringIO(chmod.format_cost_csv(project_rows, group_by="project"))))
    assert parsed_project == [
        ["provider", "project", "path", "tokens", "cost_usd"],
        ["'=codex", "'=1+1", "'@SUM(1,2)", "1200", "0.125000"],
        ["codex", "'+2+2", "'-3+4", "500", "0.050000"],
        ["codex", "'\tcmd", "'\r/tmp/cr", "100", "0.010000"],
        ["codex", "' =1+1", "'\n@SUM(1,2)", "250", "0.025000"],
        ["claude", "alpha-repo", "/work/a+b@v1", "3000", "1.500000"],
        ["", "", "", "0", "0.000000"],
    ]

    session_rows = [
        {"provider": "codex", "project": "=proj", "session": "+2+2", "tokens": 900, "cost_usd": 0.09},
        {"provider": "codex", "project": " -proj", "session": "\t@sess", "tokens": 400, "cost_usd": 0.04},
        {"provider": "claude", "project": "normal-repo", "session": "sess-123", "tokens": 700, "cost_usd": 0.07},
    ]
    parsed_session = list(csv.reader(io.StringIO(chmod.format_cost_csv(session_rows, group_by="session"))))
    assert parsed_session == [
        ["provider", "project", "session", "tokens", "cost_usd"],
        ["codex", "'=proj", "'+2+2", "900", "0.090000"],
        ["codex", "' -proj", "'\t@sess", "400", "0.040000"],
        ["claude", "normal-repo", "sess-123", "700", "0.070000"],
    ]

    provider_rows = [
        {"date": "=2026-01-15", "provider": " @codex", "tokens": 1000, "cost_usd": 0.25},
        {"date": "2026-01-16", "provider": "claude", "tokens": 2000, "cost_usd": 0.5},
    ]
    parsed_provider = list(csv.reader(io.StringIO(chmod.format_cost_csv(provider_rows, group_by="provider"))))
    assert parsed_provider == [
        ["date", "provider", "tokens", "cost_usd"],
        ["'=2026-01-15", "' @codex", "1000", "0.250000"],
        ["2026-01-16", "claude", "2000", "0.500000"],
    ]



