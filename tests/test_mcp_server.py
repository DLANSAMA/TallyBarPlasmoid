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

    # Non-object request -> -32600 Invalid Request
    arr_err = json.loads(server.handle_line("[1, 2, 3]\n"))
    assert arr_err["error"]["code"] == mcp_server.ERR_INVALID_REQUEST

    # Wrong jsonrpc version -> -32600
    ver_err = server.handle_message({"jsonrpc": "1.0", "id": 5, "method": "ping"})
    assert ver_err["error"]["code"] == mcp_server.ERR_INVALID_REQUEST
    assert ver_err["id"] == 5

    # Unknown method -> -32601
    unk_err = server.handle_message(_rpc("resources/list", req_id=6))
    assert unk_err["error"]["code"] == mcp_server.ERR_METHOD_NOT_FOUND
    assert unk_err["id"] == 6


def test_mcp_tools_list_exposes_four_read_only_tools():
    server = mcp_server.TallyBarMCPServer()
    resp = server.handle_message(_rpc("tools/list", req_id=1))
    tools = resp["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == [
        "tallybar_snapshot",
        "tallybar_cost",
        "tallybar_blocks",
        "tallybar_cost_history",
    ]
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
    assert payload == backend.load_snapshot()
    assert "claude" in payload["providers"] and "codex" in payload["providers"]

    # Provider filter
    filtered = server.handle_message(
        _rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {"provider": "claude"}}, req_id=2)
    )
    filtered_payload = json.loads(filtered["result"]["content"][0]["text"])
    assert list(filtered_payload["providers"].keys()) == ["claude"]


def test_mcp_tool_snapshot_refresh_forces_background_and_no_notifications(monkeypatch):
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
    ],
)
def test_mcp_invalid_params_return_32602(params):
    server = mcp_server.TallyBarMCPServer()
    resp = server.handle_message(_rpc("tools/call", params, req_id=99))
    assert resp["id"] == 99
    assert resp["error"]["code"] == mcp_server.ERR_INVALID_PARAMS


def test_mcp_scrubs_credentials_in_errors(monkeypatch):
    secret_bearer = "Bearer sk-ant-sid01-SuperSecretToken1234567890"
    secret_cookie = "sessionKey=sk-ant-sid01-AnotherSecretCookie99999"

    def _boom():
        raise RuntimeError(f"upstream failed with {secret_bearer} and {secret_cookie}")

    monkeypatch.setattr(backend, "load_snapshot", _boom)
    server = mcp_server.TallyBarMCPServer()

    resp = server.handle_message(
        _rpc("tools/call", {"name": "tallybar_snapshot", "arguments": {}}, req_id=42)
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
    assert bad_resp["error"]["code"] == mcp_server.ERR_INVALID_PARAMS
    assert "AnotherSecretCookie99999" not in bad_resp["error"]["message"]
    assert "[REDACTED]" in bad_resp["error"]["message"]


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
    assert len(responses[2]["result"]["tools"]) == 4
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
    assert len(parsed[1]["result"]["tools"]) == 4
    assert list(json.loads(parsed[2]["result"]["content"][0]["text"])["providers"].keys()) == ["claude"]
    assert "claude" in json.loads(parsed[3]["result"]["content"][0]["text"])["providers"]
    assert "claude" in json.loads(parsed[4]["result"]["content"][0]["text"])["providers"]
    assert json.loads(parsed[5]["result"]["content"][0]["text"])["mode"] == "week"
