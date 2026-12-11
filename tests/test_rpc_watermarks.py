"""Tests for incremental Antigravity RPC harvest (rpcWatermarks + deadline).

Covers:
  1. Unchanged cascade skipped (mark re-confirmed, absent from usage)
  2. New / changed cascade queried, mark set
  3. Failed metadata call doesn't advance the mark
  4. Deadline partial abort
  5. Missing / empty lastModifiedTime always queried
  6. Ledger integration round-trip (marks persisted + fed back as `known`)
  7. .bak recovery preserves rpcWatermarks
  8. Prune: entry-less stale mark dropped; entry-bearing mark kept with LS down
  9. No write churn when marks identical
 10. Old ledger (missing / wrong-typed rpcWatermarks) loads fine
"""

import datetime as dt
import http.server
import json
import threading
import time
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
import sys
sys.path.insert(0, str(CODE_DIR))

from providers import antigravity as agmod  # noqa: E402
from providers import cost as costmod       # noqa: E402


_LMT_A = "2026-06-07T10:00:00.000000000Z"
_LMT_B = "2026-06-07T11:30:00.000000000Z"


def _make_rpc_stubs(summaries: dict, metadata_payloads: dict | None = None,
                    calls: list | None = None, steps: dict | None = None):
    """Return a fake `_post_local_rpc` that serves deterministic responses.

    ``summaries``        – {cascadeId: lastModifiedTime} for GetAllCascadeTrajectories.
    ``metadata_payloads`` – {cascadeId: list-of-gen-dicts} for GetCascadeTrajectoryGeneratorMetadata.
    ``calls``            – if given, each RPC URL+cascadeId is appended here so the test
                           can assert which cascades were queried.
    """
    if metadata_payloads is None:
        metadata_payloads = {}
    if calls is None:
        calls = []

    traj_response = {
        "trajectorySummaries": {
            cid: {"lastModifiedTime": lmt} for cid, lmt in summaries.items()
        }
    }

    def _fake_post(url, token, metadata, per_call):
        if "GetAllCascadeTrajectories" in url:
            return 200, traj_response
        if "GetAvailableModels" in url:
            return 200, {"response": {"models": {}}}  # display-name lookup; not tracked in `calls`
        cid = metadata.get("cascadeId", "")
        if "GetCascadeTrajectorySteps" in url:
            return 200, {"steps": (steps or {}).get(cid, [])}
        # GetCascadeTrajectoryGeneratorMetadata
        calls.append(cid)
        if cid not in metadata_payloads:
            return 404, {}
        gens = metadata_payloads[cid]
        return 200, {"generatorMetadata": gens}

    return _fake_post


def _gen(step_index: int, tokens: int = 100) -> dict:
    """Minimal well-formed generatorMetadata entry."""
    return {
        "stepIndices": [step_index],
        "chatModel": {
            "usage": {
                "inputTokens": tokens,
                "cacheReadTokens": 0,
                "outputTokens": tokens // 2,
                "model": "MODEL_PLACEHOLDER_M133",
                "apiProvider": "API_PROVIDER_GOOGLE_GEMINI",
            },
            "chatStartMetadata": {"createdAt": ""},
        },
    }


def _harvest(*args, **kwargs):
    h = agmod.collect_antigravity_rpc_usage(*args, **kwargs)
    return h.usage, h.marks


def _fake_processes(pid=9999, token="tok", scheme="http"):
    return [(pid, token, scheme)]


def _fake_ports(pid):
    return [12345], {}


def test_unchanged_cascade_skipped():
    cid = "aaaa-unchanged"
    calls = []
    fake_post = _make_rpc_stubs(
        summaries={cid: _LMT_A},
        metadata_payloads={cid: [_gen(0)]},
        calls=calls,
    )
    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=fake_post):
        usage, marks = _harvest(3.0, known={cid: _LMT_A})

    assert cid not in calls
    assert cid not in usage
    assert marks.get(cid) == _LMT_A


