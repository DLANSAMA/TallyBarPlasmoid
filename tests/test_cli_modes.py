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

    monkeypatch.setattr(sys, "argv", ["backend.py", "--cost", "--format", "table"])
    assert backend.main() == 2
    assert "supports only --format json or csv" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["backend.py", "--watch", "5"])
    with pytest.raises(SystemExit) as excinfo:
        backend.main()
    assert excinfo.value.code == 2
    assert "at least 10 seconds" in capsys.readouterr().err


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
