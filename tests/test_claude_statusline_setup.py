"""Tests for packaged claude_statusline.py, --chain forwarding, read-only diagnostics,
explicit --install-claude-statusline / --remove-claude-statusline CLI flags, and QML wiring.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import backend
import claude_statusline
import io_helpers
import providers.claude as claude_mod

REPO_ROOT = Path(__file__).parent.parent
PACKAGED_SCRIPT = REPO_ROOT / "io.github.dlansama.tallybar" / "contents" / "code" / "claude_statusline.py"
WRAPPER_SCRIPT = REPO_ROOT / "integrations" / "claude_code" / "statusline_capture.py"
UI_DIR = REPO_ROOT / "io.github.dlansama.tallybar" / "contents" / "ui"


def test_claude_statusline_reuses_io_helpers_atomic_write():
    assert claude_statusline.atomic_write_text is io_helpers.atomic_write_text


def test_packaged_script_captures_all_three_windows(tmp_path):
    resets = int(dt.datetime.now(dt.timezone.utc).timestamp()) + 3600
    payload = {
        "rate_limits": {
            "five_hour": {"used_percentage": 22.5, "resets_at": resets},
            "seven_day": {"used_percentage": 61.0, "resets_at": resets + 86400},
            "spend_limit": {"used_percentage": 115.0, "resets_at": resets + 172800},
        }
    }
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    proc = subprocess.run(
        [sys.executable, str(PACKAGED_SCRIPT)],
        input=json.dumps(payload),
        text=True,
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0
    assert "5h 22%" in proc.stdout or "5h 23%" in proc.stdout
    assert "7d 61%" in proc.stdout
    assert "$ 115%" in proc.stdout

    state_file = tmp_path / ".tallybar" / "claude_statusline.json"
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert "capturedAt" in saved
    assert set(saved["rateLimits"]) == {"five_hour", "seven_day", "spend_limit"}
    assert saved["rateLimits"]["five_hour"]["usedPercent"] == 22.5
    assert saved["rateLimits"]["seven_day"]["usedPercent"] == 61.0
    assert saved["rateLimits"]["spend_limit"]["usedPercent"] == 115.0


def test_packaged_script_exits_zero_on_malformed_input(tmp_path):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    for bad_input in ("", "{not valid json", "[]", "null", '{"rate_limits": "bad"}'):
        proc = subprocess.run(
            [sys.executable, str(PACKAGED_SCRIPT)],
            input=bad_input,
            text=True,
            env=env,
            capture_output=True,
            timeout=30,
        )
        assert proc.returncode == 0
        assert proc.stdout.strip() != ""
    assert not (tmp_path / ".tallybar" / "claude_statusline.json").exists()


def test_packaged_script_chains_existing_command_without_losing_stdin(tmp_path):
    resets = int(dt.datetime.now(dt.timezone.utc).timestamp()) + 3600
    payload = {
        "session_id": "abc-123",
        "rate_limits": {
            "five_hour": {"used_percentage": 48.0, "resets_at": resets},
        },
    }
    raw_payload = json.dumps(payload)
    chained_script = tmp_path / "custom_status.py"
    chained_script.write_text(
        "import json, sys\n"
        "data = json.loads(sys.stdin.read())\n"
        "print('CUSTOM:' + data['session_id'] + ':' + str(int(data['rate_limits']['five_hour']['used_percentage'])))\n",
        encoding="utf-8",
    )
    chain_cmd = f"{sys.executable} {chained_script}"
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    proc = subprocess.run(
        [sys.executable, str(PACKAGED_SCRIPT), "--chain", chain_cmd],
        input=raw_payload,
        text=True,
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "CUSTOM:abc-123:48"

    saved = json.loads((tmp_path / ".tallybar" / "claude_statusline.json").read_text(encoding="utf-8"))
    assert saved["rateLimits"]["five_hour"]["usedPercent"] == 48.0


def test_chained_command_failure_still_exits_zero_and_captures(tmp_path):
    resets = int(dt.datetime.now(dt.timezone.utc).timestamp()) + 3600
    payload = {"rate_limits": {"five_hour": {"used_percentage": 19.0, "resets_at": resets}}}
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    proc = subprocess.run(
        [sys.executable, str(PACKAGED_SCRIPT), "--chain", f"{sys.executable} -c 'import sys; sys.exit(1)'"],
        input=json.dumps(payload),
        text=True,
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0
    assert "5h 19%" in proc.stdout
    saved = json.loads((tmp_path / ".tallybar" / "claude_statusline.json").read_text(encoding="utf-8"))
    assert saved["rateLimits"]["five_hour"]["usedPercent"] == 19.0


def test_wrapper_script_delegates_chain_flag(tmp_path):
    resets = int(dt.datetime.now(dt.timezone.utc).timestamp()) + 3600
    payload = {"rate_limits": {"five_hour": {"used_percentage": 55.0, "resets_at": resets}}}
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    proc = subprocess.run(
        [sys.executable, str(WRAPPER_SCRIPT), "--chain", f"{sys.executable} -c 'print(\"WRAPPER_OK\")'"],
        input=json.dumps(payload),
        text=True,
        env=env,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "WRAPPER_OK"
    assert (tmp_path / ".tallybar" / "claude_statusline.json").is_file()


def test_install_and_remove_preserve_unrelated_keys_and_create_backup(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    original = {"theme": "dark", "permissions": {"allow": ["Bash(ls)"]}}
    settings.write_text(json.dumps(original, indent=2), encoding="utf-8")

    # Install without prior statusLine
    diag = claude_statusline.install_claude_statusline(
        settings_path=settings,
        state_path=tmp_path / "capture.json",
        script_path=PACKAGED_SCRIPT,
    )
    assert diag["configured"] is True
    assert diag["hasExistingCustom"] is False
    assert diag["scriptPath"] == str(PACKAGED_SCRIPT.resolve())

    bak = settings.with_name("settings.json.bak")
    assert bak.is_file()
    assert json.loads(bak.read_text(encoding="utf-8")) == original

    updated = json.loads(settings.read_text(encoding="utf-8"))
    assert updated["theme"] == "dark"
    assert updated["permissions"] == {"allow": ["Bash(ls)"]}
    assert updated["statusLine"]["type"] == "command"
    assert "claude_statusline.py" in updated["statusLine"]["command"]
    assert "--chain" not in updated["statusLine"]["command"]

    # Remove cleanly restores absence of statusLine and keeps unrelated keys
    diag_after = claude_statusline.remove_claude_statusline(
        settings_path=settings,
        state_path=tmp_path / "capture.json",
        script_path=PACKAGED_SCRIPT,
    )
    assert diag_after["configured"] is False
    cleaned = json.loads(settings.read_text(encoding="utf-8"))
    assert "statusLine" not in cleaned
    assert cleaned["theme"] == "dark"
    assert cleaned["permissions"] == {"allow": ["Bash(ls)"]}


def test_install_chains_existing_custom_statusline_and_remove_restores_it(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    custom_cmd = "/usr/local/bin/my-statusline --color=always"
    settings.write_text(json.dumps({
        "model": "sonnet",
        "statusLine": {"type": "command", "command": custom_cmd},
    }), encoding="utf-8")

    before = claude_statusline.inspect_claude_statusline(
        settings_path=settings,
        state_path=tmp_path / "capture.json",
        script_path=PACKAGED_SCRIPT,
    )
    assert before["configured"] is False
    assert before["hasExistingCustom"] is True
    assert before["existingCommand"] == custom_cmd

    installed = claude_statusline.install_claude_statusline(
        settings_path=settings,
        state_path=tmp_path / "capture.json",
        script_path=PACKAGED_SCRIPT,
    )
    assert installed["configured"] is True
    assert installed["hasExistingCustom"] is True
    assert installed["existingCommand"] == custom_cmd

    written = json.loads(settings.read_text(encoding="utf-8"))
    assert written["model"] == "sonnet"
    assert "--chain" in written["statusLine"]["command"]
    assert claude_statusline.extract_chained_command(written["statusLine"]["command"]) == custom_cmd

    # Re-installing must not double-wrap TallyBar
    claude_statusline.install_claude_statusline(
        settings_path=settings,
        state_path=tmp_path / "capture.json",
        script_path=PACKAGED_SCRIPT,
    )
    rewritten = json.loads(settings.read_text(encoding="utf-8"))
    assert claude_statusline.extract_chained_command(rewritten["statusLine"]["command"]) == custom_cmd

    # Removing restores the original custom command verbatim
    removed = claude_statusline.remove_claude_statusline(
        settings_path=settings,
        state_path=tmp_path / "capture.json",
        script_path=PACKAGED_SCRIPT,
    )
    assert removed["configured"] is False
    assert removed["hasExistingCustom"] is True
    restored = json.loads(settings.read_text(encoding="utf-8"))
    assert restored["model"] == "sonnet"
    assert restored["statusLine"] == {"type": "command", "command": custom_cmd}


def test_install_refuses_corrupt_settings_json(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{corrupt json", encoding="utf-8")

    with pytest.raises(ValueError):
        claude_statusline.install_claude_statusline(settings_path=settings)
    assert settings.read_text(encoding="utf-8") == "{corrupt json"


def test_inspect_scrubs_credentials_in_existing_command(tmp_path):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({
        "statusLine": {
            "type": "command",
            "command": "curl -H 'Authorization: Bearer sk-ant-secret1234567890' https://example.com",
        }
    }), encoding="utf-8")

    diag = claude_statusline.inspect_claude_statusline(settings_path=settings)
    assert diag["configured"] is False
    assert diag["hasExistingCustom"] is True
    assert "sk-ant-secret1234567890" not in diag["existingCommand"]


def test_backend_cli_install_and_remove_flags(tmp_path, monkeypatch, capsys):
    settings = tmp_path / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"keepMe": True}), encoding="utf-8")
    monkeypatch.setattr(claude_statusline, "CLAUDE_SETTINGS_PATH", settings)

    monkeypatch.setattr(sys, "argv", ["backend.py", "--install-claude-statusline"])
    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["claudeStatusLine"]["configured"] is True
    assert settings.with_name("settings.json.bak").is_file()

    monkeypatch.setattr(sys, "argv", ["backend.py", "--remove-claude-statusline"])
    assert backend.main() == 0
    out_rm = json.loads(capsys.readouterr().out)
    assert out_rm["ok"] is True
    assert out_rm["claudeStatusLine"]["configured"] is False
    assert json.loads(settings.read_text(encoding="utf-8")) == {"keepMe": True}


@pytest.mark.asyncio
async def test_build_snapshot_exposes_claude_statusline_and_never_writes_settings(tmp_path, monkeypatch):
    settings = tmp_path / ".claude" / "settings.json"
    monkeypatch.setattr(claude_statusline, "CLAUDE_SETTINGS_PATH", settings)

    captured_at = dt.datetime.now(dt.timezone.utc).isoformat()
    claude_mod.CLAUDE_STATUSLINE_PATH.write_text(json.dumps({
        "capturedAt": captured_at,
        "rateLimits": {"five_hour": {"usedPercent": 10.0, "resetsAt": dt.datetime.now(dt.timezone.utc).timestamp() + 3600}},
    }), encoding="utf-8")

    args = MagicMock()
    args.no_network = True
    args.timeout = 0.5
    args.cost = False
    args.provider = None

    async def noop(*a, **k):
        return {"status": "ok", "label": "X", "limits": []}

    with patch("backend.load_config", return_value={}), \
         patch("backend.load_snapshot", return_value={}), \
         patch("backend.collect_browser_sessions", return_value=([], {"kwallet": {"status": "ok"}})), \
         patch("backend.run_threaded_provider", side_effect=noop), \
         patch("backend.run_codex_rpc", side_effect=noop), \
         patch("backend.compute_local_cost_summaries", side_effect=lambda deadline=None: {}), \
         patch("pricing_data.refresh_pricing", noop):
        snap = await backend.build_snapshot(args)

    # Read-only: ~/.claude/settings.json must NOT be created during --once refresh
    assert not settings.exists()
    sl = snap["diagnostics"]["claudeStatusLine"]
    assert sl["configured"] is False
    assert sl["hasExistingCustom"] is False
    assert sl["lastCapturedAt"] == captured_at
    assert sl["scriptPath"] == str(PACKAGED_SCRIPT.resolve())


def test_empty_state_compact_height_mirrors_statusline_setup_button():
    full = (UI_DIR / "FullRepresentation.qml").read_text(encoding="utf-8")
    m = re.search(r"function emptyStateCompactHeight\(\)\s*\{(.*?)\n    \}", full, re.S)
    assert m, "emptyStateCompactHeight() not found"
    body = m.group(1)
    assert "emptyStateShowsStatusLineSetup()" in body
    empty = (UI_DIR / "components" / "EmptyStateSection.qml").read_text(encoding="utf-8")
    assert "emptyStateShowsStatusLineSetup()" in empty
    assert "openSettingsToStatusLine()" in empty
    assert 'i18n("Set up statusLine fallback")' in empty
