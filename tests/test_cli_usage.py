"""Antigravity CLI (agy) token capture via statusLine push + fold-in to the cost summary."""

import datetime as dt
import io
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
CLI_DIR = Path(__file__).parent.parent / "integrations" / "antigravity_cli"
sys.path.insert(0, str(CODE_DIR))
sys.path.insert(0, str(CLI_DIR))

from providers import cost as costmod  # noqa: E402
import pricing_data  # noqa: E402
from providers import antigravity as agmod  # noqa: E402
import cli_statusline_capture as cap  # noqa: E402


@pytest.fixture(autouse=True)
def _no_live_rpc(monkeypatch):
    # Unit tests must never reach a live Antigravity language server. Default the RPC source to
    # empty; tests exercising the RPC fold override this with their own fake payload.
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

# A real statusLine payload (captured live from agy) — the confirmed schema.
REAL_PAYLOAD = {
    "session_id": "cafe1234-0000-0000-0000-0000000000ce",
    "model": {"id": "Gemini 3.5 Flash (High)"},
    "plan_tier": "Google AI Ultra",
    "context_window": {
        "total_input_tokens": 61794,
        "total_output_tokens": 4798,
        "used_percentage": 5.89,
        "current_usage": {
            "input_tokens": 2321,
            "output_tokens": 2213,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 48848,
        },
    },
}


def test_extract_real_schema():
    sid, agg = cap._extract(REAL_PAYLOAD)
    assert sid == "cafe1234-0000-0000-0000-0000000000ce"
    # u = total_input(61794) - cache_read(48848) = 12946 ; c = 48848 ; o = total_output(4798)
    assert agg == {"u": 12946, "c": 48848, "o": 4798, "t": 0, "x": 0}


@pytest.fixture
def cli_paths(tmp_path, monkeypatch):
    usage = tmp_path / "antigravity_cli_usage.json"
    monkeypatch.setattr(cap, "USAGE_PATH", usage)
    monkeypatch.setattr(cap, "_LOCK_PATH", tmp_path / "antigravity_cli_usage.lock")
    monkeypatch.setattr(cap, "_RAW_DUMP", tmp_path / "raw.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", usage)
    return usage


def _run_capture(monkeypatch, payload):
    monkeypatch.setattr(cap._sys, "stdin", io.StringIO(json.dumps(payload)))
    cap.main()


def test_capture_writes_ledger(cli_paths, monkeypatch):
    _run_capture(monkeypatch, REAL_PAYLOAD)
    data = json.loads(cli_paths.read_text())
    assert list(data["entries"]) == ["cli:cafe1234-0000-0000-0000-0000000000ce"]
    e = data["entries"]["cli:cafe1234-0000-0000-0000-0000000000ce"]
    assert (e["u"], e["c"], e["o"]) == (12946, 48848, 4798)
    assert e["model"] == "Gemini 3.5 Flash (High)"


def test_normalize_model_name():
    assert costmod._normalize_model_name("Gemini 3.5 Flash (High)") == "gemini-3.5-flash"
    assert costmod._normalize_model_name("Gemini 3.1 Pro (High)") == "gemini-3.1-pro"


def test_cli_priced_per_model_not_pro_default(cli_paths, monkeypatch, tmp_path):
    """A Flash CLI session must cost less than the same tokens at the Pro default rate."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ide_ledger.json")
    # A pinned catalog: the resolution order is under test, not today's LiteLLM rates
    # No gpt-oss key,
    # so that one must come from _EXTRA_MODEL_PRICES. 3.6 Flash is here because the real
    # active pricing always carries its embedded _FALLBACK_PRICING row.
    catalog = {"gemini-3.5-flash": {"input": 1.5, "output": 9.0, "cache_read": 0.15},
               "gemini-3.6-flash": {"input": 0.75, "output": 3.75, "cache_read": 0.075},
               "gemini-3.1-pro": {"input": 2.0, "output": 12.0, "cache_read": 0.2},
               "claude-opus-4-6": {"input": 5.0, "output": 25.0, "cache_read": 0.5}}
    monkeypatch.setattr(costmod, "model_pricing", lambda name, *a, **k: dict(catalog.get(name, {})))
    today = dt.date.today().isoformat()
    toks = {"u": 100000, "c": 0, "o": 50000, "t": 0, "x": 0}

    def cost_with(entry):
        cli_paths.write_text(json.dumps({"trackingStarted": today, "entries": {"cli:s": {"d": today, **entry}}}))
        s = costmod.antigravity_ledger_cost_summary()
        return next(b for b in s["weeklyTokenUsage"] if b["date"] == today)["cost"]

    flash_cost = cost_with({"model": "Gemini 3.5 Flash (High)", **toks})
    pro_cost = cost_with(toks)  # no model -> Gemini 3.1 Pro default
    # Claude Opus uses hyphen version key (claude-opus-4-6); the dot->hyphen fallback must find it,
    # so Opus prices ABOVE Pro (not silently falling back to the Pro default).
    opus_cost = cost_with({"model": "Claude Opus 4.6 (Thinking)", **toks})
    # GPT-OSS has no catalog price -> our embedded estimate (cheap), must NOT fall back to Pro.
    oss_cost = cost_with({"model": "GPT-OSS 120B", **toks})
    # Gemini 3.6 Flash ($0.75/$3.75, below 3.5 Flash's $1.50/$9) must NOT fall back to Pro.
    flash36_cost = cost_with({"model": "Gemini 3.6 Flash (High)", **toks})
    assert 0 < oss_cost < flash36_cost < flash_cost < pro_cost < opus_cost


def test_gemini_36_enums_resolve(monkeypatch, tmp_path):
    """me-only ledger entries for the 3.6 Flash effort trio must resolve (display
    AND pricing) via the static enum table, not fall to the Pro default."""
    for enum in (1264, 1265, 1266):
        name = costmod._MODEL_ENUM_NAMES[enum]
        assert name.startswith("Gemini 3.6 Flash")
        assert costmod._normalize_model_name(name) == "gemini-3.6-flash"
    assert "gemini-3.6-flash" in dict(pricing_data._FALLBACK_PRICING)


def test_extra_model_prices_never_shadow_an_embedded_fallback_row():
    """_FALLBACK_PRICING rows are always merged into the active pricing, so _prices_for
    finds them first and an _EXTRA_MODEL_PRICES entry with the same key is never read."""
    fallback_keys = {key for key, _ in pricing_data._FALLBACK_PRICING}
    assert not set(costmod._EXTRA_MODEL_PRICES) & fallback_keys


def test_capture_is_idempotent_overwrite(cli_paths, monkeypatch):
    _run_capture(monkeypatch, REAL_PAYLOAD)
    bigger = json.loads(json.dumps(REAL_PAYLOAD))
    bigger["context_window"]["total_input_tokens"] = 90000
    bigger["context_window"]["total_output_tokens"] = 9000
    _run_capture(monkeypatch, bigger)
    data = json.loads(cli_paths.read_text())
    assert len(data["entries"]) == 1
    e = data["entries"]["cli:cafe1234-0000-0000-0000-0000000000ce"]
    assert e["u"] == 90000 - 48848 and e["o"] == 9000


def test_summary_includes_cli_tokens(cli_paths, monkeypatch, tmp_path):
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ide_ledger.json")
    _run_capture(monkeypatch, REAL_PAYLOAD)

    summary = costmod.antigravity_ledger_cost_summary()
    assert summary is not None
    today = dt.date.today().isoformat()
    bucket = next(b for b in summary["weeklyTokenUsage"] if b["date"] == today)
    # Token volume = total processed = uncached input + cached re-read + output (the
    # industry-standard total; cached is billed at the discounted cache-read rate in the
    # cost and shown as its own lane in the breakdown).
    assert bucket["tokens"] == 12946 + 48848 + 4798  # 66592


def test_cache_counted_in_volume_and_billed(monkeypatch, tmp_path):
    # Cached re-reads are part of the standard token VOLUME AND are billed in the cost
    # (at the cache-read rate). More cache -> more tokens AND more cost.
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(costmod, "model_pricing",
                        lambda *a, **k: {"input": 10.0, "output": 10.0, "cache_read": 10.0})
    today = dt.date.today().isoformat()

    def vol_and_cost(c):
        ledger.write_text(json.dumps({"trackingStarted": today, "entries": {
            "conv:0": {"d": today, "me": 1133, "u": 100000, "c": c, "o": 50000, "t": 0, "x": 0}}}))
        b = next(x for x in costmod.antigravity_ledger_cost_summary()["weeklyTokenUsage"]
                 if x["date"] == today)
        return b["tokens"], b["cost"]

    tok0, cost0 = vol_and_cost(0)
    tok1, cost1 = vol_and_cost(900000)
    assert tok1 == tok0 + 900000
    assert cost1 > cost0           # and billed (at the cache-read rate)


def test_relaxed_gate_shows_cli_when_ide_not_running(cli_paths, monkeypatch, tmp_path):
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ide_ledger.json")
    _run_capture(monkeypatch, REAL_PAYLOAD)

    providers = {"antigravity": {"label": "Antigravity", "status": "not-running", "limits": []}}
    costmod.apply_cost_summaries(providers, costmod.compute_local_cost_summaries())
    assert "costSummary" in providers["antigravity"]


def test_pb_find_usage_is_model_agnostic():
    # usage record: field1=model enum 1133 (Flash), field2=100 input, field3=50 output, field6=24 marker
    blob = bytes([0x08, 0xED, 0x08, 0x10, 0x64, 0x18, 0x32, 0x30, 0x18])
    found = costmod._pb_find_usage(blob)
    assert found and found[0].get(1) == 1133 and found[0].get(2) == 100 and found[0].get(6) == 24
    assert found[0].get(1) != 1016


def test_desktop_entry_priced_by_model_enum(monkeypatch, tmp_path):
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    today = dt.date.today().isoformat()
    toks = {"u": 100000, "c": 0, "o": 50000, "t": 0, "x": 0}

    def cost_with(enum):
        ledger.write_text(json.dumps({"trackingStarted": today, "entries": {"x:0": {"d": today, "me": enum, **toks}}}))
        s = costmod.antigravity_ledger_cost_summary()
        return next(b for b in s["weeklyTokenUsage"] if b["date"] == today)["cost"]

    flash = cost_with(1133)   # -> gemini-3.5-flash $0.5/$3
    pro = cost_with(1016)     # -> gemini-3-pro $2/$12
    assert 0 < flash < pro


def test_learned_model_name_heals_unmapped_enum_to_real_name(monkeypatch, tmp_path):
    """A model enum GetAvailableModels reports live (even with zero usage this run) gets
    remembered in the ledger's learnedModelNames, healing ANY entry with that enum --
    including a disk-scan entry from an entirely separate run -- to its real picker name
    instead of the generic "Model M<N>" placeholder. The learned name must also survive a
    later run where Antigravity has closed and the RPC returns nothing at all."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger_path = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger_path)
    today = dt.date.today().isoformat()

    # Seed a disk-scan-style entry (me only, no model string) for an enum not in
    # _MODEL_ENUM_NAMES -- simulating a prior scan that couldn't name it.
    assert 1084 not in costmod._MODEL_ENUM_NAMES
    ledger_path.write_text(json.dumps({
        "trackingStarted": today,
        "entries": {"disk-stem:0": {"d": today, "u": 100000, "c": 0, "o": 50000, "me": 1084}},
    }))

    def _fake_rpc_with_learned(timeout, known=None, deadline=None, **_kw):
        # zero NEW usage this run -- the model was only seen via GetAvailableModels
        return agmod.RpcHarvest(learned_names={"MODEL_PLACEHOLDER_M84": "Gemini 4.0 Ultra"})

    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", _fake_rpc_with_learned)

    summary = costmod.antigravity_ledger_cost_summary()
    labels = {row["model"] for row in summary["modelBreakdown"]}
    assert "Gemini 4.0 Ultra" in labels
    assert "Model M84" not in labels

    saved = json.loads(ledger_path.read_text())
    assert saved["learnedModelNames"].get("1084") == "Gemini 4.0 Ultra"

    # Antigravity has since closed -- the RPC returns nothing at all -- but the persisted
    # learned name must still heal the entry, not just during the run it was captured.
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())
    summary2 = costmod.antigravity_ledger_cost_summary()
    labels2 = {row["model"] for row in summary2["modelBreakdown"]}
    assert "Gemini 4.0 Ultra" in labels2