def test_new_cascade_queried():
    cid_new = "bbbb-new"
    cid_changed = "cccc-changed"
    calls = []
    fake_post = _make_rpc_stubs(
        summaries={cid_new: _LMT_A, cid_changed: _LMT_B},
        metadata_payloads={cid_new: [_gen(1)], cid_changed: [_gen(2)]},
        calls=calls,
    )
    # Known has cid_changed at an old LMT.
    known = {cid_changed: "2026-06-06T09:00:00.000000000Z"}
    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=fake_post):
        usage, marks = _harvest(3.0, known=known)

    assert cid_new in calls
    assert cid_changed in calls
    assert cid_new in usage
    assert cid_changed in usage
    assert marks.get(cid_new) == _LMT_A
    assert marks.get(cid_changed) == _LMT_B


def test_failed_metadata_does_not_advance_mark():
    cid = "dddd-fail"
    calls = []

    def _fail_metadata(url, token, metadata, per_call):
        if "GetAllCascadeTrajectories" in url:
            return 200, {"trajectorySummaries": {cid: {"lastModifiedTime": _LMT_A}}}
        calls.append(metadata.get("cascadeId", ""))
        return 500, {}  # server error

    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=_fail_metadata):
        usage, marks = _harvest(3.0, known={})

    assert cid in calls          # call was attempted
    assert cid not in usage      # no usage — server returned 500
    assert cid not in marks      # mark NOT advanced — will be retried next refresh


def test_exception_during_metadata_does_not_advance_mark():
    cid = "eeee-exc"

    def _exc_metadata(url, token, metadata, per_call):
        if "GetAllCascadeTrajectories" in url:
            return 200, {"trajectorySummaries": {cid: {"lastModifiedTime": _LMT_A}}}
        raise OSError("connection refused")

    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=_exc_metadata):
        usage, marks = _harvest(3.0, known={})

    assert cid not in usage
    assert cid not in marks


def test_deadline_pre_list_returns_empty():
    """Deadline already expired before the list call → returns ({}. {})."""
    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports):
        usage, marks = _harvest(
            3.0, known={}, deadline=time.time() - 1.0
        )

    assert usage == {}
    assert marks == {}


def test_deadline_partial_harvest():
    """Deadline expires after the first wave → completed cascades harvested + marked; later waves unmarked."""
    cids = [f"cid-{i:02d}" for i in range(agmod._RPC_METADATA_WORKERS * 3)]

    # Thread-safe fake clock: stays before deadline until the first metadata call completes,
    # then jumps past the deadline so later worker waves abort without querying remaining cascades.
    lock = threading.Lock()
    call_count = {"n": 0}
    deadline = 100.0
    clock = [90.0]

    def _mock_time():
        with lock:
            return clock[0]

    def _timed_post(url, token, metadata, per_call):
        if "GetAllCascadeTrajectories" in url:
            return 200, {"trajectorySummaries": {
                cid: {"lastModifiedTime": _LMT_A} for cid in cids
            }}
        if "GetAvailableModels" in url:
            return 200, {"response": {"models": {}}}  # display-name lookup, not a metadata call
        with lock:
            call_count["n"] += 1
            if call_count["n"] == 1:
                clock[0] = deadline + 10.0
        return 200, {"generatorMetadata": [_gen(1)]}

    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=_timed_post), \
         patch.object(agmod.time, "time", side_effect=_mock_time):

        usage, marks = _harvest(
            3.0, known={}, deadline=deadline
        )

    # At least one cascade from the first wave was harvested and marked, while later waves
    # were aborted by the deadline and left unmarked.
    assert 1 <= len(marks) <= agmod._RPC_METADATA_WORKERS
    assert set(usage.keys()) == set(marks.keys())
    assert len(marks) < len(cids)


