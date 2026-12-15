"""Tests for mcp_server.py, backend.py --mcp dispatch, and tools/tallybar --mcp."""

import datetime as dt
import io
import json
import os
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
import mcp_server  # noqa: E402
from providers.cost_history import query_cost_history  # noqa: E402


def _load_mock_snapshot() -> dict:
    snap = json.loads(MOCK_SNAPSHOT_PATH.read_text(encoding="utf-8"))
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    snap["providers"]["claude"]["costSummary"]["activeBlock"] = {
        "startTime": (now - dt.timedelta(hours=1, minutes=30)).isoformat(),
        "endTime": (now + dt.timedelta(hours=3, minutes=30)).isoformat(),
        "elapsedMinutes": 90,
        "remainingMinutes": 210,
        "tokens": 4_200_000,
        "cost": 12.50,
        "burnRatePerHour": 8.33,
        "projectedCost": 41.67,
        "windowSource": "quota",
    }
    return snap


def _isolated_env(home: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_RUNTIME_DIR": str(home / "run"),
    }


def _rpc(method: str, params=None, req_id=1):
    msg = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        msg["id"] = req_id
    if params is not None:
        msg["params"] = params
    return msg


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 framing and MCP lifecycle
# ---------------------------------------------------------------------------


def test_mcp_initialize_ping_and_notifications():
    server = mcp_server.TallyBarMCPServer()

    # Initialize handshake (supports id=0, which is falsy in Python)
    init_resp = server.handle_message(
        _rpc("initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test"}}, req_id=0)
    )
    assert init_resp is not None
    assert init_resp["jsonrpc"] == "2.0"
    assert init_resp["id"] == 0
    assert init_resp["result"]["protocolVersion"] == "2025-03-26"
    assert init_resp["result"]["capabilities"]["tools"]["listChanged"] is False
    assert init_resp["result"]["serverInfo"]["name"] == "tallybar"
    assert isinstance(init_resp["result"]["serverInfo"]["version"], str)

    # Fallback protocol version when client sends an unknown version
    init_fallback = server.handle_message(
        _rpc("initialize", {"protocolVersion": "1999-01-01"}, req_id=2)
    )
    assert init_fallback["result"]["protocolVersion"] == mcp_server.DEFAULT_PROTOCOL_VERSION
    assert mcp_server.DEFAULT_PROTOCOL_VERSION == max(mcp_server.SUPPORTED_PROTOCOL_VERSIONS)

    # Every revision a client may ask for is echoed back unchanged
    for version in ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"):
        echoed = server.handle_message(_rpc("initialize", {"protocolVersion": version}, req_id=3))
        assert echoed["result"]["protocolVersion"] == version

    # Notification produces no response
    assert server.handle_message(_rpc("notifications/initialized", req_id=None)) is None
    assert server.handle_message(_rpc("notifications/cancelled", {"requestId": 1}, req_id=None)) is None

    # Ping returns empty object
    ping_resp = server.handle_message(_rpc("ping", req_id="p1"))
    assert ping_resp == {"jsonrpc": "2.0", "id": "p1", "result": {}}


def test_mcp_framing_errors_and_empty_lines():
    server = mcp_server.TallyBarMCPServer()

    assert server.handle_line("") is None
    assert server.handle_line("   \n") is None

    # Malformed JSON -> -32700 Parse error
    parse_err = json.loads(server.handle_line("{not valid json\n"))
    assert parse_err["error"]["code"] == mcp_server.ERR_PARSE_ERROR
    assert parse_err["id"] is None

    # JSON too deep for the parser still gets a reply instead of silence
    deep_err = json.loads(server.handle_line("[" * 200_000 + "\n"))
    assert deep_err["error"]["code"] == mcp_server.ERR_PARSE_ERROR

    # Non-object request -> -32600 Invalid Request
    scalar_err = json.loads(server.handle_line("7\n"))
    assert scalar_err["error"]["code"] == mcp_server.ERR_INVALID_REQUEST
    empty_batch = json.loads(server.handle_line("[]\n"))
    assert empty_batch["error"]["code"] == mcp_server.ERR_INVALID_REQUEST

    # Wrong jsonrpc version -> -32600
    ver_err = server.handle_message({"jsonrpc": "1.0", "id": 5, "method": "ping"})
    assert ver_err["error"]["code"] == mcp_server.ERR_INVALID_REQUEST
    assert ver_err["id"] == 5

    # Unknown method -> -32601
    unk_err = server.handle_message(_rpc("resources/list", req_id=6))
    assert unk_err["error"]["code"] == mcp_server.ERR_METHOD_NOT_FOUND
    assert unk_err["id"] == 6


def test_mcp_batch_requests_get_one_array_reply():
    server = mcp_server.TallyBarMCPServer()
    batch = [_rpc("ping", req_id=1), _rpc("notifications/initialized", req_id=None), 5, _rpc("ping", req_id=2)]
    replies = json.loads(server.handle_line(json.dumps(batch) + "\n"))
    assert [r["id"] for r in replies] == [1, None, 2]
    assert replies[1]["error"]["code"] == mcp_server.ERR_INVALID_REQUEST
    only_notifications = json.dumps([_rpc("notifications/initialized", req_id=None)])
    assert server.handle_line(only_notifications + "\n") is None