def test_unmapped_enum_shows_self_documenting_placeholder_not_other(monkeypatch, tmp_path):
    # A model placeholder Antigravity has started using ahead of a _MODEL_ENUM_NAMES
    # update (enum = 1000 + N, matching MODEL_PLACEHOLDER_M<N> everywhere else in this
    # codebase) must read as "Model M84" in the cost breakdown, not silently collapse
    # into an unidentifiable "Other" bucket.
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    today = dt.date.today().isoformat()
    toks = {"u": 100000, "c": 0, "o": 50000, "t": 0, "x": 0}
    assert 1084 not in costmod._MODEL_ENUM_NAMES  # sanity: this test is about an UNMAPPED enum
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": {"x:0": {"d": today, "me": 1084, **toks}}}))
    summary = costmod.antigravity_ledger_cost_summary()
    labels = {row["model"] for row in summary["modelBreakdown"]}
    assert "Model M84" in labels
    assert "Other" not in labels and "Unknown" not in labels


_FLASH_38 = {"input": 0.75, "output": 3.75, "cache_read": 0.075}
_PRO_31 = {"input": 2.0, "output": 12.0, "cache_read": 0.2}


def _summary_for_disk_entry(monkeypatch, tmp_path, me, learned=None, pinned_catalog=True):
    """Summarize a ledger holding ONE disk-scan entry (enum only, no model string).
    pinned_catalog=False prices it through the real pricing chain instead."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    if pinned_catalog:
        catalog = {"gemini-3.8-flash": _FLASH_38, "gemini-3.1-pro": _PRO_31}
        monkeypatch.setattr(costmod, "model_pricing", lambda name, *a, **k: dict(catalog.get(name, {})))
    today = dt.date.today().isoformat()
    body = {"trackingStarted": today,
            "entries": {"disk-stem:0": {"d": today, "me": me, "u": 1000, "c": 200, "o": 500}}}
    if learned:
        body["learnedModelNames"] = learned
    ledger.write_text(json.dumps(body))
    return costmod.antigravity_ledger_cost_summary()


# 1000 input + 200 cache read + 500 output: $0.00264 at 3.8 Flash, $0.00804 at the Pro default.
_FLASH_38_COST = (1000 * 0.75 + 200 * 0.075 + 500 * 3.75) / 1e6


def test_learned_enum_bills_at_its_learned_model_not_the_pro_default(monkeypatch, tmp_path):
    """A disk entry carries only the model enum. When that enum is known only from the
    ledger's learnedModelNames, pricing must use the learned name, not the gemini-3.1-pro default."""
    assert 1999 not in costmod._MODEL_ENUM_NAMES  # this test is about a LEARNED-only enum
    summary = _summary_for_disk_entry(monkeypatch, tmp_path, 1999,
                                      learned={"1999": "Gemini 3.8 Flash (High)"})
    assert summary["cost30d"] == pytest.approx(_FLASH_38_COST)
    assert {row["model"] for row in summary["modelBreakdown"]} == {"Gemini 3.8 Flash"}


def test_static_enum_table_prices_gemini_3_8_flash_without_learned_names(monkeypatch, tmp_path):
    """Cold start / a machine that never ran the live RPC: no learnedModelNames, so the
    static table alone must name and price the current Flash enums."""
    for me in (1318, 1319, 1320, 1322):
        summary = _summary_for_disk_entry(monkeypatch, tmp_path, me)
        assert summary["cost30d"] == pytest.approx(_FLASH_38_COST), me
        assert {row["model"] for row in summary["modelBreakdown"]} == {"Gemini 3.8 Flash"}


def test_static_enum_table_names_and_prices_gemini_4_argon(monkeypatch, tmp_path):
    """Offline (no catalog on disk), the embedded row prices Argon at $2 in / $0.10 cache
    read / $10 out through 2026-11-30, and $4 / $0.20 / $20 from 2026-12-01."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    rate = 1.0 if dt.date.today() < dt.date(2026, 12, 1) else 2.0
    for me in (1417, 1418, 1419):
        summary = _summary_for_disk_entry(monkeypatch, tmp_path, me, pinned_catalog=False)
        assert {row["model"] for row in summary["modelBreakdown"]} == {"Gemini 4 Argon"}
        assert summary["cost30d"] == pytest.approx(rate * (1000 * 2.0 + 200 * 0.10 + 500 * 10.0) / 1e6), me


def test_static_enum_table_names_and_prices_gemini_helium_and_current_models(monkeypatch, tmp_path):
    """Offline (no catalog on disk), Helium, Carbon, Hydrogen, Neon, and image enums name
    cleanly, bill at their published rates with no 200K surcharge, and never mark unpriced."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    carbon_mult = 1.0 if dt.date.today() < dt.date(2026, 12, 1) else 2.0
    cases = [
        ((1556, 1557, 1558, 1559, 1561, 1562, 1669), "Gemini Helium", (1.50, 0.075, 7.50)),
        ((1427, 1437, 1438), "Gemini Carbon", (2.00 * carbon_mult, 0.10 * carbon_mult, 10.00 * carbon_mult)),
        ((1461, 1462, 1463, 1464), "Gemini 4 Hydrogen", (1.50, 0.075, 7.50)),
        ((1525, 1526, 1527, 1528, 1530, 1531), "Gemini Hydrogen", (1.50, 0.075, 7.50)),
        ((1465, 1466, 1467, 1468), "Gemini 4 Neon", (3.00, 0.15, 15.00)),
        ((1532, 1533, 1534, 1535), "Gemini Neon", (3.00, 0.15, 15.00)),
        ((1470,), "Nano Banana 3", (1.50, 0.15, 7.50)),
        ((1021,), "Gemini 3.1 Flash Image", (0.50, 0.05, 3.00)),
    ]
    for enums, label, (inp, cache, out) in cases:
        expected = (1000 * inp + 200 * cache + 500 * out) / 1e6
        for me in enums:
            summary = _summary_for_disk_entry(monkeypatch, tmp_path, me, pinned_catalog=False)
            assert {row["model"] for row in summary["modelBreakdown"]} == {label}, me
            assert summary["cost30d"] == pytest.approx(expected), me
            assert "unpricedModels" not in summary, me

    # Verify flat 1M pricing on Helium: a >200K-token prompt stays at base rates.
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    today = dt.date.today().isoformat()
    ledger.write_text(json.dumps({
        "trackingStarted": today,
        "entries": {"long:0": {"d": today, "me": 1556, "u": 250_000, "c": 50_000, "o": 1_000}},
    }))
    long_summary = costmod.antigravity_ledger_cost_summary()
    assert long_summary["cost30d"] == pytest.approx((250_000 * 1.50 + 50_000 * 0.075 + 1_000 * 7.50) / 1e6)


def test_orchestrator_aliases_price_underlying_model_and_keep_distinct_labels(monkeypatch, tmp_path):
    """Orchestrator (<Model>) aliases unwrap their parenthetical to price at the underlying
    Gemini model instead of collapsing to an unpriced 'orchestrator' key."""
    monkeypatch.setattr(pricing_data, "PRICING_CACHE_PATH", tmp_path / "missing" / "pricing_cache.json")
    mult = 1.0 if dt.date.today() < dt.date(2026, 12, 1) else 2.0
    cases = [
        (1537, "Orchestrator (Neon)", (3.00, 0.15, 15.00)),
        (1667, "Orchestrator (Carbon)", (2.00 * mult, 0.10 * mult, 10.00 * mult)),
        (1681, "Orchestrator (Argon)", (2.00 * mult, 0.10 * mult, 10.00 * mult)),
    ]
    for me, label, (inp, cache, out) in cases:
        summary = _summary_for_disk_entry(monkeypatch, tmp_path, me, pinned_catalog=False)
        assert {row["model"] for row in summary["modelBreakdown"]} == {label}, me
        assert summary["cost30d"] == pytest.approx((1000 * inp + 200 * cache + 500 * out) / 1e6), me
        assert "unpricedModels" not in summary, me


def test_antigravity_model_breakdown_per_window(monkeypatch, tmp_path):
    """modelBreakdown1d / modelBreakdown7d / modelBreakdown each cover only their own
    window: one model used today, one three days ago, one 20 days ago."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(costmod, "model_pricing", lambda name, *a, **k: dict(_PRO_31))
    today = dt.date.today()

    def day(n):
        return (today - dt.timedelta(days=n)).isoformat()

    used = ((0, 1318), (3, 1418), (20, 1036))  # 3.8 Flash, 4 Argon, 3.1 Pro
    entries = {f"stem{i}:0": {"d": day(n), "me": me, "u": 1000, "c": 0, "o": 100}
               for i, (n, me) in enumerate(used)}
    ledger.write_text(json.dumps({"trackingStarted": day(30), "entries": entries}))
    summary = costmod.antigravity_ledger_cost_summary()
    names = {k: {row["model"] for row in summary[k]}
             for k in ("modelBreakdown1d", "modelBreakdown7d", "modelBreakdown")}
    assert names["modelBreakdown1d"] == {"Gemini 3.8 Flash"}
    assert names["modelBreakdown7d"] == {"Gemini 3.8 Flash", "Gemini 4 Argon"}
    assert names["modelBreakdown"] == {"Gemini 3.8 Flash", "Gemini 4 Argon", "Gemini 3.1 Pro"}
    assert sum(r["cost"] for r in summary["modelBreakdown1d"]) == pytest.approx(summary["costToday"], abs=1e-6)
    assert sum(r["cost"] for r in summary["modelBreakdown7d"]) == pytest.approx(summary["cost7d"], abs=1e-6)


def test_no_summary_without_tokens(cli_paths, monkeypatch, tmp_path):
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ide_ledger.json")
    providers = {"antigravity": {"label": "Antigravity", "status": "ok", "limits": []}}
    costmod.apply_cost_summaries(providers, costmod.compute_local_cost_summaries())
    assert "costSummary" not in providers["antigravity"]  # subscription price NOT shown


def test_google_ai_tier_propagates_to_gemini_when_ok():
    """Only Antigravity's GetUserStatus exposes the exact Google AI tier name; Gemini
    and Antigravity share one subscription, so apply_cost_summaries (via
    google_ai_subscription_tier) must copy it onto providers['gemini']['tier'] whenever
    Gemini's own fetch came back 'ok'."""
    providers = {
        "antigravity": {"label": "Antigravity", "status": "ok", "tier": "Google AI Ultra", "limits": []},
        "gemini": {"label": "Gemini", "status": "ok", "limits": []},
    }
    costmod.apply_cost_summaries(providers, {})
    assert providers["gemini"]["tier"] == "Google AI Ultra"


def test_google_ai_tier_not_propagated_when_gemini_not_ok():
    # Gemini's own fetch failed this run (e.g. unauthorized) -- don't stamp a tier onto
    # a provider entry whose data isn't actually live.
    providers = {
        "antigravity": {"label": "Antigravity", "status": "ok", "tier": "Google AI Ultra", "limits": []},
        "gemini": {"label": "Gemini", "status": "unauthorized", "limits": []},
    }
    costmod.apply_cost_summaries(providers, {})
    assert "tier" not in providers["gemini"]


def test_google_ai_tier_not_propagated_when_tier_not_google_ai():
    # google_ai_subscription_tier only recognises tiers that literally start with
    # "google ai" -- an unrelated/blank Antigravity tier must not leak onto Gemini.
    providers = {
        "antigravity": {"label": "Antigravity", "status": "ok", "tier": "Free", "limits": []},
        "gemini": {"label": "Gemini", "status": "ok", "limits": []},
    }
    costmod.apply_cost_summaries(providers, {})
    assert "tier" not in providers["gemini"]