def test_missing_lmt_always_queried():
    cid = "ffff-nolmt"
    calls = []

    def _post(url, token, metadata, per_call):
        if "GetAllCascadeTrajectories" in url:
            # summary without a lastModifiedTime key
            return 200, {"trajectorySummaries": {cid: {}}}
        calls.append(metadata.get("cascadeId", ""))
        return 200, {"generatorMetadata": [_gen(0)]}

    # Even if 'known' has a mark, the empty LMT must still trigger a query.
    known = {cid: ""}
    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=_post):
        usage, marks = _harvest(3.0, known=known)

    assert cid in calls
    assert cid in usage
    # Mark set to empty-string — cascade will be re-queried next refresh (can't tell if changed).
    assert marks.get(cid) == ""


def test_ledger_marks_round_trip(monkeypatch, tmp_path):
    """Watermarks land in the saved ledger JSON; a second run feeds them back as `known`."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")

    today = dt.date.today().isoformat()
    cid = "gggg-round-trip"
    lmt = "2026-06-07T08:00:00.000000000Z"

    received_known = {}

    def _fake_rpc(timeout, known=None, deadline=None, **_kwargs):
        received_known.update(known or {})
        return agmod.RpcHarvest(
            {cid: [{"stepKey": "0", "u": 10, "c": 0, "o": 5,
                    "model_placeholder": "MODEL_PLACEHOLDER_M133",
                    "api_provider": "API_PROVIDER_GOOGLE_GEMINI",
                    "date": today, "hour": 9}]},
            {cid: lmt},
        )

    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", _fake_rpc)

    # First run — no prior watermarks.
    costmod.update_antigravity_token_ledger()
    saved = json.loads((tmp_path / "ledger.json").read_text())
    assert "rpcWatermarks" in saved
    assert saved["rpcWatermarks"].get(cid) == lmt

    # Second run — watermark should arrive in `known`.
    received_known.clear()
    costmod.update_antigravity_token_ledger()
    assert received_known.get(cid) == lmt


def test_bak_recovery_preserves_watermarks(monkeypatch, tmp_path):
    ledger_path = tmp_path / "ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger_path)

    today = dt.date.today().isoformat()
    cid = "hhhh-bak"
    lmt = "2026-06-07T09:00:00.000000000Z"
    good = {
        "trackingStarted": today,
        "entries": {f"{cid}#0": {"d": today, "u": 1, "c": 0, "o": 1}},
        "rpcWatermarks": {cid: lmt},
    }

    # Write good data to .bak, corrupt the main file.
    bak = ledger_path.with_name(ledger_path.name + ".bak")
    bak.write_text(json.dumps(good), encoding="utf-8")
    ledger_path.write_text("NOT JSON", encoding="utf-8")

    loaded = costmod._load_antigravity_ledger()
    assert loaded.get("rpcWatermarks", {}).get(cid) == lmt


def test_stale_mark_without_entries_is_pruned(monkeypatch, tmp_path):
    """A mark for a cascade with no persisted entries and absent from live_marks is dropped."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")

    stale_cid = "iiii-stale"
    today = dt.date.today().isoformat()
    # Pre-seed a ledger with a watermark but NO entries for stale_cid.
    (tmp_path / "ledger.json").write_text(json.dumps({
        "trackingStarted": today,
        "entries": {},
        "rpcWatermarks": {stale_cid: _LMT_A},
    }), encoding="utf-8")

    # RPC returns empty (LS not running or cascade unloaded).
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    costmod.update_antigravity_token_ledger()

    saved = json.loads((tmp_path / "ledger.json").read_text())
    assert stale_cid not in saved.get("rpcWatermarks", {})