def test_mcp_tools_list_exposes_six_read_only_tools():
    server = mcp_server.TallyBarMCPServer()
    resp = server.handle_message(_rpc("tools/list", req_id=1))
    tools = resp["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == [
        "tallybar_headroom",
        "tallybar_cost",
        "tallybar_blocks",
        "tallybar_cost_history",
        "tallybar_snapshot",
        "tallybar_doctor",
    ]
    by_name = {t["name"]: t for t in tools}
    assert by_name["tallybar_headroom"]["description"].startswith("START HERE")
    assert by_name["tallybar_snapshot"]["description"].startswith("Large raw dump")
    for name in ("tallybar_headroom", "tallybar_snapshot", "tallybar_doctor"):
        assert by_name[name]["annotations"]["openWorldHint"] is True
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False
        assert tool["inputSchema"]["properties"]["provider"]["enum"] == list(backend.PROVIDER_ORDER)


# ---------------------------------------------------------------------------
# Tool dispatch & schema parity
# ---------------------------------------------------------------------------


def test_mcp_tool_snapshot_cached_filtered_and_fast():
    snap = _load_mock_snapshot()
    backend.save_snapshot(snap)
    server = mcp_server.TallyBarMCPServer()

    t0 = time.monotonic()
    resp = server.handle_message(_rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {}}, req_id=1))
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert elapsed_ms < 200.0, f"cached snapshot tool took {elapsed_ms:.1f}ms (budget < 200ms)"

    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload == mcp_server.compact_snapshot(backend._omit_chart_arrays(backend.load_snapshot()))
    assert "claude" in payload["providers"] and "codex" in payload["providers"]
    assert "weeklyTokenUsage" not in payload["providers"]["claude"]["costSummary"]
    assert "notifications" not in payload

    charts = server.handle_message(
        _rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {"include_charts": True}}, req_id=5)
    )
    charts_payload = json.loads(charts["result"]["content"][0]["text"])
    assert charts_payload["providers"]["claude"]["costSummary"]["weeklyTokenUsage"]
    assert len(resp["result"]["content"][0]["text"]) < len(charts["result"]["content"][0]["text"]) / 2

    # Provider filter
    filtered = server.handle_message(
        _rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {"provider": "claude"}}, req_id=2)
    )
    filtered_payload = json.loads(filtered["result"]["content"][0]["text"])
    assert list(filtered_payload["providers"].keys()) == ["claude"]


def test_mcp_refresh_forces_background_and_no_notifications(monkeypatch):
    seen_args = {}
    mock_snap = _load_mock_snapshot()

    def _fake_collect(args):
        seen_args["background"] = args.background
        seen_args["provider"] = args.provider
        seen_args["format"] = args.format
        seen_args["no_network"] = args.no_network
        seen_args["timeout"] = args.timeout
        return mock_snap

    monkeypatch.setattr(backend, "_collect_once_snapshot", _fake_collect)
    server = mcp_server.TallyBarMCPServer(timeout=9.0, no_network=True)
    resp = server.handle_message(
        _rpc(
            "tools/call",
            {"name": "tallybar_snapshot", "arguments": {"provider": "codex", "refresh": True}},
            req_id=3,
        )
    )
    assert resp["result"]["isError"] is False
    assert seen_args["background"] is True
    assert seen_args["provider"] == "codex"
    assert seen_args["format"] == "mcp"
    assert seen_args["no_network"] is True
    assert seen_args["timeout"] == 9.0
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert list(payload["providers"].keys()) == ["codex"]
    assert payload["refresh"] == "refreshed"


def test_mcp_snapshot_without_a_cache_says_so():
    server = mcp_server.TallyBarMCPServer()
    resp = server.handle_message(_rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {}}))
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["ok"] is False and payload["snapshotState"] == "missing"
    assert "refresh=true" in payload["note"]


def test_compact_snapshot_drops_desktop_internals():
    snap = {
        "providers": {
            "claude": {"status": "ok", "accounts": [{"id": "default", "label": "Default", "browser": "chrome", "profile": "Work"}]},
            "codex": {"status": "ok", "accounts": [
                {"id": "a", "label": "A", "browser": "chrome", "profile": "P1", "sourceMode": "auto", "limits": []},
                {"id": "b", "label": "B", "profile": "P2", "limits": []},
            ]},
        },
        "config": {
            "path": "/somewhere/config.json", "accounts": {"claude": []}, "manualCookieStatus": {},
            "openrouterKeyStatus": {}, "monthlyBudget": 50, "refreshIntervalMinutes": 2, "providers": ["claude"],
        },
        "diagnostics": {"browser": {"stores": [{"path": "/x/Cookies"}]}, "timings": {"total": 1}},
        "notifications": [{"title": "x"}],
    }
    out = mcp_server.compact_snapshot(snap)
    assert out["config"] == {"providers": ["claude"], "refreshIntervalMinutes": 2, "monthlyBudget": 50}
    assert out["diagnostics"] == {"timings": {"total": 1}}
    assert "notifications" not in out
    assert "accounts" not in out["providers"]["claude"]
    assert out["providers"]["codex"]["accounts"] == [
        {"id": "a", "label": "A", "limits": []}, {"id": "b", "label": "B", "limits": []},
    ]
    assert "browser" in snap["diagnostics"] and "path" in snap["config"]