def test_rpc_model_pricing_key():
    # MODEL_PLACEHOLDER_M<N> resolves via enum (1000+N) to the EXACT picker display name
    # (verified live against GetAvailableModels 2026-06-09); apiProvider is the fallback family.
    assert costmod._rpc_model_pricing_key("MODEL_PLACEHOLDER_M133", "API_PROVIDER_GOOGLE_GEMINI") == "Gemini 3.5 Flash"
    assert costmod._rpc_model_pricing_key("MODEL_PLACEHOLDER_M132", "API_PROVIDER_GOOGLE_GEMINI") == "Gemini 3.5 Flash (High)"
    assert costmod._rpc_model_pricing_key("MODEL_PLACEHOLDER_M26", "API_PROVIDER_ANTHROPIC_VERTEX") == "Claude Opus 4.6 (Thinking)"
    # M16 is Gemini 3.1 Pro (High) — there is NO "Gemini 3 Pro" in the picker.
    assert costmod._rpc_model_pricing_key("MODEL_PLACEHOLDER_M16", "API_PROVIDER_GOOGLE_GEMINI") == "Gemini 3.1 Pro (High)"
    # Unknown placeholder -> provider-family fallback (never silently Gemini for a Claude model)
    assert costmod._rpc_model_pricing_key("MODEL_PLACEHOLDER_M999", "API_PROVIDER_ANTHROPIC_VERTEX") == "claude-opus-4-6"
    assert costmod._rpc_model_pricing_key("", "API_PROVIDER_GOOGLE_GEMINI") == "gemini-3.1-pro"


def test_rpc_local_date():
    # Unparseable / empty -> "" so the caller falls back to today.
    assert agmod._rpc_local_date("") == ""
    assert agmod._rpc_local_date("not-a-date") == ""
    # Nanosecond precision + trailing Z must not crash (fromisoformat rejects >6 frac digits);
    # the result is a real local YYYY-MM-DD within one tz-offset day of the UTC instant.
    out = agmod._rpc_local_date("2026-05-28T12:00:00.137443809Z")
    assert len(out) == 10 and out.count("-") == 2
    assert out in {"2026-05-27", "2026-05-28", "2026-05-29"}
    # A UTC instant just past midnight localises to the correct *local* day (not naive [:10]).
    near_midnight = agmod._rpc_local_date("2026-05-30T00:30:48.001487532Z")
    assert near_midnight in {"2026-05-29", "2026-05-30"}


def test_output_not_double_counted(monkeypatch, tmp_path):
    """`o` is total output; `t`/`x` (thinking/response) are subsets — billing them again would
    double-count. An entry with t/x set must cost (and total tokens) exactly as if t=x=0."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    today = dt.date.today().isoformat()

    def summarize(entry):
        ledger.write_text(json.dumps({"trackingStarted": today, "entries": {"x#0": {"d": today, **entry}}}))
        s = costmod.antigravity_ledger_cost_summary()
        b = next(b for b in s["weeklyTokenUsage"] if b["date"] == today)
        return b["cost"], b["tokens"]

    base = {"u": 1000, "c": 0, "o": 300, "model": "gemini-3.5-flash"}
    with_subsets = summarize({**base, "t": 200, "x": 100})   # o == t + x
    without = summarize({**base, "t": 0, "x": 0})
    assert with_subsets == without            # t/x are NOT billed/counted on top of o
    assert without[1] == 1000 + 0 + 300       # tokens = u + c + o


def _fake_rpc(payload):
    return lambda *a, **k: agmod.RpcHarvest(payload, {})


def test_rpc_usage_folds_with_per_model_pricing(monkeypatch, tmp_path):
    """Desktop/IDE generations harvested from the language-server RPC land in the ledger, each
    priced by its real model (Gemini Flash vs Claude Opus), keyed `<cascadeId>#<step>`."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ide_ledger.json")
    today = dt.date.today().isoformat()
    cid = "cafe1234-0000-0000-0000-000000000001"
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", _fake_rpc({
        cid: [
            {"stepKey": 4, "u": 1000, "c": 0, "o": 200,
             "model_placeholder": "MODEL_PLACEHOLDER_M133", "api_provider": "API_PROVIDER_GOOGLE_GEMINI", "date": today},
            {"stepKey": 6, "u": 1000, "c": 0, "o": 200,
             "model_placeholder": "MODEL_PLACEHOLDER_M26", "api_provider": "API_PROVIDER_ANTHROPIC_VERTEX", "date": today},
        ]
    }))
    res = costmod.update_antigravity_token_ledger()
    assert res["entries"][f"{cid}#4"]["model"] == "Gemini 3.5 Flash"
    assert res["entries"][f"{cid}#6"]["model"] == "Claude Opus 4.6 (Thinking)"
    # Identical tokens, different model -> Claude Opus must cost more than Gemini Flash.
    flash_c = costmod.model_pricing("gemini-3.5-flash")
    opus_c = costmod.model_pricing("claude-opus-4-6")
    assert opus_c["output"] > flash_c["output"] > 0


def test_rpc_supersedes_legacy_db_entries(monkeypatch, tmp_path):
    """When the RPC covers a conversation, its stale on-disk-sourced entries are dropped so the two
    sources never double-count the same conversation."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    today = dt.date.today().isoformat()
    cid = "cafe1234-0000-0000-0000-000000000002"
    # Seed legacy DB-sourced entries for this conversation (old steps.metadata format).
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": {
        f"{cid}:3": {"d": today, "u": 5, "c": 0, "o": 5, "t": 0, "x": 0, "me": 1133},
        f"{cid}:5": {"d": today, "u": 7, "c": 0, "o": 7, "t": 0, "x": 0, "me": 1133},
        "other:1": {"d": today, "u": 9, "c": 0, "o": 9, "t": 0, "x": 0, "me": 1016},
    }}))
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", _fake_rpc({
        cid: [{"stepKey": 4, "u": 1000, "c": 0, "o": 200,
               "model_placeholder": "MODEL_PLACEHOLDER_M26", "api_provider": "API_PROVIDER_ANTHROPIC_VERTEX", "date": today}]
    }))
    res = costmod.update_antigravity_token_ledger()
    keys = set(res["entries"])
    assert f"{cid}:3" not in keys and f"{cid}:5" not in keys   # legacy purged
    assert f"{cid}#4" in keys                                  # RPC entry added
    assert "other:1" in keys                                   # unrelated conversation untouched


def test_update_antigravity_token_ledger_pruning(monkeypatch, tmp_path):
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    ledger_path = tmp_path / "ide_ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger_path)

    current_date = dt.date.today()
    old_date = (current_date - dt.timedelta(days=36)).isoformat()
    recent_date = (current_date - dt.timedelta(days=34)).isoformat()

    ledger_data = {
        "trackingStarted": old_date,
        "entries": {
            "old:1": {"d": old_date, "u": 100, "c": 0, "o": 50, "t": 0, "x": 0},
            "recent:1": {"d": recent_date, "u": 200, "c": 0, "o": 100, "t": 0, "x": 0}
        }
    }
    ledger_path.write_text(json.dumps(ledger_data))

    res = costmod.update_antigravity_token_ledger()

    assert "old:1" not in res["entries"]
    assert "recent:1" in res["entries"]

    saved_data = json.loads(ledger_path.read_text())
    assert "old:1" not in saved_data["entries"]
    assert "recent:1" in saved_data["entries"]


def test_update_antigravity_token_ledger_multi_generation_aggregation(monkeypatch, tmp_path):
    from unittest.mock import patch, MagicMock
    mock_found = [
        {2: 100, 5: 10, 3: 50, 9: 5, 10: 2, 1: 1016},
        {2: 200, 5: 20, 3: 100, 9: 10, 10: 4, 1: 1016}
    ]
    with patch("providers.cost._pb_find_usage", return_value=mock_found), \
         patch("providers.cost.sqlite3.connect") as mock_connect, \
         patch("providers.cost._load_antigravity_ledger", return_value={"trackingStarted": None, "entries": {}}), \
         patch("providers.cost._save_antigravity_ledger") as mock_save:

        mock_con = MagicMock()

        def mock_execute(query, *args):
            cursor = MagicMock()
            if "PRAGMA" in query:
                cursor.__iter__.return_value = []
                cursor.fetchall.return_value = []
            elif "SELECT idx FROM steps" in query:
                cursor.__iter__.return_value = [(1,)]
                cursor.fetchall.return_value = [(1,)]
            elif "SELECT idx, metadata" in query:
                cursor.__iter__.return_value = [(1, b"mockblob")]
                cursor.fetchall.return_value = [(1, b"mockblob")]
            return cursor

        mock_con.execute.side_effect = mock_execute
        mock_connect.return_value = mock_con

        db_dir = tmp_path / "convs"
        db_dir.mkdir()
        (db_dir / "test.db").write_text("")
        _stamp_now(db_dir / "test.db")
        monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", (db_dir,))

        res = costmod.update_antigravity_token_ledger()

        entry = res["entries"]["test:1"]
        assert entry["u"] == 300
        assert entry["c"] == 30
        assert entry["o"] == 150
        assert entry["t"] == 15
        assert entry["x"] == 6
        assert entry["me"] == 1016
        assert entry["n"] == 2  # two distinct records summed -> bills at the base rates

        mock_save.assert_called_once()


# --- field6==24 usage blob bytes (mirrors test_pb_find_usage_is_model_agnostic) -----------------
# field1=1133 (Flash enum), field2=100 (input), field3=50 (output), field6=24 (usage marker).
_USAGE_BLOB_F6_24 = bytes([0x08, 0xED, 0x08, 0x10, 0x64, 0x18, 0x32, 0x30, 0x18])


def _stamp_now(path):
    """Date a fixture DB by the test's clock: the scan skips a DB older than its window, and
    a bare utime would stamp the kernel's real time, not the shifted session clock."""
    os.utime(path, (time.time(), time.time()))


def _make_steps_db(path, indices, blob=_USAGE_BLOB_F6_24):
    """Write a REAL plaintext SQLite trajectory DB with a steps(idx, metadata) table.

    Each given index gets a row holding a genuine field6==24 usage blob, so the scan
    path runs end-to-end against real sqlite3 + real _pb_find_usage (no mocks)."""
    import sqlite3 as _sql
    con = _sql.connect(str(path))
    con.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, metadata BLOB)")
    con.executemany("INSERT INTO steps (idx, metadata) VALUES (?, ?)",
                    [(i, blob) for i in indices])
    con.commit()
    con.close()
    _stamp_now(path)


def test_real_temp_db_two_phase_scan_short_circuits(monkeypatch, tmp_path):
    """A real on-disk steps DB is parsed exactly once: the first update captures the
    usage entry, and a SECOND update must NOT re-run _pb_find_usage on the already-seen blob
    (the `key in entries` short-circuit that keeps the SQLite read lock window minimal and avoids
    re-parsing every step's protobuf on every widget poll)."""
    from providers import cost as cm
    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    _make_steps_db(conv_dir / "mydb.db", [0])
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    real_pb = cm._pb_find_usage
    calls = {"n": 0}

    def spy(buf, *a, **k):
        calls["n"] += 1
        return real_pb(buf, *a, **k)
    monkeypatch.setattr(cm, "_pb_find_usage", spy)

    res1 = costmod.update_antigravity_token_ledger()
    assert "mydb:0" in res1["entries"]             # first scan captured the real blob
    assert calls["n"] == 1
    entry = res1["entries"]["mydb:0"]
    assert (entry["u"], entry["o"], entry["me"]) == (100, 50, 1133)

    seen = calls["n"]
    res2 = costmod.update_antigravity_token_ledger()
    assert "mydb:0" in res2["entries"]
    assert calls["n"] == seen                        # already-seen short-circuit: NO re-parse


def test_deadline_break_abandons_scan_early(monkeypatch, tmp_path):
    """A deadline already in the past makes update_antigravity_token_ledger abandon the
    on-disk scan before capturing anything (the OUTER conversation-dir guard breaks immediately),
    returning cleanly with no exception — so a huge conversation set can't hard-hang the snapshot."""
    import time
    from providers import cost as cm
    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    _make_steps_db(conv_dir / "mydb.db", list(range(10)))  # several unseen indices
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    res = costmod.update_antigravity_token_ledger(deadline=time.time() - 100)
    # The scan never ran (deadline spent at the top of the dir loop) -> nothing captured.
    assert res["entries"] == {}


