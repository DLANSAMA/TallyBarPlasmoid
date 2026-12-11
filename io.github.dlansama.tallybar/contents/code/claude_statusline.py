#!/usr/bin/env python3
"""Capture Claude Code's official rate-limit data via its statusLine hook.

Claude Code pipes a JSON session blob to ``statusLine.command`` on stdin. Since
v2.1.x that blob carries the subscriber's real quota — documented at
https://code.claude.com/docs/en/statusline:

    rate_limits.five_hour.used_percentage   0-100
    rate_limits.five_hour.resets_at         Unix epoch seconds
    rate_limits.seven_day.used_percentage / .resets_at
    rate_limits.spend_limit.used_percentage / .resets_at   (gateway only; may exceed 100)

Packaged inside the plasmoid (``contents/code/claude_statusline.py``) so release
installs include it alongside ``backend.py`` and reuse ``io_helpers.atomic_write_text``.

Supports ``--chain <command>`` so users with an existing Claude Code status line
keep their output: stdin is read once, captured to ``~/.tallybar/claude_statusline.json``,
and forwarded verbatim to the chained command.

Never raises when invoked as a statusLine hook: an error breaks Claude Code's status bar.
"""

from __future__ import annotations

import datetime as _dt
import json as _json
import shlex as _shlex
import subprocess as _subprocess
import sys as _sys
from pathlib import Path as _Path
from typing import Any

# Ensure sibling modules in contents/code/ are importable even when invoked via a symlink
# or from an external wrapper script.
_CODE_DIR = str(_Path(__file__).resolve().parent)
if _CODE_DIR not in _sys.path:
    _sys.path.insert(0, _CODE_DIR)

from io_helpers import atomic_write_text  # noqa: E402

STATE_DIR = _Path.home() / ".tallybar"
STATE_PATH = STATE_DIR / "claude_statusline.json"
CLAUDE_SETTINGS_PATH = _Path.home() / ".claude" / "settings.json"
CHAIN_TIMEOUT_SECONDS = 3.0

# Windows documented on the statusline page. Each may be independently absent,
# and Claude Code drops a window once its resets_at has passed — so an absent
# window means "expired or not applicable", never "zero".
_WINDOWS = ("five_hour", "seven_day", "spend_limit")
_TALLYBAR_SCRIPT_NAMES = ("claude_statusline.py", "statusline_capture.py")


def _clean_window(raw: object) -> dict[str, float] | None:
    """One window's {used_percentage, resets_at}, or None if unusable."""
    if not isinstance(raw, dict):
        return None
    pct = raw.get("used_percentage")
    if not isinstance(pct, (int, float)) or isinstance(pct, bool):
        return None
    out: dict[str, float] = {"usedPercent": float(pct)}
    resets = raw.get("resets_at")
    if isinstance(resets, (int, float)) and not isinstance(resets, bool) and resets > 0:
        out["resetsAt"] = float(resets)
    return out


def _extract(payload: object) -> dict[str, dict[str, float]]:
    if not isinstance(payload, dict):
        return {}
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return {}
    found: dict[str, dict[str, float]] = {}
    for name in _WINDOWS:
        window = _clean_window(limits.get(name))
        if window is not None:
            found[name] = window
    return found


def _status_text(found: dict[str, dict[str, float]]) -> str:
    if not found:
        return "TallyBar: no quota yet"
    parts = []
    for name, label in (("five_hour", "5h"), ("seven_day", "7d"), ("spend_limit", "$")):
        window = found.get(name)
        if window:
            parts.append(f"{label} {window['usedPercent']:.0f}%")
    return "TallyBar: " + " · ".join(parts)


def _parse_chain_arg(argv: list[str]) -> str | None:
    """Extract ``--chain <cmd>`` or ``--chain=<cmd>`` without ever raising or exiting."""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--chain" and i + 1 < len(argv):
            val = argv[i + 1].strip()
            return val or None
        if arg.startswith("--chain="):
            val = arg.split("=", 1)[1].strip()
            return val or None
        i += 1
    return None