def test_mcp_tool_results_never_carry_the_home_directory(monkeypatch):
    home = Path.home()
    snap = {"providers": {"claude": {"status": "ok", "costSummary": {"projectBreakdown": [
        {"project": home.name, "path": str(home)}, {"project": "app", "path": str(home / "work" / "app")},
    ]}}}}
    monkeypatch.setattr(backend, "load_snapshot_with_status", lambda: (snap, "ok"))
    monkeypatch.setattr(backend, "build_doctor_report", lambda ns: {"cliBinary": str(home / ".local/bin/codex")})
    server = mcp_server.TallyBarMCPServer()
    for name in ("tallybar_snapshot", "tallybar_doctor"):
        resp = server.handle_message(_rpc("tools/call", {"name": name, "arguments": {}}))
        text = resp["result"]["content"][0]["text"]
        assert resp["result"]["isError"] is False
        assert str(home) not in text and home.name not in text
    rows = json.loads(
        server.handle_message(_rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {}}))["result"]["content"][0]["text"]
    )["providers"]["claude"]["costSummary"]["projectBreakdown"]
    assert rows == [{"project": "~", "path": "~"}, {"project": "app", "path": "~/work/app"}]
    # Only a project is named after the home directory; a provider or account that
    # happens to share the login name is left alone.
    assert mcp_server.redact_home({home.name: {"id": home.name, "project": home.name, "path": home.name}}) == {
        home.name: {"id": home.name, "project": "~", "path": "~"}
    }

    def _boom():
        raise FileNotFoundError(f"missing {home / '.tallybar' / 'last_snapshot.json'}")

    monkeypatch.setattr(backend, "load_snapshot_with_status", _boom)
    err = server.handle_message(_rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {}}))
    assert err["result"]["isError"] is True
    assert str(home) not in err["result"]["content"][0]["text"]
    assert "~/.tallybar" in err["result"]["content"][0]["text"]


def test_mcp_tool_cost_caps_grouped_rows(monkeypatch):
    rows = [{"provider": "claude", "session": f"s{i}", "cost_usd": 100 - i} for i in range(60)]
    monkeypatch.setattr(backend, "cost_export", lambda snap, **kw: {"groupBy": kw["group_by"], "rows": list(rows)})
    server = mcp_server.TallyBarMCPServer()

    def _call(arguments):
        resp = server.handle_message(_rpc("tools/call", {"name": "tallybar_cost", "arguments": arguments}))
        return resp["result"]["isError"], resp["result"]["content"][0]["text"]

    default = json.loads(_call({"group_by": "session"})[1])
    assert len(default["rows"]) == mcp_server.DEFAULT_COST_ROWS
    assert default["rows"][0]["session"] == "s0"
    assert default["rowsTotal"] == 60 and default["rowsOmitted"] == 60 - mcp_server.DEFAULT_COST_ROWS
    assert len(json.loads(_call({"group_by": "session", "limit": 3})[1])["rows"]) == 3
    everything = json.loads(_call({"group_by": "session", "limit": 100})[1])
    assert len(everything["rows"]) == 60 and "rowsOmitted" not in everything
    for bad in (0, 501, 2.5, True, "10"):
        is_error, text = _call({"group_by": "session", "limit": bad})
        assert is_error is True and "limit" in text


def test_mcp_tool_cost_matches_cost_export():
    snap = _load_mock_snapshot()
    backend.save_snapshot(snap)
    server = mcp_server.TallyBarMCPServer()

    resp = server.handle_message(
        _rpc(
            "tools/call",
            {
                "name": "tallybar_cost",
                "arguments": {
                    "provider": "claude",
                    "granularity": "day",
                    "group_by": "provider",
                },
            },
            req_id=10,
        )
    )
    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    expected = backend.cost_export(snap, provider="claude", granularity="day", group_by="provider")
    assert payload == expected


def test_mcp_tool_blocks_matches_blocks_export():
    snap = _load_mock_snapshot()
    backend.save_snapshot(snap)
    server = mcp_server.TallyBarMCPServer()

    resp = server.handle_message(
        _rpc("tools/call", {"name": "tallybar_blocks", "arguments": {"provider": "claude"}}, req_id=11)
    )
    assert resp["result"]["isError"] is False
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert "claude" in payload["providers"]
    assert payload["providers"]["claude"]["cost"] == 12.50
    assert payload["totals"]["tokens"] == 4_200_000


def test_mcp_tool_cost_history_matches_query_cost_history():
    server = mcp_server.TallyBarMCPServer()
    target = dt.date(2026, 3, 15)

    for mode in ("day", "week", "month"):
        resp = server.handle_message(
            _rpc(
                "tools/call",
                {
                    "name": "tallybar_cost_history",
                    "arguments": {"provider": "claude", "mode": mode, "date": target.isoformat()},
                },
                req_id=f"hist-{mode}",
            )
        )
        assert resp["result"]["isError"] is False
        payload = json.loads(resp["result"]["content"][0]["text"])
        assert payload == query_cost_history("claude", mode, target)


# ---------------------------------------------------------------------------
# Invalid parameters & credential scrubbing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        "not-a-dict",
        {},
        {"name": "unknown_tool", "arguments": {}},
        {"name": "tallybar_snapshot", "arguments": "not-a-dict"},
    ],
)
def test_mcp_malformed_tool_calls_return_32602(params):
    server = mcp_server.TallyBarMCPServer()
    resp = server.handle_message(_rpc("tools/call", params, req_id=99))
    assert resp["id"] == 99
    assert resp["error"]["code"] == mcp_server.ERR_INVALID_PARAMS