def test_deadline_break_skips_remaining_db_connects(monkeypatch, tmp_path):
    """Pins the INNER per-DB pre-connect guard specifically: once the deadline trips
    mid-scan, the remaining DBs must be abandoned WITHOUT paying a connect + index query each.

    The previous test uses an already-expired deadline, so the outer conv-dir guard fires first and
    it would still pass even if the per-DB guard were deleted. Here the clock is still BEFORE the
    deadline when the conv-dir loop is entered (outer guard passes), then a connect-spy advances it
    PAST the deadline the moment the first DB opens — so the inner guard must skip the second DB.
    If the per-DB guard is removed, the second DB gets connected and this fails."""
    import time
    import sqlite3
    from providers import cost as cm
    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    _make_steps_db(conv_dir / "db1.db", list(range(5)))
    _make_steps_db(conv_dir / "db2.db", list(range(5)))
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    base = 1_000_000.0
    clock = {"t": base}
    deadline = base + 5.0  # still in the future when the conv-dir loop is entered
    # update_antigravity_token_ledger does `import time` then calls time.time(); patch the module fn.
    monkeypatch.setattr(time, "time", lambda: clock["t"])

    real_connect = sqlite3.connect
    connected_dbs = set()

    def spy_connect(dsn, *a, **k):
        connected_dbs.add(str(dsn).split("file:", 1)[-1].split("?", 1)[0])
        clock["t"] = base + 100.0  # first DB opened -> spend the budget so the per-DB guard trips next
        return real_connect(dsn, *a, **k)

    monkeypatch.setattr(sqlite3, "connect", spy_connect)

    costmod.update_antigravity_token_ledger(deadline=deadline)
    assert len(connected_dbs) == 1


def test_hourly_residual_fold(monkeypatch, tmp_path):
    """hourlyTokenUsage buckets today's usage by local hour: an entry carrying a valid
    "h" lands in that hour, while a today entry with NO "h" (disk first-seen / CLI / pre-hour RPC)
    is folded into the CURRENT local hour — so the Day bars always sum to the Today total."""
    from providers import cost as cm
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())
    monkeypatch.setattr(costmod, "model_pricing",
                        lambda *a, **k: {"input": 10.0, "output": 10.0, "cache_read": 10.0})

    today = dt.date.today().isoformat()
    hnow = dt.datetime.now().astimezone().hour
    hfixed = 3 if hnow != 3 else 4            # a fixed hour distinct from "now"
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": {
        "x#0": {"d": today, "u": 1000, "c": 0, "o": 200, "model": "Gemini 3.5 Flash (High)", "h": hfixed},
        "x#1": {"d": today, "u": 500, "c": 0, "o": 100, "model": "Gemini 3.5 Flash (High)"},
    }}))

    summary = costmod.antigravity_ledger_cost_summary()
    by_hour = {b["hour"]: b for b in summary["hourlyTokenUsage"]}
    assert by_hour[hfixed]["tokens"] == 1200            # h-bearing tokens landed in their hour
    assert by_hour[hnow]["tokens"] == 600               # hour-less residual folded into "now"
    today_total = 1200 + 600
    assert sum(b["tokens"] for b in summary["hourlyTokenUsage"]) == today_total  # Day sums to Today
    # Per-bucket model attribution rides along — including through the hour-less fold.
    # Display names are FAMILY-grouped ("(High)" collapses away — _model_family).
    assert by_hour[hfixed]["models"][0]["model"] == "Gemini 3.5 Flash"
    assert by_hour[hfixed]["models"][0]["tokens"] == 1200
    assert by_hour[hnow]["models"][0]["tokens"] == 600
    day_bucket = next(b for b in summary["weeklyTokenUsage"] if b["date"] == today)
    assert day_bucket["models"][0] == {"model": "Gemini 3.5 Flash",
                                       "cost": day_bucket["cost"], "tokens": today_total}


def test_enum_map_heals_fallback_model_retroactively(monkeypatch, tmp_path):
    """An RPC entry captured while its placeholder was UNKNOWN stores the family-fallback
    model string (e.g. gemini-3-pro) plus the raw enum in "me". Once the enum is mapped
    in _MODEL_ENUM_NAMES, the summary re-attributes the entry WITHOUT a re-query — the
    enum map outranks the stored string."""
    from providers import cost as cm
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    today = dt.date.today().isoformat()
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": {
        # Stale fallback attribution, raw enum preserved: must read as 3.5 Flash now.
        "x#0": {"d": today, "u": 1000, "c": 0, "o": 200, "model": "gemini-3-pro", "me": 1132},
        # CLI display-name entry (no "me"): untouched by the enum-first order.
        "y#0": {"d": today, "u": 500, "c": 0, "o": 100, "model": "Gemini 3.1 Pro (High)"},
    }}))

    summary = costmod.antigravity_ledger_cost_summary()
    names = {r["model"] for r in summary["modelBreakdown"]}
    # Breakdown rows are family-grouped: enum 1132 reads "Gemini 3.5 Flash" (healed
    # from the stale gemini-3-pro string), the CLI entry reads "Gemini 3.1 Pro".
    assert "Gemini 3.5 Flash" in names
    assert "Gemini 3.1 Pro" in names
    assert "gemini-3-pro" not in names


def test_model_family_grouping():
    """The breakdown collapses effort/thinking variants into display families:
    Gemini keeps version+tier, Claude and GPT are single buckets. Pricing is
    untouched (it resolves the exact name before grouping)."""
    fam = costmod._model_family
    assert fam("Gemini 3.1 Pro (High)") == "Gemini 3.1 Pro"
    assert fam("Gemini 3.1 Pro (Low)") == "Gemini 3.1 Pro"
    assert fam("Gemini 3.5 Flash (Medium)") == "Gemini 3.5 Flash"
    assert fam("Gemini 3.5 Flash") == "Gemini 3.5 Flash"
    assert fam("Gemini 3 Flash") == "Gemini 3 Flash"
    assert fam("Gemini 3.1 Flash Lite") == "Gemini 3.1 Flash Lite"
    # Hyphenated pricing-key fallbacks read like the picker family
    assert fam("gemini-3.1-pro") == "Gemini 3.1 Pro"
    assert fam("gemini-3.5-flash") == "Gemini 3.5 Flash"
    # Claude / GPT collapse to one bucket each, whatever the variant
    assert fam("Claude Opus 4.6 (Thinking)") == "Claude"
    assert fam("Claude Sonnet 4.6 (Thinking)") == "Claude"
    assert fam("claude-opus-4-6") == "Claude"
    assert fam("gpt-oss") == "GPT"
    assert fam("GPT-5.2 (High)") == "GPT"
    # Unknown / empty stay the QML "Other" sentinel
    assert fam("Unknown") == "Unknown"
    assert fam("") == "Unknown"
    assert fam(None) == "Unknown"


def test_legacy_model_strings_migrated_on_update(monkeypatch, tmp_path):
    """Pre-2026-06-09 ledgers stored normalized pricing keys ("gemini-3-pro" was a mislabel
    of M16 = Gemini 3.1 Pro (High)). update_antigravity_token_ledger normalizes them to the
    exact picker names under its flock, so old ledgers / .bak restores converge safely."""
    from providers import cost as cm
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    today = dt.date.today().isoformat()
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": {
        "x#0": {"d": today, "u": 10, "c": 0, "o": 5, "model": "gemini-3-pro"},
        "x#1": {"d": today, "u": 10, "c": 0, "o": 5, "model": "claude-opus-4-6"},
        "x#2": {"d": today, "u": 10, "c": 0, "o": 5, "model": "Gemini 3.5 Flash (High)"},
    }}))

    res = costmod.update_antigravity_token_ledger()
    assert res["entries"]["x#0"]["model"] == "Gemini 3.1 Pro (High)"
    assert res["entries"]["x#1"]["model"] == "Claude Opus 4.6 (Thinking)"
    assert res["entries"]["x#2"]["model"] == "Gemini 3.5 Flash (High)"  # already exact — untouched
    # The migration persisted (survives a reload), not just the returned dict.
    assert json.loads(ledger.read_text())["entries"]["x#0"]["model"] == "Gemini 3.1 Pro (High)"


def test_pb_find_usage_accepts_both_markers_rejects_missing_input(monkeypatch):
    """The disk gate accepts BOTH usage markers — field6==24 (pre-2.0) and field6==26 (the
    Antigravity-2.0 marker flip) — provided token field 2 is present. A field6==24 record MISSING
    token field 2 is still rejected so non-usage submessages don't slip into the ledger as garbage."""
    # field1=1133, field2=100, field3=50, field6=24 (pre-2.0 marker) -> accepted.
    found_v1 = costmod._pb_find_usage(_USAGE_BLOB_F6_24)
    assert len(found_v1) == 1 and found_v1[0].get(2) == 100
    # Otherwise-identical but the field6 value byte 0x18(24) -> 0x1A(26): the 2.0 marker -> accepted.
    v2_blob = bytes([0x08, 0xED, 0x08, 0x10, 0x64, 0x18, 0x32, 0x30, 0x1A])
    found_v2 = costmod._pb_find_usage(v2_blob)
    assert len(found_v2) == 1 and found_v2[0].get(6) == 26 and found_v2[0].get(2) == 100
    # field6==24 but field 2 (input tokens) dropped -> `2 in varints` fails the gate.
    no_input_blob = bytes([0x08, 0xED, 0x08, 0x18, 0x32, 0x30, 0x18])
    assert costmod._pb_find_usage(no_input_blob) == []


def test_rpc_local_hour(monkeypatch):
    """_rpc_local_hour mirrors _rpc_local_date: empty/garbage -> None; a nanosecond UTC
    createdAt yields an int hour in 0..23; localisation IS applied (not naive UTC-hour slicing) —
    a just-past-midnight UTC instant must read as its local hour, not 0."""
    assert agmod._rpc_local_hour("") is None
    assert agmod._rpc_local_hour("not-a-date") is None

    h = agmod._rpc_local_hour("2026-05-28T12:00:00.137443809Z")
    assert isinstance(h, int) and 0 <= h <= 23          # ns precision parsed without crashing

    # The expected hour computed the same way the impl does (ns->us trim, UTC->local). If the impl
    # naively sliced UTC it would read 0 for this 00:30Z stamp; assert it matches the LOCAL hour.
    import re as _re
    iso = "2026-05-30T00:30:48.001487532Z"
    norm = _re.sub(r"(\.\d{6})\d+", r"\1", iso[:-1] + "+00:00")
    expected = dt.datetime.fromisoformat(norm).astimezone().hour
    assert agmod._rpc_local_hour(iso) == expected
    # Sanity: in any tz with a non-zero UTC offset this differs from the naive UTC hour (0),
    # proving localisation. (Skip the strict inequality only in the pathological UTC case.)
    if dt.datetime.now(dt.UTC).astimezone().utcoffset() != dt.timedelta(0):
        assert agmod._rpc_local_hour(iso) != 0


def test_cli_statusline_superseded_by_ledger_coverage(monkeypatch, tmp_path):
    """A statusLine 'cli:<id>' entry is the session's CUMULATIVE total. Once the ledger
    covers the same session per-generation (trajectory DB scanned -> '<id>:<n>' keys, or
    live agy RPC -> '<id>#<n>'), the summary merge must drop the cli: entry or the whole
    session counts twice. Sessions without ledger coverage (the encrypted pre-2026-06-02
    .pb era) keep their statusLine entry — it is the only record of them."""
    from providers import cost as cm
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    cli_file = tmp_path / "cli.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", cli_file)
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)

    today = dt.date.today().isoformat()
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": {
        "S:0": {"d": today, "u": 100, "c": 0, "o": 50, "model": "Gemini 3.5 Flash"},
    }}))
    cli_file.write_text(json.dumps({"trackingStarted": today, "entries": {
        # Same session as the ledger's S:0 -> must be dropped (else double-count)
        "cli:S": {"d": today, "u": 999, "c": 0, "o": 999, "model": "Gemini 3.5 Flash (High)"},
        # No ledger coverage -> kept
        "cli:T": {"d": today, "u": 10, "c": 0, "o": 5, "model": "Gemini 3.1 Pro (High)"},
    }}))

    summary = costmod.antigravity_ledger_cost_summary()
    assert summary["tokensToday"] == (100 + 50) + (10 + 5)
    names = {r["model"] for r in summary["modelBreakdown"]}
    assert names == {"Gemini 3.5 Flash", "Gemini 3.1 Pro"}