def _run_chained_command(command: str, raw_stdin: str, timeout: float = CHAIN_TIMEOUT_SECONDS) -> str | None:
    """Forward exact stdin payload to ``command`` and return its stdout, or None on failure."""
    try:
        proc = _subprocess.run(
            command,
            shell=True,
            input=raw_stdin,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        if proc.returncode == 0 or proc.stdout:
            return proc.stdout
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Read-only inspection and explicit opt-in ~/.claude/settings.json helpers
# ---------------------------------------------------------------------------

def _split_command_tokens(cmd: str) -> list[str]:
    try:
        return _shlex.split(cmd)
    except ValueError:
        return cmd.split()


def is_tallybar_statusline_command(cmd: str) -> bool:
    """True if ``cmd`` invokes TallyBar's packaged or legacy statusLine capture script."""
    if not isinstance(cmd, str) or not cmd.strip():
        return False
    tokens = _split_command_tokens(cmd)
    for tok in tokens:
        if any(tok == name or tok.endswith("/" + name) or tok.endswith("\\" + name)
               for name in _TALLYBAR_SCRIPT_NAMES):
            return True
    return False


def extract_chained_command(cmd: str) -> str | None:
    """Return the ``--chain`` target inside a TallyBar statusLine command, if present."""
    if not isinstance(cmd, str) or not cmd.strip():
        return None
    tokens = _split_command_tokens(cmd)
    return _parse_chain_arg(tokens)


def build_statusline_command(script_path: _Path | str | None = None, chain: str | None = None) -> str:
    """Build the ``statusLine.command`` string for ``~/.claude/settings.json``."""
    resolved = _Path(script_path) if script_path is not None else _Path(__file__).resolve()
    cmd = f"python3 {_shlex.quote(str(resolved))}"
    if isinstance(chain, str) and chain.strip():
        cmd += f" --chain {_shlex.quote(chain.strip())}"
    return cmd


def _read_last_captured_at(state_path: _Path) -> str:
    try:
        data = _json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if isinstance(data, dict) and isinstance(data.get("capturedAt"), str):
        return data["capturedAt"]
    return ""


def inspect_claude_statusline(
    settings_path: _Path | None = None,
    state_path: _Path | None = None,
    script_path: _Path | None = None,
) -> dict[str, Any]:
    """Read-only inspection of ``~/.claude/settings.json`` and ``~/.tallybar/claude_statusline.json``.

    Never creates or modifies any file. Safe to call during ``--once`` refreshes.
    """
    from http_helpers import scrub_credentials

    s_path = settings_path or CLAUDE_SETTINGS_PATH
    c_path = state_path or STATE_PATH
    resolved_script = (script_path or _Path(__file__)).resolve()

    configured = False
    has_existing_custom = False
    existing_command = ""

    try:
        raw_settings = _json.loads(s_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw_settings = None

    if isinstance(raw_settings, dict):
        sl = raw_settings.get("statusLine")
        if isinstance(sl, dict) and isinstance(sl.get("command"), str) and sl["command"].strip():
            cmd = sl["command"].strip()
            if is_tallybar_statusline_command(cmd):
                configured = True
                chained = extract_chained_command(cmd)
                if chained:
                    has_existing_custom = True
                    existing_command = scrub_credentials(chained)[:160]
            else:
                has_existing_custom = True
                existing_command = scrub_credentials(cmd)[:160]

    return {
        "configured": configured,
        "hasExistingCustom": has_existing_custom,
        "existingCommand": existing_command,
        "lastCapturedAt": _read_last_captured_at(c_path),
        "scriptPath": str(resolved_script),
    }


def install_claude_statusline(
    settings_path: _Path | None = None,
    state_path: _Path | None = None,
    script_path: _Path | None = None,
) -> dict[str, Any]:
    """Explicit opt-in: configure ``~/.claude/settings.json`` to run TallyBar's statusLine script.

    Backs up an existing ``settings.json`` to ``settings.json.bak``, preserves all unrelated keys,
    chains any existing non-TallyBar command via ``--chain``, and writes atomically.
    Raises ValueError if ``settings.json`` exists but is not a valid JSON object.
    """
    s_path = settings_path or CLAUDE_SETTINGS_PATH
    c_path = state_path or STATE_PATH
    resolved_script = (script_path or _Path(__file__)).resolve()

    data: dict[str, Any] = {}
    if s_path.exists():
        raw_text = s_path.read_text(encoding="utf-8")
        try:
            parsed = _json.loads(raw_text)
        except ValueError as exc:
            raise ValueError(f"{s_path} is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"{s_path} must contain a JSON object")
        data = parsed
        atomic_write_text(s_path.with_name(s_path.name + ".bak"), raw_text)

    chained: str | None = None
    existing_sl = data.get("statusLine")
    if isinstance(existing_sl, dict) and isinstance(existing_sl.get("command"), str):
        existing_cmd = existing_sl["command"].strip()
        if existing_cmd:
            if is_tallybar_statusline_command(existing_cmd):
                chained = extract_chained_command(existing_cmd)
            else:
                chained = existing_cmd

    new_sl: dict[str, Any] = dict(existing_sl) if isinstance(existing_sl, dict) else {}
    new_sl["type"] = "command"
    new_sl["command"] = build_statusline_command(resolved_script, chain=chained)
    data["statusLine"] = new_sl

    atomic_write_text(s_path, _json.dumps(data, indent=2) + "\n")
    return inspect_claude_statusline(settings_path=s_path, state_path=c_path, script_path=resolved_script)


def remove_claude_statusline(
    settings_path: _Path | None = None,
    state_path: _Path | None = None,
    script_path: _Path | None = None,
) -> dict[str, Any]:
    """Explicit opt-in: remove TallyBar's statusLine hook from ``~/.claude/settings.json``.

    Backs up ``settings.json`` to ``settings.json.bak`` and restores any chained custom command,
    or removes the ``statusLine`` key cleanly when unchained. No-op when TallyBar is not wired.
    """
    s_path = settings_path or CLAUDE_SETTINGS_PATH
    c_path = state_path or STATE_PATH
    resolved_script = (script_path or _Path(__file__)).resolve()

    if not s_path.exists():
        return inspect_claude_statusline(settings_path=s_path, state_path=c_path, script_path=resolved_script)

    raw_text = s_path.read_text(encoding="utf-8")
    try:
        parsed = _json.loads(raw_text)
    except ValueError as exc:
        raise ValueError(f"{s_path} is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{s_path} must contain a JSON object")

    existing_sl = parsed.get("statusLine")
    if not (isinstance(existing_sl, dict) and isinstance(existing_sl.get("command"), str)
            and is_tallybar_statusline_command(existing_sl["command"])):
        return inspect_claude_statusline(settings_path=s_path, state_path=c_path, script_path=resolved_script)

    atomic_write_text(s_path.with_name(s_path.name + ".bak"), raw_text)
    chained = extract_chained_command(existing_sl["command"])
    if chained:
        restored = dict(existing_sl)
        restored["type"] = "command"
        restored["command"] = chained
        parsed["statusLine"] = restored
    else:
        parsed.pop("statusLine", None)

    atomic_write_text(s_path, _json.dumps(parsed, indent=2) + "\n")
    return inspect_claude_statusline(settings_path=s_path, state_path=c_path, script_path=resolved_script)


def main(argv: list[str] | None = None) -> int:
    args = _sys.argv[1:] if argv is None else argv
    chain_cmd = _parse_chain_arg(args)

    try:
        raw = _sys.stdin.read()
    except Exception:
        print("TallyBar: no input")
        return 0

    try:
        payload = _json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}

    found = _extract(payload)

    # Only write when we actually have a window. An empty capture must NOT clobber
    # a good earlier one — rate_limits is absent before the session's first API
    # response, so a blank write here would blind the widget for no reason.
    if found:
        try:
            atomic_write_text(
                STATE_PATH,
                _json.dumps({
                    "capturedAt": _dt.datetime.now(_dt.UTC).isoformat(),
                    "rateLimits": found,
                }, indent=2, sort_keys=True),
            )
        except Exception:
            pass

    if chain_cmd:
        chained_out = _run_chained_command(chain_cmd, raw)
        if chained_out is not None:
            _sys.stdout.write(chained_out)
            return 0

    print(_status_text(found))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        print("TallyBar")
        raise SystemExit(0)
