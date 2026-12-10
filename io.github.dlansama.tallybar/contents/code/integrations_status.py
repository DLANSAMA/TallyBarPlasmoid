"""Read-only probe for optional statusLine capture hooks.

Inspects the user's Claude Code and Antigravity CLI settings files and capture outputs
without ever modifying external files, reporting each hook's status and a copyable JSON
configuration snippet for SettingsPopout.qml.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import providers.claude as claude_provider
import providers.cost as cost_provider

CLAUDE_SETTINGS_PATH = Path.home() / ".claude" / "settings.json"
ANTIGRAVITY_CLI_SETTINGS_PATH = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"

ANTIGRAVITY_CLI_STALE_AFTER_SECONDS = 24 * 3600

_CLAUDE_SCRIPT_NAME = "statusline_capture.py"
_ANTIGRAVITY_SCRIPT_NAME = "cli_statusline_capture.py"
_CLAUDE_DEFAULT_CMD = "/path/to/TallyBarPlasmoid/integrations/claude_code/statusline_capture.py"
_ANTIGRAVITY_DEFAULT_CMD = "/path/to/TallyBarPlasmoid/integrations/antigravity_cli/cli_statusline_capture.py"


def _repo_integration_command(relative_parts: tuple[str, ...], fallback: str) -> str:
    """Resolve the local checkout's integration script path if present, else the README placeholder."""
    try:
        candidate = Path(__file__).resolve().parents[3].joinpath(*relative_parts)
        if candidate.is_file():
            return str(candidate)
    except (OSError, IndexError):
        pass
    return fallback


def _statusline_snippet(command: str) -> str:
    return json.dumps(
        {
            "statusLine": {
                "type": "command",
                "command": command,
            }
        },
        indent=2,
    )


def _settings_configures_script(settings_path: Path, script_name: str) -> bool:
    """True when ``settings_path`` is readable JSON whose ``statusLine`` references ``script_name``."""
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    sl = data.get("statusLine")
    if isinstance(sl, str):
        return script_name in sl
    if isinstance(sl, dict):
        cmd = sl.get("command")
        return isinstance(cmd, str) and script_name in cmd
    return False


def _parse_iso_utc(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=dt.UTC)


def _probe_claude_statusline(now: dt.datetime) -> dict[str, Any]:
    configured = _settings_configures_script(CLAUDE_SETTINGS_PATH, _CLAUDE_SCRIPT_NAME)
    capture_path = claude_provider.CLAUDE_STATUSLINE_PATH
    capture = claude_provider.load_claude_statusline(capture_path)
    captured_at: str | None = None
    age_seconds: int | None = None
    status = "configured-waiting" if configured else "not-configured"

    if isinstance(capture, dict):
        ts = _parse_iso_utc(capture.get("capturedAt"))
        if ts is not None:
            captured_at = ts.astimezone().isoformat(timespec="seconds")
            age = (now - ts).total_seconds()
            age_seconds = max(0, int(age))
            rows = claude_provider.claude_statusline_limits(capture, now)
            if rows and -60 <= age <= claude_provider.STATUSLINE_STALE_AFTER_SECONDS:
                status = "active"
            else:
                status = "stale"
        else:
            status = "stale"

    cmd = _repo_integration_command(("integrations", "claude_code", _CLAUDE_SCRIPT_NAME), _CLAUDE_DEFAULT_CMD)
    return {
        "status": status,
        "configured": configured,
        "capturedAt": captured_at,
        "ageSeconds": age_seconds,
        "settingsPath": "~/.claude/settings.json",
        "snippet": _statusline_snippet(cmd),
    }


def _probe_antigravity_cli_statusline(now: dt.datetime) -> dict[str, Any]:
    configured = _settings_configures_script(ANTIGRAVITY_CLI_SETTINGS_PATH, _ANTIGRAVITY_SCRIPT_NAME)
    usage_path = cost_provider.ANTIGRAVITY_CLI_USAGE_PATH
    captured_at: str | None = None
    age_seconds: int | None = None
    status = "configured-waiting" if configured else "not-configured"

    try:
        if usage_path.is_file():
            raw = json.loads(usage_path.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else None
            if isinstance(entries, dict) and entries:
                mtime = dt.datetime.fromtimestamp(usage_path.stat().st_mtime, tz=dt.UTC)
                captured_at = mtime.astimezone().isoformat(timespec="seconds")
                age = (now - mtime).total_seconds()
                age_seconds = max(0, int(age))
                status = "active" if -60 <= age <= ANTIGRAVITY_CLI_STALE_AFTER_SECONDS else "stale"
    except (OSError, ValueError):
        pass

    cmd = _repo_integration_command(("integrations", "antigravity_cli", _ANTIGRAVITY_SCRIPT_NAME), _ANTIGRAVITY_DEFAULT_CMD)
    return {
        "status": status,
        "configured": configured,
        "capturedAt": captured_at,
        "ageSeconds": age_seconds,
        "settingsPath": "~/.gemini/antigravity-cli/settings.json",
        "snippet": _statusline_snippet(cmd),
    }


def probe_integrations_status(now: dt.datetime | None = None) -> dict[str, dict[str, Any]]:
    """Read-only status of the optional Claude Code and Antigravity CLI statusLine hooks."""
    current = now or dt.datetime.now(dt.UTC)
    return {
        "claudeStatusline": _probe_claude_statusline(current),
        "antigravityCliStatusline": _probe_antigravity_cli_statusline(current),
    }
