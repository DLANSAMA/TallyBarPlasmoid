"""Unit tests for manual cookie storage, validation, CLI commands, and build_snapshot integration."""
from __future__ import annotations

import argparse
import io
import json
import os
import stat
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

import backend
from cookies import BrowserCookie, select_session_cookies


# --- Header parsing & validation ---------------------------------------------

def test_parse_manual_cookie_header_accepts_valid_and_strips_prefix():
    pairs = backend.parse_manual_cookie_header("Cookie: sessionKey=sk-ant-123; __cf_bm=abc=def; ")
    assert pairs == [("sessionKey", "sk-ant-123"), ("__cf_bm", "abc=def")]

    pairs_no_prefix = backend.parse_manual_cookie_header("SID=val1; HSID=val2")
    assert pairs_no_prefix == [("SID", "val1"), ("HSID", "val2")]


@pytest.mark.parametrize("bad_input", [
    "",
    "   ",
    "Cookie:   ",
    "not-a-cookie-pair",
    "bad name=secret_val_123",
    "a=1; malformed_segment",
    "sessionKey=secret_val\r\nX-Injected: yes",
    "sessionKey=secret_val\nanother=2",
    "sessionKey=secret_val\x00",
    "sessionKey=secret_val\x7f",
    "sessionKey=" + ("a" * (32 * 1024 + 1)),
    "emptyOnly=",
])
def test_parse_manual_cookie_header_rejects_invalid_without_echoing_secret(bad_input):
    with pytest.raises(ValueError) as exc_info:
        backend.parse_manual_cookie_header(bad_input)
    msg = str(exc_info.value)
    assert "secret_val" not in msg
    assert "X-Injected" not in msg


# --- Atomic 0600 storage, O_NOFOLLOW, and non-secret metadata ----------------

def test_set_manual_cookie_writes_0600_and_never_leaks_into_config_or_public_config():
    secret = "sk-ant-sid01-SUPERSECRET_MANUAL_TOKEN_999"
    cfg = backend.set_manual_cookie("claude", f"Cookie: sessionKey={secret}; __cf_bm=cf_secret_777")

    assert backend.MANUAL_COOKIES_PATH.is_file()
    file_mode = stat.S_IMODE(backend.MANUAL_COOKIES_PATH.stat().st_mode)
    dir_mode = stat.S_IMODE(backend.MANUAL_COOKIES_PATH.parent.stat().st_mode)
    assert file_mode == 0o600
    assert dir_mode == 0o700

    # Raw cookie values must NEVER appear in config.json or public_config.
    config_text = backend.CONFIG_PATH.read_text(encoding="utf-8")
    assert secret not in config_text
    assert "cf_secret_777" not in config_text
    assert cfg["cookieSources"]["claude"] == "manual"

    pub = backend.public_config(cfg)
    pub_json = json.dumps(pub)
    assert secret not in pub_json
    assert "cf_secret_777" not in pub_json
    assert pub["cookieSources"]["claude"] == "manual"
    assert pub["manualCookieStatus"]["claude"]["configured"] is True
    assert pub["manualCookieStatus"]["claude"]["cookieCount"] == 2
    assert pub["manualCookieStatus"]["claude"]["updatedAt"]
    assert pub["manualCookieStatus"]["gemini"] == {
        "configured": False,
        "cookieCount": 0,
        "updatedAt": "",
    }


def test_load_manual_cookies_refuses_symlinks(tmp_path):
    target = tmp_path / "outside.json"
    target.write_text(json.dumps({"claude": {"header": "sessionKey=should_not_read"}}), encoding="utf-8")
    backend.MANUAL_COOKIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, backend.MANUAL_COOKIES_PATH)
    assert backend.load_manual_cookies() == {}


def test_clear_manual_cookie_deletes_header_and_resets_source_to_auto():
    backend.set_manual_cookie("gemini", "__Secure-1PSID=g_secret_1; SID=g_secret_2")
    assert backend.manual_cookie_status()["gemini"]["configured"] is True

    cfg = backend.clear_manual_cookie("gemini")
    assert cfg["cookieSources"]["gemini"] == "auto"
    assert backend.manual_cookie_status()["gemini"]["configured"] is False
    raw_disk = backend.MANUAL_COOKIES_PATH.read_text(encoding="utf-8")
    assert "g_secret_1" not in raw_disk
    assert "g_secret_2" not in raw_disk