def test_agy_cmdline_discovered():
    # The agy CLI serves the language-server RPC in-process; its cmdline is just "agy"
    # (which the language-server gate rejects). Without a pid there is no token to look up.
    assert agmod._parse_agy_cmdline(["agy"]) == ("", "http")
    assert agmod._parse_agy_cmdline(["/usr/local/bin/agy", "--continue"]) == ("", "http")
    assert agmod._parse_agy_cmdline(["agy-helper"]) is None
    assert agmod._parse_agy_cmdline([]) is None
    assert agmod._parse_language_server_cmdline("agy", ["agy"]) is None


def _fake_proc(root, pid, ppid, env=None, start=1000):
    """A /proc/<pid> entry: stat (ppid = field 4, start time = field 22) and environ."""
    d = root / str(pid)
    d.mkdir(parents=True)
    fields = ["S", str(ppid)] + ["0"] * 17 + [str(start), "0", "0"]
    (d / "stat").write_text(f"{pid} (sh (x)) " + " ".join(fields))  # comm may hold spaces/parens
    (d / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in (env or {}).items()) + b"\0")


_TOOL_ENV = {"PATH": "/bin", "ANTIGRAVITY_CSRF_TOKEN": "xyz", "ANTIGRAVITY_LS_ADDRESS": "localhost:33387"}


def test_agy_csrf_token_found_below_agy_and_remembered(monkeypatch, tmp_path):
    """agy 1.2.x answers 401 "missing CSRF token" without the header and hands the token only
    to the commands its agent runs (not to its MCP servers or statusLine). A tool command two
    levels down carries it; the backend saves it under agy's pid + start time so later
    refreshes work while no command is running, and drops records of exited processes."""
    sessions = tmp_path / "antigravity" / "cli_sessions.json"
    monkeypatch.setattr(agmod, "ANTIGRAVITY_CLI_SESSIONS_PATH", sessions)
    sessions.parent.mkdir()
    sessions.write_text(json.dumps({"sessions": {"999": {"csrf_token": "gone", "start": "5"}}}))
    proc = tmp_path / "proc"
    _fake_proc(proc, 4242, 1, start=777)                                   # agy
    _fake_proc(proc, 300, 4242, {"PATH": "/bin"})                          # an MCP server
    _fake_proc(proc, 301, 4242)                                            # a shell ...
    _fake_proc(proc, 302, 301, _TOOL_ENV)                                  # ... running a tool
    _fake_proc(proc, 400, 9999, {"ANTIGRAVITY_CSRF_TOKEN": "another-agys-token"})
    (proc / "self").mkdir()
    assert agmod._find_agy_csrf_token(4242, proc_root=str(proc)) == "xyz"
    saved = json.loads(sessions.read_text())["sessions"]
    assert list(saved) == ["4242"]
    assert saved["4242"]["csrf_token"] == "xyz" and saved["4242"]["start"] == "777"
    assert saved["4242"]["address"] == "localhost:33387"
    assert stat.S_IMODE(sessions.stat().st_mode) == 0o600

    # The tool has finished: the saved record still answers for this agy process...
    import shutil
    shutil.rmtree(proc / "302")
    assert agmod._find_agy_csrf_token(4242, proc_root=str(proc)) == "xyz"
    # ...but not for a new process that reused the pid (different start time).
    shutil.rmtree(proc / "4242")
    _fake_proc(proc, 4242, 1, start=888)
    assert agmod._find_agy_csrf_token(4242, proc_root=str(proc)) == ""


def test_agy_csrf_token_never_taken_from_another_agys_record(monkeypatch, tmp_path):
    sessions = tmp_path / "cli_sessions.json"
    sessions.write_text(json.dumps({"sessions": {"5151": {"csrf_token": "tok-b", "start": "1000"}}}))
    monkeypatch.setattr(agmod, "ANTIGRAVITY_CLI_SESSIONS_PATH", sessions)
    proc = tmp_path / "proc"
    _fake_proc(proc, 4242, 1)
    _fake_proc(proc, 5151, 1)
    assert agmod._find_agy_csrf_token(4242, proc_root=str(proc)) == ""
    assert agmod._find_agy_csrf_token(5151, proc_root=str(proc)) == "tok-b"


def test_agy_csrf_token_empty_when_no_source_has_it(monkeypatch, tmp_path):
    """Fail open: an empty token keeps the old request shape (no CSRF header)."""
    monkeypatch.setattr(agmod, "ANTIGRAVITY_CLI_SESSIONS_PATH", tmp_path / "missing.json")
    proc = tmp_path / "proc"
    _fake_proc(proc, 4242, 1)
    _fake_proc(proc, 300, 4242, {"PATH": "/bin"})
    assert agmod._find_agy_csrf_token(4242, proc_root=str(proc)) == ""
    assert agmod._find_agy_csrf_token(31337, proc_root=str(proc)) == ""  # agy already gone
    (tmp_path / "corrupt.json").write_text("{not json")
    monkeypatch.setattr(agmod, "ANTIGRAVITY_CLI_SESSIONS_PATH", tmp_path / "corrupt.json")
    assert agmod._find_agy_csrf_token(4242, proc_root=str(proc)) == ""
    assert not (tmp_path / "missing.json").exists()


def test_scan_keeps_language_servers_ahead_of_an_agy_with_a_token(monkeypatch):
    """Account-level calls take the first process. Once agy carries a token it must still
    rank after a Desktop/IDE language server (sorting on 'has a token' alone put it first)."""
    import types
    uid = types.SimpleNamespace(real=agmod.os.getuid())
    procs = [types.SimpleNamespace(info={"pid": 10, "cmdline": ["agy"], "uids": uid}),
             types.SimpleNamespace(info={"pid": 20, "uids": uid, "cmdline": [
                 "/opt/antigravity/language_server", "--app_data_dir", "antigravity",
                 "--csrf_token", "ls-token"]})]
    fake_psutil = types.SimpleNamespace(
        process_iter=lambda attrs: iter(procs),
        NoSuchProcess=OSError, AccessDenied=OSError, ZombieProcess=OSError)
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    monkeypatch.setattr(agmod.os, "listdir", lambda path: [])
    monkeypatch.setattr(agmod, "_find_agy_csrf_token", lambda pid, proc_root="/proc": "agy-token")
    assert agmod._scan_antigravity_processes() == [(20, "ls-token", "http"), (10, "agy-token", "http")]


def test_local_rpc_csrf_header_omitted_when_tokenless(monkeypatch):
    """An empty token means 'agy in-process server' — the CSRF header must be omitted
    (sending an empty value is what we're avoiding); a real token must still be sent."""
    seen = {}

    class _Resp:
        status = 200
        def read(self, n=-1):
            return b"{}"
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def _fake_open(req, timeout=None):
        seen["req"] = req
        return _Resp()

    monkeypatch.setattr(agmod, "_open_local_request", _fake_open)
    # urllib capitalizes stored header names: "X-Codeium-Csrf-Token" -> "X-codeium-csrf-token"
    agmod._post_local_rpc("http://127.0.0.1:1/x", "", {}, 1.0)
    assert not seen["req"].has_header("X-codeium-csrf-token")
    agmod._post_local_rpc("http://127.0.0.1:1/x", "tok", {}, 1.0)
    assert seen["req"].get_header("X-codeium-csrf-token") == "tok"
    agmod.post_local_json("http://127.0.0.1:1/x", "", 1.0)
    assert not seen["req"].has_header("X-codeium-csrf-token")
    agmod.post_local_json("http://127.0.0.1:1/x", "tok2", 1.0)
    assert seen["req"].get_header("X-codeium-csrf-token") == "tok2"


def test_heal_never_downgrades_stored_name_when_lookup_fails(monkeypatch, tmp_path):
    """Re-queried cascade with an UNMAPPED enum while GetAvailableModels failed this
    refresh (model_display=""): the previously-captured exact picker name must survive
    — never downgrade to the family fallback. A MISSING stored name is still filled."""
    from providers import cost as cm
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)

    today = dt.date.today().isoformat()
    cid = "c1"
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": {
        f"{cid}#0": {"d": today, "u": 10, "c": 0, "o": 5,
                     "model": "Gemini 4 Ultra (High)", "me": 1999},
        f"{cid}#1": {"d": today, "u": 10, "c": 0, "o": 5, "me": 1999},  # no stored name
    }}))

    def rec(step):
        return {"stepKey": step, "u": 10, "c": 0, "o": 5,
                "model_placeholder": "MODEL_PLACEHOLDER_M999",
                "api_provider": "API_PROVIDER_GOOGLE_GEMINI",
                "model_display": "",   # lookup failed / id retired from the picker
                "date": today, "hour": None}

    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage",
                        lambda *a, **k: agmod.RpcHarvest({cid: [rec("0"), rec("1")]}, {cid: "lmt"}))
    res = costmod.update_antigravity_token_ledger()
    assert res["entries"][f"{cid}#0"]["model"] == "Gemini 4 Ultra (High)"  # preserved
    assert res["entries"][f"{cid}#1"]["model"] == "gemini-3.1-pro"         # filled


def test_ledger_family_resolution_is_memoized(monkeypatch, tmp_path):
    """antigravity_ledger_cost_summary resolves each distinct (me, model) pair's display
    family ONCE, not once per entry — there are only a handful of pairs across tens of
    thousands of entries. Guards the per-call memo against a regression to per-entry work."""
    from providers import cost as cm
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)

    today = dt.date.today().isoformat()
    # 3 distinct model enums, 20 entries each = 60 entries but only 3 (me, model) pairs.
    entries = {}
    for enum in (1016, 1026, 1132):
        for i in range(20):
            entries[f"stem{enum}:{i}"] = {"d": today, "me": enum, "u": 1000, "c": 0, "o": 500}
    ledger.write_text(json.dumps({"trackingStarted": today, "entries": entries}))

    calls = []
    real_resolve = cm._resolve_model_display

    def counting(e, learned=None):
        calls.append((e.get("me"), e.get("model")))
        return real_resolve(e, learned=learned)

    monkeypatch.setattr(cm, "_resolve_model_display", counting)
    summary = costmod.antigravity_ledger_cost_summary()
    assert summary is not None
    # Resolver invoked exactly once per distinct pair, not once per entry.
    assert len(calls) == 3
    assert len(set(calls)) == 3


def test_ledger_rate_and_model_resolution_cached_across_live_and_history(monkeypatch, tmp_path):
    """_resolve_model_key, _normalize_model_name, and prompt_tier_prices run once per
    distinct model or (norm_key, day) rate group rather than once per ledger entry in both
    antigravity_ledger_cost_summary and _iter_antigravity_cached_records."""
    from providers import cost as cm
    from providers import cost_history as ch

    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)

    today = dt.date.today()
    yesterday = today - dt.timedelta(days=1)
    days = (today.isoformat(), yesterday.isoformat())
    entries = {}
    # 3 distinct (me, model) pairs x 2 days x 10 entries = 60 entries (half over 200K prompt tier).
    for enum in (1016, 1026, 1132):
        for d in days:
            for i in range(10):
                u = 210_000 if i % 2 == 0 else 1_000
                entries[f"stem{enum}_{d}:{i}"] = {
                    "d": d, "h": i % 4, "me": enum, "u": u, "c": 500, "o": 250,
                }
    ledger.write_text(json.dumps({"trackingStarted": yesterday.isoformat(), "entries": entries}))

    key_calls: list[tuple] = []
    norm_calls: list[str] = []
    tier_calls: list[float] = []
    real_key = cm._resolve_model_key
    real_norm = cm._normalize_model_name
    real_tier = cm.prompt_tier_prices

    def count_key(e, learned=None):
        key_calls.append((e.get("me"), e.get("model")))
        return real_key(e, learned)

    def count_norm(name):
        norm_calls.append(name)
        return real_norm(name)

    def count_tier(prices, prompt_tokens):
        tier_calls.append(prompt_tokens)
        return real_tier(prices, prompt_tokens)

    monkeypatch.setattr(cm, "_resolve_model_key", count_key)
    monkeypatch.setattr(cm, "_normalize_model_name", count_norm)
    monkeypatch.setattr(cm, "prompt_tier_prices", count_tier)

    summary = cm.antigravity_ledger_cost_summary()
    assert summary is not None
    assert len(key_calls) == 3
    assert len(norm_calls) == 3
    # Gemini 3.1 Pro (enum 1016) has a long-context tier -> 1 call per distinct day (2 days).
    assert 1 <= len(tier_calls) <= 6

    key_calls.clear()
    norm_calls.clear()
    tier_calls.clear()
    rows = ch._iter_antigravity_cached_records(yesterday, today)
    assert len(key_calls) == 3
    assert len(norm_calls) == 3
    assert 1 <= len(tier_calls) <= 6
    # Aggregated groups emit far fewer rows than the 60 raw entries and match live totals.
    assert len(rows) < len(entries)
    assert sum(r[2] for r in rows) == summary["tokens30d"]
    assert round(sum(r[3] for r in rows), 6) == pytest.approx(summary["cost30d"], abs=1e-5)