@pytest.mark.parametrize(
    "params",
    [
        {"name": "tallybar_snapshot", "arguments": {"provider": "bogus"}},
        {"name": "tallybar_snapshot", "arguments": {"refresh": "yes"}},
        {"name": "tallybar_cost", "arguments": {"date_from": "2026-99-99"}},
        {"name": "tallybar_cost", "arguments": {"date_from": "2026-04-10", "date_to": "2026-04-01"}},
        {"name": "tallybar_cost", "arguments": {"granularity": "year"}},
        {"name": "tallybar_cost", "arguments": {"group_by": "team"}},
        {"name": "tallybar_cost", "arguments": {"project": 123}},
        {"name": "tallybar_blocks", "arguments": {"provider": "invalid"}},
        {"name": "tallybar_cost_history", "arguments": {}},
        {"name": "tallybar_cost_history", "arguments": {"provider": "claude", "mode": "quarter"}},
        {"name": "tallybar_cost_history", "arguments": {"provider": "claude", "date": "bad-date"}},
        {"name": "tallybar_headroom", "arguments": {"refresh": 1}},
        {"name": "tallybar_snapshot", "arguments": {"include_charts": "yes"}},
        {"name": "tallybar_cost", "arguments": {"refresh": True}},
        {"name": "tallybar_blocks", "arguments": {"Provider": "claude"}},
    ],
)
def test_mcp_bad_arguments_come_back_as_readable_tool_errors(params):
    server = mcp_server.TallyBarMCPServer()
    resp = server.handle_message(_rpc("tools/call", params, req_id=99))
    assert resp["id"] == 99
    assert resp["result"]["isError"] is True
    assert resp["result"]["content"][0]["text"].startswith("Invalid arguments: ")


def test_mcp_scrubs_credentials_in_errors(monkeypatch):
    secret_bearer = "Bearer sk-ant-sid01-SuperSecretToken1234567890"
    secret_cookie = "sessionKey=sk-ant-sid01-AnotherSecretCookie99999"

    def _boom():
        raise RuntimeError(f"upstream failed with {secret_bearer} and {secret_cookie}")

    monkeypatch.setattr(backend, "load_snapshot", _boom)
    server = mcp_server.TallyBarMCPServer()

    resp = server.handle_message(
        _rpc("tools/call", {"name": "tallybar_blocks", "arguments": {}}, req_id=42)
    )
    assert resp["result"]["isError"] is True
    text = resp["result"]["content"][0]["text"]
    assert "SuperSecretToken1234567890" not in text
    assert "AnotherSecretCookie99999" not in text
    assert "[REDACTED]" in text

    # Also verify invalid-params error path scrubs credentials echoed in bad values
    bad_resp = server.handle_message(
        _rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {"provider": secret_cookie}}, req_id=43)
    )
    bad_text = bad_resp["result"]["content"][0]["text"]
    assert bad_resp["result"]["isError"] is True
    assert "AnotherSecretCookie99999" not in bad_text
    assert "[REDACTED]" in bad_text