def test_set_manual_cookie_lock_contention_raises_timeout(monkeypatch):
    seen: list[tuple[object, float]] = []

    def _contended(fd, budget):
        seen.append((fd, budget))
        return False

    monkeypatch.setattr(backend, "flock_with_timeout", _contended)
    with pytest.raises(TimeoutError, match="Timed out waiting for manual cookie lock"):
        backend.set_manual_cookie("claude", "sessionKey=sk-ant-blocked-123")
    assert len(seen) == 1
    assert isinstance(seen[0][0], int)
    assert seen[0][1] == 2.0
    assert not backend.MANUAL_COOKIES_PATH.exists()


def test_clear_manual_cookie_lock_contention_raises_timeout(monkeypatch):
    backend.set_manual_cookie("gemini", "__Secure-1PSID=g_keep_1")
    seen: list[tuple[object, float]] = []

    def _contended(fd, budget):
        seen.append((fd, budget))
        return False

    monkeypatch.setattr(backend, "flock_with_timeout", _contended)
    with pytest.raises(TimeoutError, match="Timed out waiting for manual cookie lock"):
        backend.clear_manual_cookie("gemini")
    assert len(seen) == 1
    assert isinstance(seen[0][0], int)
    assert seen[0][1] == 2.0
    assert backend.manual_cookie_status()["gemini"]["configured"] is True


def test_clear_manual_cookie_skips_missing_parent_dir(tmp_path, monkeypatch):
    missing_dir = tmp_path / "does_not_exist"
    monkeypatch.setattr(backend, "MANUAL_COOKIES_PATH", missing_dir / "manual_cookies.json")
    cfg = backend.clear_manual_cookie("claude")
    assert isinstance(cfg, dict)
    assert not missing_dir.exists()


# --- CLI commands ------------------------------------------------------------

def test_cli_set_and_clear_manual_cookie_via_stdin(monkeypatch, capsys):
    secret = "chatgpt_manual_secret_42"
    monkeypatch.setattr("sys.stdin", io.StringIO(f"__Secure-next-auth.session-token={secret}\n"))
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "codex"])
    rc = backend.main()
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["cookieSources"]["codex"] == "manual"
    assert out["config"]["manualCookieStatus"]["codex"]["configured"] is True
    assert out["config"]["manualCookieStatus"]["codex"]["cookieCount"] == 1
    assert secret not in json.dumps(out)

    monkeypatch.setattr("sys.argv", ["backend.py", "--clear-manual-cookie", "--provider", "codex"])
    rc = backend.main()
    assert rc == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ok"] is True
    assert out2["config"]["cookieSources"]["codex"] == "auto"
    assert out2["config"]["manualCookieStatus"]["codex"]["configured"] is False


def test_cli_set_manual_cookie_from_clipboard(monkeypatch, capsys):
    secret = "sk-ant-clipboard-secret-88"
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/wl-paste" if name == "wl-paste" else None)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout=f"Cookie: sessionKey={secret}", stderr=""),
    )
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard"])
    rc = backend.main()
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["cookieSources"]["claude"] == "manual"
    assert out["config"]["manualCookieStatus"]["claude"]["configured"] is True
    assert secret not in json.dumps(out)


def test_cli_set_manual_cookie_from_clipboard_clears_clipboard_and_klipper_history(monkeypatch, capsys):
    secret = "sk-ant-clipboard-clear-99"
    cookie_text = f"Cookie: sessionKey={secret}"
    klipper_history = [cookie_text, "unrelated-user-text"]
    calls: list[tuple[list[str], str | None]] = []

    tools = {"wl-paste", "wl-copy", "xclip", "xsel", "qdbus6"}
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in tools else None)

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), kwargs.get("input")))
        if cmd[0] == "wl-paste":
            return subprocess.CompletedProcess(cmd, 0, stdout=cookie_text, stderr="")
        if cmd[:4] == ["qdbus6", "org.kde.klipper", "/klipper", "getClipboardHistoryItem"]:
            idx = int(cmd[4])
            if 0 <= idx < len(klipper_history):
                return subprocess.CompletedProcess(cmd, 0, stdout=klipper_history[idx] + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:4] == ["qdbus6", "org.kde.klipper", "/klipper", "removeClipboardHistoryItem"]:
            idx = int(cmd[4])
            if 0 <= idx < len(klipper_history):
                klipper_history.pop(idx)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard"])
    rc = backend.main()
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert secret not in json.dumps(out)

    cmds = [c for c, _ in calls]
    assert ["wl-copy", "--clear"] in cmds
    assert (["xclip", "-i", "-selection", "clipboard"], "") in calls
    assert ["xsel", "--clipboard", "--clear"] in cmds
    assert ["qdbus6", "org.kde.klipper", "/klipper", "clearClipboardContents"] in cmds
    assert ["qdbus6", "org.kde.klipper", "/klipper", "removeClipboardHistoryItem", "0"] in cmds
    assert ["qdbus6", "org.kde.klipper", "/klipper", "saveClipboardHistory"] in cmds
    assert ["qdbus6", "org.kde.klipper", "/klipper", "clearClipboardHistory"] not in cmds
    assert klipper_history == ["unrelated-user-text"]