def test_merge_antigravity_entries_skips_stem_scan_without_cli_keys(monkeypatch, tmp_path):
    """_merge_antigravity_entries skips the 3-separator covered_stems scan and avoids copying
    ledger_entries when cli_entries has no 'cli:' keys, while still superseding covered
    'cli:' entries when present."""
    from providers import cost as cm

    cli_path = tmp_path / "cli.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", cli_path)

    class CountingDict(dict):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.iter_count = 0

        def __iter__(self):
            self.iter_count += 1
            return super().__iter__()

    today = dt.date.today().isoformat()
    base = CountingDict({
        "stemA#0": {"d": today, "u": 100, "c": 0, "o": 50},
        "stemB:1": {"d": today, "u": 200, "c": 0, "o": 50},
    })

    # Case 1: no CLI usage file -> returns ledger_entries directly with zero scans/copies.
    merged, _learned = cm._merge_antigravity_entries({"entries": base})
    assert merged is base
    assert base.iter_count == 0

    # Case 2: CLI file with no "cli:" keys -> no covered_stems scan on ledger_entries.
    cli_path.write_text(json.dumps({"entries": {"other:0": {"d": today, "u": 10, "c": 0, "o": 5}}}))
    merged2, _learned = cm._merge_antigravity_entries({"entries": base})
    assert "other:0" in merged2 and "stemA#0" in merged2
    assert base.iter_count == 0  # dict unpacking copies via C mapping protocol without __iter__

    # Case 3: CLI file with "cli:" keys -> covered stem dropped, uncovered stem kept.
    cli_path.write_text(json.dumps({"entries": {
        "cli:stemA": {"d": today, "u": 999, "c": 0, "o": 1},
        "cli:stemC": {"d": today, "u": 300, "c": 0, "o": 20},
    }}))
    merged3, _learned = cm._merge_antigravity_entries({"entries": base})
    assert "cli:stemA" not in merged3
    assert "cli:stemC" in merged3
    assert base.iter_count == 1


def test_aggregated_groups_keep_unmapped_enums_and_tiers_distinct(monkeypatch, tmp_path):
    """Unmapped enums (Model M999 vs Model M998) stay separate in breakdowns, same-family
    models with distinct rates (Opus vs Sonnet) bill at their own rates, and cumulative cli:
    or n>1 entries stay on base rates even when u+c > 200K."""
    from providers import cost as cm
    from providers import cost_history as ch

    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    cli_path = tmp_path / "cli.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", cli_path)
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)

    today = dt.date.today()
    today_iso = today.isoformat()
    entries = {
        "u1#0": {"d": today_iso, "h": 10, "me": 1999, "u": 1_000, "c": 0, "o": 500},
        "u2#0": {"d": today_iso, "h": 10, "me": 1998, "u": 2_000, "c": 0, "o": 500},
        "c1#0": {"d": today_iso, "h": 10, "me": 1026, "u": 10_000, "c": 0, "o": 1_000},
        "c2#0": {"d": today_iso, "h": 10, "me": 1035, "u": 10_000, "c": 0, "o": 1_000},
        # Gemini 3.1 Pro: one single call > 200K (long tier) + one multi-record n=2 > 200K (base).
        "g1#0": {"d": today_iso, "h": 10, "me": 1016, "u": 250_000, "c": 0, "o": 1_000},
        "g2:0": {"d": today_iso, "h": 10, "me": 1016, "u": 250_000, "c": 0, "o": 1_000, "n": 2},
    }
    ledger.write_text(json.dumps({"trackingStarted": today_iso, "entries": entries}))
    cli_path.write_text(json.dumps({"entries": {
        "cli:sess1": {"d": today_iso, "me": 1016, "u": 250_000, "c": 0, "o": 1_000},
    }}))

    summary = cm.antigravity_ledger_cost_summary()
    assert summary is not None
    families = {row["model"]: row["tokens"] for row in summary["modelBreakdown"]}
    assert families["Model M999"] == 1_500
    assert families["Model M998"] == 2_500
    assert families["Claude"] == 22_000
    assert families["Gemini 3.1 Pro"] == 753_000

    # Verify history scan agrees with live summary totals and preserves distinct families.
    rows = ch._iter_antigravity_cached_records(today, today)
    assert sum(r[2] for r in rows) == summary["tokensToday"]
    assert round(sum(r[3] for r in rows), 6) == pytest.approx(summary["costToday"], abs=1e-5)
    hist_families = {r[4] for r in rows}
    assert {"Model M999", "Model M998", "Claude", "Gemini 3.1 Pro"} <= hist_families


def test_aggregate_antigravity_entries_coerces_non_int_tokens_without_double_counting():
    """String/None token counts coerce via int(x or 0) without double-counting partially
    accumulated lanes, respect skip_zero_tokens, apply prompt-tier thresholds on coerced
    totals, and map invalid hour values to None."""
    from providers import cost as cm

    day = "2026-04-10"
    entries = {
        # Base-tier bucket (hour 9): first entry seeds int lanes; second mixes int u with
        # string c and None o (previously risked double-counting u on TypeError retry).
        "s1#0": {"d": day, "h": 9, "me": 1016, "u": 1_000, "c": 200, "o": 100},
        "s1#1": {"d": day, "h": 9, "me": 1016, "u": 500, "c": "300", "o": None},
        # All-string single call > 200K threshold on Gemini 3.1 Pro -> long-context tier.
        "s2#0": {"d": day, "h": 9, "me": 1016, "u": "150000", "c": "60000", "o": "1000"},
        # Multi-record (n=2) and cli: entries > 200K with string tokens stay on base tier.
        "s3:0": {"d": day, "h": 9, "me": 1016, "u": "210000", "c": "", "o": "500", "n": 2},
        "cli:sess": {"d": day, "h": 9, "me": 1016, "u": "220000", "c": None, "o": "250"},
        # Invalid hour values all collapse to hour=None (bucket 24).
        "bad_h1#0": {"d": day, "h": "9", "me": 1026, "u": "100", "c": None, "o": 50},
        "bad_h2#0": {"d": day, "h": 24, "me": 1026, "u": 200, "c": "50", "o": ""},
        "bad_h3#0": {"d": day, "h": -1, "me": 1026, "u": 300, "c": 0, "o": "25"},
        "bad_h4#0": {"d": day, "h": True, "me": 1026, "u": 400, "c": 0, "o": 0},
        # Zero-token entries (both int and coerced None/""/"0").
        "zero_int#0": {"d": day, "h": 11, "me": 1026, "u": 0, "c": 0, "o": 0},
        "zero_str#0": {"d": day, "h": 12, "me": 1026, "u": None, "c": "0", "o": ""},
    }

    groups_skip = cm._aggregate_antigravity_entries(entries, {}, skip_zero_tokens=True)
    # Zero-token hours 11 and 12 must be omitted when skip_zero_tokens=True.
    assert all(g.hour not in (11, 12) for g in groups_skip)

    # Gemini 3.1 Pro at hour 9 should emit two groups: base tier and long-context tier.
    gemini_h9 = [g for g in groups_skip if g.family == "Gemini 3.1 Pro" and g.hour == 9]
    assert len(gemini_h9) == 2
    base_g, long_g = gemini_h9[0], gemini_h9[1]
    # Base: (1000+500+210000+220000, 200+300+0+0, 100+0+500+250) — no double-counting of u=500.
    assert (base_g.u, base_g.c, base_g.o) == (431_500, 500, 850)
    assert (long_g.u, long_g.c, long_g.o) == (150_000, 60_000, 1_000)
    # Long-context tier bills at a higher per-input-token rate than base tier.
    assert (long_g.u_cost / long_g.u) > (base_g.u_cost / base_g.u)

    # All four invalid-hour Claude entries merge into a single hour=None group.
    claude_hourless = [g for g in groups_skip if g.family == "Claude" and g.hour is None]
    assert len(claude_hourless) == 1
    assert (claude_hourless[0].u, claude_hourless[0].c, claude_hourless[0].o) == (1_000, 50, 75)

    # With skip_zero_tokens=False, the zero-token hours 11 and 12 are preserved.
    groups_keep = cm._aggregate_antigravity_entries(entries, {}, skip_zero_tokens=False)
    zero_hours = sorted(g.hour for g in groups_keep if g.hour in (11, 12))
    assert zero_hours == [11, 12]
    for g in groups_keep:
        if g.hour in (11, 12):
            assert (g.u, g.c, g.o) == (0, 0, 0)
            assert g.cost == 0.0


def test_aggregate_antigravity_entries_hourly_vs_daily_emission_parity():
    """Hourly (need_hour=True) and daily-only (need_hour=False) emission paths produce
    identical per-(day, norm_key, family) token sums, USD costs, and is_estimated flags."""
    from providers import cost as cm

    day1 = "2026-04-09"
    day2 = "2026-04-10"
    entries = {
        "a#0": {"d": day1, "h": 8, "me": 1016, "u": 10_000, "c": 2_000, "o": 500},
        "a#1": {"d": day1, "h": 14, "me": 1016, "u": "250000", "c": "1000", "o": "2000"},
        "a#2": {"d": day1, "me": 1016, "u": 5_000, "c": None, "o": 300},
        "b#0": {"d": day2, "h": 0, "me": 1026, "u": 12_000, "c": 4_000, "o": 1_000},
        "b#1": {"d": day2, "h": 23, "me": 1026, "u": "8000", "c": "1000", "o": "500"},
        "u#0": {"d": day2, "h": 5, "me": 1999, "u": 3_000, "c": 0, "o": 400},
        "z#0": {"d": day2, "h": 6, "me": 1026, "u": 0, "c": 0, "o": 0},
    }

    hourly_groups = cm._aggregate_antigravity_entries(
        entries, {}, skip_zero_tokens=True, track_estimated=True,
    )
    # hour_day on an unrelated date forces need_hour=False for all entries above.
    daily_groups = cm._aggregate_antigravity_entries(
        entries, {}, skip_zero_tokens=True, hour_day="1970-01-01", track_estimated=True,
    )

    assert any(g.hour is not None for g in hourly_groups)
    assert all(g.hour is None for g in daily_groups)

    def _rollup(groups):
        totals: dict[tuple[str, str | None, str], list] = {}
        for g in groups:
            key = (g.day, g.norm_key, g.family)
            acc = totals.setdefault(key, [0, 0, 0, 0.0, 0.0, 0.0, 0.0, g.is_estimated])
            acc[0] += g.u
            acc[1] += g.c
            acc[2] += g.o
            acc[3] += g.cost
            acc[4] += g.u_cost
            acc[5] += g.o_cost
            acc[6] += g.c_cost
            assert acc[7] == g.is_estimated
        return totals

    h_roll = _rollup(hourly_groups)
    d_roll = _rollup(daily_groups)
    assert set(h_roll) == set(d_roll)
    for key in h_roll:
        assert h_roll[key][:3] == d_roll[key][:3]
        assert h_roll[key][3:7] == pytest.approx(d_roll[key][3:7], rel=1e-12, abs=1e-12)
        assert h_roll[key][7] == d_roll[key][7]


def _pb_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _pb_tag(field: int, wt: int) -> bytes:
    return _pb_varint((field << 3) | wt)


def _pb_vfield(field: int, value: int) -> bytes:
    return _pb_tag(field, 0) + _pb_varint(value)