def test_run_stdio_server_in_process_stream_loop():
    snap = _load_mock_snapshot()
    backend.save_snapshot(snap)
    requests = "\n".join([
        json.dumps(_rpc("initialize", {"protocolVersion": "2024-11-05"}, req_id=1)),
        json.dumps(_rpc("notifications/initialized", req_id=None)),
        json.dumps(_rpc("ping", req_id=2)),
        json.dumps(_rpc("tools/list", req_id=3)),
        json.dumps(_rpc("tools/call", {"name": "tallybar_blocks", "arguments": {}}, req_id=4)),
    ]) + "\n"

    in_buf = io.StringIO(requests)
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    rc = mcp_server.run_stdio_server(stdin=in_buf, stdout=out_buf, stderr=err_buf)
    assert rc == 0
    assert err_buf.getvalue() == ""

    lines = [ln for ln in out_buf.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 4  # notification emits no line
    responses = [json.loads(ln) for ln in lines]
    assert [r["id"] for r in responses] == [1, 2, 3, 4]
    assert len(responses[2]["result"]["tools"]) == 6
    blocks_payload = json.loads(responses[3]["result"]["content"][0]["text"])
    assert "claude" in blocks_payload["providers"]


# ---------------------------------------------------------------------------
# CLI mode conflicts and subprocess stdio tests
# ---------------------------------------------------------------------------


def test_mcp_mode_conflicts_exit_code_2(monkeypatch, capsys, tmp_path):
    for argv in (
        ["backend.py", "--mcp", "--once"],
        ["backend.py", "--mcp", "--cached"],
        ["backend.py", "--mcp", "--last-snapshot"],
        ["backend.py", "--mcp", "--watch"],
        ["backend.py", "--mcp", "--cost"],
        ["backend.py", "--mcp", "--cost-history"],
        ["backend.py", "--mcp", "--blocks"],
    ):
        monkeypatch.setattr(sys, "argv", argv)
        assert backend.main() == 2, f"expected exit 2 for {argv}"
        err = capsys.readouterr().err
        assert "conflicting mode flags" in err
        assert "--mcp" in err

    home = tmp_path / "home"
    home.mkdir()
    env = _isolated_env(home)
    for cli_args in (["--mcp", "--once"], ["--mcp", "--cached"], ["--mcp", "--cost"], ["--mcp", "--watch"]):
        proc = subprocess.run(
            [str(TOOLS_TALLYBAR), *cli_args],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        assert proc.returncode == 2, f"expected exit 2 for {cli_args}, got {proc.returncode}"
        assert "conflicting mode flags" in proc.stderr


@pytest.mark.parametrize(
    "cmd",
    [
        [sys.executable, str(CODE_DIR / "backend.py"), "--mcp"],
        [str(TOOLS_TALLYBAR), "--mcp"],
    ],
)
def test_mcp_stdio_subprocess_end_to_end(tmp_path, cmd):
    home = tmp_path / "home"
    tallybar_dir = home / ".tallybar"
    tallybar_dir.mkdir(parents=True)
    snap = _load_mock_snapshot()
    (tallybar_dir / "last_snapshot.json").write_text(json.dumps(snap), encoding="utf-8")

    wire = "\n".join([
        json.dumps(_rpc("initialize", {"protocolVersion": "2024-11-05"}, req_id=1)),
        json.dumps(_rpc("notifications/initialized", req_id=None)),
        json.dumps(_rpc("tools/list", req_id=2)),
        json.dumps(_rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {"provider": "claude"}}, req_id=3)),
        json.dumps(_rpc("tools/call", {"name": "tallybar_cost", "arguments": {"provider": "claude"}}, req_id=4)),
        json.dumps(_rpc("tools/call", {"name": "tallybar_blocks", "arguments": {}}, req_id=5)),
        json.dumps(_rpc("tools/call", {"name": "tallybar_cost_history", "arguments": {"provider": "claude", "mode": "week"}}, req_id=6)),
    ]) + "\n"

    proc = subprocess.run(
        cmd,
        input=wire,
        capture_output=True,
        text=True,
        env=_isolated_env(home),
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""

    lines = proc.stdout.splitlines()
    assert len(lines) == 6
    parsed = [json.loads(line) for line in lines]
    assert [r["id"] for r in parsed] == [1, 2, 3, 4, 5, 6]
    assert parsed[0]["result"]["serverInfo"]["name"] == "tallybar"
    assert len(parsed[1]["result"]["tools"]) == 6
    assert list(json.loads(parsed[2]["result"]["content"][0]["text"])["providers"].keys()) == ["claude"]
    assert "claude" in json.loads(parsed[3]["result"]["content"][0]["text"])["providers"]
    assert "claude" in json.loads(parsed[4]["result"]["content"][0]["text"])["providers"]
    assert json.loads(parsed[5]["result"]["content"][0]["text"])["mode"] == "week"


def test_mcp_stdio_survives_bad_bytes_and_noisy_child_processes(tmp_path):
    """A tool that prints, or runs a child that writes stdout or reads stdin, must not
    corrupt the response stream or swallow the client's next request."""
    script = f"""
import os, subprocess, sys
sys.path.insert(0, {str(CODE_DIR)!r})
import mcp_server

def noisy(self, arguments):
    print("python-level noise")
    os.write(1, b"fd-level noise\\n")
    subprocess.run(["sh", "-c", "echo child noise; cat"], check=False)
    return {{"ok": True}}

mcp_server.TallyBarMCPServer._tool_blocks = noisy
raise SystemExit(mcp_server.run_stdio_server())
"""
    wire = (
        b"\xff\xfe not utf-8\n"
        + json.dumps(_rpc("tools/call", {"name": "tallybar_blocks", "arguments": {}}, req_id=1)).encode()
        + b"\n"
        + json.dumps(_rpc("ping", req_id=2)).encode()
        + b"\n"
    )
    home = tmp_path / "home"
    home.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", script], input=wire, capture_output=True, env=_isolated_env(home), timeout=20
    )
    assert proc.returncode == 0, proc.stderr
    replies = [json.loads(line) for line in proc.stdout.decode().splitlines()]
    assert [r.get("id") for r in replies] == [None, 1, 2]
    assert replies[0]["error"]["code"] == mcp_server.ERR_PARSE_ERROR
    assert json.loads(replies[1]["result"]["content"][0]["text"]) == {"ok": True}
    for noise in (b"python-level noise", b"fd-level noise", b"child noise"):
        assert noise in proc.stderr


# ---------------------------------------------------------------------------
# tallybar_headroom / tallybar_doctor
# ---------------------------------------------------------------------------

_NOW = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.UTC)


def _prov(limits, *, status="ok", age=60, now=_NOW, **extra):
    fetched = (now - dt.timedelta(seconds=age)).isoformat()
    return {"label": "P", "status": status, "fetchedAt": fetched, "limits": limits, **extra}


def _headroom_call(server, arguments):
    resp = server.handle_message(_rpc("tools/call", {"name": "tallybar_headroom", "arguments": arguments}))
    assert resp["result"]["isError"] is False
    return json.loads(resp["result"]["content"][0]["text"])