def test_cli_set_manual_cookie_from_clipboard_klipper_falls_back_to_clear_history(monkeypatch, capsys):
    cookie_text = "sessionKey=sk-ant-klipper-fallback-11"
    calls: list[list[str]] = []

    tools = {"wl-paste", "qdbus6"}
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in tools else None)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "wl-paste":
            return subprocess.CompletedProcess(cmd, 0, stdout=cookie_text, stderr="")
        if cmd[:4] == ["qdbus6", "org.kde.klipper", "/klipper", "getClipboardHistoryItem"]:
            if cmd[4] == "0":
                return subprocess.CompletedProcess(cmd, 0, stdout=cookie_text + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[:4] == ["qdbus6", "org.kde.klipper", "/klipper", "removeClipboardHistoryItem"]:
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="Cannot find method")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard"])
    assert backend.main() == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert ["qdbus6", "org.kde.klipper", "/klipper", "clearClipboardHistory"] in calls
    assert ["qdbus6", "org.kde.klipper", "/klipper", "saveClipboardHistory"] in calls


def test_cli_set_manual_cookie_from_clipboard_clears_on_validation_error(monkeypatch, capsys):
    bad_cookie = "not_a_valid_cookie_secret_777"
    calls: list[list[str]] = []

    tools = {"wl-paste", "wl-copy", "qdbus6"}
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in tools else None)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "wl-paste":
            return subprocess.CompletedProcess(cmd, 0, stdout=bad_cookie, stderr="")
        if cmd[:4] == ["qdbus6", "org.kde.klipper", "/klipper", "getClipboardHistoryItem"]:
            if cmd[4] == "0":
                return subprocess.CompletedProcess(cmd, 0, stdout=bad_cookie + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard"])
    rc = backend.main()
    assert rc == 2
    err = capsys.readouterr().err
    assert "Malformed cookie header" in err
    assert "secret_777" not in err
    assert ["wl-copy", "--clear"] in calls
    assert ["qdbus6", "org.kde.klipper", "/klipper", "clearClipboardContents"] in calls
    assert ["qdbus6", "org.kde.klipper", "/klipper", "removeClipboardHistoryItem", "0"] in calls


def test_cli_set_manual_cookie_from_clipboard_skips_clear_when_clipboard_changed(monkeypatch, capsys):
    cookie_text = "sessionKey=sk-ant-original-55"
    reads = iter([cookie_text, "user-copied-something-else"])
    calls: list[list[str]] = []

    tools = {"wl-paste", "wl-copy", "xclip", "xsel", "qdbus6"}
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in tools else None)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "wl-paste":
            return subprocess.CompletedProcess(cmd, 0, stdout=next(reads), stderr="")
        raise AssertionError(f"Unexpected clear helper invoked when clipboard changed: {cmd}")

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard"])
    rc = backend.main()
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert calls == [["wl-paste", "--no-newline"], ["wl-paste", "--no-newline"]]


def test_cli_set_manual_cookie_from_clipboard_ignores_clear_helper_errors(monkeypatch, capsys):
    cookie_text = "sessionKey=sk-ant-best-effort-33"
    tools = {"wl-paste", "wl-copy", "xclip", "xsel", "qdbus6"}
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name in tools else None)

    def fake_run(cmd, **kwargs):
        if cmd[0] == "wl-paste":
            return subprocess.CompletedProcess(cmd, 0, stdout=cookie_text, stderr="")
        if cmd[0] == "wl-copy":
            raise subprocess.TimeoutExpired(cmd, 2.0)
        if cmd[0] == "xclip":
            raise OSError("xclip unavailable")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="not running")

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard"])
    rc = backend.main()
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["manualCookieStatus"]["claude"]["configured"] is True