def test_entry_bearing_mark_survives_ls_down(monkeypatch, tmp_path):
    """A mark for a cascade WITH persisted entries is kept even when the LS is down."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")

    cid = "jjjj-has-entries"
    today = dt.date.today().isoformat()
    (tmp_path / "ledger.json").write_text(json.dumps({
        "trackingStarted": today,
        "entries": {f"{cid}#0": {"d": today, "h": 9, "u": 5, "c": 0, "o": 2, "model": "Gemini 3.5 Flash (High)"}},
        "rpcWatermarks": {cid: _LMT_A},
    }), encoding="utf-8")

    # LS down — RPC returns nothing.
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    costmod.update_antigravity_token_ledger()

    saved = json.loads((tmp_path / "ledger.json").read_text())
    assert saved.get("rpcWatermarks", {}).get(cid) == _LMT_A


def test_no_write_churn_when_marks_identical(monkeypatch, tmp_path):
    """When watermarks and entries are unchanged, the ledger file is NOT re-written."""
    ledger_path = tmp_path / "ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger_path)
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")

    cid = "kkkk-no-churn"
    today = dt.date.today().isoformat()
    ledger_content = {
        "trackingStarted": today,
        "entries": {f"{cid}#0": {"d": today, "h": 9, "u": 10, "c": 0, "o": 5, "model": "Gemini 3.5 Flash (High)"}},
        "rpcWatermarks": {cid: _LMT_A},
    }
    ledger_path.write_text(json.dumps(ledger_content), encoding="utf-8")
    mtime_before = ledger_path.stat().st_mtime_ns

    # RPC re-confirms the same watermark (unchanged cascade).
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage",
                        lambda *a, **k: agmod.RpcHarvest({}, {cid: _LMT_A}))

    costmod.update_antigravity_token_ledger()

    # File must not have been re-written (mtime unchanged).
    mtime_after = ledger_path.stat().st_mtime_ns
    assert mtime_before == mtime_after, "Ledger was unnecessarily re-written despite no changes"


def test_old_ledger_without_watermarks(monkeypatch, tmp_path):
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")

    today = dt.date.today().isoformat()
    # Old-format ledger with no rpcWatermarks key.
    (tmp_path / "ledger.json").write_text(json.dumps({
        "trackingStarted": today,
        "entries": {},
    }), encoding="utf-8")

    received_known = {}

    def _fake_rpc(timeout, known=None, deadline=None, **_kwargs):
        received_known.update(known or {})
        return agmod.RpcHarvest()

    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", _fake_rpc)
    costmod.update_antigravity_token_ledger()

    # `known` was passed as empty dict — no KeyError / crash.
    assert received_known == {}


@pytest.mark.parametrize("bad_value", [None, 42, "not-a-dict", []])
def test_wrong_typed_watermarks_treated_as_empty(monkeypatch, tmp_path, bad_value):
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")

    today = dt.date.today().isoformat()
    (tmp_path / "ledger.json").write_text(json.dumps({
        "trackingStarted": today,
        "entries": {},
        "rpcWatermarks": bad_value,
    }), encoding="utf-8")

    received_known = {}

    def _fake_rpc(timeout, known=None, deadline=None, **_kwargs):
        received_known.update(known or {})
        return agmod.RpcHarvest()

    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", _fake_rpc)
    costmod.update_antigravity_token_ledger()  # must not raise

    assert received_known == {}


# --- Per-generation keys are stable across polls ------------------------------------------
# A ledger entry is keyed `<cascadeId>#<stepKey>`: stepIndices[0] when present, else
# `g<position in the generator list>` (never the position among usage-bearing records, which
# shifts between polls and would double-count or silently drop a generation).

def _gen_no_step(tokens: int = 100) -> dict:
    g = _gen(0, tokens)
    del g["stepIndices"]
    return g


def _step_keys(generations: list) -> list[str]:
    cid = "eeee-keys"
    fake_post = _make_rpc_stubs(summaries={cid: _LMT_A}, metadata_payloads={cid: generations})
    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=fake_post):
        usage, _ = _harvest(3.0)
    return [r["stepKey"] for r in usage[cid]]


def test_generation_keys_are_stable_when_a_usageless_generation_appears():
    # An earlier stepless generation has no usage on the first poll and gains it on the next:
    # the later one keeps its key, so it is neither billed twice nor dropped.
    first = [_gen(7), {"chatModel": {}}, _gen_no_step()]
    second = [_gen(7), _gen_no_step(), _gen_no_step()]
    assert _step_keys(first) == ["7", "g2"]
    assert _step_keys(second) == ["7", "g1", "g2"]


def test_step_index_keys_ignore_list_position_and_never_collide_with_g_keys():
    shifted = [{"stepIndices": [3], "chatModel": {}}, _gen(7), _gen_no_step()]
    # stepIndices[0] survives a shift; the stepless one is keyed by its list position (g2).
    assert _step_keys(shifted) == ["7", "g2"]
    assert _step_keys([_gen(1), _gen_no_step(), _gen_no_step()]) == ["1", "g1", "g2"]


def test_timeless_generations_cost_no_step_lookup():
    # Antigravity 2.23+ sends no chatStartMetadata.createdAt. The harvest leaves such a
    # generation undated (the ledger dates it from its conversation DB) and never asks the
    # server for the cascade's steps, whose reply can run past any read cap.
    cid = "ffff-steps"
    urls: list = []
    stub = _make_rpc_stubs(summaries={cid: _LMT_A}, metadata_payloads={cid: [_gen(2), _gen_no_step()]})

    def fake_post(url, *args):
        urls.append(url)
        return stub(url, *args)

    with patch.object(agmod, "find_antigravity_processes", return_value=_fake_processes()), \
         patch.object(agmod, "antigravity_ports", side_effect=_fake_ports), \
         patch.object(agmod, "_post_local_rpc", side_effect=fake_post):
        usage, _ = _harvest(3.0)
    assert [(r["stepKey"], r["date"], r["hour"]) for r in usage[cid]] == [("2", "", None), ("g1", "", None)]
    assert urls and not any("GetCascadeTrajectorySteps" in u for u in urls)


def test_undated_entries_take_the_real_date(monkeypatch, tmp_path):
    # An entry stored without an hour takes the real date and hour when a query of its
    # (changed) cascade carries one. Hourless entries never bypass the watermark skip.
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    today = dt.date.today()
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    undated, dated = "llll-undated", "mmmm-dated"
    (tmp_path / "ledger.json").write_text(json.dumps({
        "trackingStarted": yesterday,
        "entries": {
            f"{undated}#0": {"d": today.isoformat(), "u": 5, "c": 0, "o": 2, "model": "Gemini 3.5 Flash (High)"},
            f"{dated}#0": {"d": today.isoformat(), "h": 3, "u": 5, "c": 0, "o": 2, "model": "Gemini 3.5 Flash (High)"},
        },
        "rpcWatermarks": {undated: _LMT_A, dated: _LMT_A},
    }), encoding="utf-8")
    received = {}

    def _fake_rpc(timeout, known=None, deadline=None, **_kwargs):
        received.update(known or {})
        rec = {"stepKey": "0", "u": 5, "c": 0, "o": 2, "model_placeholder": "MODEL_PLACEHOLDER_M133",
               "api_provider": "API_PROVIDER_GOOGLE_GEMINI", "date": yesterday, "hour": 22}
        return agmod.RpcHarvest({undated: [rec]}, {undated: _LMT_A, dated: _LMT_A})

    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", _fake_rpc)
    costmod.update_antigravity_token_ledger()
    assert received == {undated: _LMT_A, dated: _LMT_A}
    entries = json.loads((tmp_path / "ledger.json").read_text())["entries"]
    assert (entries[f"{undated}#0"]["d"], entries[f"{undated}#0"]["h"]) == (yesterday, 22)
    assert (entries[f"{dated}#0"]["d"], entries[f"{dated}#0"]["h"]) == (today.isoformat(), 3)


# --- Loopback HTTP/1.1 parallel harvest & persistent connection tests ---------------------

class _CountingHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass):
        self.tcp_connections = 0
        self._conn_lock = threading.Lock()
        super().__init__(server_address, RequestHandlerClass)

    def get_request(self):
        req, addr = super().get_request()
        with self._conn_lock:
            self.tcp_connections += 1
        return req, addr


def _start_loopback_server(handler_cls):
    server = _CountingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_loopback_parallel_harvest_100_cascades_reuses_connections_within_budget():
    """100 cascades over HTTP/1.1 finish well within 4.0 s and reuse <= workers + 1 TCP sockets."""
    all_cids = [f"cascade-{i:03d}" for i in range(100)]
    unchanged_cids = set(all_cids[:5])
    failing_cids = set(all_cids[5:7])
    expected_ok_cids = set(all_cids[7:])
    expected_token = "loopback-csrf-token"

    requested_meta: list[str] = []
    seen_tokens: list[str] = []
    meta_lock = threading.Lock()

    class _RpcHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            content_len = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(content_len) if content_len else b"{}"
            body = json.loads(raw.decode("utf-8"))
            with meta_lock:
                seen_tokens.append(self.headers.get("X-Codeium-Csrf-Token", ""))

            if self.path.endswith("/GetAllCascadeTrajectories"):
                payload = {
                    "trajectorySummaries": {
                        cid: {"lastModifiedTime": _LMT_A} for cid in all_cids
                    }
                }
                status = 200
            elif self.path.endswith("/GetAvailableModels"):
                payload = {
                    "response": {
                        "models": {
                            "m1": {
                                "model": "MODEL_PLACEHOLDER_M133",
                                "displayName": "Gemini Test Model",
                            }
                        }
                    }
                }
                status = 200
            elif self.path.endswith("/GetCascadeTrajectoryGeneratorMetadata"):
                cid = body.get("cascadeId", "")
                with meta_lock:
                    requested_meta.append(cid)
                time.sleep(0.025)  # 95 * 25ms = 2.38s serial vs ~0.35s across 8 workers
                if cid in failing_cids:
                    status = 500
                    payload = {"error": "transient failure"}
                else:
                    idx = int(cid.rsplit("-", 1)[1])
                    status = 200
                    payload = {"generatorMetadata": [_gen(idx, tokens=100 + idx)]}
            else:
                status = 404
                payload = {}

            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    server = _start_loopback_server(_RpcHandler)
    port = server.server_address[1]
    known = {cid: _LMT_A for cid in unchanged_cids}
    try:
        started = time.monotonic()
        with patch.object(agmod, "find_antigravity_processes", return_value=[(9999, expected_token, "http")]), \
             patch.object(agmod, "antigravity_ports", return_value=([port], {})):
            harvest = agmod.collect_antigravity_rpc_usage(4.0, known=known, deadline=time.time() + 4.0)
        elapsed = time.monotonic() - started

        assert elapsed < 4.0
        assert server.tcp_connections <= agmod._RPC_METADATA_WORKERS + 1
        assert len(harvest.listed) == 100
        assert harvest.listing_complete is True
        assert set(requested_meta) == expected_ok_cids | failing_cids
        assert all(tok == expected_token for tok in seen_tokens)
        assert set(harvest.usage.keys()) == expected_ok_cids
        assert set(harvest.marks.keys()) == unchanged_cids | expected_ok_cids
        for cid in failing_cids:
            assert cid not in harvest.marks
            assert cid not in harvest.usage
        sample = harvest.usage["cascade-010"][0]
        assert sample["model_display"] == "Gemini Test Model"
    finally:
        server.shutdown()
        server.server_close()


def test_loopback_stale_keepalive_reconnects_once():
    """A stale keep-alive disconnect triggers one reconnect; persistent disconnects raise."""
    state = {"reqs_on_first_conn": 0}
    lock = threading.Lock()

    class _StaleKeepAliveHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            content_len = int(self.headers.get("Content-Length") or "0")
            if content_len:
                self.rfile.read(content_len)
            with lock:
                state["reqs_on_first_conn"] += 1
                req_num = state["reqs_on_first_conn"]
            if self.path == "/drop-always":
                self.close_connection = True
                return
            if req_num == 2:
                # Simulate server closing an idle keep-alive socket without sending a response.
                self.close_connection = True
                return
            encoded = json.dumps({"ok": True, "req": req_num}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    server = _start_loopback_server(_StaleKeepAliveHandler)
    port = server.server_address[1]
    session = agmod._LocalRpcSession()
    try:
        st1, data1 = session.post(f"http://127.0.0.1:{port}/ok", "tok", {"a": 1}, 3.0)
        assert st1 == 200 and data1["ok"] is True
        st2, data2 = session.post(f"http://127.0.0.1:{port}/ok", "tok", {"a": 2}, 3.0)
        assert st2 == 200 and data2["ok"] is True
        assert server.tcp_connections == 2

        # Persistent disconnect on a fresh connection must fail instead of looping.
        with pytest.raises(Exception):
            session.post(f"http://127.0.0.1:{port}/drop-always", "tok", {"a": 3}, 3.0)
    finally:
        session.close()
        server.shutdown()
        server.server_close()


def test_loopback_session_refuses_redirects_and_omits_empty_csrf():
    """_LocalRpcSession never follows 3xx responses and omits X-Codeium-Csrf-Token when empty."""
    target_hits: list[str] = []

    class _RedirectAndCsrfHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            content_len = int(self.headers.get("Content-Length") or "0")
            if content_len:
                self.rfile.read(content_len)
            if self.path == "/target":
                target_hits.append("POST")
                encoded = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
                return
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/target")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            encoded = json.dumps({
                "hasCsrf": "X-Codeium-Csrf-Token" in self.headers,
                "csrf": self.headers.get("X-Codeium-Csrf-Token", ""),
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    server = _start_loopback_server(_RedirectAndCsrfHandler)
    port = server.server_address[1]
    session = agmod._LocalRpcSession()
    try:
        st, data = session.post(f"http://127.0.0.1:{port}/echo", "", {}, 3.0)
        assert st == 200 and data == {"hasCsrf": False, "csrf": ""}

        st, data = session.post(f"http://127.0.0.1:{port}/echo", "secret", {}, 3.0)
        assert st == 200 and data == {"hasCsrf": True, "csrf": "secret"}

        with pytest.raises(urllib.error.HTTPError) as exc:
            session.post(f"http://127.0.0.1:{port}/redirect", "secret", {}, 3.0)
        assert exc.value.code == 302
        assert target_hits == []
    finally:
        session.close()
        server.shutdown()
        server.server_close()


def test_loopback_deadline_partial_harvest():
    """Real loopback harvest stops promptly at the deadline and returns a partial harvest."""
    all_cids = [f"slow-{i:02d}" for i in range(40)]

    class _SlowRpcHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            content_len = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(content_len) if content_len else b"{}"
            body = json.loads(raw.decode("utf-8"))
            if self.path.endswith("/GetAllCascadeTrajectories"):
                payload = {"trajectorySummaries": {cid: {"lastModifiedTime": _LMT_A} for cid in all_cids}}
            elif self.path.endswith("/GetAvailableModels"):
                payload = {"response": {"models": {}}}
            else:
                time.sleep(0.06)
                idx = int(body.get("cascadeId", "slow-00").rsplit("-", 1)[1])
                payload = {"generatorMetadata": [_gen(idx)]}
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    server = _start_loopback_server(_SlowRpcHandler)
    port = server.server_address[1]
    try:
        started = time.monotonic()
        with patch.object(agmod, "find_antigravity_processes", return_value=[(9999, "tok", "http")]), \
             patch.object(agmod, "antigravity_ports", return_value=([port], {})):
            harvest = agmod.collect_antigravity_rpc_usage(4.0, known={}, deadline=time.time() + 0.18)
        elapsed = time.monotonic() - started

        assert elapsed < 1.0
        assert 1 <= len(harvest.marks) < len(all_cids)
        assert set(harvest.usage.keys()) == set(harvest.marks.keys())
    finally:
        server.shutdown()
        server.server_close()
