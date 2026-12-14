"""Tests for cli_format.py, backend.py CLI modes/--watch, tools/tallybar, and Makefile CLI targets."""

import datetime as dt
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
CODE_DIR = REPO_ROOT / "io.github.dlansama.tallybar" / "contents" / "code"
TOOLS_TALLYBAR = REPO_ROOT / "tools" / "tallybar"
MOCK_SNAPSHOT_PATH = REPO_ROOT / "tools" / "preview" / "mock-telemetry.json"

sys.path.insert(0, str(CODE_DIR))

import backend  # noqa: E402
import cli_format  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _load_mock_snapshot() -> dict:
    return json.loads(MOCK_SNAPSHOT_PATH.read_text(encoding="utf-8"))


def _isolated_env(home: Path, **extra: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_RUNTIME_DIR": str(home / "run"),
    }
    env.update(extra)
    return env


# ---------------------------------------------------------------------------
# cli_format unit tests
# ---------------------------------------------------------------------------


def test_format_table_mock_snapshot_plain():
    snap = _load_mock_snapshot()
    out = cli_format.format_table(snap, color=False)
    assert not ANSI_RE.search(out)
    lines = out.splitlines()
    assert lines[0].startswith("TallyBar — Updated ")
    assert "Provider" in lines[1] and "Plan" in lines[1] and "Session" in lines[1] and "Weekly" in lines[1]
    assert "Codex" in out and "Plus" in out and "34%" in out and "61%" in out
    assert "Claude" in out and "Max" in out and "68%" in out and "31%" in out
    assert "Gemini" in out and "Daily 22%" in out
    assert "Antigravity" in out and "Gemini 23%" in out and "Others 11%" in out
    assert "Grok" in out and "SuperGrok" in out and "57%" in out
    assert "$41.24" in out
    assert "Total today: $46.91" in out


def test_format_table_color_preserves_visible_alignment():
    snap = _load_mock_snapshot()
    plain = cli_format.format_table(snap, color=False)
    colored = cli_format.format_table(snap, color=True)
    assert ANSI_RE.search(colored)
    assert ANSI_RE.sub("", colored) == plain


def test_format_table_error_and_fatal_states():
    snap = {
        "ok": False,
        "timestamp": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "unauthorized",
                "message": "API rejected session cookies (401)",
                "tier": "",
                "limits": [],
            },
            "codex": {
                "label": "Codex",
                "status": "ok",
                "cached": True,
                "tier": "Plus",
                "limits": [{"label": "Session", "percent": 92.0, "reset": "Resets in 10m"}],
            },
        },
        "diagnostics": {"fatal": "RuntimeError: boom", "refresh_skipped": "screen-locked"},
    }
    out = cli_format.format_table(snap, color=False)
    assert "paused: screen locked" in out
    assert "degraded" in out
    assert "unauthorized: API rejected session cookies (401)" in out
    assert "ok (cached)" in out
    assert "Warning: RuntimeError: boom" in out


def test_format_table_provider_filter_and_empty():
    snap = _load_mock_snapshot()
    only_claude = cli_format.format_table(snap, provider="claude", color=False)
    assert "Claude" in only_claude
    assert "Codex" not in only_claude
    assert "Total today: $41.24" in only_claude

    assert "not found" in cli_format.format_table(snap, provider="copilot", color=False)
    assert "No cached snapshot" in cli_format.format_table({}, color=False)


def test_format_statusline_single_line_and_no_ansi():
    snap = _load_mock_snapshot()
    line = cli_format.format_statusline(snap, color=False)
    assert "\n" not in line
    assert not ANSI_RE.search(line)
    assert "Codex 34%" in line
    assert "Claude 68%" in line
    assert "Grok 57%" in line
    assert "$46.91" in line

    assert cli_format.format_statusline({}, color=False) == "tallybar: no data"


def test_format_waybar_classes_and_json_contract():
    snap = _load_mock_snapshot()
    raw = cli_format.format_waybar(snap)
    assert "\n" not in raw
    data = json.loads(raw)
    assert set(data.keys()) >= {"text", "tooltip", "class"}
    assert not ANSI_RE.search(data["text"])
    assert not ANSI_RE.search(data["tooltip"])
    assert data["class"] == "ok"
    assert data["percentage"] == 68

    # High usage -> critical
    snap["providers"]["claude"]["limits"][0]["percent"] = 95.0
    assert json.loads(cli_format.format_waybar(snap))["class"] == "critical"

    # Moderate warning usage -> warning
    snap["providers"]["claude"]["limits"][0]["percent"] = 80.0
    assert json.loads(cli_format.format_waybar(snap))["class"] == "warning"

    # Provider error -> warning
    snap["providers"]["claude"]["limits"][0]["percent"] = 20.0
    snap["providers"]["codex"]["status"] = "wallet-locked"
    assert json.loads(cli_format.format_waybar(snap))["class"] == "warning"

    # Empty snapshot -> inactive
    empty = json.loads(cli_format.format_waybar({}))
    assert empty["class"] == "inactive"
    assert set(empty.keys()) >= {"text", "tooltip", "class"}


def test_should_use_color_respects_tty_and_no_color(monkeypatch):
    class _FakeStream:
        def __init__(self, tty: bool):
            self._tty = tty

        def isatty(self) -> bool:
            return self._tty

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert cli_format.should_use_color(no_color=False, stream=_FakeStream(True)) is True
    assert cli_format.should_use_color(no_color=True, stream=_FakeStream(True)) is False
    assert cli_format.should_use_color(no_color=False, stream=_FakeStream(False)) is False

    monkeypatch.setenv("NO_COLOR", "1")
    assert cli_format.should_use_color(no_color=False, stream=_FakeStream(True)) is False

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    assert cli_format.should_use_color(no_color=False, stream=_FakeStream(True)) is False


def test_format_cost_table_providers_totals_and_color_alignment():
    export = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "costToday": 41.24,
                "cost7d": 182.5,
                "cost30d": 620.0,
                "burnRatePerDay": 20.67,
                "projectedMonthlyCost": 620.1,
            },
            "codex": {
                "costToday": 5.67,
                "cost7d": 28.0,
                "cost30d": 110.0,
                "burnRatePerDay": 3.67,
                "projectedMonthlyCost": 110.1,
                "stale": True,
            },
        },
        "totals": {
            "cost30d": 730.0,
            "burnRatePerDay": 24.34,
            "projectedMonthlyCost": 730.2,
        },
    }
    plain = cli_format.format_cost_table(export, color=False)
    colored = cli_format.format_cost_table(export, color=True)

    assert not ANSI_RE.search(plain)
    assert ANSI_RE.search(colored)
    assert ANSI_RE.sub("", colored) == plain

    lines = plain.splitlines()
    assert lines[0].startswith("TallyBar Cost Summary — ")
    for col in ("Provider", "Today", "7d", "30d", "Burn/Day", "Est. Month"):
        assert col in lines[1]
    assert "Codex (stale)" in plain
    assert "Claude" in plain
    assert "$41.24" in plain
    assert "$46.91" in plain
    assert "$730" in plain
    assert "Total" in lines[-1]


def test_format_cost_table_history_and_empty_states():
    export_with_history = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "costToday": 10.0,
                "cost7d": 20.0,
                "cost30d": 30.0,
                "burnRatePerDay": 1.0,
                "projectedMonthlyCost": 30.0,
            }
        },
        "totals": {"cost30d": 30.0, "burnRatePerDay": 1.0, "projectedMonthlyCost": 30.0},
        "history": [
            {"date": "2026-03-14", "provider": "claude", "tokens": 1_250_000, "cost_usd": 12.34},
            {"date": "2026-03-15", "provider": "codex", "tokens": 500_000, "cost_usd": 4.56},
        ],
    }
    out = cli_format.format_cost_table(export_with_history, color=False)
    assert "History" in out
    assert "Date" in out and "Tokens" in out and "Cost" in out
    assert "2026-03-14" in out and "1.25M" in out and "$12.34" in out
    assert "2026-03-15" in out and "500K" in out and "$4.56" in out
    assert "1.75M" in out and "$16.90" in out

    # Empty providers + degraded warning + non-finite safety
    degraded = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {},
        "totals": {"cost30d": float("nan"), "burnRatePerDay": float("inf"), "projectedMonthlyCost": None},
        "degraded": True,
        "degradedReason": "cost_summary_timeout",
    }
    deg_out = cli_format.format_cost_table(degraded, color=False)
    assert "degraded" in deg_out
    assert "No cost data available." in deg_out
    assert "Warning: Cost scan degraded (cost summary timeout)" in deg_out
    assert "nan" not in deg_out.lower() and "inf" not in deg_out.lower()

    # Empty history list
    empty_hist = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {},
        "totals": {"cost30d": 0.0, "burnRatePerDay": 0.0, "projectedMonthlyCost": 0.0},
        "history": [],
    }
    assert "No cost history for the selected date range." in cli_format.format_cost_table(empty_hist, color=False)

    # Grouped rows (--group-by project)
    grouped = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {},
        "totals": {"cost30d": 0.0, "burnRatePerDay": 0.0, "projectedMonthlyCost": 0.0},
        "groupBy": "project",
        "projectFilter": "tallybar",
        "rows": [
            {"provider": "claude", "project": "TallyBarPlasmoid", "tokens": 250_000, "cost_usd": 3.5},
        ],
    }
    grouped_out = cli_format.format_cost_table(grouped, color=False)
    assert "Breakdown by project (filter: tallybar)" in grouped_out
    assert "TallyBarPlasmoid" in grouped_out and "250K" in grouped_out and "$3.50" in grouped_out