def test_cli_set_manual_cookie_rejects_invalid_provider_and_malformed_input(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "grok"])
    assert backend.main() == 2
    assert "requires --provider" in capsys.readouterr().err

    monkeypatch.setattr("sys.stdin", io.StringIO("not_valid_cookie\n"))
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude"])
    assert backend.main() == 2
    err = capsys.readouterr().err
    assert "Malformed cookie header" in err
    assert "not_valid_cookie" not in err


def test_cli_set_manual_cookie_from_file_ingests_0600_and_unlinks(tmp_path, monkeypatch, capsys):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700)
    os.chmod(runtime_dir, 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    secret = "sk-ant-sid01-PRIVATE_HANDOFF_SECRET_12345"
    handoff = backend.create_manual_cookie_handoff_file()
    assert stat.S_IMODE(handoff.stat().st_mode) == 0o600
    handoff.write_text(f"Cookie: sessionKey={secret}; __cf_bm=cf_handoff_99", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-file", str(handoff)],
    )
    rc = backend.main()
    assert rc == 0
    assert not handoff.exists(), "transient handoff file must be unlinked immediately after read"

    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["cookieSources"]["claude"] == "manual"
    assert out["config"]["manualCookieStatus"]["claude"]["configured"] is True
    assert out["config"]["manualCookieStatus"]["claude"]["cookieCount"] == 2
    assert secret not in json.dumps(out)
    assert stat.S_IMODE(backend.MANUAL_COOKIES_PATH.stat().st_mode) == 0o600


def test_cli_set_manual_cookie_from_file_unlinks_on_error(tmp_path, monkeypatch, capsys):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700)
    os.chmod(runtime_dir, 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    handoff = backend.create_manual_cookie_handoff_file()
    handoff.write_text("malformed_cookie_without_equals_sk-ant-sid01-SECRET999", encoding="utf-8")

    monkeypatch.setattr(
        "sys.argv",
        ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-file", str(handoff)],
    )
    rc = backend.main()
    assert rc == 2
    assert not handoff.exists(), "transient handoff file must be unlinked even when validation fails"
    err = capsys.readouterr().err
    assert "SECRET999" not in err


def test_read_and_unlink_manual_cookie_handoff_refuses_symlinks(tmp_path, monkeypatch, capsys):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700)
    os.chmod(runtime_dir, 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    outside = tmp_path / "outside.txt"
    outside.write_text("sessionKey=should_never_be_read", encoding="utf-8")
    os.chmod(outside, 0o600)
    link = runtime_dir / "handoff-symlink.tmp"
    os.symlink(outside, link)

    with pytest.raises(ValueError, match="symlink"):
        backend.read_and_unlink_manual_cookie_handoff(str(link))
    assert outside.exists(), "symlink target must not be deleted"
    assert link.is_symlink()

    monkeypatch.setattr(
        "sys.argv",
        ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-file", str(link)],
    )
    assert backend.main() == 2
    assert "symlink" in capsys.readouterr().err.lower()
    assert outside.exists()


def test_read_and_unlink_manual_cookie_handoff_rejects_outside_runtime_dir_and_bad_mode(tmp_path, monkeypatch, capsys):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700)
    os.chmod(runtime_dir, 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    outside = tmp_path / "not_in_runtime.tmp"
    outside.write_text("sessionKey=abc", encoding="utf-8")
    os.chmod(outside, 0o600)
    with pytest.raises(ValueError, match="XDG_RUNTIME_DIR"):
        backend.read_and_unlink_manual_cookie_handoff(str(outside))
    assert outside.exists()

    world_readable = runtime_dir / "handoff-badmode.tmp"
    world_readable.write_text("sessionKey=abc", encoding="utf-8")
    os.chmod(world_readable, 0o644)
    with pytest.raises(ValueError, match="0600"):
        backend.read_and_unlink_manual_cookie_handoff(str(world_readable))
    assert not world_readable.exists(), "bad-mode file inside XDG_RUNTIME_DIR should still be unlinked"

    monkeypatch.setattr(
        "sys.argv",
        ["backend.py", "--set-manual-cookie", "--provider", "claude", "--from-clipboard", "--from-file", str(outside)],
    )
    assert backend.main() == 2
    assert "cannot be combined" in capsys.readouterr().err


def test_prepare_manual_cookie_handoff_roundtrip_and_token_auth(tmp_path, monkeypatch, capsys):
    import urllib.error
    import urllib.request

    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700)
    os.chmod(runtime_dir, 0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))

    info = backend.prepare_manual_cookie_handoff()
    assert info["ok"] is True
    handoff_path = info["handoffPath"]
    assert os.path.exists(handoff_path)
    assert stat.S_IMODE(os.stat(handoff_path).st_mode) == 0o600

    url = f"http://127.0.0.1:{info['port']}/handoff"
    bad_req = urllib.request.Request(
        url,
        data=b"__Secure-1PSID=bad",
        headers={"X-TallyBar-Handoff-Token": "0" * 64},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(bad_req, timeout=3.0)
    assert exc_info.value.code == 403

    secret = "g_handoff_roundtrip_secret_987"
    good_req = urllib.request.Request(
        url,
        data=f"__Secure-1PSID={secret}".encode("utf-8"),
        headers={"X-TallyBar-Handoff-Token": info["token"]},
        method="POST",
    )
    with urllib.request.urlopen(good_req, timeout=3.0) as resp:
        assert resp.status == 200

    monkeypatch.setattr(
        "sys.argv",
        ["backend.py", "--set-manual-cookie", "--provider", "gemini", "--from-file", handoff_path],
    )
    assert backend.main() == 0
    assert not os.path.exists(handoff_path)
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["cookieSources"]["gemini"] == "manual"
    assert out["config"]["manualCookieStatus"]["gemini"]["configured"] is True
    assert secret not in json.dumps(out)


def test_cli_manual_cookie_error_scrubs_credentials_when_lazy_symbol_unloaded(monkeypatch, capsys):
    # Regression guard: isolated CLI invocations must lazy-load scrub_credentials before error formatting.
    monkeypatch.delitem(backend.__dict__, "scrub_credentials", raising=False)
    leaked_token = "sk-ant-sid01-ABCDEFGHIJKLMNOPQRSTUVWX123456"
    monkeypatch.setattr(
        backend,
        "set_manual_cookie",
        lambda _p, _raw: (_ for _ in ()).throw(ValueError(f"backend rejected Bearer {leaked_token}")),
    )
    monkeypatch.setattr("sys.stdin", io.StringIO("sessionKey=valid_cookie_123\n"))
    monkeypatch.setattr("sys.argv", ["backend.py", "--set-manual-cookie", "--provider", "claude"])
    rc = backend.main()
    assert rc == 2
    err = capsys.readouterr().err
    assert leaked_token not in err
    assert "[REDACTED]" in err


# --- build_snapshot orchestration --------------------------------------------

@pytest.mark.asyncio
async def test_build_snapshot_feeds_manual_cookies_to_all_three_providers_and_skips_browser_scan(monkeypatch):
    claude_secret = "sk-ant-manual-claude-111"
    gemini_secret = "g.a000manual-gemini-222"
    codex_secret = "nextauth-manual-codex-333"

    backend.set_manual_cookie("claude", f"sessionKey={claude_secret}")
    backend.set_manual_cookie("gemini", f"__Secure-1PSID={gemini_secret}")
    backend.set_manual_cookie("codex", f"__Secure-next-auth.session-token={codex_secret}")
    backend.update_config_values({"providers": ["claude", "gemini", "codex"]})

    collect_mock = AsyncMock(side_effect=AssertionError("collect_browser_sessions must be skipped when all targeted providers are manual"))
    monkeypatch.setattr(backend, "collect_browser_sessions", collect_mock)
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda deadline=None: {})

    seen_jars: dict[str, dict[str, str]] = {}

    async def fake_claude(cookies, timeout, prev_claude=None, pinned_store=None):
        selected = select_session_cookies(cookies, ("claude.ai",), pinned_store=pinned_store)
        seen_jars["claude"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Claude", "browser-api"), "status": "ok", "limits": []}

    def fake_gemini(cookies, timeout, pinned_store=None):
        selected = select_session_cookies(cookies, backend.GEMINI_DOMAINS, pinned_store=pinned_store)
        seen_jars["gemini"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Gemini", "gemini-web"), "status": "ok", "limits": []}

    async def fake_codex_rpc(timeout):
        return {**backend.default_provider("Codex", "json-rpc"), "status": "missing-cli", "limits": []}

    async def fake_openai_cookie(cookies, timeout, pinned_store=None):
        selected = select_session_cookies(cookies, backend.OPENAI_COOKIE_DOMAINS, pinned_store=pinned_store)
        seen_jars["codex"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Codex", "browser-api"), "status": "ok", "limits": []}

    monkeypatch.setattr(backend, "run_claude_api", fake_claude)
    monkeypatch.setattr(backend, "run_gemini_web", fake_gemini)
    monkeypatch.setattr(backend, "run_codex_rpc", fake_codex_rpc)
    monkeypatch.setattr(backend, "run_openai_cookie_api", fake_openai_cookie)
    monkeypatch.setattr(backend, "pricing_data", MagicMock(catalog_age_days=lambda: 1, PRICING_STALE_AFTER_DAYS=14))

    args = argparse.Namespace(timeout=5.0, no_network=False, background=True, provider=None, cost=False)
    snapshot = await backend.build_snapshot(args)

    collect_mock.assert_not_called()
    assert snapshot["diagnostics"]["browser"]["status"] == "skipped"
    assert snapshot["diagnostics"]["browser"]["kwallet"]["status"] == "skipped"
    assert seen_jars["claude"] == {"sessionKey": claude_secret}
    assert seen_jars["gemini"] == {"__Secure-1PSID": gemini_secret}
    assert seen_jars["codex"] == {"__Secure-next-auth.session-token": codex_secret}

    # Raw cookie strings must NEVER appear in the snapshot JSON.
    snap_json = json.dumps(snapshot)
    assert claude_secret not in snap_json
    assert gemini_secret not in snap_json
    assert codex_secret not in snap_json


@pytest.mark.asyncio
async def test_build_snapshot_isolates_manual_provider_from_browser_cookies_when_mixed(monkeypatch):
    manual_secret = "sk-ant-manual-only-444"
    browser_secret = "sk-ant-browser-ignored-555"
    backend.set_manual_cookie("claude", f"sessionKey={manual_secret}")
    backend.update_config_values({
        "providers": ["claude", "gemini"],
        "cookieSources": {"claude": "manual", "gemini": "auto"},
    })

    browser_cookies = [
        BrowserCookie(browser="Chrome", profile="Default", host="claude.ai", name="sessionKey",
                      path="/", value=browser_secret, secure=True, expires_unix=None, last_used_unix=1e12),
        BrowserCookie(browser="Chrome", profile="Default", host="gemini.google.com", name="SID",
                      path="/", value="browser-gemini-sid", secure=True, expires_unix=None, last_used_unix=1e12),
    ]
    collect_mock = AsyncMock(return_value=(browser_cookies, {"kwallet": {"status": "ok"}, "stores": [], "availableStores": []}))
    monkeypatch.setattr(backend, "collect_browser_sessions", collect_mock)
    monkeypatch.setattr(backend, "compute_local_cost_summaries", lambda deadline=None: {})

    seen: dict[str, dict[str, str]] = {}

    async def fake_claude(cookies, timeout, prev_claude=None, pinned_store=None):
        selected = select_session_cookies(cookies, ("claude.ai",), pinned_store=pinned_store)
        seen["claude"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Claude", "browser-api"), "status": "ok", "limits": []}

    def fake_gemini(cookies, timeout, pinned_store=None):
        selected = select_session_cookies(cookies, backend.GEMINI_DOMAINS, pinned_store=pinned_store)
        seen["gemini"] = {c.name: c.value for c in selected}
        return {**backend.default_provider("Gemini", "gemini-web"), "status": "ok", "limits": []}

    monkeypatch.setattr(backend, "run_claude_api", fake_claude)
    monkeypatch.setattr(backend, "run_gemini_web", fake_gemini)
    monkeypatch.setattr(backend, "pricing_data", MagicMock(catalog_age_days=lambda: 1, PRICING_STALE_AFTER_DAYS=14))

    args = argparse.Namespace(timeout=5.0, no_network=False, background=True, provider=None, cost=False)
    await backend.build_snapshot(args)

    collect_mock.assert_called_once()
    assert seen["claude"] == {"sessionKey": manual_secret}
    assert seen["gemini"] == {"SID": "browser-gemini-sid"}
