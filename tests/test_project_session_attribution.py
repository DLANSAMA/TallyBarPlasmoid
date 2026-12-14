"""Tests for project and session attribution across local log parsers, CLI export, and CostPopout UI."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sys
import urllib.parse
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).parent.parent
APPLET = REPO / "io.github.dlansama.tallybar" / "contents"
CODE_DIR = APPLET / "code"
UI = APPLET / "ui"
sys.path.insert(0, str(CODE_DIR))

import accounting  # noqa: E402
from accounting import log_parsers as lp  # noqa: E402
import backend  # noqa: E402
from providers import cost as costmod  # noqa: E402

_NOW = dt.datetime(2026, 6, 15, 14, 0, tzinfo=dt.UTC).astimezone()
_PRICES = {
    "input": 3.0,
    "output": 15.0,
    "cache_read": 0.3,
    "cache_write": 3.75,
    "cache_write_1h": 6.0,
}


def _iso(days_ago: int = 0, hour: int = 10) -> str:
    d = _NOW.date() - dt.timedelta(days=days_ago)
    return dt.datetime(d.year, d.month, d.day, hour, 0, tzinfo=_NOW.tzinfo).astimezone(dt.UTC).isoformat().replace("+00:00", "Z")


def test_claude_project_and_session_attribution(tmp_path):
    root = tmp_path / "projects"
    # Project A (encoded path): today + subagent in same session
    p_a_main = root / "-home-alice-code-alpha" / "sess-a1.jsonl"
    p_a_sub = root / "-home-alice-code-alpha" / "sess-a1" / "subagents" / "agent1.jsonl"
    # Project B (encoded path): 3 days ago (in 7d & 30d, not today)
    p_b = root / "-home-alice-code-beta" / "sess-b1.jsonl"
    # Project C: 15 days ago (in 30d only)
    p_c = root / "-home-alice-code-gamma" / "sess-c1.jsonl"

    def _msg(ts, msg_id, inp, out):
        return json.dumps({
            "type": "assistant",
            "timestamp": ts,
            "uuid": f"u-{msg_id}",
            "message": {
                "id": msg_id,
                "model": "claude-sonnet-4-5",
                "stop_reason": "end_turn",
                "usage": {"input_tokens": inp, "output_tokens": out},
            },
        })

    for path, lines in (
        (p_a_main, [_msg(_iso(0), "m1", 10_000, 2_000)]),
        (p_a_sub, [_msg(_iso(0), "m2", 5_000, 1_000)]),
        (p_b, [_msg(_iso(3), "m3", 30_000, 5_000)]),
        (p_c, [_msg(_iso(15), "m4", 20_000, 4_000)]),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        summary = accounting.local_claude_token_summary(projects_dir=root, now=_NOW, cache_dir=None)

    assert lp._CLAUDE_STATE_VERSION == 1
    assert summary is not None

    # Sorted by cost descending: beta (35k) > gamma (24k) > alpha (18k)
    assert [r["project"] for r in summary["projectBreakdown"]] == ["beta", "gamma", "alpha"]
    assert summary["projectBreakdown"][0]["path"] == "/home/alice/code/beta"
    assert sum(r["tokens"] for r in summary["projectBreakdown"]) == summary["tokens30d"]
    assert sum(r["tokens"] for r in summary["projectBreakdown7d"]) == summary["tokens7d"]
    assert sum(r["tokens"] for r in summary["projectBreakdown1d"]) == summary["tokensToday"]

    # Subagent transcript folded under the same session ID "sess-a1"
    assert [r["session"] for r in summary["sessionBreakdown1d"]] == ["sess-a1"]
    assert summary["sessionBreakdown1d"][0]["project"] == "alpha"
    assert summary["sessionBreakdown1d"][0]["tokens"] == 18_000
    assert sum(r["tokens"] for r in summary["sessionBreakdown"]) == summary["tokens30d"]
    assert sum(r["tokens"] for r in summary["sessionBreakdown7d"]) == summary["tokens7d"]


def test_codex_project_and_session_attribution(tmp_path):
    s1 = tmp_path / "2026" / "06" / "15" / "rollout-1.jsonl"
    s2 = tmp_path / "2026" / "06" / "12" / "rollout-2.jsonl"
    s3 = tmp_path / "2026" / "06" / "01" / "rollout-no-meta.jsonl"

    def _tc(ts, inp, out):
        usage = {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}
        return json.dumps({
            "timestamp": ts,
            "payload": {"info": {"last_token_usage": usage, "total_token_usage": usage}},
        })

    s1.parent.mkdir(parents=True, exist_ok=True)
    s1.write_text("\n".join([
        json.dumps({"timestamp": _iso(0), "type": "session_meta", "payload": {"id": "codex-s1", "cwd": "/work/repo-one"}}),
        json.dumps({"timestamp": _iso(0), "payload": {"model": "gpt-5-codex"}}),
        _tc(_iso(0), 10_000, 2_000),
    ]) + "\n", encoding="utf-8")

    s2.parent.mkdir(parents=True, exist_ok=True)
    s2.write_text("\n".join([
        json.dumps({"timestamp": _iso(3), "type": "session_meta", "payload": {"id": "codex-s2", "cwd": "/work/repo-two"}}),
        json.dumps({"timestamp": _iso(3), "payload": {"model": "gpt-5-codex"}}),
        _tc(_iso(3), 40_000, 8_000),
    ]) + "\n", encoding="utf-8")

    # Session without session_meta falls back to filename stem for session ID and has no project.
    s3.parent.mkdir(parents=True, exist_ok=True)
    s3.write_text("\n".join([
        json.dumps({"timestamp": _iso(14), "payload": {"model": "gpt-5-codex"}}),
        _tc(_iso(14), 5_000, 1_000),
    ]) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        summary = accounting.local_codex_token_summary(sessions_dir=tmp_path, now=_NOW, cache_dir=None)

    assert summary is not None
    assert [r["project"] for r in summary["projectBreakdown"]] == ["repo-two", "repo-one"]
    assert summary["projectBreakdown"][0]["path"] == "/work/repo-two"
    assert [r["project"] for r in summary["projectBreakdown1d"]] == ["repo-one"]
    assert sum(r["tokens"] for r in summary["projectBreakdown7d"]) == summary["tokens7d"]
    assert sum(r["tokens"] for r in summary["projectBreakdown1d"]) == summary["tokensToday"]

    assert [r["session"] for r in summary["sessionBreakdown"]] == ["codex-s2", "codex-s1", "rollout-no-meta"]
    assert sum(r["tokens"] for r in summary["sessionBreakdown"]) == summary["tokens30d"]
    assert sum(r["tokens"] for r in summary["sessionBreakdown7d"]) == summary["tokens7d"]
    assert sum(r["tokens"] for r in summary["sessionBreakdown1d"]) == summary["tokensToday"]


def test_grok_project_and_session_attribution(tmp_path):
    logs = tmp_path / "logs"
    sessions = tmp_path / "sessions"
    logs.mkdir()

    # Session g1 has both model and URL-encoded project directory.
    enc_a = urllib.parse.quote("/home/alice/repos/grok-app", safe="")
    (sessions / enc_a / "g1").mkdir(parents=True)
    (sessions / enc_a / "g1" / "summary.json").write_text(json.dumps({
        "info": {"id": "g1"},
        "current_model_id": "grok-build",
    }), encoding="utf-8")

    # Session g2 omits current_model_id; project directory must still be mapped.
    enc_b = urllib.parse.quote("/home/alice/repos/grok-lib", safe="")
    (sessions / enc_b / "g2").mkdir(parents=True)
    (sessions / enc_b / "g2" / "summary.json").write_text(json.dumps({
        "info": {"id": "g2"},
    }), encoding="utf-8")

    lines = [
        json.dumps({"ts": _iso(0), "msg": "shell.turn.inference_done", "sid": "g1",
                    "ctx": {"loop_index": 0, "prompt_tokens": 10_000, "completion_tokens": 2_000, "cached_prompt_tokens": 0}}),
        json.dumps({"ts": _iso(2), "msg": "shell.turn.inference_done", "sid": "g2",
                    "ctx": {"loop_index": 0, "prompt_tokens": 30_000, "completion_tokens": 6_000, "cached_prompt_tokens": 0}}),
    ]
    (logs / "unified.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        summary = accounting.local_grok_token_summary(logs_dir=logs, sessions_dir=sessions, now=_NOW, cache_dir=None)

    assert summary is not None
    assert [r["project"] for r in summary["projectBreakdown"]] == ["grok-lib", "grok-app"]
    assert summary["projectBreakdown"][0]["path"] == "/home/alice/repos/grok-lib"
    assert [r["session"] for r in summary["sessionBreakdown"]] == ["g2", "g1"]
    assert sum(r["tokens"] for r in summary["projectBreakdown"]) == summary["tokens30d"]
    assert sum(r["tokens"] for r in summary["sessionBreakdown"]) == summary["tokens30d"]
    assert sum(r["tokens"] for r in summary["projectBreakdown1d"]) == summary["tokensToday"]


def test_gemini_project_and_session_attribution(tmp_path):
    long_hash = "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789"
    p1 = tmp_path / "tmp" / long_hash / "chats" / "session-2026-06-15-aaa111.json"
    p2 = tmp_path / "tmp" / "my-workspace" / "chats" / "session-2026-06-12-bbb222.json"

    p1.parent.mkdir(parents=True, exist_ok=True)
    p1.write_text(json.dumps({
        "messages": [
            {"id": "gm1", "type": "gemini", "timestamp": _iso(0), "model": "gemini-2.5-pro",
             "tokens": {"input": 10_000, "output": 2_000, "cached": 0, "thoughts": 0, "tool": 0, "total": 12_000}},
        ]
    }), encoding="utf-8")

    p2.parent.mkdir(parents=True, exist_ok=True)
    p2.write_text(json.dumps({
        "messages": [
            {"id": "gm2", "type": "gemini", "timestamp": _iso(3), "model": "gemini-2.5-pro",
             "tokens": {"input": 25_000, "output": 5_000, "cached": 0, "thoughts": 0, "tool": 0, "total": 30_000}},
        ]
    }), encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        summary = accounting.local_gemini_token_summary(gemini_dir=tmp_path, now=_NOW, cache_dir=None)

    assert summary is not None
    assert [r["project"] for r in summary["projectBreakdown"]] == ["my-workspace", long_hash[:12]]
    assert summary["projectBreakdown"][1]["path"] == long_hash
    assert [r["session"] for r in summary["sessionBreakdown"]] == ["2026-06-12-bbb222", "2026-06-15-aaa111"]
    assert sum(r["tokens"] for r in summary["projectBreakdown"]) == summary["tokens30d"]
    assert sum(r["tokens"] for r in summary["sessionBreakdown"]) == summary["tokens30d"]
    assert sum(r["tokens"] for r in summary["projectBreakdown1d"]) == summary["tokensToday"]


def test_cli_cost_group_by_project_and_session_json_and_csv(monkeypatch, tmp_path, capsys):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lp, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "last_snapshot.json")

    # Populate Codex parse cache with two projects / sessions.
    ts_a = _iso(0)
    ts_b = _iso(2)
    codex_cache = {
        "schema": lp._CACHE_SCHEMA_VERSION,
        "version": lp._CODEX_PARSE_VERSION,
        "files": {
            "/fake/rollout-a.jsonl": {
                "mtime": 1,
                "size": 100,
                "records": [
                    {"t": ts_a, "m": "gpt-5-codex", "u": {"input_tokens": 10_000, "output_tokens": 2_000},
                     "p": "/work/alpha-repo", "s": "codex-sess-a"},
                ],
            },
            "/fake/rollout-b.jsonl": {
                "mtime": 1,
                "size": 100,
                "records": [
                    {"t": ts_b, "m": "gpt-5-codex", "u": {"input_tokens": 30_000, "output_tokens": 6_000},
                     "p": "/work/beta-repo", "s": "codex-sess-b"},
                ],
            },
        },
    }
    (cache_dir / "codex_logs.json").write_text(json.dumps(codex_cache), encoding="utf-8")

    # 1. CSV --group-by project
    monkeypatch.setattr(
        backend,
        "build_snapshot",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("build_snapshot must not run for CSV")),
    )
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost", "--format", "csv", "--group-by", "project"])
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        rc = backend.main()
    assert rc == 0
    raw_csv = capsys.readouterr().out
    assert "\r\n" in raw_csv
    parsed_rows = list(csv.reader(io.StringIO(raw_csv)))
    assert parsed_rows[0] == ["provider", "project", "path", "tokens", "cost_usd"]
    assert [r[1] for r in parsed_rows[1:]] == ["beta-repo", "alpha-repo"]
    assert parsed_rows[1][2] == "/work/beta-repo"
    assert parsed_rows[1][3] == "36000"

    # 2. CSV --group-by session --project alpha
    monkeypatch.setattr(
        sys, "argv",
        ["backend.py", "--cost", "--format", "csv", "--group-by", "session", "--project", "alpha"],
    )
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        rc = backend.main()
    assert rc == 0
    sess_csv = list(csv.reader(io.StringIO(capsys.readouterr().out)))
    assert sess_csv[0] == ["provider", "project", "session", "tokens", "cost_usd"]
    assert len(sess_csv) == 2
    assert sess_csv[1][:4] == ["codex", "alpha-repo", "codex-sess-a", "12000"]

    # 3. JSON --group-by project --project beta
    async def _fake_snapshot(_args):
        return {
            "timestamp": _NOW.isoformat(),
            "providers": {
                "codex": {
                    "costSummary": {
                        "costToday": 0.06,
                        "cost7d": 0.24,
                        "cost30d": 0.24,
                        "tokensToday": 12_000,
                        "tokens7d": 48_000,
                        "tokens30d": 48_000,
                        "burnRatePerDay": 0.03,
                        "projectedMonthlyCost": 0.9,
                        "projectBreakdown": [
                            {"project": "beta-repo", "path": "/work/beta-repo", "cost": 0.18, "tokens": 36_000},
                            {"project": "alpha-repo", "path": "/work/alpha-repo", "cost": 0.06, "tokens": 12_000},
                        ],
                        "sessionBreakdown": [
                            {"session": "codex-sess-b", "project": "beta-repo", "path": "/work/beta-repo", "cost": 0.18, "tokens": 36_000},
                            {"session": "codex-sess-a", "project": "alpha-repo", "path": "/work/alpha-repo", "cost": 0.06, "tokens": 12_000},
                        ],
                    }
                }
            },
        }

    monkeypatch.setattr(backend, "build_snapshot", _fake_snapshot)
    monkeypatch.setattr(
        sys, "argv",
        ["backend.py", "--cost", "--group-by", "project", "--project", "beta"],
    )
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        rc = backend.main()
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["groupBy"] == "project"
    assert payload["projectFilter"] == "beta"
    assert len(payload["rows"]) == 1
    assert payload["rows"][0]["project"] == "beta-repo"
    assert payload["rows"][0]["tokens"] == 36_000
    assert payload["totals"]["tokens"] == 36_000
    assert [r["project"] for r in payload["providers"]["codex"]["projectBreakdown"]] == ["beta-repo"]


def test_project_filtered_monthly_rollup_skips_archive_and_live_summaries(monkeypatch, tmp_path, capsys):
    from providers import cost_history as chmod

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(lp, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "last_snapshot.json")

    codex_cache = {
        "schema": lp._CACHE_SCHEMA_VERSION,
        "version": lp._CODEX_PARSE_VERSION,
        "files": {
            "/fake/rollout-alpha-may.jsonl": {
                "mtime": 1,
                "size": 100,
                "records": [
                    {"t": "2026-05-03T12:00:00Z", "m": "gpt-5-codex", "u": {"input_tokens": 10_000, "output_tokens": 2_000},
                     "p": "/work/alpha-repo", "s": "codex-a1"},
                    {"t": "2026-05-18T12:00:00Z", "m": "gpt-5-codex", "u": {"input_tokens": 5_000, "output_tokens": 1_000},
                     "p": "/work/alpha-repo", "s": "codex-a2"},
                ],
            },
            "/fake/rollout-alpha-jun.jsonl": {
                "mtime": 1,
                "size": 100,
                "records": [
                    {"t": "2026-06-10T12:00:00Z", "m": "gpt-5-codex", "u": {"input_tokens": 20_000, "output_tokens": 4_000},
                     "p": "/work/alpha-repo", "s": "codex-a3"},
                ],
            },
            "/fake/rollout-beta-may.jsonl": {
                "mtime": 1,
                "size": 100,
                "records": [
                    {"t": "2026-05-05T12:00:00Z", "m": "gpt-5-codex", "u": {"input_tokens": 50_000, "output_tokens": 10_000},
                     "p": "/work/beta-repo", "s": "codex-b1"},
                ],
            },
        },
    }
    (cache_dir / "codex_logs.json").write_text(json.dumps(codex_cache), encoding="utf-8")

    # Archive and live summaries have larger totals and extra months without project attribution.
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-04": {"sealed": True, "codex": {"tokens": 99_000, "cost": 9.9, "days": {"2026-04-10": {"tokens": 99_000, "cost": 9.9}}}},
            "2026-05": {"sealed": True, "codex": {"tokens": 88_000, "cost": 8.8, "days": {"2026-05-03": {"tokens": 88_000, "cost": 8.8}}}},
        },
    }), encoding="utf-8")
    live_summaries = {
        "codex": {
            "monthlyTokenUsage": [
                {"date": "2026-06-10", "inMonth": True, "tokens": 77_000, "cost": 7.7},
                {"date": "2026-06-12", "inMonth": True, "tokens": 66_000, "cost": 6.6},
            ],
        },
    }

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        all_rows = chmod.collect_cost_history_rows(
            ["codex"],
            granularity="month",
            project="alpha",
            live_summaries=live_summaries,
            live_summaries_authoritative=True,
        )
        bounded_rows = chmod.collect_cost_history_rows(
            ["codex"],
            date_from=dt.date(2026, 6, 1),
            date_to=dt.date(2026, 6, 30),
            granularity="month",
            project="alpha",
            live_summaries=live_summaries,
            live_summaries_authoritative=True,
        )

    assert [(r["date"], r["provider"], r["tokens"]) for r in all_rows] == [
        ("2026-05", "codex", 18_000),
        ("2026-06", "codex", 24_000),
    ]
    assert [(r["date"], r["provider"], r["tokens"]) for r in bounded_rows] == [
        ("2026-06", "codex", 24_000),
    ]

    # Exercise via CLI --project with --granularity month in CSV mode.
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--granularity", "month", "--project", "alpha"],
    )
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        rc = backend.main()
    assert rc == 0
    parsed = list(csv.reader(io.StringIO(capsys.readouterr().out)))
    assert parsed[0] == ["date", "provider", "tokens", "cost_usd"]
    assert [(r[0], r[1], r[2]) for r in parsed[1:]] == [
        ("2026-05", "codex", "18000"),
        ("2026-06", "codex", "24000"),
    ]


def test_cost_popout_has_tabbed_breakdown_switcher_and_preserves_height():
    popout = (UI / "CostPopout.qml").read_text(encoding="utf-8")
    full = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    assert 'property string costBreakdownTab: "models"' in full
    assert "function costProjectBreakdown(" in full
    assert "function costSessionBreakdown(" in full
    assert "function effectiveCostBreakdownTab()" in full

    # Inline segmented switcher uses AccessibleTabButton, hides empty tabs, and mirrors costModelHeaderHeight.
    assert "id: breakdownHeaderRow" in popout
    assert "Layout.preferredHeight: Math.max(root.costModelHeaderHeight, implicitHeight)" in popout
    assert "visible: tokenCard.hasProjectTab" in popout
    assert "visible: tokenCard.hasSessionTab" in popout
    assert 'onActivated: root.costBreakdownTab = "models"' in popout
    assert 'onActivated: root.costBreakdownTab = "projects"' in popout
    assert 'onActivated: root.costBreakdownTab = "sessions"' in popout


def test_cli_cost_csv_neutralizes_formula_prefixes_in_project_and_session(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(lp, "_PARSE_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")
    snap_path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)
    monkeypatch.setattr(
        backend,
        "build_snapshot",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("build_snapshot must not run for CSV")),
    )

    snapshot = {
        "timestamp": _NOW.isoformat(),
        "providers": {
            "codex": {
                "costSummary": {
                    "projectBreakdown": [
                        {"project": "=1+1", "path": "@SUM(1,2)", "tokens": 5000, "cost": 0.5},
                        {"project": "+2+2", "path": "-3+4", "tokens": 4000, "cost": 0.4},
                        {"project": "\ttab-proj", "path": "\rcr-path", "tokens": 3000, "cost": 0.3},
                        {"project": " =spaced", "path": " +spaced-path", "tokens": 2000, "cost": 0.2},
                        {"project": "normal-repo", "path": "/work/normal-repo", "tokens": 1000, "cost": 0.1},
                    ],
                    "sessionBreakdown": [
                        {"project": "=1+1", "path": "@SUM(1,2)", "session": "+2+2", "tokens": 5000, "cost": 0.5},
                        {"project": "-neg", "path": "/work/neg", "session": "@CMD()", "tokens": 4000, "cost": 0.4},
                        {"project": "\ttab-proj", "path": "/work/tab", "session": "\rcr-sess", "tokens": 3000, "cost": 0.3},
                        {"project": " =spaced", "path": "/work/spaced", "session": " -spaced-sess", "tokens": 2000, "cost": 0.2},
                        {"project": "normal-repo", "path": "/work/normal-repo", "session": "sess-normal-1", "tokens": 1000, "cost": 0.1},
                    ],
                }
            }
        },
    }
    snap_path.write_text(json.dumps(snapshot), encoding="utf-8")

    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--group-by", "project", "--provider", "codex"],
    )
    assert backend.main() == 0
    project_csv = list(csv.reader(io.StringIO(capsys.readouterr().out)))
    assert project_csv == [
        ["provider", "project", "path", "tokens", "cost_usd"],
        ["codex", "'=1+1", "'@SUM(1,2)", "5000", "0.500000"],
        ["codex", "'+2+2", "'-3+4", "4000", "0.400000"],
        ["codex", "'\ttab-proj", "'\rcr-path", "3000", "0.300000"],
        ["codex", "' =spaced", "' +spaced-path", "2000", "0.200000"],
        ["codex", "normal-repo", "/work/normal-repo", "1000", "0.100000"],
    ]

    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--group-by", "session", "--provider", "codex"],
    )
    assert backend.main() == 0
    session_csv = list(csv.reader(io.StringIO(capsys.readouterr().out)))
    assert session_csv == [
        ["provider", "project", "session", "tokens", "cost_usd"],
        ["codex", "'=1+1", "'+2+2", "5000", "0.500000"],
        ["codex", "'-neg", "'@CMD()", "4000", "0.400000"],
        ["codex", "'\ttab-proj", "'\rcr-sess", "3000", "0.300000"],
        ["codex", "' =spaced", "' -spaced-sess", "2000", "0.200000"],
        ["codex", "normal-repo", "sess-normal-1", "1000", "0.100000"],
    ]