def test_format_cost_history_table_modes_flags_and_edge_cases():
    # Week mode with archive + partial flags and top models
    week_res = {
        "ok": True,
        "provider": "claude",
        "mode": "week",
        "date": "2026-03-15",
        "periodStart": "2026-03-09",
        "periodEnd": "2026-03-15",
        "buckets": [
            {"date": "2026-03-14", "day": "Sat", "tokens": 1_000_000, "cost": 10.25},
            {"date": "2026-03-15", "day": "Sun", "tokens": 500_000, "cost": 5.0},
        ],
        "totalTokens": 1_500_000,
        "totalCost": 15.25,
        "models": [
            {"model": "claude-sonnet-4-5", "tokens": 1_200_000, "cost": 12.0},
            {"model": "claude-haiku-4-5", "tokens": 300_000, "cost": 3.25},
        ],
        "fromArchive": True,
        "partial": True,
    }
    plain = cli_format.format_cost_history_table(week_res, color=False)
    colored = cli_format.format_cost_history_table(week_res, color=True)
    assert not ANSI_RE.search(plain)
    assert ANSI_RE.search(colored)
    assert ANSI_RE.sub("", colored) == plain
    assert "Claude (week: 2026-03-09 to 2026-03-15) [archive, partial]" in plain
    assert "2026-03-14" in plain and "Sat" in plain and "1M" in plain and "$10.25" in plain
    assert "1.5M" in plain and "$15.25" in plain
    assert "Top models" in plain and "claude-sonnet-4-5" in plain

    # Month mode skips inMonth=False calendar padding buckets
    month_res = {
        "ok": True,
        "provider": "codex",
        "mode": "month",
        "date": "2026-03-15",
        "periodStart": "2026-03-01",
        "periodEnd": "2026-03-31",
        "buckets": [
            {"date": "2026-02-28", "inMonth": False, "tokens": 999_000, "cost": 99.0},
            {"date": "2026-03-05", "inMonth": True, "tokens": 200_000, "cost": 2.5},
            {"date": "2026-03-06", "inMonth": True, "tokens": 0, "cost": 0.0},
            {"date": "2026-04-01", "inMonth": False, "tokens": 888_000, "cost": 88.0},
        ],
        "totalTokens": 200_000,
        "totalCost": 2.5,
        "models": [],
        "fromArchive": False,
        "partial": False,
    }
    month_out = cli_format.format_cost_history_table(month_res, color=False)
    assert "2026-02-28" not in month_out
    assert "2026-04-01" not in month_out
    assert "2026-03-05" in month_out and "200K" in month_out and "$2.50" in month_out

    # Day mode
    day_res = {
        "ok": True,
        "provider": "claude",
        "mode": "day",
        "date": "2026-03-15",
        "periodStart": "2026-03-15",
        "periodEnd": "2026-03-15",
        "buckets": [
            {"hour": 8, "label": "8a", "tokens": 0, "cost": 0.0},
            {"hour": 9, "label": "9a", "tokens": 40_000, "cost": 0.45},
        ],
        "totalTokens": 40_000,
        "totalCost": 0.45,
        "models": [],
        "fromArchive": False,
        "partial": False,
    }
    day_out = cli_format.format_cost_history_table(day_res, color=False)
    assert "Claude (day: 2026-03-15)" in day_out
    assert "Hour" in day_out and "9a" in day_out and "40K" in day_out and "$0.45" in day_out
    assert "8a" not in day_out

    # Zero-activity period
    zero_res = {
        "ok": True,
        "provider": "gemini",
        "mode": "week",
        "date": "2026-03-15",
        "periodStart": "2026-03-09",
        "periodEnd": "2026-03-15",
        "buckets": [{"date": "2026-03-15", "day": "Sun", "tokens": 0, "cost": 0.0}],
        "totalTokens": 0,
        "totalCost": 0.0,
        "models": [],
        "fromArchive": False,
        "partial": False,
    }
    assert "No usage recorded for this period." in cli_format.format_cost_history_table(zero_res, color=False)


# ---------------------------------------------------------------------------
# backend.py main() format, --cached, and --watch tests
# ---------------------------------------------------------------------------


def test_backend_cached_alias_and_formats(monkeypatch, capsys):
    snap = _load_mock_snapshot()
    backend.save_snapshot(snap)

    for fmt in ("table", "statusline", "waybar", "json"):
        monkeypatch.setattr(sys, "argv", ["backend.py", "--cached", "--format", fmt])
        rc = backend.main()
        assert rc == 0
        out = capsys.readouterr().out
        if fmt == "json":
            parsed = json.loads(out)
            assert "providers" in parsed
        elif fmt == "waybar":
            parsed = json.loads(out)
            assert set(parsed.keys()) >= {"text", "tooltip", "class"}
        elif fmt == "statusline":
            assert len(out.strip().splitlines()) == 1
            assert not ANSI_RE.search(out)
        else:
            assert "Claude" in out and "Codex" in out


