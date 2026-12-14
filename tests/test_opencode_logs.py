"""Tests for OpenCode local log parsing, cost summaries, cost history, and tab visibility."""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch

import accounting
import backend
import pricing_data
from accounting import log_parsers as lp
from providers import cost_history


def _write_opencode_message(root: Path, session_id: str, msg_id: str, payload: dict) -> Path:
    msg_dir = root / "message" / session_id
    msg_dir.mkdir(parents=True, exist_ok=True)
    path = msg_dir / f"{msg_id}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_local_opencode_token_summary_parses_json_jsonl_and_openrouter_models(tmp_path):
    now = dt.datetime.now(dt.UTC).astimezone()
    ts_ms = int(now.timestamp() * 1000)

    storage = tmp_path / "opencode" / "storage"
    _write_opencode_message(
        storage,
        "ses_001",
        "msg_001",
        {
            "id": "msg_001",
            "sessionID": "ses_001",
            "role": "assistant",
            "providerID": "anthropic",
            "modelID": "claude-sonnet-4",
            "time": {"created": ts_ms - 1000, "completed": ts_ms},
            "tokens": {
                "input": 100_000,
                "output": 20_000,
                "reasoning": 5_000,
                "cache": {"read": 50_000, "write": 10_000},
            },
        },
    )
    # Routed OpenRouter model in JSONL format with duplicate id (larger wins).
    jsonl_dir = storage / "message" / "ses_002"
    jsonl_dir.mkdir(parents=True, exist_ok=True)
    jsonl_file = jsonl_dir / "stream.jsonl"
    jsonl_file.write_text(
        json.dumps({
            "id": "msg_002",
            "role": "assistant",
            "providerID": "openrouter",
            "modelID": "deepseek/deepseek-r1",
            "time": {"created": ts_ms},
            "tokens": {"input": 10_000, "output": 2_000},
        }) + "\n" + json.dumps({
            "id": "msg_002",
            "role": "assistant",
            "providerID": "openrouter",
            "modelID": "deepseek/deepseek-r1",
            "time": {"completed": ts_ms},
            "tokens": {"input": 200_000, "output": 50_000},
        }) + "\n",
        encoding="utf-8",
    )

    live_catalog = pricing_data._litellm_to_tallybar({
        "claude-sonnet-4": {
            "litellm_provider": "anthropic",
            "mode": "chat",
            "input_cost_per_token": 3e-06,
            "output_cost_per_token": 1.5e-05,
            "cache_read_input_token_cost": 3e-07,
            "cache_creation_input_token_cost": 3.75e-06,
        },
        "openrouter/deepseek/deepseek-r1": {
            "litellm_provider": "openrouter",
            "mode": "chat",
            "input_cost_per_token": 5.5e-07,
            "output_cost_per_token": 2.19e-06,
        },
    })

    with patch.object(pricing_data, "_load_cache", return_value=live_catalog), \
            patch.object(pricing_data, "_load_cache_stale", return_value=None):
        pricing_data.invalidate_cache()
        summary = accounting.local_opencode_token_summary(
            opencode_dir=storage,
            now=now,
            cache_dir=tmp_path / "cache",
        )

    assert summary is not None
    assert summary["source"] == "local-opencode-logs"
    # msg_001: 100k + 20k + 5k + 50k + 10k = 185k; msg_002 (deduped): 200k + 50k = 250k -> 435k total.
    assert summary["tokensToday"] == 435_000
    assert summary["tokens7d"] == 435_000
    assert summary["tokens30d"] == 435_000
    assert summary["costToday"] > 0
    model_names = {row["model"] for row in summary.get("modelBreakdown") or []}
    assert "claude-sonnet-4" in model_names
    assert "openrouter/deepseek/deepseek-r1" in model_names


def test_build_snapshot_no_network_populates_opencode_and_cost_history(tmp_path, monkeypatch):
    now = dt.datetime.now(dt.UTC).astimezone()
    ts_ms = int(now.timestamp() * 1000)
    storage = tmp_path / ".local" / "share" / "opencode" / "storage"
    _write_opencode_message(
        storage,
        "ses_live",
        "msg_live",
        {
            "id": "msg_live",
            "role": "assistant",
            "providerID": "anthropic",
            "modelID": "claude-sonnet-4",
            "time": {"completed": ts_ms},
            "tokens": {"input": 50_000, "output": 10_000},
        },
    )
    monkeypatch.setattr(lp, "OPENCODE_STORAGE_DIR", storage)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    args = argparse.Namespace(
        once=True, timeout=5.0, background=True, no_network=True,
        pretty=False, provider=None, cost=False, blocks=False,
    )
    snap = asyncio.run(backend.build_snapshot(args))
    oc = snap["providers"]["opencode"]
    assert oc["status"] == "ok"
    assert oc["costSummary"]["tokensToday"] == 60_000
    assert oc["costSummary"]["costToday"] > 0
    assert "opencode" in snap["config"]["providers"]

    # Cost history query returns OpenCode rows.
    rows = cost_history.collect_cost_history_rows(
        ["opencode"],
        granularity="day",
        live_summaries={"opencode": oc["costSummary"]},
        now=now,
    )
    assert len(rows) >= 1
    assert rows[0]["provider"] == "opencode"
    assert rows[0]["tokens"] == 60_000


def test_inactive_opencode_hidden_with_saved_provider_catalog():
    cfg = {
        "providers": ["codex", "claude"],
        "providerCatalog": ["codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor"],
    }
    providers = {
        "codex": {"status": "ok", "limits": [{"label": "Session", "percent": 10}]},
        "claude": {"status": "ok", "limits": [{"label": "Session", "percent": 20}]},
        "openrouter": {"status": "not-running", "limits": []},
        "opencode": {"status": "not-running", "limits": []},
    }
    enabled = backend.public_config(cfg, providers)["providers"]
    assert "openrouter" in enabled
    assert "opencode" not in enabled

    # Once OpenCode has local session data, it appears automatically.
    providers["opencode"]["costSummary"] = {"todayTokens": 1000, "todayCost": 0.01}
    enabled_active = backend.public_config(cfg, providers)["providers"]
    assert "opencode" in enabled_active