def test_headroom_advice_levels_and_tightest_limit():
    reset = (_NOW + dt.timedelta(hours=2)).isoformat()
    snap = {"providers": {"claude": _prov([
        {"label": "Session", "percent": 40, "resetAt": reset, "runoutKind": "lasts"},
        {"label": "Weekly", "percent": 75, "runoutKind": "lasts"},
    ])}}
    out = mcp_server.build_headroom(snap, now=_NOW)
    row = out["providers"]["claude"]
    assert row["advice"] == "watch" and row["tightest"] == "Weekly" and row["reliable"] is True
    assert row["limits"][0]["resetsInMinutes"] == 120
    assert row["limits"][0]["remainingPercent"] == 60.0
    assert out["overallAdvice"] == "watch"
    assert "reason" not in row and "note" not in out


@pytest.mark.parametrize(
    "limit,expected",
    [
        ({"percent": 10, "runoutKind": "lasts"}, "ok"),
        ({"percent": 95, "runoutKind": "lasts"}, "slow"),
        ({"percent": 30, "runoutKind": "runs-out", "forecastReady": True, "runoutSeconds": 5400}, "slow"),
        # A projection the widget itself does not show yet is not grounds to slow down.
        ({"percent": 1, "runoutKind": "runs-out"}, "ok"),
        ({"percent": 100}, "stop"),
        ({"percent": 140}, "stop"),
    ],
)
def test_headroom_limit_advice(limit, expected):
    snap = {"providers": {"codex": _prov([{"label": "Weekly", **limit}])}}
    entry = mcp_server.build_headroom(snap, now=_NOW)["providers"]["codex"]
    assert entry["advice"] == expected
    if "runoutSeconds" in limit:
        assert entry["limits"][0]["runsOutInMinutes"] == 90


def test_headroom_never_reports_ok_without_a_reliable_reading():
    past = (_NOW - dt.timedelta(minutes=5)).isoformat()
    cases = {
        "flagged-stale": _prov([{"label": "Weekly", "percent": 0}], stale=True, message="period ended"),
        "old": _prov([{"label": "Weekly", "percent": 5}], age=3 * 3600),
        "carried": _prov([{"label": "Weekly", "percent": 5}], staleAsOf=(_NOW - dt.timedelta(hours=2)).isoformat()),
        "failing": _prov([], status="unauthorized", message="sign in"),
        "failing-with-rows": _prov([{"label": "Weekly", "percent": 5}], status="api-error"),
        "no-limits": _prov([]),
        "no-timestamp": {"label": "P", "status": "ok", "limits": [{"label": "Weekly", "percent": 5}]},
        "window-rolled-over": _prov([{"label": "Session", "percent": 100, "resetAt": past}]),
    }
    for name, prov in cases.items():
        out = mcp_server.build_headroom({"providers": {"codex": prov}}, now=_NOW)
        entry = out["providers"]["codex"]
        assert entry["reliable"] is False, name
        assert entry["advice"] == "unknown" and entry["reason"], name
        assert all(row["advice"] == "unknown" for row in entry["limits"]), name
        assert out["overallAdvice"] == "unknown" and out["note"], name
    flagged = mcp_server.build_headroom({"providers": {"grok": cases["flagged-stale"]}}, now=_NOW)
    assert flagged["providers"]["grok"]["message"] == "period ended"

    for snapshot, state in (({}, "missing"), ({}, "corrupt"), ({"providers": {}}, "ok"), (None, "ok"), ([], "ok")):
        empty = mcp_server.build_headroom(snapshot, now=_NOW, snapshot_state=state)
        assert empty["overallAdvice"] == "unknown" and empty["providers"] == {} and empty["note"]
    absent = mcp_server.build_headroom({"providers": {"codex": _prov([{"label": "W", "percent": 1}])}}, "claude", now=_NOW)
    assert absent["overallAdvice"] == "unknown" and "claude is not in" in absent["note"]


def test_headroom_unreliable_providers_are_left_out_of_the_overall_advice():
    snap = {"providers": {
        "grok": _prov([{"label": "Weekly", "percent": 100}], stale=True),
        "claude": _prov([], status="unauthorized", message="sign in"),
        "codex": _prov([{"label": "Weekly", "percent": 96}]),
    }}
    out = mcp_server.build_headroom(snap, now=_NOW)
    assert out["overallAdvice"] == "slow" and "note" not in out
    assert out["providers"]["claude"]["message"] == "sign in"
    assert list(mcp_server.build_headroom(snap, "claude", now=_NOW)["providers"]) == ["claude"]


def test_headroom_stale_threshold_follows_refresh_interval():
    assert mcp_server.stale_after_seconds({}) == mcp_server.STALE_FLOOR_SECONDS
    assert mcp_server.stale_after_seconds({"config": {"refreshIntervalMinutes": 2}}) == mcp_server.STALE_FLOOR_SECONDS
    assert mcp_server.stale_after_seconds({"config": {"refreshIntervalMinutes": "x"}}) == mcp_server.STALE_FLOOR_SECONDS
    half_hour = {"config": {"refreshIntervalMinutes": 30}}
    assert mcp_server.stale_after_seconds(half_hour) == 65 * 60
    reading = {"providers": {"codex": _prov([{"label": "Weekly", "percent": 5}], age=40 * 60)}}
    assert mcp_server.build_headroom(reading, now=_NOW)["providers"]["codex"]["reliable"] is False
    assert mcp_server.build_headroom({**reading, **half_hour}, now=_NOW)["providers"]["codex"]["reliable"] is True
    # A reading with no time of its own is as old as the snapshot that holds it.
    undated = {"timestamp": (_NOW - dt.timedelta(minutes=1)).isoformat(), "providers": {
        "codex": {"status": "ok", "limits": [{"label": "Weekly", "percent": 5}]}}}
    entry = mcp_server.build_headroom(undated, now=_NOW)["providers"]["codex"]
    assert entry["reliable"] is True and entry["ageSeconds"] == 60