def test_backend_format_validation_errors(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cached", "--format", "csv"])
    assert backend.main() == 2
    assert "only supported with --cost" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost", "--format", "statusline"])
    assert backend.main() == 2
    assert "supports only --format json, csv, or table" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost-history", "--provider", "claude", "--format", "csv"])
    assert backend.main() == 2
    assert "supports only --format json or table" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost-history", "--provider", "claude", "--format", "statusline"])
    assert backend.main() == 2
    assert "supports only --format json or table" in capsys.readouterr().err

    for bad_fmt in ("waybar", "csv"):
        monkeypatch.setattr(sys, "argv", ["backend.py", "--blocks", "--cached", "--format", bad_fmt])
        assert backend.main() == 2
        err = capsys.readouterr().err
        assert "--blocks supports only --format json, table, or statusline" in err

    monkeypatch.setattr(sys, "argv", ["backend.py", "--watch", "5"])
    with pytest.raises(SystemExit) as excinfo:
        backend.main()
    assert excinfo.value.code == 2
    assert "at least 10 seconds" in capsys.readouterr().err


def test_backend_cost_table_and_degraded_exit_code(monkeypatch, capsys):
    snap = _load_mock_snapshot()

    async def _fake_build(args):
        return snap

    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost", "--format", "table", "--no-color"])
    assert backend.main() == 0
    out = capsys.readouterr().out
    assert not ANSI_RE.search(out)
    assert "TallyBar Cost Summary" in out
    assert "Provider" in out and "Today" in out and "Est. Month" in out
    assert "Claude" in out and "Total" in out

    # Degraded scan prints table warning and still exits with code 3
    degraded_snap = {
        "timestamp": "2026-03-15T14:22:08-04:00",
        "providers": {},
        "diagnostics": {"cost_summary_timeout": True},
    }

    async def _fake_degraded(args):
        return degraded_snap

    monkeypatch.setattr(backend, "build_snapshot", _fake_degraded)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost", "--format", "table", "--no-color"])
    assert backend.main() == 3
    deg_out = capsys.readouterr().out
    assert "Warning: Cost scan degraded" in deg_out

    # Default --cost (no --format) still prints JSON
    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost"])
    assert backend.main() == 0
    parsed = json.loads(capsys.readouterr().out)
    assert "providers" in parsed and "totals" in parsed


def test_backend_cost_history_table_and_json_default(monkeypatch, capsys):
    sample_history = {
        "ok": True,
        "provider": "claude",
        "mode": "week",
        "date": "2026-03-15",
        "periodStart": "2026-03-09",
        "periodEnd": "2026-03-15",
        "buckets": [
            {"date": "2026-03-15", "day": "Sun", "tokens": 500_000, "cost": 5.25},
        ],
        "totalTokens": 500_000,
        "totalCost": 5.25,
        "models": [{"model": "claude-sonnet-4-5", "tokens": 500_000, "cost": 5.25}],
        "fromArchive": False,
        "partial": False,
    }
    monkeypatch.setattr(backend, "query_cost_history", lambda provider, mode, target: sample_history)

    monkeypatch.setattr(
        sys, "argv", ["backend.py", "--cost-history", "--provider", "claude", "--format", "table", "--no-color"]
    )
    assert backend.main() == 0
    out = capsys.readouterr().out
    assert not ANSI_RE.search(out)
    assert "TallyBar Cost History — Claude" in out
    assert "2026-03-15" in out and "500K" in out and "$5.25" in out
    assert "claude-sonnet-4-5" in out

    # Default --cost-history (no --format) still prints JSON
    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost-history", "--provider", "claude"])
    assert backend.main() == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["ok"] is True and parsed["provider"] == "claude"


def test_backend_watch_loop_clears_tty_and_exits_cleanly(monkeypatch, capsys):
    snap = _load_mock_snapshot()
    calls = 0

    async def _fake_build(args):
        nonlocal calls
        calls += 1
        return snap

    sleeps: list[float] = []

    def _fake_sleep(secs: float) -> None:
        sleeps.append(secs)
        if len(sleeps) >= 2:
            # Simulate SIGINT arriving during the second sleep.
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(backend.time, "sleep", _fake_sleep)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--watch", "15", "--format", "table", "--no-color"])

    prev_sigint = signal.getsignal(signal.SIGINT)
    rc = backend.main()
    assert rc == 0
    assert signal.getsignal(signal.SIGINT) == prev_sigint
    assert calls == 2
    assert sleeps == [15.0, 15.0]
    out = capsys.readouterr().out
    assert "\x1b[2J\x1b[H" in out
    assert out.count("TallyBar — Updated") == 2


def test_backend_watch_exits_cleanly_on_sigterm(monkeypatch):
    snap = _load_mock_snapshot()

    async def _fake_build(args):
        return snap

    def _fake_sleep(secs: float) -> None:
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(backend.time, "sleep", _fake_sleep)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--watch", "--format", "statusline"])

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    assert backend.main() == 0
    assert signal.getsignal(signal.SIGTERM) == prev_sigterm


# ---------------------------------------------------------------------------
# tools/tallybar subprocess & Makefile install-cli / remove tests
# ---------------------------------------------------------------------------


def test_tools_tallybar_prefers_installed_backend_and_sets_defaults(tmp_path):
    home = tmp_path / "home"
    installed = (
        home
        / ".local"
        / "share"
        / "plasma"
        / "plasmoids"
        / "io.github.dlansama.tallybar"
        / "contents"
        / "code"
        / "backend.py"
    )
    installed.parent.mkdir(parents=True)
    installed.write_text(
        "import json, sys\nprint(json.dumps({'argv': sys.argv[1:], 'source': 'installed'}))\n",
        encoding="utf-8",
    )

    env = _isolated_env(home)

    # No args -> --once --background --format table
    proc = subprocess.run([str(TOOLS_TALLYBAR)], capture_output=True, text=True, env=env, timeout=15)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["source"] == "installed"
    assert "--once" in payload["argv"]
    assert "--background" in payload["argv"]
    assert payload["argv"][payload["argv"].index("--format") + 1] == "table"

    # --interactive suppresses --background and is not forwarded
    proc_int = subprocess.run(
        [str(TOOLS_TALLYBAR), "--interactive"], capture_output=True, text=True, env=env, timeout=15
    )
    assert proc_int.returncode == 0, proc_int.stderr
    argv_int = json.loads(proc_int.stdout)["argv"]
    assert "--background" not in argv_int
    assert "--interactive" not in argv_int
    assert "--once" in argv_int

    # --cost defaults to --format table (without --once)
    proc_cost = subprocess.run(
        [str(TOOLS_TALLYBAR), "--cost"], capture_output=True, text=True, env=env, timeout=15
    )
    assert proc_cost.returncode == 0, proc_cost.stderr
    argv_cost = json.loads(proc_cost.stdout)["argv"]
    assert "--cost" in argv_cost
    assert "--once" not in argv_cost
    assert argv_cost[argv_cost.index("--format") + 1] == "table"

    # --cost-history defaults to --format table (without --once)
    proc_hist = subprocess.run(
        [str(TOOLS_TALLYBAR), "--cost-history", "--provider", "claude"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc_hist.returncode == 0, proc_hist.stderr
    argv_hist = json.loads(proc_hist.stdout)["argv"]
    assert "--cost-history" in argv_hist
    assert "--once" not in argv_hist
    assert argv_hist[argv_hist.index("--format") + 1] == "table"

    # --blocks defaults to --format table (without --once)
    proc_blocks = subprocess.run(
        [str(TOOLS_TALLYBAR), "--blocks", "--cached"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc_blocks.returncode == 0, proc_blocks.stderr
    argv_blocks = json.loads(proc_blocks.stdout)["argv"]
    assert "--blocks" in argv_blocks
    assert "--cached" in argv_blocks
    assert "--once" not in argv_blocks
    assert argv_blocks[argv_blocks.index("--format") + 1] == "table"

    # --blocks --watch defaults to --format table (without --once)
    proc_blocks_watch = subprocess.run(
        [str(TOOLS_TALLYBAR), "--blocks", "--watch", "60"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc_blocks_watch.returncode == 0, proc_blocks_watch.stderr
    argv_blocks_watch = json.loads(proc_blocks_watch.stdout)["argv"]
    assert "--blocks" in argv_blocks_watch
    assert "--watch" in argv_blocks_watch
    assert argv_blocks_watch[argv_blocks_watch.index("--watch") + 1] == "60"
    assert "--once" not in argv_blocks_watch
    assert argv_blocks_watch[argv_blocks_watch.index("--format") + 1] == "table"

    # Explicit --format json with --blocks overrides default table
    proc_blocks_json = subprocess.run(
        [str(TOOLS_TALLYBAR), "--blocks", "--cached", "--format", "json"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc_blocks_json.returncode == 0, proc_blocks_json.stderr
    argv_blocks_json = json.loads(proc_blocks_json.stdout)["argv"]
    assert argv_blocks_json.count("--format") == 1
    assert argv_blocks_json[argv_blocks_json.index("--format") + 1] == "json"

    # Explicit --format json / csv overrides default table
    proc_cost_json = subprocess.run(
        [str(TOOLS_TALLYBAR), "--cost", "--format", "json"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc_cost_json.returncode == 0, proc_cost_json.stderr
    argv_cost_json = json.loads(proc_cost_json.stdout)["argv"]
    assert argv_cost_json.count("--format") == 1
    assert argv_cost_json[argv_cost_json.index("--format") + 1] == "json"

    # Non-snapshot JSON modes still omit --format table
    for mode_args in (["--chart-history"], ["--set-config", "{}"], ["--set-refresh-interval", "5"]):
        proc_json = subprocess.run(
            [str(TOOLS_TALLYBAR), *mode_args], capture_output=True, text=True, env=env, timeout=15
        )
        assert proc_json.returncode == 0, proc_json.stderr
        argv_json = json.loads(proc_json.stdout)["argv"]
        assert "--format" not in argv_json


def test_tools_tallybar_falls_back_to_checkout_and_renders_cached_modes(tmp_path):
    home = tmp_path / "home"
    tallybar_dir = home / ".tallybar"
    tallybar_dir.mkdir(parents=True)
    (tallybar_dir / "last_snapshot.json").write_text(
        MOCK_SNAPSHOT_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )
    env = _isolated_env(home)

    # Table (default format for --cached)
    p_table = subprocess.run(
        [str(TOOLS_TALLYBAR), "--cached"], capture_output=True, text=True, env=env, timeout=20
    )
    assert p_table.returncode == 0, p_table.stderr
    assert not ANSI_RE.search(p_table.stdout)
    assert "Claude" in p_table.stdout and "Codex" in p_table.stdout

    # Statusline (single compact line, no ANSI)
    p_status = subprocess.run(
        [str(TOOLS_TALLYBAR), "--cached", "--format", "statusline"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert p_status.returncode == 0, p_status.stderr
    assert len(p_status.stdout.strip().splitlines()) == 1
    assert not ANSI_RE.search(p_status.stdout)
    assert "Claude 68%" in p_status.stdout

    # Waybar (valid JSON with text, tooltip, class)
    p_waybar = subprocess.run(
        [str(TOOLS_TALLYBAR), "--cached", "--format", "waybar"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert p_waybar.returncode == 0, p_waybar.stderr
    wb = json.loads(p_waybar.stdout)
    assert set(wb.keys()) >= {"text", "tooltip", "class"}
    assert wb["class"] == "ok"


@pytest.mark.real_clock("runs a live --watch subprocess and sends SIGINT")
def test_tools_tallybar_watch_subprocess_exits_cleanly_on_sigint(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = _isolated_env(home)

    proc = subprocess.Popen(
        [str(TOOLS_TALLYBAR), "--watch", "10", "--no-network", "--timeout", "3"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert proc.stdout is not None
        # Wait for the first rendered frame header before sending SIGINT.
        deadline = time.monotonic() + 25.0
        collected: list[str] = []
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if line:
                collected.append(line)
                if line.startswith("TallyBar — Updated"):
                    break
            elif proc.poll() is not None:
                break
        assert any(line.startswith("TallyBar — Updated") for line in collected), (
            f"watch produced no frame; rc={proc.poll()} stderr={proc.stderr.read() if proc.stderr else ''}"
        )
        proc.send_signal(signal.SIGINT)
        out_rest, err = proc.communicate(timeout=15)
        assert proc.returncode == 0, f"expected clean exit 0 on SIGINT, got {proc.returncode}; stderr={err}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_makefile_install_cli_and_remove(tmp_path):
    make = shutil.which("make")
    if make is None:
        pytest.skip("make not available")

    bindir = tmp_path / "bin"
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    kpkg = stub_dir / "kpackagetool6"
    kpkg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    kpkg.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"

    install_proc = subprocess.run(
        [make, "install-cli", f"BINDIR={bindir}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert install_proc.returncode == 0, install_proc.stderr
    launcher = bindir / "tallybar"
    assert launcher.is_file()
    mode = stat.S_IMODE(launcher.stat().st_mode)
    assert mode == 0o755

    remove_proc = subprocess.run(
        [make, "remove", f"BINDIR={bindir}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert remove_proc.returncode == 0, remove_proc.stderr
    assert not launcher.exists()


# ---------------------------------------------------------------------------
# ANSI escape and control-character sanitization tests
# ---------------------------------------------------------------------------

_DISALLOWED_CTRL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def _assert_no_terminal_controls(text: str, *, allow_newlines: bool = False) -> None:
    assert "\x1b" not in text, f"raw ESC remained in output: {text!r}"
    pattern = _DISALLOWED_CTRL_RE if allow_newlines else re.compile(r"[\x00-\x1f\x7f-\x9f]")
    match = pattern.search(text)
    assert match is None, f"disallowed control char {match.group(0)!r} in output: {text!r}"


def test_sanitize_terminal_text_strips_escapes_and_preserves_utf8():
    import parsers

    # OSC (BEL, ST, unterminated), CSI, SGR, DCS, 2-byte ESC, C1 CSI/OSC, C0 controls
    assert parsers.sanitize_terminal_text("\x1b]0;evil title\x07Visible") == "Visible"
    assert parsers.sanitize_terminal_text("\x1b]0;evil title\x1b\\Visible") == "Visible"
    assert parsers.sanitize_terminal_text("Before\x1b]0;unterminated") == "Before"
    assert parsers.sanitize_terminal_text("\x1b[2JINERT_RESET") == "INERT_RESET"
    assert parsers.sanitize_terminal_text("\x1b[31mINERT_LABEL\x1b[0m") == "INERT_LABEL"
    assert parsers.sanitize_terminal_text("\x1bP1$r0m\x1b\\AfterDCS") == "AfterDCS"
    assert parsers.sanitize_terminal_text("Before\x1bPunterminated") == "Before"
    assert parsers.sanitize_terminal_text("\x1bcReset") == "Reset"
    assert parsers.sanitize_terminal_text("\x9b31mC1CSI\x9b0m") == "C1CSI"
    assert parsers.sanitize_terminal_text("\x9d0;c1osc\x9cC1OSC") == "C1OSC"
    assert parsers.sanitize_terminal_text("foo\r\nbar\x08baz\x00") == "foo barbaz"

    # Valid non-ASCII UTF-8 characters remain intact.
    utf8_sample = "Claude · GPT — Pro… 日本語モデル"
    assert parsers.sanitize_terminal_text(utf8_sample) == utf8_sample


def test_parsers_strip_ansi_and_controls_from_untrusted_strings():
    import parsers
    from providers import codex, grok_bot

    claude_limits = parsers.parse_claude_usage({
        "limits": [{
            "kind": "weekly_scoped",
            "percent": 42,
            "resets_at": "\x1b[2JINERT_RESET\r\x08",
            "scope": {"model": {"display_name": "\x1b[31mINERT_LABEL\x1b[0m"}},
        }],
    })
    assert len(claude_limits) == 1
    assert claude_limits[0]["label"] == "INERT_LABEL"
    assert claude_limits[0]["reset"] == "INERT_RESET"
    _assert_no_terminal_controls(claude_limits[0]["label"])
    _assert_no_terminal_controls(claude_limits[0]["reset"])

    assert parsers.relative_reset("\x1b]0;title\x07in 5m\r\x08") == "in 5m"
    assert codex.codex_plan_name("\x1b[31mcustom_plan\x1b[0m\x08") == "Custom Plan"
    assert parsers.cursor_plan_name("\x1b]0;evil\x07custom_plan\r") == "Custom Plan"
    assert parsers.copilot_plan_name("\x9b31mcustom_plan\x9b0m") == "Custom Plan"
    assert grok_bot.grok_bot_tier({"grokPlanLabel": "\x1b]0;INERT_GROK\x07SuperPlan\x08"}) == "SuperPlan"
    assert parsers.cursor_plan_name("\x1b]0;only-osc\x07") is None

    ag_lanes = parsers.parse_antigravity_quota_summary({
        "groups": [{
            "displayName": "\x1b[31m日本語 · Custom\x1b[0m",
            "buckets": [{"window": "5h", "remainingFraction": 0.5, "resetTime": "\x1b[2Jsoon"}],
        }]
    })
    assert ag_lanes[0]["label"] == "日本語 · Custom"
    assert ag_lanes[0]["reset"] == "soon"

    json_limits = parsers.extract_limits_from_json({
        "custom_\x1b[31mquota\x1b[0m": {"percent": 25, "reset": "\x9d0;x\x9c5m"}
    })
    assert json_limits[0]["label"] == "Custom Quota"
    assert json_limits[0]["reset"] == "5m"


def test_cli_formatters_strip_untrusted_ansi_and_preserve_intentional_color():
    poisoned = {
        "ok": False,
        "timestamp": "\x1b]0;ts\x072026-bad-ts\r\x08",
        "providers": {
            "claude": {
                "label": "\x1b]0;title\x07Claude · 日本語\x08",
                "tier": "\x1b[31mSuperPlan\x1b[0m",
                "status": "ok",
                "limits": [{
                    "label": "\x1b[31mINERT_LABEL\x1b[0m",
                    "percent": 42.0,
                    "reset": "\x1b[2JINERT_RESET\r",
                }],
                "costSummary": {"today": "Today: \x9b31m$1.23\x9b0m"},
            },
            "codex": {
                "label": "\x9d0;osc\x9cCodex",
                "tier": "\x1bP1$r0m\x1b\\Plus",
                "status": "\x1b[31mapi-error\x1b[0m",
                "message": "bad\x1b[2J\r\nmsg\x08!",
                "limits": [],
            },
        },
        "diagnostics": {"fatal": "\x1b]0;boom\x07FatalError\x08"},
    }

    plain_table = cli_format.format_table(poisoned, color=False)
    _assert_no_terminal_controls(plain_table, allow_newlines=True)
    assert "Claude · 日本語" in plain_table
    assert "SuperPlan" in plain_table
    assert "INERT_LABEL 42%" in plain_table
    assert "INERT_RESET" in plain_table
    assert "$1.23" in plain_table
    assert "2026-bad-ts" in plain_table
    assert "api-error: bad msg!" in plain_table
    assert "Warning: FatalError" in plain_table

    colored_table = cli_format.format_table(poisoned, color=True)
    assert ANSI_RE.search(colored_table)
    assert ANSI_RE.sub("", colored_table) == plain_table

    plain_status = cli_format.format_statusline(poisoned, color=False)
    _assert_no_terminal_controls(plain_status, allow_newlines=False)
    assert "Claude · 日本語 42%" in plain_status
    assert "Codex err" in plain_status

    colored_status = cli_format.format_statusline(poisoned, color=True)
    assert ANSI_RE.search(colored_status)
    assert ANSI_RE.sub("", colored_status) == plain_status

    waybar_raw = cli_format.format_waybar(poisoned)
    _assert_no_terminal_controls(waybar_raw, allow_newlines=False)
    waybar = json.loads(waybar_raw)
    _assert_no_terminal_controls(waybar["text"], allow_newlines=False)
    _assert_no_terminal_controls(waybar["tooltip"], allow_newlines=True)
    assert "INERT_LABEL" in waybar["tooltip"]

    # Provider not-found echoes also sanitize the provider argument.
    evil_provider = "\x1b]0;pwn\x07bad\r\x08"
    _assert_no_terminal_controls(cli_format.format_table(poisoned, provider=evil_provider, color=False))
    _assert_no_terminal_controls(cli_format.format_statusline(poisoned, provider=evil_provider, color=False))
    wb_missing = json.loads(cli_format.format_waybar(poisoned, provider=evil_provider))
    _assert_no_terminal_controls(wb_missing["tooltip"])


def test_backend_last_snapshot_no_color_strips_ansi_sequences(tmp_path):
    import parsers
    from providers import grok_bot

    claude_limits = parsers.parse_claude_usage({
        "limits": [{
            "kind": "weekly_scoped",
            "percent": 42,
            "resets_at": "\x1b[2JINERT_RESET",
            "scope": {"model": {"display_name": "\x1b[31mINERT_LABEL\x1b[0m"}},
        }]
    })
    grok_tier = grok_bot.grok_bot_tier({"grokPlanLabel": "\x1b]0;INERT_GROK\x07SuperPlan"})

    snapshot = {
        "ok": True,
        "timestamp": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "label": "\x1b]0;evil\x07Claude",
                "status": "ok",
                "tier": grok_tier,
                "limits": claude_limits,
            },
            "grok": {
                "label": "Grok",
                "status": "ok",
                "tier": "\x1b]0;INERT_GROK\x07SuperPlan",
                "limits": [{"label": "\x1b[31mWeekly\x1b[0m", "percent": 57.0, "reset": "\x1b[2J2d"}],
            },
        },
        "diagnostics": {"fatal": "\x9b31mDegraded\x9b0m"},
    }

    home = tmp_path / "home"
    tallybar_dir = home / ".tallybar"
    tallybar_dir.mkdir(parents=True)
    (tallybar_dir / "last_snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")

    env = _isolated_env(home, NO_COLOR="1", TERM="dumb")
    backend_py = CODE_DIR / "backend.py"

    for fmt in ("table", "statusline", "waybar"):
        proc = subprocess.run(
            [sys.executable, str(backend_py), "--last-snapshot", "--format", fmt, "--no-color"],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
        _assert_no_terminal_controls(proc.stdout, allow_newlines=True)
        if fmt == "table":
            assert "INERT_LABEL" in proc.stdout
            assert "INERT_RESET" in proc.stdout
            assert "SuperPlan" in proc.stdout
            assert "Warning: Degraded" in proc.stdout
        elif fmt == "statusline":
            assert "Claude 42%" in proc.stdout
        else:
            wb = json.loads(proc.stdout)
            _assert_no_terminal_controls(wb["text"], allow_newlines=False)
            _assert_no_terminal_controls(wb["tooltip"], allow_newlines=True)
            assert "INERT_LABEL" in wb["tooltip"]


# ---------------------------------------------------------------------------
# Format-gated notification opt-out & targeted CLI hardening tests
# ---------------------------------------------------------------------------


def test_non_json_formats_do_not_mutate_notify_state(monkeypatch, capsys):
    snap = {
        "ok": True,
        "timestamp": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "tier": "Max",
                "limits": [{"label": "Session", "percent": 95.0, "reset": "Resets in 1h"}],
            },
            "gemini": {
                "label": "Gemini",
                "status": "unauthorized",
                "message": "Sign in required",
                "limits": [],
            },
        },
        "diagnostics": {},
        "config": {"notificationsEnabled": True, "notificationThresholds": [90, 100]},
    }

    async def _fake_build(args):
        return json.loads(json.dumps(snap))

    monkeypatch.setattr(backend, "build_snapshot", _fake_build)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)

    assert not backend.NOTIFY_STATE_PATH.exists()

    # Non-JSON --once formats must not create notify_state.json
    for fmt in ("table", "statusline", "waybar"):
        monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--format", fmt])
        assert backend.main() == 0
        capsys.readouterr()
        assert not backend.NOTIFY_STATE_PATH.exists(), f"{fmt} unexpectedly wrote notify_state.json"

    # --watch in table mode must not create notify_state.json
    def _stop_on_sleep(secs: float) -> None:
        os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(backend.time, "sleep", _stop_on_sleep)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--watch", "15", "--format", "table", "--no-color"])
    assert backend.main() == 0
    capsys.readouterr()
    assert not backend.NOTIFY_STATE_PATH.exists()

    # Direct _collect_once_snapshot check: notifications empty, neverWorked still computed
    class _Args:
        format = "table"
        background = False
        provider = None

    collected = backend._collect_once_snapshot(_Args())
    assert collected["notifications"] == []
    assert "gemini" in collected["diagnostics"]["neverWorked"]
    assert not backend.NOTIFY_STATE_PATH.exists()

    # Pre-existing notify_state.json must also remain untouched by non-JSON runs
    initial_state = json.dumps({"fired": ["codex|Session|90"], "everWorked": ["codex"]})
    backend.NOTIFY_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    backend.NOTIFY_STATE_PATH.write_text(initial_state, encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["backend.py", "--once", "--format", "waybar"])
    assert backend.main() == 0
    capsys.readouterr()
    assert backend.NOTIFY_STATE_PATH.read_text(encoding="utf-8") == initial_state

    # JSON --once (Plasma path) still computes notifications and updates notify_state.json
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert any(n.get("provider") == "claude" and n.get("threshold") == 90 for n in out["notifications"])
    updated_state = json.loads(backend.NOTIFY_STATE_PATH.read_text(encoding="utf-8"))
    assert any(k.startswith("claude|Session|90") for k in updated_state["fired"])


def test_format_stale_indicators_across_table_statusline_and_waybar():
    snap = {
        "ok": True,
        "timestamp": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "stale": True,
                "staleAsOf": "2026-03-15T14:10:00-04:00",
                "tier": "Max",
                "limits": [{"label": "Session", "percent": 42.0, "reset": "Resets in 2h"}],
            },
            "codex": {
                "label": "Codex",
                "status": "ok",
                "stale": True,
                "tier": "Plus",
                "limits": [],
            },
        },
        "diagnostics": {},
    }

    plain_table = cli_format.format_table(snap, color=False)
    assert "ok (stale)" in plain_table
    colored_table = cli_format.format_table(snap, color=True)
    assert "\x1b[33mok (stale)\x1b[0m" in colored_table
    assert "\x1b[32mok (stale)\x1b[0m" not in colored_table

    plain_status = cli_format.format_statusline(snap, color=False)
    assert "Claude 42% (stale)" in plain_status
    assert "Codex ok (stale)" in plain_status
    colored_status = cli_format.format_statusline(snap, color=True)
    assert "\x1b[33m42% (stale)\x1b[0m" in colored_status
    assert "\x1b[33mok (stale)\x1b[0m" in colored_status

    wb = json.loads(cli_format.format_waybar(snap))
    assert wb["class"] == "warning"
    assert "Claude 42% (stale)" in wb["text"]
    assert "ok (stale)" in wb["tooltip"]


def test_format_waybar_escapes_pango_markup_and_wraps_monospace_tooltip():
    import xml.etree.ElementTree as ET

    snap = {
        "ok": True,
        "timestamp": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "label": "Claude & <Beta>",
                "status": "api-error",
                "message": "upstream <502> & 'retry' > 0",
                "tier": "Pro & Max",
                "limits": [],
            },
        },
        "diagnostics": {},
    }

    raw = cli_format.format_waybar(snap)
    assert "\n" not in raw
    wb = json.loads(raw)

    assert "Claude &amp; &lt;Beta&gt;" in wb["text"]
    assert "<Beta>" not in wb["text"]
    assert wb["tooltip"].startswith("<tt>") and wb["tooltip"].endswith("</tt>")
    assert "&amp;" in wb["tooltip"]
    assert "&lt;502&gt;" in wb["tooltip"]
    assert "&gt; 0" in wb["tooltip"]
    assert "'retry'" in wb["tooltip"]
    assert "&#x27;" not in wb["tooltip"]
    # Valid Pango/XML fragment when parsed as XML
    parsed = ET.fromstring(wb["tooltip"])
    assert parsed.tag == "tt"


def test_short_status_labels_cover_all_six_additional_statuses():
    expected = {
        "missing-cli": "nocli",
        "missing-oauth": "auth",
        "missing-dependency": "deps",
        "cookie-decrypt-failed": "decrypt",
        "partial": "partial",
        "cookies-ready": "ready",
    }
    for status, short in expected.items():
        assert cli_format._SHORT_STATUS_LABELS.get(status) == short
        snap = {
            "ok": True,
            "timestamp": "2026-03-15T14:22:08-04:00",
            "providers": {
                "claude": {
                    "label": "Claude",
                    "status": status,
                    "limits": [],
                }
            },
            "diagnostics": {},
        }
        line = cli_format.format_statusline(snap, color=False)
        wb = json.loads(cli_format.format_waybar(snap))
        assert f"Claude {short}" in line
        assert f"Claude {short}" in wb["text"]
        if "-" in status:
            assert status not in line
            assert status not in wb["text"]


def test_conflicting_mode_flags_exit_with_code_2(monkeypatch, capsys, tmp_path):
    for argv in (
        ["backend.py", "--cached", "--cost"],
        ["backend.py", "--cached", "--watch"],
        ["backend.py", "--cached", "--once"],
        ["backend.py", "--last-snapshot", "--cost"],
        ["backend.py", "--cost", "--watch"],
        ["backend.py", "--blocks", "--cost"],
        ["backend.py", "--blocks", "--cost-history"],
        ["backend.py", "--blocks", "--cached", "--watch"],
        ["backend.py", "--blocks", "--last-snapshot", "--watch"],
        ["backend.py", "--blocks", "--once"],
        ["backend.py", "--cost-history", "--cost"],
        ["backend.py", "--cost-history", "--cached"],
        ["backend.py", "--cost-history", "--last-snapshot"],
        ["backend.py", "--cost-history", "--watch"],
        ["backend.py", "--cost-history", "--once"],
    ):
        monkeypatch.setattr(sys, "argv", argv)
        assert backend.main() == 2, f"expected exit 2 for {argv}"
        err = capsys.readouterr().err
        assert "conflicting mode flags" in err

    # --blocks --cached and --blocks --last-snapshot remain valid cached-source modifiers
    snap = _load_mock_snapshot()
    backend.save_snapshot(snap)
    for ok_argv in (
        ["backend.py", "--blocks", "--cached"],
        ["backend.py", "--blocks", "--last-snapshot"],
    ):
        monkeypatch.setattr(sys, "argv", ok_argv)
        assert backend.main() == 0, f"expected exit 0 for {ok_argv}"
        parsed = json.loads(capsys.readouterr().out)
        assert "providers" in parsed and "totals" in parsed

    home = tmp_path / "home"
    home.mkdir()
    env = _isolated_env(home)
    for cli_args in (
        ["--cached", "--cost"],
        ["--cached", "--watch"],
        ["--blocks", "--cost"],
        ["--blocks", "--cost-history"],
        ["--blocks", "--cached", "--watch"],
        ["--blocks", "--last-snapshot", "--watch"],
        ["--cost-history", "--cached"],
    ):
        proc = subprocess.run(
            [str(TOOLS_TALLYBAR), *cli_args],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        assert proc.returncode == 2, f"expected exit 2 for {cli_args}, got {proc.returncode}"
        assert "conflicting mode flags" in proc.stderr


def test_tools_tallybar_blocks_cached_renders_table_by_default(tmp_path):
    home = tmp_path / "home"
    tallybar_dir = home / ".tallybar"
    tallybar_dir.mkdir(parents=True)
    snap = _load_mock_snapshot()
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    snap["providers"]["claude"]["costSummary"]["activeBlock"] = {
        "startTime": (now - dt.timedelta(hours=2, minutes=45)).isoformat(),
        "endTime": (now + dt.timedelta(hours=2, minutes=15)).isoformat(),
        "elapsedMinutes": 165,
        "remainingMinutes": 135,
        "tokens": 6_200_000,
        "cost": 18.40,
        "burnRatePerHour": 6.70,
        "projectedCost": 33.50,
        "windowSource": "quota",
    }
    (tallybar_dir / "last_snapshot.json").write_text(json.dumps(snap), encoding="utf-8")
    env = _isolated_env(home)

    proc = subprocess.run(
        [str(TOOLS_TALLYBAR), "--blocks", "--cached", "--no-color"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert not ANSI_RE.search(proc.stdout)
    assert "Claude" in proc.stdout
    assert "$18.40" in proc.stdout
    # Must be a terminal table, not raw JSON
    with pytest.raises(json.JSONDecodeError):
        json.loads(proc.stdout)


def test_format_cost_table_and_history_strip_untrusted_ansi_and_preserve_color():
    poisoned_cost = {
        "generatedAt": "\x1b]0;ts\x072026-bad-ts\r\x08",
        "providers": {
            "\x1b[31mclaude\x1b[0m": {
                "costToday": 10.0,
                "cost7d": 20.0,
                "cost30d": 30.0,
                "burnRatePerDay": 1.0,
                "projectedMonthlyCost": 30.0,
                "stale": True,
            },
        },
        "totals": {"cost30d": 30.0, "burnRatePerDay": 1.0, "projectedMonthlyCost": 30.0},
        "history": [
            {
                "date": "\x1b[2J2026-03-14\r",
                "provider": "\x9b31mclaude\x9b0m",
                "tokens": 100_000,
                "cost_usd": 1.25,
            },
        ],
        "groupBy": "session",
        "rows": [
            {
                "provider": "\x1b]0;evil\x07claude",
                "project": "\x1b[31mproj-α\x1b[0m\r\n",
                "session": "\x9d0;osc\x9csess-1\x08",
                "tokens": 50_000,
                "cost_usd": 0.75,
            },
        ],
        "degraded": True,
        "degradedReason": "\x1b]0;deg\x07cost_summary_timeout\x08",
    }
    plain_cost = cli_format.format_cost_table(poisoned_cost, color=False)
    colored_cost = cli_format.format_cost_table(poisoned_cost, color=True)
    _assert_no_terminal_controls(plain_cost, allow_newlines=True)
    assert ANSI_RE.search(colored_cost)
    assert ANSI_RE.sub("", colored_cost) == plain_cost
    assert "2026-bad-ts" in plain_cost
    assert "Claude (stale)" in plain_cost
    assert "proj-α" in plain_cost
    assert "sess-1" in plain_cost
    assert "cost summary timeout" in plain_cost

    # Also test project breakdown path fallback and poisoned filter
    poisoned_proj = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {},
        "groupBy": "project",
        "projectFilter": "\x1b]0;evil\x07beta\r\x08",
        "rows": [
            {
                "provider": "\x1b[31mcodex\x1b[0m",
                "project": "\x1b]0;only-osc\x07",
                "path": "\x1b[2J/work/beta-repo\x08",
                "tokens": 36_000,
                "cost_usd": 0.18,
            },
        ],
    }
    plain_proj = cli_format.format_cost_table(poisoned_proj, color=False)
    colored_proj = cli_format.format_cost_table(poisoned_proj, color=True)
    _assert_no_terminal_controls(plain_proj, allow_newlines=True)
    assert ANSI_RE.sub("", colored_proj) == plain_proj
    assert "(filter: beta)" in plain_proj
    assert "/work/beta-repo" in plain_proj

    # format_cost_history_table: week, day, month, and error payloads
    poisoned_week = {
        "ok": True,
        "provider": "\x1b[31mclaude\x1b[0m",
        "mode": "\x1b]0;m\x07week",
        "periodStart": "\x1b[2J2026-03-09",
        "periodEnd": "2026-03-15\r\x08",
        "buckets": [
            {"date": "\x9b31m2026-03-14\x9b0m", "day": "\x1b]0;d\x07Sat\x08", "tokens": 500_000, "cost": 5.0},
        ],
        "totalTokens": 500_000,
        "totalCost": 5.0,
        "models": [{"model": "\x1b[31mclaude-sonnet-4-5\x1b[0m\x08", "tokens": 500_000, "cost": 5.0}],
    }
    plain_week = cli_format.format_cost_history_table(poisoned_week, color=False)
    colored_week = cli_format.format_cost_history_table(poisoned_week, color=True)
    _assert_no_terminal_controls(plain_week, allow_newlines=True)
    assert ANSI_RE.search(colored_week)
    assert ANSI_RE.sub("", colored_week) == plain_week
    assert "Claude (week: 2026-03-09 to 2026-03-15)" in plain_week
    assert "2026-03-14" in plain_week and "Sat" in plain_week
    assert "claude-sonnet-4-5" in plain_week

    poisoned_day = {
        "ok": True,
        "provider": "claude",
        "mode": "day",
        "date": "\x1b[2J2026-03-15\x08",
        "buckets": [{"hour": 9, "label": "\x1b[31m9a\x1b[0m\r", "tokens": 10_000, "cost": 0.25}],
        "totalTokens": 10_000,
        "totalCost": 0.25,
    }
    plain_day = cli_format.format_cost_history_table(poisoned_day, color=False)
    _assert_no_terminal_controls(plain_day, allow_newlines=True)
    assert "9a" in plain_day

    poisoned_err = {"ok": False, "error": "\x1b]0;pwn\x07bad\r\nerror\x08"}
    plain_err = cli_format.format_cost_history_table(poisoned_err, color=False)
    colored_err = cli_format.format_cost_history_table(poisoned_err, color=True)
    _assert_no_terminal_controls(plain_err, allow_newlines=False)
    assert ANSI_RE.sub("", colored_err) == plain_err
    assert plain_err == "Error: bad error"


def test_format_cost_table_project_filter_hides_global_totals():
    filtered_export = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "costToday": 41.24,
                "cost7d": 182.5,
                "cost30d": 620.0,
                "burnRatePerDay": 20.67,
                "projectedMonthlyCost": 620.1,
            },
            "codex": {
                "costToday": 5.67,
                "cost7d": 28.0,
                "cost30d": 110.0,
                "burnRatePerDay": 3.67,
                "projectedMonthlyCost": 110.1,
            },
        },
        "totals": {
            "cost30d": 730.0,
            "burnRatePerDay": 24.34,
            "projectedMonthlyCost": 730.2,
            "tokens": 250_000,
            "cost_usd": 3.5,
        },
        "totalsScope": "filtered",
        "groupBy": "project",
        "projectFilter": "tallybar",
        "rows": [
            {"provider": "claude", "project": "TallyBarPlasmoid", "tokens": 250_000, "cost_usd": 3.5},
        ],
    }
    plain = cli_format.format_cost_table(filtered_export, color=False)
    colored = cli_format.format_cost_table(filtered_export, color=True)
    assert ANSI_RE.sub("", colored) == plain

    # Unfiltered top provider summary table and global totals must be omitted
    assert "Burn/Day" not in plain
    assert "$730" not in plain
    assert "$620" not in plain
    assert "Breakdown by project (filter: tallybar)" in plain
    assert "TallyBarPlasmoid" in plain
    total_lines = [ln for ln in plain.splitlines() if ln.lstrip().startswith("Total")]
    assert len(total_lines) == 1
    assert "250K" in total_lines[0] and "$3.50" in total_lines[0]

    # Empty filtered rows must also omit the unfiltered global provider table
    empty_filtered = dict(filtered_export, rows=[])
    empty_out = cli_format.format_cost_table(empty_filtered, color=False)
    assert "Burn/Day" not in empty_out
    assert "$730" not in empty_out
    assert "No matching cost rows." in empty_out

    # cost_export() attaches totalsScope metadata while preserving existing keys
    snap = _load_mock_snapshot()
    global_export = backend.cost_export(snap)
    assert global_export["totalsScope"] == "global"
    proj_export = backend.cost_export(snap, project="tallybar")
    assert proj_export["totalsScope"] == "filtered"
    assert proj_export["projectFilter"] == "tallybar"
    assert "tokens" in proj_export["totals"] and "cost_usd" in proj_export["totals"]


def test_tools_tallybar_help_shows_prog_and_interactive(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = _isolated_env(home)

    proc = subprocess.run(
        [str(TOOLS_TALLYBAR), "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("usage: tallybar")
    assert "--interactive" in proc.stdout
    assert "credential prompts" in proc.stdout
    assert "--breakdown" in proc.stdout
    assert "--order" in proc.stdout
    assert "--timezone" in proc.stdout
    assert "--doctor" in proc.stdout


def test_format_cost_table_breakdown_and_order():
    export = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {
            "claude": {
                "costToday": 40.0,
                "cost7d": 180.0,
                "cost30d": 620.0,
                "burnRatePerDay": 20.0,
                "projectedMonthlyCost": 600.0,
                "modelBreakdown": [
                    {"model": "claude-sonnet-4-6", "cost": 420.0, "tokens": 4_000_000},
                    {"model": "claude-opus-4-6\x1b[31m", "cost": 200.0, "tokens": 1_000_000},
                ],
                "modelBreakdown7d": [
                    {"model": "claude-sonnet-4-6", "cost": 120.0, "tokens": 1_200_000},
                ],
                "modelBreakdown1d": [
                    {"model": "claude-sonnet-4-6", "cost": 40.0, "tokens": 400_000},
                ],
                "typeBreakdown": {
                    "30d": {
                        "input": {"tokens": 1_000_000, "cost": 3.0},
                        "output": {"tokens": 500_000, "cost": 7.5},
                        "cacheRead": {"tokens": 3_000_000, "cost": 0.9},
                        "cacheWrite": {"tokens": 500_000, "cost": 1.8},
                    },
                },
            },
            "codex": {
                "costToday": 5.0,
                "cost7d": 25.0,
                "cost30d": 110.0,
                "burnRatePerDay": 3.5,
                "projectedMonthlyCost": 105.0,
            },
        },
        "totals": {
            "cost30d": 730.0,
            "burnRatePerDay": 23.5,
            "projectedMonthlyCost": 705.0,
        },
        "history": [
            {
                "date": "2026-03-14",
                "provider": "claude",
                "tokens": 1_200_000,
                "cost_usd": 12.0,
                "models": [{"model": "claude-sonnet-4-6", "tokens": 1_200_000, "cost": 12.0}],
                "typeBreakdown": {
                    "input": {"tokens": 200_000, "cost": 0.6},
                    "output": {"tokens": 100_000, "cost": 1.5},
                    "cacheRead": {"tokens": 800_000, "cost": 0.24},
                    "cacheWrite": {"tokens": 100_000, "cost": 0.36},
                },
            },
            {
                "date": "2026-03-15",
                "provider": "codex",
                "tokens": 500_000,
                "cost_usd": 4.5,
            },
        ],
    }

    # Default output unchanged: no per-model sub-rows and no token-type columns.
    default_out = cli_format.format_cost_table(export, color=False)
    assert "claude-sonnet-4-6" not in default_out
    assert "Cache Read" not in default_out

    # Breakdown renders indented per-model sub-rows, token-type columns, and strips ANSI injection.
    plain_bd = cli_format.format_cost_table(export, color=False, breakdown=True)
    colored_bd = cli_format.format_cost_table(export, color=True, breakdown=True)
    assert not ANSI_RE.search(plain_bd)
    assert ANSI_RE.sub("", colored_bd) == plain_bd
    for col in ("Input", "Output", "Cache Read", "Cache Write"):
        assert col in plain_bd
    assert "  - claude-sonnet-4-6" in plain_bd
    assert "  - claude-opus-4-6" in plain_bd
    assert "\x1b" not in plain_bd

    # Order asc puts Codex ($110) before Claude ($620) and 2026-03-14 before 2026-03-15.
    asc_out = cli_format.format_cost_table(export, color=False, order="asc")
    desc_out = cli_format.format_cost_table(export, color=False, order="desc")
    assert asc_out.index("Codex") < asc_out.index("Claude")
    assert desc_out.index("Claude") < desc_out.index("Codex")
    asc_hist = asc_out[asc_out.index("History"):]
    desc_hist = desc_out[desc_out.index("History"):]
    assert asc_hist.index("2026-03-14") < asc_hist.index("2026-03-15")
    assert desc_hist.index("2026-03-15") < desc_hist.index("2026-03-14")

    # Fallback cleanly when breakdown=True but no provider has modelBreakdown or typeBreakdown.
    minimal = {
        "generatedAt": "2026-03-15T14:22:08-04:00",
        "providers": {"codex": {"costToday": 1.0, "cost7d": 2.0, "cost30d": 3.0}},
        "totals": {"cost30d": 3.0},
    }
    assert cli_format.format_cost_table(minimal, breakdown=True) == cli_format.format_cost_table(minimal, breakdown=False)


def test_format_cost_history_table_breakdown_and_order():
    week_res = {
        "ok": True,
        "provider": "claude",
        "mode": "week",
        "date": "2026-03-15",
        "periodStart": "2026-03-09",
        "periodEnd": "2026-03-15",
        "buckets": [
            {
                "date": "2026-03-14",
                "day": "Sat",
                "tokens": 1_000_000,
                "cost": 10.25,
                "models": [
                    {"model": "claude-sonnet-4-6", "tokens": 800_000, "cost": 8.0},
                    {"model": "claude-haiku-4-5", "tokens": 200_000, "cost": 2.25},
                ],
                "typeBreakdown": {
                    "input": {"tokens": 200_000, "cost": 0.6},
                    "output": {"tokens": 100_000, "cost": 1.5},
                    "cacheRead": {"tokens": 600_000, "cost": 0.18},
                    "cacheWrite": {"tokens": 100_000, "cost": 0.36},
                },
            },
            {
                "date": "2026-03-15",
                "day": "Sun",
                "tokens": 500_000,
                "cost": 5.0,
                "models": [],
            },
        ],
        "totalTokens": 1_500_000,
        "totalCost": 15.25,
        "models": [{"model": "claude-sonnet-4-6", "tokens": 800_000, "cost": 8.0}],
        "fromArchive": False,
        "partial": False,
    }

    default_out = cli_format.format_cost_history_table(week_res, color=False)
    assert "  - claude-sonnet-4-6" not in default_out
    assert "Cache Read" not in default_out

    plain_bd = cli_format.format_cost_history_table(week_res, color=False, breakdown=True, order="desc")
    colored_bd = cli_format.format_cost_history_table(week_res, color=True, breakdown=True, order="desc")
    assert not ANSI_RE.search(plain_bd)
    assert ANSI_RE.sub("", colored_bd) == plain_bd
    for col in ("Input", "Output", "Cache Read", "Cache Write"):
        assert col in plain_bd
    assert "  - claude-sonnet-4-6" in plain_bd
    assert "  - claude-haiku-4-5" in plain_bd
    plain_body = "\n".join(plain_bd.splitlines()[1:])
    assert plain_body.index("2026-03-15") < plain_body.index("2026-03-14")

    asc_out = cli_format.format_cost_history_table(week_res, color=False, order="asc")
    asc_body = "\n".join(asc_out.splitlines()[1:])
    assert asc_body.index("2026-03-14") < asc_body.index("2026-03-15")


def test_backend_cli_breakdown_order_timezone_and_invalid_tz(monkeypatch, capsys, tmp_path):
    from accounting import log_parsers as lpmod
    from providers import cost as costmod

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")

    # 2026-02-10T01:30:00Z is 2026-02-10 in UTC, 2026-02-09 in America/Los_Angeles.
    cache_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._CODEX_PARSE_VERSION,
        "files": {
            "/fake/session.jsonl": {
                "mtime": 1,
                "size": 100,
                "r": [
                    {
                        "t": "2026-02-10T01:30:00+00:00",
                        "m": "gpt-5",
                        "u": {"input_tokens": 1000, "output_tokens": 500, "cached_input_tokens": 200},
                    },
                    {
                        "t": "2026-02-10T05:30:00+00:00",
                        "m": "gpt-5-mini",
                        "u": {"input_tokens": 2000, "output_tokens": 300},
                    },
                ],
            }
        },
    }
    (cache_dir / "codex_logs.json").write_text(json.dumps(cache_payload))

    # 1. Invalid timezone returns exit code 2 with clear stderr error for both --cost and --cost-history.
    monkeypatch.setattr(
        sys, "argv", ["backend.py", "--cost-history", "--provider", "codex", "--timezone", "Mars/Olympus", "--format", "table"]
    )
    assert backend.main() == 2
    err = capsys.readouterr().err
    assert "invalid --timezone" in err and "Mars/Olympus" in err

    monkeypatch.setattr(
        sys, "argv", ["backend.py", "--cost-history", "--provider", "codex", "--timezone", "Mars/Olympus"]
    )
    assert backend.main() == 2
    captured = capsys.readouterr()
    assert "invalid --timezone" in captured.err
    assert json.loads(captured.out)["ok"] is False

    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost", "--timezone", "Not/AZone"])
    assert backend.main() == 2
    assert "invalid --timezone" in capsys.readouterr().err

    # 2. Valid --cost-history with --timezone UTC, --breakdown, --order desc.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backend.py",
            "--cost-history",
            "--provider",
            "codex",
            "--mode",
            "day",
            "--date",
            "2026-02-10",
            "--timezone",
            "UTC",
            "--breakdown",
            "--order",
            "desc",
            "--format",
            "table",
            "--no-color",
        ],
    )
    assert backend.main() == 0
    out = capsys.readouterr().out
    assert "5a" in out and "1a" in out
    assert out.index("5a") < out.index("1a")
    assert "  - gpt-5" in out and "  - gpt-5-mini" in out
    assert "Input" in out and "Output" in out

    # 3. Valid --cost with --from/--to, --timezone, --breakdown, --order desc (JSON & table).
    async def fake_build_snapshot(_args):
        return _load_mock_snapshot()

    monkeypatch.setattr(backend, "build_snapshot", fake_build_snapshot)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backend.py",
            "--cost",
            "--provider",
            "codex",
            "--from",
            "2026-02-09",
            "--to",
            "2026-02-11",
            "--timezone",
            "America/Los_Angeles",
            "--breakdown",
            "--order",
            "desc",
            "--format",
            "json",
        ],
    )
    assert backend.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["history"]) == 1
    assert payload["history"][0]["date"] == "2026-02-09"
    assert "models" in payload["history"][0]
    assert "typeBreakdown" in payload["history"][0]

    # 4. Omitting new flags preserves default JSON keys (no typeBreakdown/models on history rows).
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backend.py",
            "--cost",
            "--provider",
            "codex",
            "--from",
            "2026-02-09",
            "--to",
            "2026-02-11",
            "--format",
            "json",
        ],
    )
    assert backend.main() == 0
    default_payload = json.loads(capsys.readouterr().out)
    for row in default_payload["history"]:
        assert set(row.keys()) == {"date", "provider", "tokens", "cost_usd"}


# ---------------------------------------------------------------------------
# --doctor diagnostic mode tests
# ---------------------------------------------------------------------------


def test_format_doctor_table_sections_alignment_and_sanitization():
    report = {
        "ok": False,
        "timestamp": "2026-03-15T14:22:08-04:00",
        "version": "TallyBar 0.2.1 (commit abc1234)",
        "systemTools": [
            {"name": "python", "label": "Python", "status": "pass", "detail": "3.12.16", "hint": ""},
            {
                "name": "gi",
                "label": "PyGObject (gi)",
                "status": "warn",
                "detail": "not installed",
                "hint": "Install python3-gi",
            },
        ],
        "keyringAndBrowsers": [
            {
                "name": "keyring",
                "label": "Keyring",
                "status": "warn",
                "detail": "KWallet is locked",
                "hint": "Unlock KWallet or rerun with --interactive.",
            },
            {
                "name": "browsers",
                "label": "Browser profiles",
                "status": "pass",
                "detail": "1 profile(s), 2 matched cookie(s)",
                "hint": "",
            },
        ],
        "providers": [
            {
                "name": "claude",
                "label": "Claude",
                "status": "pass",
                "detail": "ok (Max)",
                "hint": "",
            },
            {
                "name": "codex",
                "label": "Codex",
                "status": "fail",
                "detail": "\x1b]0;evil\x07cookie decrypt failed\x08",
                "hint": "\x1b[31mUnlock keyring\x1b[0m",
            },
        ],
        "integrations": [
            {
                "name": "claudeStatusline",
                "label": "Claude Code statusLine",
                "status": "pass",
                "detail": "active",
                "hint": "",
            },
        ],
        "pricing": [
            {
                "name": "pricing_catalog",
                "label": "Pricing catalog",
                "status": "warn",
                "detail": "cached (10d old)",
                "hint": "Run an online refresh.",
            },
        ],
        "summary": {"pass": 3, "warn": 3, "fail": 1},
        "fatal": "\x1b]0;pwn\x07RuntimeError: boom\r\n",
    }

    plain = cli_format.format_doctor_table(report, color=False)
    colored = cli_format.format_doctor_table(report, color=True)

    _assert_no_terminal_controls(plain, allow_newlines=True)
    assert ANSI_RE.search(colored)
    assert ANSI_RE.sub("", colored) == plain

    assert plain.splitlines()[0].startswith("TallyBar Doctor — 2026-03-15 ")
    assert "(blocking issues found)" in plain.splitlines()[0]
    for heading in (
        "System Tools",
        "Keyring and Browsers",
        "Providers",
        "Integrations",
        "Pricing",
        "[PASS]",
        "[WARN]",
        "[FAIL]",
        "Unlock KWallet or rerun with --interactive.",
        "cookie decrypt failed — Unlock keyring",
        "Summary: 3 pass, 3 warn, 1 fail",
        "Fatal: RuntimeError: boom",
    ):
        assert heading in plain

    assert cli_format.format_doctor_table({}, color=False) == "No diagnostic report available."


def test_backend_doctor_json_table_and_provider_filter(monkeypatch, capsys):
    async def _fake_build_snapshot(args):
        providers = {
            "claude": {"label": "Claude", "status": "ok", "tier": "Max", "source": "browser-api", "message": ""},
            "codex": {"label": "Codex", "status": "missing-cli", "source": "json-rpc", "message": "Codex CLI not installed"},
        }
        return {
            "ok": True,
            "timestamp": "2026-03-15T14:22:08-04:00",
            "providers": providers,
            "diagnostics": {
                "browser": {
                    "activeKeyring": "KWallet",
                    "keyring": {"status": "ok", "message": ""},
                    "kwallet": {"status": "ok", "message": ""},
                    "availableProfiles": [{"id": "chrome:Default"}],
                    "selectedProfile": "",
                    "matchedCookies": 2,
                    "stores": [],
                },
                "integrations": {
                    "claudeStatusline": {"status": "active", "configured": True},
                    "antigravityCliStatusline": {"status": "not-configured", "configured": False},
                },
                "pricing_catalog": "built-in",
            },
            "config": {"providers": ["claude", "codex"]},
        }

    monkeypatch.setattr(backend, "build_snapshot", _fake_build_snapshot)

    # JSON output with --no-network
    monkeypatch.setattr(sys, "argv", ["backend.py", "--doctor", "--no-network", "--format", "json"])
    rc = backend.main()
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["options"]["noNetwork"] is True
    assert {item["name"] for item in payload["systemTools"]} >= {
        "python", "gi", "libcrypto", "notify-send", "busctl", "secret-tool", "lsof", "codex", "agy", "antigravity"
    }
    assert [p["name"] for p in payload["providers"]] == ["claude", "codex"]

    # --provider filtering restricts providers section
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--doctor", "--no-network", "--provider", "claude", "--format", "json"],
    )
    rc = backend.main()
    assert rc == 0
    filtered = json.loads(capsys.readouterr().out)
    assert filtered["options"]["provider"] == "claude"
    assert [p["name"] for p in filtered["providers"]] == ["claude"]

    # Table output
    monkeypatch.setattr(sys, "argv", ["backend.py", "--doctor", "--no-network", "--format", "table", "--no-color"])
    rc = backend.main()
    assert rc == 0
    table_out = capsys.readouterr().out
    assert "System Tools" in table_out
    assert "Keyring and Browsers" in table_out
    assert "Providers" in table_out
    assert "Integrations" in table_out
    assert "Pricing" in table_out
    assert "Summary:" in table_out


def test_backend_doctor_rejects_unsupported_formats_and_conflicting_modes(monkeypatch, capsys):
    for bad_fmt in ("csv", "statusline", "waybar"):
        monkeypatch.setattr(sys, "argv", ["backend.py", "--doctor", "--format", bad_fmt])
        rc = backend.main()
        assert rc == 2
        assert "--doctor supports only --format json or table" in capsys.readouterr().err

    for conflict in (
        ["--doctor", "--once"],
        ["--doctor", "--cached"],
        ["--doctor", "--cost"],
        ["--doctor", "--blocks"],
        ["--doctor", "--watch"],
        ["--doctor", "--cost-history"],
    ):
        monkeypatch.setattr(sys, "argv", ["backend.py", *conflict])
        rc = backend.main()
        assert rc == 2
        err = capsys.readouterr().err
        assert "conflicting mode flags" in err
        assert "--doctor" in err


def test_backend_doctor_preserves_snapshot_and_notify_state(tmp_path, monkeypatch, capsys):
    tb_dir = tmp_path / ".tallybar"
    tb_dir.mkdir(parents=True, exist_ok=True)
    snap_path = tb_dir / "last_snapshot.json"
    notify_path = tb_dir / "notify_state.json"

    original_snap = json.dumps({"ok": True, "timestamp": "2026-01-01T00:00:00Z", "providers": {}})
    original_notify = json.dumps({"claude": {"80": "2026-01-01T00:00:00Z"}})
    snap_path.write_text(original_snap, encoding="utf-8")
    notify_path.write_text(original_notify, encoding="utf-8")

    monkeypatch.setattr(backend, "SNAPSHOT_PATH", snap_path)
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", notify_path)

    async def _fake_build_snapshot(args):
        return {
            "ok": True,
            "timestamp": "2026-03-15T14:22:08-04:00",
            "providers": {
                "claude": {"label": "Claude", "status": "ok", "tier": "Max", "limits": [{"label": "Session", "percent": 95}]},
            },
            "diagnostics": {"pricing_catalog": "built-in"},
            "config": {"providers": ["claude"]},
        }

    monkeypatch.setattr(backend, "build_snapshot", _fake_build_snapshot)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--doctor", "--no-network", "--format", "json"])
    rc = backend.main()
    assert rc == 0
    _ = json.loads(capsys.readouterr().out)

    # Read-only guarantee: neither cache file is modified
    assert snap_path.read_text(encoding="utf-8") == original_snap
    assert notify_path.read_text(encoding="utf-8") == original_notify


def test_backend_doctor_locked_keyring_background_and_fatal_scrubbing(monkeypatch, capsys):
    # Locked keyring in --background mode reports warn with unlock hint, exit 0
    async def _locked_snapshot(args):
        assert args.background is True
        return {
            "ok": True,
            "timestamp": "2026-03-15T14:22:08-04:00",
            "providers": {
                "claude": {"label": "Claude", "status": "wallet-locked", "message": "KWallet is locked"},
            },
            "diagnostics": {
                "browser": {
                    "activeKeyring": "",
                    "kwallet": {"status": "wallet-locked", "locked": True, "message": "KWallet locked"},
                    "secretService": {"status": "unavailable", "locked": False, "message": ""},
                    "keyring": {"status": "wallet-locked", "locked": True, "message": "KWallet locked"},
                    "availableProfiles": [{"id": "chrome:Default"}],
                    "selectedProfile": "",
                    "matchedCookies": 0,
                    "stores": [],
                },
                "pricing_catalog": "built-in",
            },
            "config": {"providers": ["claude"]},
        }

    monkeypatch.setattr(backend, "build_snapshot", _locked_snapshot)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--doctor", "--background", "--no-network", "--format", "json"])
    rc = backend.main()
    assert rc == 0
    locked_report = json.loads(capsys.readouterr().out)
    kr_item = next(item for item in locked_report["keyringAndBrowsers"] if item["name"] == "keyring")
    assert kr_item["status"] == "warn"
    assert "unlock" in kr_item["hint"].lower()

    # Fatal snapshot error scrubs credentials and returns exit code 3
    async def _exploding_snapshot(args):
        raise RuntimeError("boom Authorization: Bearer sk-ant-secret1234567890")

    monkeypatch.setattr(backend, "build_snapshot", _exploding_snapshot)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--doctor", "--no-network", "--format", "json"])
    rc = backend.main()
    assert rc == 3
    fatal_report = json.loads(capsys.readouterr().out)
    assert fatal_report["ok"] is False
    assert "fatal" in fatal_report
    assert "sk-ant-secret1234567890" not in fatal_report["fatal"]


def test_tools_tallybar_doctor_defaults_to_table_and_background(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = _isolated_env(home)

    proc = subprocess.run(
        [str(TOOLS_TALLYBAR), "--doctor", "--no-network"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert not ANSI_RE.search(proc.stdout)
    assert "TallyBar Doctor" in proc.stdout
    assert "System Tools" in proc.stdout
    assert "Keyring and Browsers" in proc.stdout
    assert "Providers" in proc.stdout
    assert "Integrations" in proc.stdout
    assert "Pricing" in proc.stdout
    # Must not create last_snapshot.json or notify_state.json
    assert not (home / ".tallybar" / "last_snapshot.json").exists()
    assert not (home / ".tallybar" / "notify_state.json").exists()

    # Explicit --format json works through tools/tallybar and enables --background by default
    proc_json = subprocess.run(
        [str(TOOLS_TALLYBAR), "--doctor", "--no-network", "--format", "json"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc_json.returncode == 0, proc_json.stderr
    data = json.loads(proc_json.stdout)
    assert data["ok"] is True
    assert data["options"]["background"] is True
    assert data["options"]["noNetwork"] is True


# ---------------------------------------------------------------------------
# Display-projection parity across table, statusline, and Waybar
# ---------------------------------------------------------------------------


def test_cli_skips_idle_claude_session_row_for_active_weekly():
    now = dt.datetime(2026, 3, 15, 12, 0, 0, tzinfo=dt.UTC)
    snap = {
        "ok": True,
        "timestamp": now.isoformat(),
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "tier": "Max",
                "limits": [
                    {
                        "label": "Session",
                        "percent": 0.0,
                        "reset": "Starts with your next message",
                        "unit": "%",
                        "idle": True,
                    },
                    {
                        "label": "Weekly",
                        "percent": 42.0,
                        "reset": "Resets in 9d 0h",
                        "resetAt": (now + dt.timedelta(days=2, hours=5)).isoformat(),
                        "unit": "%",
                        "isExtraUsage": False,
                    },
                    {
                        "label": "Extra usage",
                        "percent": 95.0,
                        "reset": "Monthly credit pool",
                        "unit": "usd",
                        "isExtraUsage": True,
                    },
                ],
            },
        },
        "diagnostics": {},
    }

    status = cli_format.format_statusline(snap, color=False, now=now)
    assert "Claude 42%" in status
    assert "Claude 0%" not in status

    table = cli_format.format_table(snap, color=False, now=now)
    assert "42%" in table
    assert "in 2d 5h" in table
    assert "Starts with your next message" not in table

    wb = json.loads(cli_format.format_waybar(snap, now=now))
    assert "Claude 42%" in wb["text"]
    assert wb["percentage"] == 42
    assert wb["class"] == "ok"
    assert "in 2d 5h" in wb["tooltip"]


def test_cli_99_6_rounding_used_remaining_and_waybar():
    snap = {
        "ok": True,
        "timestamp": "2026-03-15T12:00:00Z",
        "config": {"usageDisplayMode": "used"},
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "tier": "Max",
                "limits": [{"label": "Session", "percent": 99.6, "reset": "Resets in 1h 0m"}],
            },
        },
        "diagnostics": {},
    }

    # Used mode: 99.6% caps at 99% and Waybar percentage is 99 (never 100).
    assert "99%" in cli_format.format_table(snap, color=False)
    assert "100%" not in cli_format.format_table(snap, color=False)
    assert "Claude 99%" in cli_format.format_statusline(snap, color=False)
    wb_used = json.loads(cli_format.format_waybar(snap))
    assert "Claude 99%" in wb_used["text"]
    assert wb_used["percentage"] == 99
    assert wb_used["class"] == "critical"

    # Remaining mode: 99.6% used -> 1% left (never 0% left), still red/critical from used pressure.
    snap["config"]["usageDisplayMode"] = "remaining"
    table_rem_plain = cli_format.format_table(snap, color=False)
    table_rem_color = cli_format.format_table(snap, color=True)
    assert "1%" in table_rem_plain
    assert "0%" not in table_rem_plain
    assert "\x1b[31m1%\x1b[0m" in table_rem_color

    status_rem_plain = cli_format.format_statusline(snap, color=False)
    status_rem_color = cli_format.format_statusline(snap, color=True)
    assert "Claude 1%" in status_rem_plain
    assert "\x1b[31m1%\x1b[0m" in status_rem_color

    wb_rem = json.loads(cli_format.format_waybar(snap))
    assert "Claude 1%" in wb_rem["text"]
    assert wb_rem["percentage"] == 99
    assert wb_rem["class"] == "critical"


def test_cli_live_reset_at_recomputation_and_non_countdown_preservation():
    t0 = dt.datetime(2026, 3, 15, 12, 0, 0, tzinfo=dt.UTC)
    reset_at = (t0 + dt.timedelta(hours=2, minutes=5)).isoformat()
    snap = {
        "ok": True,
        "timestamp": t0.isoformat(),
        "providers": {
            "codex": {
                "label": "Codex",
                "status": "ok",
                "tier": "Plus",
                "limits": [
                    {"label": "Session", "percent": 34.0, "reset": "Resets in 9h 0m", "resetAt": reset_at},
                ],
            },
            "gemini": {
                "label": "Gemini",
                "status": "ok",
                "tier": "Pro",
                "limits": [
                    {"label": "Daily", "percent": 22.0, "reset": "Monthly credit pool", "resetAt": reset_at},
                ],
            },
        },
        "diagnostics": {},
    }

    # Rendered at t0: Codex updates live to 2h 5m, Gemini preserves non-countdown text.
    table_t0 = cli_format.format_table(snap, color=False, now=t0)
    assert "in 2h 5m" in table_t0
    assert "in 9h 0m" not in table_t0
    assert "Monthly credit pool" in table_t0

    # Rendered 1 hour later: countdown drops to 1h 5m.
    table_t1 = cli_format.format_table(snap, color=False, now=t0 + dt.timedelta(hours=1))
    assert "in 1h 5m" in table_t1

    # Rendered past deadline: shows Reset due.
    table_past = cli_format.format_table(snap, color=False, now=t0 + dt.timedelta(hours=3))
    assert "Reset due" in table_past
    assert "Monthly credit pool" in table_past


def test_cli_remaining_mode_preserves_warning_and_critical_thresholds():
    snap = {
        "ok": True,
        "timestamp": "2026-03-15T12:00:00Z",
        "config": {"usageDisplayMode": "remaining"},
        "providers": {
            "codex": {
                "label": "Codex",
                "status": "ok",
                "tier": "Plus",
                "limits": [{"label": "Session", "percent": 80.0, "reset": "Resets in 1h"}],
            },
            "claude": {
                "label": "Claude",
                "status": "ok",
                "tier": "Max",
                "limits": [{"label": "Session", "percent": 20.0, "reset": "Resets in 2h"}],
            },
        },
        "diagnostics": {},
    }

    colored_table = cli_format.format_table(snap, color=True)
    # 80% used -> 20% remaining, still yellow (\x1b[33m).
    assert "\x1b[33m20%\x1b[0m" in colored_table
    # 20% used -> 80% remaining, still green (\x1b[32m).
    assert "\x1b[32m80%\x1b[0m" in colored_table

    colored_status = cli_format.format_statusline(snap, color=True)
    assert "Codex \x1b[33m20%\x1b[0m" in colored_status
    assert "Claude \x1b[32m80%\x1b[0m" in colored_status

    wb = json.loads(cli_format.format_waybar(snap))
    assert wb["class"] == "warning"
    assert "Codex 20%" in wb["text"]
    assert "Claude 80%" in wb["text"]
    assert wb["percentage"] == 80


def test_cli_active_incident_surfaces_and_sanitizes_across_table_statusline_waybar():
    snap = {
        "ok": True,
        "timestamp": "2026-03-15T12:00:00Z",
        "providers": {
            "claude": {
                "label": "Claude",
                "status": "ok",
                "tier": "Max",
                "limits": [{"label": "Session", "percent": 25.0, "reset": "Resets in 2h"}],
                "incident": {
                    "title": "\x1b]0;evil\x07Elevated <API> & error rates\r\x08",
                    "severity": "major",
                },
            },
        },
        "diagnostics": {},
    }

    plain_table = cli_format.format_table(snap, color=False)
    colored_table = cli_format.format_table(snap, color=True)
    _assert_no_terminal_controls(plain_table, allow_newlines=True)
    assert ANSI_RE.sub("", colored_table) == plain_table
    assert "ok (incident: Elevated <API> & error rates)" in plain_table
    assert "\x1b[33mok (incident: Elevated <API> & error rates)\x1b[0m" in colored_table

    plain_status = cli_format.format_statusline(snap, color=False)
    colored_status = cli_format.format_statusline(snap, color=True)
    _assert_no_terminal_controls(plain_status, allow_newlines=False)
    assert ANSI_RE.sub("", colored_status) == plain_status
    assert "Claude 25% (incident)" in plain_status
    assert "\x1b[33m25% (incident)\x1b[0m" in colored_status

    raw_wb = cli_format.format_waybar(snap)
    assert "\n" not in raw_wb
    _assert_no_terminal_controls(raw_wb, allow_newlines=False)
    wb = json.loads(raw_wb)
    assert wb["class"] == "warning"
    assert "Claude 25% (incident)" in wb["text"]
    assert "Elevated &lt;API&gt; &amp; error rates" in wb["tooltip"]

    # High quota pressure + active incident stays critical (at least warning).
    snap["providers"]["claude"]["limits"][0]["percent"] = 95.0
    wb_crit = json.loads(cli_format.format_waybar(snap))
    assert wb_crit["class"] == "critical"
    assert "\x1b[31m95% (incident)\x1b[0m" in cli_format.format_statusline(snap, color=True)

    # Whitespace-only incident title is ignored.
    snap["providers"]["claude"]["limits"][0]["percent"] = 25.0
    snap["providers"]["claude"]["incident"] = {"title": "   "}
    assert "incident" not in cli_format.format_table(snap, color=False)
    assert "incident" not in cli_format.format_statusline(snap, color=False)
    assert json.loads(cli_format.format_waybar(snap))["class"] == "ok"