def _pb_lfield(field: int, payload: bytes) -> bytes:
    return _pb_tag(field, 2) + _pb_varint(len(payload)) + payload


def _encode_generation(u, c, o, me, secs, marker=24):
    """A single generation: field4=usage (field6 in {24,26} gated), field9.field4=Timestamp(field1=secs).

    ``marker`` selects the usage-record marker — 24 (pre-2.0) or 26 (Antigravity-2.0 flip); both
    must be captured. Also embeds the DUPLICATE usage record at field17.2 (byte-identical to field4)
    — the impl must read field4 ONLY and never sum both, exactly as the real DBs store it."""
    usage = (_pb_vfield(1, me) + _pb_vfield(2, u) + _pb_vfield(3, o)
             + _pb_vfield(5, c) + _pb_vfield(6, marker))
    timestamp = _pb_lfield(4, _pb_vfield(1, secs))  # field9.field4 = google.protobuf.Timestamp
    f17 = _pb_lfield(2, usage)  # the duplicate copy under field17.2
    return (_pb_lfield(4, usage) + _pb_lfield(9, timestamp) + _pb_lfield(17, f17))


def _encode_gen_metadata_blob(generations):
    """root wrapping one-or-more generations under field 1."""
    return b"".join(_pb_lfield(1, _encode_generation(**g)) for g in generations)


def _make_gen_metadata_db(path, blobs):
    """Write a REAL gen_metadata(idx INTEGER PRIMARY KEY, data BLOB) SQLite DB."""
    import sqlite3 as _sql
    con = _sql.connect(str(path))
    con.execute("DROP TABLE IF EXISTS gen_metadata")
    con.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
    con.executemany("INSERT INTO gen_metadata (idx, data) VALUES (?, ?)",
                    list(enumerate(blobs)))
    con.commit()
    con.close()
    _stamp_now(path)


def test_pb_generations_counts_each_generation_once_dated_by_timestamp():
    """A gen_metadata blob with two generations decodes to two records, each dated by its OWN
    embedded timestamp — NOT doubled (the field17.2 duplicate must be ignored)."""
    secs_a = int(dt.datetime(2026, 6, 1, 10, 0, 0).timestamp())
    secs_b = int(dt.datetime(2026, 6, 2, 11, 0, 0).timestamp())
    blob = _encode_gen_metadata_blob([
        {"u": 100, "c": 10, "o": 50, "me": 1133, "secs": secs_a},
        {"u": 200, "c": 20, "o": 80, "me": 1016, "secs": secs_b},
    ])
    gens = costmod._pb_generations(blob)
    assert len(gens) == 2  # each counted ONCE, not 4 (the field17.2 duplicate is ignored)
    # "mk" is the record's field-6 marker (_encode_generation's default: the pre-2.0 24).
    assert gens[0] == {"u": 100, "c": 10, "o": 50, "me": 1133, "mk": 24, "secs": secs_a}
    assert gens[1] == {"u": 200, "c": 20, "o": 80, "me": 1016, "mk": 24, "secs": secs_b}


def test_disk_scan_dates_by_embedded_timestamp_not_today(monkeypatch, tmp_path):
    """A gen_metadata generation is dated by its EMBEDDED timestamp, never 'today'."""
    from providers import cost as cm
    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    old = dt.date.today() - dt.timedelta(days=5)
    secs = int(dt.datetime(old.year, old.month, old.day, 9, 0, 0).timestamp())
    _make_gen_metadata_db(conv_dir / "mydb.db",
                          [_encode_gen_metadata_blob([{"u": 100, "c": 0, "o": 50, "me": 1133, "secs": secs, "marker": 26}])])
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    res = costmod.update_antigravity_token_ledger()
    key = "mydb@0.0"
    assert key in res["entries"]
    e = res["entries"][key]
    assert e["d"] == old.isoformat()
    assert (e["u"], e["c"], e["o"], e["me"]) == (100, 0, 50, 1133)


def test_disk_scan_counts_generation_once_not_doubled(monkeypatch, tmp_path):
    """End-to-end: a real gen_metadata DB with one generation produces exactly one ledger entry
    with the un-doubled tokens (the duplicate field17.2 usage record must not be summed)."""
    from providers import cost as cm
    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    secs = int(dt.datetime.now().timestamp())
    _make_gen_metadata_db(conv_dir / "c.db",
                          [_encode_gen_metadata_blob([{"u": 1000, "c": 0, "o": 300, "me": 1133, "secs": secs, "marker": 26}])])
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    res = costmod.update_antigravity_token_ledger()
    conv_keys = [k for k in res["entries"] if k.startswith("c@")]
    assert conv_keys == ["c@0.0"]
    assert res["entries"]["c@0.0"]["u"] == 1000
    assert res["entries"]["c@0.0"]["o"] == 300


def test_disk_scan_rescans_changed_db_skips_unchanged(monkeypatch, tmp_path):
    """A DB whose mtime changed is re-scanned; an unchanged DB is skipped."""
    import os
    import time as _time
    from providers import cost as cm
    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    db = conv_dir / "grow.db"
    secs0 = int(dt.datetime.now().timestamp())
    _make_gen_metadata_db(db, [_encode_gen_metadata_blob([{"u": 100, "c": 0, "o": 50, "me": 1133, "secs": secs0, "marker": 26}])])
    # Use a fixed mtime within the 35-day scan window (2 days ago) so the DB is not treated
    # as a stale-backlog and skipped.  The exact value is stable across run-1 and run-2 so the
    # content signature matches and run-2 is memoised (the skip-on-unchanged contract).
    mtime_stable = _time.time() - 2 * 86400
    mtime_changed = _time.time() - 1 * 86400
    os.utime(db, (mtime_stable, mtime_stable))
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    real_pb = cm._pb_generations
    calls = {"n": 0}

    def spy(buf, *a, **k):
        calls["n"] += 1
        return real_pb(buf, *a, **k)
    monkeypatch.setattr(cm, "_pb_generations", spy)

    res1 = costmod.update_antigravity_token_ledger()
    assert "grow@0.0" in res1["entries"]
    first = calls["n"]
    assert first == 1

    res2 = costmod.update_antigravity_token_ledger()
    assert calls["n"] == first
    assert "grow@0.0" in res2["entries"]

    secs1 = int(dt.datetime.now().timestamp())
    _make_gen_metadata_db(db, [
        _encode_gen_metadata_blob([{"u": 100, "c": 0, "o": 50, "me": 1133, "secs": secs0, "marker": 26}]),
        _encode_gen_metadata_blob([{"u": 999, "c": 0, "o": 5, "me": 1016, "secs": secs1, "marker": 26}]),
    ])
    os.utime(db, (mtime_changed, mtime_changed))
    res3 = costmod.update_antigravity_token_ledger()
    assert calls["n"] > first
    assert "grow@0.0" in res3["entries"] and "grow@1.0" in res3["entries"]
    assert res3["entries"]["grow@1.0"]["u"] == 999


def test_disk_dating_migration_resets_db_scanned(monkeypatch, tmp_path):
    """A ledger missing diskDatingVersion has its dbScanned cache cleared, triggering re-scan."""
    from providers import cost as cm
    import os, time as _time
    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    secs = int(dt.datetime.now().timestamp())
    db = conv_dir / "mig.db"
    _make_gen_metadata_db(db, [_encode_gen_metadata_blob([{"u": 7, "c": 0, "o": 3, "me": 1133, "secs": secs, "marker": 26}])])
    # Set mtime within the 35-day scan window so the DB is not treated as a stale-backlog.
    # The pre-seeded dbScanned value uses a different format so the sig never matches and the
    # DB is always re-scanned; the migration additionally clears the memo map.
    recent_mtime = _time.time() - 3 * 86400
    os.utime(db, (recent_mtime, recent_mtime))
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({
        "trackingStarted": dt.date.today().isoformat(),
        "entries": {},
        "dbScanned": {"mig": "stale-sig-placeholder"},
    }))
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    res = costmod.update_antigravity_token_ledger()
    assert res["diskDatingVersion"] == cm.ANTIGRAVITY_DISK_DATING_VERSION
    assert "mig@0.0" in res["entries"]


def test_pb_generations_captures_2_0_marker_26(tmp_path, monkeypatch):
    """End-to-end: a gen_metadata DB with Antigravity-2.0 usage marker (field6==26) is captured.
    The parser returns both markers; the scan ingests only the 26 (a 24 duplicates a steps row),
    keeping the generation index of the full list in the key."""
    from providers import cost as cm
    secs = int(dt.datetime.now().timestamp())
    blob = _encode_gen_metadata_blob([
        {"u": 100, "c": 0, "o": 50, "me": 1133, "secs": secs, "marker": 24},
        {"u": 200, "c": 0, "o": 70, "me": 1026, "secs": secs, "marker": 26},
    ])
    gens = costmod._pb_generations(blob)
    assert len(gens) == 2
    assert {g["u"] for g in gens} == {100, 200}
    assert {g["o"] for g in gens} == {50, 70}

    conv_dir = tmp_path / "convs"
    conv_dir.mkdir()
    _make_gen_metadata_db(conv_dir / "conv26.db", [blob])
    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv_dir,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())
    res = costmod.update_antigravity_token_ledger()
    folded = {k: (v["u"], v["o"]) for k, v in res["entries"].items() if k.startswith("conv26@")}
    assert folded == {"conv26@0.1": (200, 70)}


def test_antigravity_summary_burn_rate_uses_unbiased_denominator(tmp_path, monkeypatch):
    """antigravity_ledger_cost_summary must use the same trailing_week_days()
    denominator as token_summary — not a hard-coded 7.0."""
    import accounting
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    ledger = tmp_path / "ledger.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    today = dt.date.today()
    entries = {}
    for i in range(7):
        d = (today - dt.timedelta(days=6 - i)).isoformat()
        entries[f"conv:{i}"] = {"d": d, "me": 1016, "u": 100, "c": 0, "o": 50, "t": 0, "x": 0, "#": True}
    monkeypatch.setattr(costmod, "model_pricing",
                        lambda *a, **k: {"input": 0.0, "output": 0.0, "cache_read": 0.0})

    called_with = []

    def fake_twd(now=None):
        v = accounting.trailing_week_days(now)
        called_with.append(v)
        return v

    monkeypatch.setattr(costmod, "trailing_week_days", fake_twd)
    ledger.write_text(json.dumps({"trackingStarted": today.isoformat(), "entries": entries}))
    s = costmod.antigravity_ledger_cost_summary()
    assert called_with, "trailing_week_days was never called — cost.py still uses hard-coded 7.0"
    expected_denom = accounting.trailing_week_days()
    week_cost = s["cost7d"]
    assert s["burnRatePerDay"] == pytest.approx(week_cost / expected_denom, rel=1e-3)
    assert s["projectedMonthlyCost"] == pytest.approx(s["burnRatePerDay"] * 30.0, rel=1e-3)


# ---------------------------------------------------------------------------
# Cache reads are billed per call, identically in every key namespace
# ---------------------------------------------------------------------------

def _write_ledger(tmp_path, entries: dict) -> None:
    import json as _json
    ledger = tmp_path / "ledger.json"
    ledger.write_text(_json.dumps({
        "trackingStarted": dt.date.today().isoformat(),
        "entries": entries,
    }))


def _cost_summary(tmp_path, monkeypatch, pricing=None) -> dict:
    """Run antigravity_ledger_cost_summary with no live RPC and no conv dirs."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    # Zero pricing by default so token counts can be asserted cleanly.
    prices = pricing or {"input": 0.0, "output": 0.0, "cache_read": 0.0}
    monkeypatch.setattr(costmod, "model_pricing", lambda *a, **k: dict(prices))
    return costmod.antigravity_ledger_cost_summary()


def test_cache_read_billed_per_call_steps_entries(tmp_path, monkeypatch):
    """Every ':' steps entry is one API call that pays for the cache it re-reads, so a
    conversation's cache volume is the SUM over its calls — not its peak."""
    today = dt.date.today().isoformat()
    entries = {
        "conv:0": {"d": today, "me": 1016, "u": 500, "c": 10_000, "o": 100},
        "conv:1": {"d": today, "me": 1016, "u": 300, "c": 20_000, "o": 80},
        "conv:2": {"d": today, "me": 1016, "u": 400, "c": 30_000, "o": 90},
    }
    _write_ledger(tmp_path, entries)
    s = _cost_summary(tmp_path, monkeypatch)
    assert s["tokensToday"] == (500 + 300 + 400) + 60_000 + (100 + 80 + 90)