def test_headroom_spend_caps_do_not_stop_a_plan_with_quota_left():
    capped = {"label": "Monthly", "percent": 100.0, "unit": "EUR", "currency": "EUR", "used": 50.0, "limit": 50.0}
    snap = {"providers": {"claude": _prov([{"label": "Weekly", "percent": 20, "unit": "%"}, capped])}}
    entry = mcp_server.build_headroom(snap, now=_NOW)["providers"]["claude"]
    assert entry["advice"] == "ok" and entry["tightest"] == "Weekly"
    assert entry["limits"][1] == {
        "label": "Monthly", "kind": "spend-cap", "usedPercent": 100.0, "remainingPercent": 0.0,
        "advice": "stop", "used": 50.0, "limit": 50.0, "currency": "EUR",
    }
    alone = {"providers": {"cursor": _prov([{"label": "On-demand", "percent": 100.0, "unit": "usd"}])}}
    assert mcp_server.build_headroom(alone, now=_NOW)["providers"]["cursor"]["advice"] == "stop"


def test_headroom_reads_the_rows_each_provider_parser_builds():
    import parsers
    from accounting import limits as limits_mod

    cursor = parsers.parse_cursor_period_usage({
        "planUsage": {"totalPercentUsed": 40},
        "spendLimitUsage": {"individualLimit": 5000, "individualUsed": 5000},
    })
    copilot = parsers.parse_copilot_usage({
        "copilot_plan": "pro",
        "quota_snapshots": {"premium_interactions": {"percent_remaining": 5}, "chat": {"unlimited": True}},
    })
    spent = parsers.parse_openrouter_usage({"data": {"total_credits": 10, "total_usage": 9.5}}, {})
    broke = parsers.parse_openrouter_usage({"data": {"total_credits": 0, "total_usage": 0}}, {})
    keyed = parsers.parse_openrouter_usage({}, {"data": {"limit": 20, "usage": 20}})
    for parsed in (cursor, copilot, spent, broke, keyed):
        limits_mod._enrich_provider_reading_formatting("x", parsed)

    def advice(parsed):
        prov = _prov(parsed["limits"], **({"creditBalance": parsed["creditBalance"]} if parsed.get("creditBalance") else {}))
        return mcp_server.build_headroom({"providers": {"p": prov}}, now=_NOW)["providers"]["p"]

    assert [(r["label"], r.get("kind"), r["advice"]) for r in advice(cursor)["limits"]] == [
        ("Plan", None, "ok"), ("On-demand", "spend-cap", "stop"),
    ]
    assert advice(cursor)["advice"] == "ok"
    assert advice(copilot)["advice"] == "slow" and advice(copilot)["tightest"] == "Premium requests"
    # OpenRouter's prepaid credits are its only budget, whatever the widget files them under.
    assert spent["limits"][0]["isExtraUsage"] is True
    assert advice(spent)["advice"] == "slow"
    assert advice(spent)["creditBalance"] == {"remaining": 0.5, "total": 10.0, "used": 9.5, "currency": "USD"}
    assert advice(spent)["limits"][0]["detail"] == "$0.50 remaining · $10.00 total"
    empty = advice(broke)
    assert empty["advice"] == "unknown" and empty["reliable"] is False
    assert empty["limits"][0]["remainingPercent"] == 0.0
    assert advice(keyed)["advice"] == "stop"


def test_headroom_names_rows_that_share_a_label_and_keeps_text_only_resets():
    lanes = [
        {"label": "Gemini", "percent": 3.7, "reset": "Resets in 4h 26m", "sublabel": "5-hour", "window": "5h"},
        {"label": "Gemini", "percent": 81.0, "reset": "Resets in 5d 12h", "sublabel": "Weekly", "window": "weekly"},
        {"label": "Claude · GPT", "percent": 0.0, "reset": "", "window": "5h"},
        {"label": "Plan", "percent": 0.0, "reset": "Starts with your next message", "idle": True},
    ]
    accounts = [{"id": "a", "label": "Work"}, {"id": "b", "label": "Home"}]
    snap = {"providers": {"antigravity": _prov(lanes, accounts=accounts, accountLabel="Work", tier="Ultra")}}
    entry = mcp_server.build_headroom(snap, now=_NOW)["providers"]["antigravity"]
    assert entry["tightest"] == "Gemini (Weekly)" and entry["advice"] == "watch"
    assert entry["account"] == "Work" and entry["tier"] == "Ultra"
    assert [(r.get("scope"), r.get("resetText")) for r in entry["limits"]] == [
        ("5-hour", "Resets in 4h 26m"), ("Weekly", "Resets in 5d 12h"), ("5h", None),
        (None, "Starts with your next message"),
    ]
    assert [r.get("noUsageReported") for r in entry["limits"]] == [None, None, True, None]


