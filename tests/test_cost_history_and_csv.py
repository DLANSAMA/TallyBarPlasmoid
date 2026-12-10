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
    anchor = dt.datetime(2026, 9, 17, 15, 0, tzinfo=dt.timezone.utc)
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

    ts1 = dt.datetime(2026, 2, 10, 9, 30, tzinfo=dt.timezone.utc).astimezone().isoformat()
    ts2 = dt.datetime(2026, 2, 10, 14, 15, tzinfo=dt.timezone.utc).astimezone().isoformat()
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

    t1 = int(dt.datetime(2026, 2, 10, 10, 15, tzinfo=dt.timezone.utc).astimezone().timestamp())
    t2 = int(dt.datetime(2026, 2, 10, 11, 20, tzinfo=dt.timezone.utc).astimezone().timestamp())
    t3 = int(dt.datetime(2026, 2, 10, 12, 5, tzinfo=dt.timezone.utc).astimezone().timestamp())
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

    ts_prev = dt.datetime(2026, 2, 9, 22, 0, tzinfo=dt.timezone.utc).astimezone()
    ts_in = dt.datetime(2026, 2, 10, 10, 0, tzinfo=dt.timezone.utc).astimezone()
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

    ts_early = dt.datetime(2026, 2, 8, 12, 0, tzinfo=dt.timezone.utc).astimezone()
    ts_live = dt.datetime(2026, 2, 10, 12, 0, tzinfo=dt.timezone.utc).astimezone()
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
        now=dt.datetime(2026, 4, 1, 12, 0, tzinfo=dt.timezone.utc),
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
        "  ], '2026-03-05')"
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


def test_qml_history_datasource_controls_and_mode_persistence():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    cost_qml = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # main.qml: dedicated historyExecutable DataSource with watchdog & stale-response guard.
    assert "id: historyExecutable" in main_qml
    assert "id: historyWatchdog" in main_qml
    assert "--cost-history" in main_qml
    assert "sourceName !== root.costHistoryActiveSource" in main_qml

    # FullRepresentation.qml: toggleCostPopout preserves costGraphMode (does not reset to week).
    toggle_fn = re.search(r"function\s+toggleCostPopout\s*\([^)]*\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert toggle_fn is not None
    assert 'costGraphMode = "week"' not in toggle_fn.group(1)

    # FullRepresentation.qml: costPeriodControlHeight mirrored in drawerHeightFor().
    assert re.search(r"readonly\s+property\s+int\s+costPeriodControlHeight\s*:\s*\d+", full_qml)
    drawer_fn = re.search(r"function\s+drawerHeightFor\s*\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert drawer_fn is not None
    assert "root.costPeriodControlHeight + 10" in drawer_fn.group(1)

    # CostPopout.qml: periodControlRow + ActivateArea controls with Accessible.role and Accessible.name.
    assert "id: periodControlRow" in cost_qml
    assert "Layout.preferredHeight: root.costPeriodControlHeight" in cost_qml
    for btn_id in ("prevPeriodButton", "currentPeriodButton", "nextPeriodButton", "copyCsvButton"):
        assert f"id: {btn_id}" in cost_qml
    assert 'i18n("Previous period")' in cost_qml
    assert 'i18n("Current period")' in cost_qml
    assert 'i18n("Next period")' in cost_qml
    assert 'i18n("Copy CSV")' in cost_qml
    assert "tokenCard.copyBucketText(root.costCsvForCurrentPeriod())" in cost_qml