def test_cache_read_billed_per_call_same_across_namespaces(tmp_path, monkeypatch):
    """The SAME per-call records must cost the same whether captured by the disk steps
    scan (':'), the gen_metadata scan ('@') or the live RPC ('#'). The agy RPC and the CLI
    steps rows carry identical per-call values, and a CLI stem flips from '#' to ':' when
    its session ends — so any namespace-specific accounting changes a conversation's cost
    retroactively depending on which path happened to capture it."""
    today = dt.date.today().isoformat()
    calls = [(500, 10_000, 100), (300, 20_000, 80), (400, 30_000, 90)]
    pricing = {"input": 2.0, "output": 12.0, "cache_read": 0.2}
    results = []
    for sep in (":", "@", "#"):
        sub = tmp_path / sep.replace(":", "colon").replace("@", "at").replace("#", "hash")
        sub.mkdir()
        entries = {f"conv{sep}{i}": {"d": today, "me": 1016, "u": u, "c": c, "o": o}
                   for i, (u, c, o) in enumerate(calls)}
        _write_ledger(sub, entries)
        s = _cost_summary(sub, monkeypatch, pricing)
        results.append((s["tokensToday"], s["costToday"]))
    assert results[0] == results[1] == results[2], results
    expected_cost = sum(u * 2.0 + c * 0.2 + o * 12.0 for u, c, o in calls) / 1_000_000
    assert results[0][1] == pytest.approx(expected_cost)


def test_cache_read_single_step_unchanged(tmp_path, monkeypatch):
    today = dt.date.today().isoformat()
    entries = {"conv:0": {"d": today, "me": 1016, "u": 1000, "c": 65_000, "o": 200}}
    _write_ledger(tmp_path, entries)
    s = _cost_summary(tmp_path, monkeypatch)
    assert s["tokensToday"] == 1000 + 65_000 + 200


def test_cache_read_cli_sessions_each_counted(tmp_path, monkeypatch):
    """CLI statusLine entries ('cli:<sessionId>') are separate sessions — both count in full."""
    today = dt.date.today().isoformat()
    entries = {
        "cli:session-aaa": {"d": today, "model": "Gemini 3.5 Flash (High)", "u": 100, "c": 5_000, "o": 50},
        "cli:session-bbb": {"d": today, "model": "Gemini 3.5 Flash (High)", "u": 200, "c": 3_000, "o": 80},
    }
    _write_ledger(tmp_path, entries)
    s = _cost_summary(tmp_path, monkeypatch)
    assert s["tokensToday"] == 300 + 8_000 + 130


def test_cache_read_breakdown_line_reports_full_cache(tmp_path, monkeypatch):
    """The 30-day "Cached" breakdown lane reports the same summed cache volume the
    token totals use (no second, deflated notion of cache anywhere in the summary)."""
    today = dt.date.today().isoformat()
    entries = {
        "conv:0": {"d": today, "me": 1016, "u": 1_000, "c": 400_000, "o": 1_000},
        "conv:1": {"d": today, "me": 1016, "u": 1_000, "c": 600_000, "o": 1_000},
    }
    _write_ledger(tmp_path, entries)
    s = _cost_summary(tmp_path, monkeypatch)
    assert "Cached 1M" in s["breakdown"], s["breakdown"]


def test_enum_330_is_mapped():
    name = costmod._MODEL_ENUM_NAMES.get(330)
    assert name is not None, "Enum 330 is unmapped — must resolve to a flash-lite tier display name"
    assert "flash" in name.lower() or "lite" in name.lower(), (
        f"Enum 330 mapped to '{name}' — expected a flash/lite tier name"
    )


def test_enum_1050_is_mapped():
    name = costmod._MODEL_ENUM_NAMES.get(1050)
    assert name is not None, "Enum 1050 is unmapped"
    assert "flash" in name.lower() or "lite" in name.lower()


def test_enum_330_resolve_model_display():
    entry = {"me": 330, "u": 100, "c": 0, "o": 50}
    name = costmod._resolve_model_display(entry)
    assert name != "Unknown", "330 fell through to Unknown; should resolve to flash-lite name"
    assert name == costmod._MODEL_ENUM_NAMES[330]


def test_enum_330_in_model_family_gemini_group():
    entry = {"me": 330, "u": 100, "c": 0, "o": 50}
    name = costmod._resolve_model_display(entry)
    family = costmod._model_family(name)
    assert "gemini" in family.lower() or "flash" in family.lower(), (
        f"Expected Gemini family for enum 330, got '{family}'"
    )


def test_marker26_and_marker24_steps_disjoint_keys(tmp_path, monkeypatch):
    """Marker-26 entries from gen_metadata and marker-24 entries from steps.metadata
    must be keyed disjointly (<stem>@<idx> vs <stem>:<idx>) with no double-counting."""
    import sqlite3 as _sqlite3

    CODE_DIR_inner = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
    sys.path.insert(0, str(CODE_DIR_inner))
    from providers import cost as cm

    def _varint(n: int) -> bytes:
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            if n:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)

    def _field(fn: int, val: int) -> bytes:
        return _varint(fn << 3) + _varint(val)

    def _blob(marker: int, *, u=100, o=50, c=20, model=1016) -> bytes:
        return _field(1, model) + _field(2, u) + _field(3, o) + _field(5, c) + _field(6, marker)

    conv = tmp_path / "convs"
    conv.mkdir()
    db = conv / "dedup.db"
    con = _sqlite3.connect(str(db))
    con.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, metadata BLOB)")
    con.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB, size INTEGER)")
    # steps: marker-24 record for step 0
    con.execute("INSERT INTO steps VALUES (0, ?)", (_blob(24, u=100, o=50, c=20),))
    # gen_metadata: marker-24 duplicate (must be ignored) + NEW marker-26 record
    con.execute("INSERT INTO gen_metadata VALUES (0, ?, ?)",
                (_blob(24, u=100, o=50, c=20), 0))  # dup -> ignored
    con.execute("INSERT INTO gen_metadata VALUES (1, ?, ?)",
                (_blob(26, u=200, o=80, c=30, model=1026), 0))  # new -> must ingest
    con.commit()
    con.close()
    _stamp_now(db)

    monkeypatch.setattr(cm, "ANTIGRAVITY_CONVERSATION_DIRS", (conv,))
    monkeypatch.setattr(cm, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(cm, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "cli.json")
    monkeypatch.setattr(agmod, "collect_antigravity_rpc_usage", lambda *a, **k: agmod.RpcHarvest())

    res = cm.update_antigravity_token_ledger()
    entries = res["entries"]
    # Exactly two entries: steps:0 and gen@1 — the gen-side marker-24 is skipped
    assert set(entries) == {"dedup:0", "dedup@1.0"}, (
        f"Expected {{dedup:0, dedup@1.0}}, got {set(entries)}"
    )
    assert entries["dedup:0"]["u"] == 100
    assert entries["dedup@1.0"]["u"] == 200
    assert entries["dedup@1.0"]["me"] == 1026


def test_apply_cost_summaries_replaces_stale_and_clears_on_no_data():
    """apply_cost_summaries ASSIGNS the scan's summary: a pre-existing (stale) costSummary
    is replaced, a scan reporting no data clears it, and an absent key leaves it alone."""
    providers = {
        "claude": {"label": "Claude", "status": "ok", "limits": [], "costSummary": {"cost30d": 1.0}},
        "codex": {"label": "Codex", "status": "ok", "limits": [], "costSummary": {"cost30d": 2.0}},
        "gemini": {"label": "Gemini", "status": "ok", "limits": [], "costSummary": {"cost30d": 3.0}},
        "antigravity": {"label": "Antigravity", "status": "ok", "limits": [], "costSummary": {"cost30d": 4.0}},
    }
    costmod.apply_cost_summaries(providers, {"claude": {"cost30d": 99.0}, "codex": None,
                                             "antigravity": {"cost30d": 44.0}})
    assert providers["claude"]["costSummary"]["cost30d"] == 99.0
    assert "costSummary" not in providers["codex"]
    assert providers["gemini"]["costSummary"]["cost30d"] == 3.0      # not in this scan: untouched
    assert providers["antigravity"]["costSummary"]["cost30d"] == 44.0


# --- Prompt-length tiers on the ledger: per call, never on a cumulative session total ----
# Gemini 3.1 Pro bills a prompt over 200K at $4 / $18 / $0.40 (base $2 / $12 / $0.20).
_PRO_31_TIERED = {"input": 2.0, "output": 12.0, "cache_read": 0.2, "long_context_threshold": 200_000,
                  "long_input": 4.0, "long_output": 18.0, "long_cache_read": 0.4}


def _tiered_cost_today(monkeypatch, tmp_path, ledger_entries, cli_entries=None):
    """costToday for one IDE-ledger + statusLine fixture, priced with _PRO_31_TIERED."""
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CONVERSATION_DIRS", ())
    ledger, cli = tmp_path / "ide_ledger.json", tmp_path / "cli.json"
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", ledger)
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", cli)
    monkeypatch.setattr(costmod, "model_pricing",
                        lambda name, *a, **k: dict(_PRO_31_TIERED) if name == "gemini-3.1-pro" else {})
    today = dt.date.today().isoformat()
    for path, entries in ((ledger, ledger_entries), (cli, cli_entries or {})):
        path.write_text(json.dumps({"trackingStarted": today, "entries": {
            k: {"d": today, **v} for k, v in entries.items()}}))
    return costmod.antigravity_ledger_cost_summary()["costToday"]


def test_ledger_calls_pick_their_own_prompt_tier(monkeypatch, tmp_path):
    """Each ':' / '@' / '#' ledger entry is one API call, so its own prompt (uncached input
    + cache reads) picks the tier: 200_001 tokens bills every rate at the tier, exactly
    200_000 stays on the base rates."""
    over = {"me": 1016, "u": 150_000, "c": 50_001, "o": 10_000}
    at = {"me": 1016, "u": 150_000, "c": 50_000, "o": 10_000}
    # 150_000*4 + 50_001*0.4 + 10_000*18 = 800_000.4 per call, in every per-call namespace.
    assert _tiered_cost_today(monkeypatch, tmp_path, {"a:0": over, "b@0": over, "c#g0": over}) \
        == pytest.approx(3 * 0.8000004, abs=1e-6)
    # 150_000*2 + 50_000*0.2 + 10_000*12 = 430_000
    assert _tiered_cost_today(monkeypatch, tmp_path, {"a:0": at}) == pytest.approx(0.43, abs=1e-6)


def test_cumulative_cli_entry_bills_at_the_base_rates(monkeypatch, tmp_path):
    """A statusLine "cli:" entry is a whole session's running total: its u + c adds every
    call's prompt together, so passing 200K says nothing about any one call. It bills at
    the base rates, where the same numbers as one ledger call take the tier."""
    session = {"model": "Gemini 3.1 Pro (High)", "u": 150_000, "c": 50_001, "o": 10_000}
    # 150_000*2 + 50_001*0.2 + 10_000*12 = 430_000.2
    assert _tiered_cost_today(monkeypatch, tmp_path, {}, {"cli:s": session}) \
        == pytest.approx(0.43, abs=1e-6)


def test_summed_entry_bills_at_the_base_rates_unless_it_is_one_call(monkeypatch, tmp_path):
    """An entry marked "n" > 1 sums several requests (no single prompt size is known), so it
    bills at the base rates; the identical entry without "n" is one call and takes the tier."""
    entry = {"me": 1016, "u": 150_000, "c": 50_001, "o": 10_000}
    assert _tiered_cost_today(monkeypatch, tmp_path, {"a:0": {**entry, "n": 2}}) \
        == pytest.approx(0.43, abs=1e-6)       # 150_000*2 + 50_001*0.2 + 10_000*12 (base)
    assert _tiered_cost_today(monkeypatch, tmp_path, {"a:0": entry}) \
        == pytest.approx(0.8000004, abs=1e-6)  # same numbers as one call: long tier