def test_headroom_tool_refreshes_only_a_stale_cache_and_not_twice(monkeypatch):
    now = dt.datetime.now(dt.UTC)
    stale = {"providers": {"codex": _prov([{"label": "W", "percent": 96}], age=7200, now=now)}}
    fresh = {"providers": {"codex": _prov([{"label": "W", "percent": 12}], age=1, now=now)}}
    cache = {"snap": stale}
    seen = []

    def _fake_collect(args):
        seen.append((args.provider, args.background, args.format, args.no_network))
        return fresh

    monkeypatch.setattr(backend, "load_snapshot_with_status", lambda: (cache["snap"], "ok"))
    monkeypatch.setattr(backend, "_collect_once_snapshot", _fake_collect)
    server = mcp_server.TallyBarMCPServer(no_network=True)

    cached = _headroom_call(server, {"provider": "codex"})
    assert cached["overallAdvice"] == "unknown" and "refresh=true" in cached["hint"]
    assert seen == []

    refreshed = _headroom_call(server, {"provider": "codex", "refresh": True})
    assert seen == [("codex", True, "mcp", True)]
    assert refreshed["refresh"] == "refreshed" and refreshed["overallAdvice"] == "ok"
    assert "hint" not in refreshed

    again = _headroom_call(server, {"provider": "codex", "refresh": True})
    assert len(seen) == 1 and again["refresh"].startswith("throttled")
    assert again["overallAdvice"] == "unknown"

    cache["snap"] = fresh
    settled = _headroom_call(mcp_server.TallyBarMCPServer(), {"refresh": True})
    assert len(seen) == 1 and settled["refresh"].startswith("not needed")
    assert settled["overallAdvice"] == "ok"


def test_headroom_tool_does_not_ask_for_a_refresh_that_cannot_help(monkeypatch):
    """A widget that just refreshed leaves some providers stale or unconfigured for good."""
    now = dt.datetime.now(dt.UTC)
    snap = {
        "timestamp": (now - dt.timedelta(seconds=40)).isoformat(),
        "config": {"refreshIntervalMinutes": 2},
        "diagnostics": {"refreshedProviders": ["claude", "copilot", "grok"]},
        "providers": {
            "claude": _prov([{"label": "Weekly", "percent": 26}], age=40, now=now),
            "grok": _prov([{"label": "Weekly", "percent": 0}], age=40 * 86400, now=now, stale=True),
            "copilot": _prov([], status="idle", age=40, now=now),
        },
    }
    calls = []
    monkeypatch.setattr(backend, "load_snapshot_with_status", lambda: (snap, "ok"))
    monkeypatch.setattr(backend, "_collect_once_snapshot", lambda args: calls.append(args) or snap)
    server = mcp_server.TallyBarMCPServer()

    plain = _headroom_call(server, {})
    assert plain["overallAdvice"] == "ok" and "hint" not in plain
    assert plain["providers"]["grok"]["reason"] == "the reading is 40 days old"
    asked = _headroom_call(server, {"refresh": True})
    assert calls == [] and asked["refresh"].startswith("not needed")

    # The same providers, last tried long ago or by a refresh that skipped them, are worth a re-read.
    snap["timestamp"] = (now - dt.timedelta(hours=3)).isoformat()
    assert "refresh=true" in _headroom_call(server, {})["hint"]
    snap["timestamp"] = (now - dt.timedelta(seconds=40)).isoformat()
    snap["diagnostics"]["refreshedProviders"] = ["claude"]
    assert "refresh=true" in _headroom_call(server, {})["hint"]
    assert "hint" not in _headroom_call(server, {"provider": "claude"})


def test_headroom_tool_reports_a_missing_cache_and_a_skipped_refresh(monkeypatch):
    server = mcp_server.TallyBarMCPServer()
    missing = _headroom_call(server, {})
    assert missing["overallAdvice"] == "unknown" and missing["providers"] == {}
    assert "no cached snapshot" in missing["note"] and "refresh=true" in missing["hint"]

    now = dt.datetime.now(dt.UTC)
    stale = {"providers": {"codex": _prov([{"label": "W", "percent": 3}], age=7200, now=now)}}
    monkeypatch.setattr(backend, "load_snapshot_with_status", lambda: (stale, "ok"))
    monkeypatch.setattr(
        backend, "_collect_once_snapshot",
        lambda args: {**stale, "diagnostics": {"refresh_skipped": "screen-locked"}},
    )
    locked = _headroom_call(server, {"refresh": True})
    assert locked["refresh"] == "skipped: screen-locked"
    assert locked["overallAdvice"] == "unknown" and locked["providers"]["codex"]["reliable"] is False


def test_headroom_and_doctor_tools_dispatch(monkeypatch):
    now = dt.datetime.now(dt.UTC)
    snap = {"providers": {"codex": _prov([{"label": "W", "percent": 1}], now=now)}}
    monkeypatch.setattr(backend, "load_snapshot_with_status", lambda: (snap, "ok"))
    monkeypatch.setattr(backend, "build_doctor_report", lambda ns: {"ok": True, "provider": ns.provider, "bg": ns.background})
    server = mcp_server.TallyBarMCPServer()
    for name, check in (
        ("tallybar_headroom", lambda d: d["providers"]["codex"]["advice"] == "ok" and d["overallAdvice"] == "ok"),
        ("tallybar_doctor", lambda d: d == {"ok": True, "provider": "codex", "bg": True}),
    ):
        resp = server.handle_message(_rpc("tools/call", {"name": name, "arguments": {"provider": "codex"}}, req_id=9))
        assert resp["result"]["isError"] is False
        assert check(json.loads(resp["result"]["content"][0]["text"]))
