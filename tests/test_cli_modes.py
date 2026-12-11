"""Tests for cli_format.py, backend.py CLI modes/--watch, tools/tallybar, and Makefile CLI targets."""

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
