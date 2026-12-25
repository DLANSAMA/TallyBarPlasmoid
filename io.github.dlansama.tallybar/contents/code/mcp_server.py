"""Stdlib-only stdio JSON-RPC 2.0 MCP server for TallyBar.

Exposes six tools backed by existing TallyBar helpers:
- ``tallybar_headroom``: compact per-provider quota headroom with an ok/watch/slow/stop advice level
- ``tallybar_cost``: structured per-provider / project / session cost summary
- ``tallybar_blocks``: active 5-hour billing-block summary
- ``tallybar_cost_history``: local historical cost/token buckets (day, week, month)
- ``tallybar_snapshot``: the raw telemetry snapshot, compacted
- ``tallybar_doctor``: live diagnostic health report (why a provider reads empty or stale)

Transport contract:
- Reads newline-delimited JSON-RPC 2.0 requests from stdin.
- Writes ONLY newline-delimited JSON-RPC 2.0 responses to stdout (strict JSON, no NaN/Inf).
- Sends all warnings or diagnostics to stderr and scrubs every error string through
  ``http_helpers.scrub_credentials``.
- Tool results never carry the home directory: it is written as ``~``.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, TextIO

from http_helpers import scrub_credentials

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

JSONRPC_VERSION = "2.0"
ERR_PARSE_ERROR = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL_ERROR = -32603

_METADATA_PATH = Path(__file__).resolve().parents[2] / "metadata.json"

_READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

STALE_FLOOR_SECONDS = 20 * 60
REFRESH_MIN_GAP_SECONDS = 120.0
WATCH_AT_PERCENT = 70.0
SLOW_AT_PERCENT = 90.0
_ADVICE_RANK = {"ok": 0, "watch": 1, "slow": 2, "stop": 3}
_SPEND_UNITS = frozenset(("usd", "cost", "currency"))
_CREDIT_BALANCE_KEYS = ("label", "amount", "remaining", "total", "used", "currency")

DEFAULT_COST_ROWS = 25
MAX_COST_ROWS = 500

_SNAPSHOT_CONFIG_KEYS = (
    "providers",
    "mutedProviders",
    "defaultProvider",
    "refreshIntervalMinutes",
    "monthlyBudget",
    "notificationThresholds",
)
_ACCOUNT_PRIVATE_KEYS = ("browser", "profile", "sourceMode")

_ADVICE_KEY = (
    "ok: carry on; watch: 70%+ used; slow: 90%+ used or projected to run out before the reset, "
    "prefer cheap models and short tasks; stop: a limit is exhausted; unknown: no fresh healthy "
    "reading, so nothing is claimed. usedPercent is the share of the limit consumed. Only "
    "reliable=true providers count toward overallAdvice. kind=spend-cap rows are pay-per-use "
    "budgets and set the advice only when a provider has no plan quota. resetText is relative "
    "to the reading, ageSeconds ago. noUsageReported: 0% with no reset, so nothing was measured."
)


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _parse_time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def stale_after_seconds(snapshot: Any) -> int:
    """How old a reading may be before headroom stops trusting it."""
    config = snapshot.get("config") if isinstance(snapshot, dict) else None
    interval = _num(config.get("refreshIntervalMinutes")) if isinstance(config, dict) else None
    if interval is None or interval <= 0:
        return STALE_FLOOR_SECONDS
    # The widget may refresh as rarely as every 30 minutes, so a fixed cutoff would flag a
    # healthy setup stale between two refreshes.
    # → tests/test_mcp_server.py::test_headroom_stale_threshold_follows_refresh_interval
    return max(STALE_FLOOR_SECONDS, int(interval * 120) + 300)


def _limit_advice(used: float, projected_runout: bool) -> str:
    if used >= 100.0:
        return "stop"
    if used >= SLOW_AT_PERCENT or projected_runout:
        return "slow"
    if used >= WATCH_AT_PERCENT:
        return "watch"
    return "ok"


def _age_text(seconds: int) -> str:
    if seconds >= 2 * 86400:
        return f"{seconds // 86400} days"
    if seconds >= 2 * 3600:
        return f"{seconds // 3600} hours"
    return f"{seconds // 60} minutes"


def _is_spend_cap(limit: dict[str, Any]) -> bool:
    return str(limit.get("unit") or "").lower() in _SPEND_UNITS or bool(limit.get("currency"))


def _headroom_limit(
    limit: dict[str, Any],
    now: dt.datetime,
    credit_total: float | None,
) -> dict[str, Any] | None:
    used = _num(limit.get("percent"))
    if used is None:
        return None
    used = max(0.0, used)
    remaining = max(0.0, 100.0 - used)
    reset_at = _parse_time(limit.get("resetAt"))
    rolled_over = reset_at is not None and reset_at <= now
    # An empty prepaid balance parses as 0% of 0 used; that is not 100% left.
    no_credit = limit.get("labelKey") == "credits" and credit_total is not None and credit_total <= 0
    if no_credit:
        remaining = 0.0
    projected = limit.get("runoutKind") == "runs-out" and limit.get("forecastReady") is True
    out: dict[str, Any] = {"label": str(limit.get("label") or "")}
    if limit.get("sublabel"):
        out["scope"] = str(limit["sublabel"])
    elif isinstance(limit.get("window"), str) and limit["window"]:
        out["scope"] = limit["window"]
    if _is_spend_cap(limit):
        out["kind"] = "spend-cap"
    out["usedPercent"] = round(used, 1)
    out["remainingPercent"] = round(remaining, 1)
    out["advice"] = "unknown" if rolled_over or no_credit else _limit_advice(used, projected)
    for src, dst in (("used", "used"), ("limit", "limit")):
        amount = _num(limit.get(src))
        if amount is not None:
            out[dst] = round(amount, 2)
    if limit.get("currency"):
        out["currency"] = str(limit["currency"])
    if limit.get("detailText"):
        out["detail"] = str(limit["detailText"])
    if reset_at is not None:
        out["resetAt"] = reset_at.isoformat()
        if rolled_over:
            out["resetPassed"] = True
        else:
            out["resetsInMinutes"] = int((reset_at - now).total_seconds() // 60)
    elif isinstance(limit.get("reset"), str) and limit["reset"].strip():
        out["resetText"] = limit["reset"].strip()
    elif used == 0:
        # 0% with no reset is a window that has not opened, or a lane the provider left
        # out of its answer and the widget drew empty; neither is a measured 100% left.
        out["noUsageReported"] = True
    mins = _num(limit.get("windowMinutes"))
    if mins:
        out["windowMinutes"] = int(mins)
    if limit.get("paceState"):
        out["pace"] = limit["paceState"]
    if limit.get("runoutKind"):
        out["runout"] = limit["runoutKind"]
        runout_seconds = _num(limit.get("runoutSeconds"))
        if runout_seconds is not None:
            out["runsOutInMinutes"] = int(runout_seconds // 60)
    return out


def _row_name(row: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    label = str(row["label"])
    qualifier = row.get("scope")
    if qualifier and sum(1 for other in rows if other["label"] == label) > 1:
        return f"{label} ({qualifier})"
    return label


def _headroom_provider(
    key: str,
    prov: dict[str, Any],
    now: dt.datetime,
    stale_after: int,
    snapshot_time: dt.datetime | None,
) -> dict[str, Any]:
    balance = prov.get("creditBalance") if isinstance(prov.get("creditBalance"), dict) else None
    credit_total = _num(balance.get("total")) if balance else None
    rows = [
        row
        for row in (
            _headroom_limit(raw, now, credit_total)
            for raw in prov.get("limits") or []
            if isinstance(raw, dict)
        )
        if row is not None
    ]
    read_at = (
        _parse_time(prov.get("staleAsOf")) or _parse_time(prov.get("fetchedAt")) or snapshot_time
    )
    age = max(0, int((now - read_at).total_seconds())) if read_at else None
    stale = bool(prov.get("stale")) or age is None or age > stale_after
    status = str(prov.get("status") or "unknown")

    quota_rows = [r for r in rows if r.get("kind") != "spend-cap"]
    judged = [r for r in (quota_rows or rows) if r["advice"] != "unknown"]

    reason = ""
    if status != "ok":
        reason = f"provider status is {status}"
    elif not rows:
        reason = "no quota limit is reported for this provider"
    elif age is None:
        reason = "the reading has no timestamp"
    elif age > stale_after:
        reason = f"the reading is {_age_text(age)} old"
    elif stale:
        reason = "TallyBar is showing its last good reading because the latest read failed"
    elif not judged:
        reason = "the quota window reset after this reading, or the credit balance is empty"

    entry: dict[str, Any] = {"label": prov.get("label") or key, "status": status}
    if prov.get("tier"):
        entry["tier"] = prov["tier"]
    accounts = prov.get("accounts")
    if isinstance(accounts, list) and len(accounts) > 1 and prov.get("accountLabel"):
        entry["account"] = str(prov["accountLabel"])
    entry["ageSeconds"] = age
    entry["stale"] = stale
    # Stale or failing data must not read as "plenty left".
    # → tests/test_mcp_server.py::test_headroom_never_reports_ok_without_a_reliable_reading
    entry["reliable"] = not reason
    if reason:
        entry["advice"] = "unknown"
        entry["reason"] = reason
        for row in rows:
            row["advice"] = "unknown"
        if prov.get("message"):
            entry["message"] = _scrub(prov["message"])
    else:
        tightest = max(judged, key=lambda r: (_ADVICE_RANK[r["advice"]], r["usedPercent"]))
        entry["advice"] = tightest["advice"]
        entry["tightest"] = _row_name(tightest, rows)
    if balance:
        credit = {k: balance[k] for k in _CREDIT_BALANCE_KEYS if k in balance}
        if credit:
            entry["creditBalance"] = credit
    entry["limits"] = rows
    return entry


def build_headroom(
    snapshot: Any,
    provider: str | None = None,
    now: dt.datetime | None = None,
    *,
    snapshot_state: str = "ok",
) -> dict[str, Any]:
    """Boil the cached snapshot down to what an agent needs to pace itself."""
    now = now or dt.datetime.now(dt.UTC)
    raw = snapshot.get("providers") if isinstance(snapshot, dict) else None
    providers_in = raw if isinstance(raw, dict) else {}
    stale_after = stale_after_seconds(snapshot)
    snapshot_time = _parse_time(snapshot.get("timestamp")) if isinstance(snapshot, dict) else None
    result: dict[str, Any] = {}
    for key, prov in providers_in.items():
        if provider is not None and key != provider:
            continue
        if isinstance(prov, dict):
            result[key] = _headroom_provider(str(key), prov, now, stale_after, snapshot_time)

    reliable = [entry for entry in result.values() if entry["reliable"]]
    overall = (
        max((entry["advice"] for entry in reliable), key=_ADVICE_RANK.__getitem__)
        if reliable
        else "unknown"
    )
    note = ""
    if snapshot_state == "missing":
        note = "TallyBar has no cached snapshot yet: the widget has not refreshed on this machine."
    elif snapshot_state == "corrupt":
        note = "TallyBar's cached snapshot is unreadable."
    elif provider is not None and provider not in result:
        note = f"{provider} is not in TallyBar's snapshot: it is not enabled or was never read."
    elif not result:
        note = "TallyBar's cached snapshot has no providers."
    elif not reliable:
        note = "No provider has a fresh, healthy reading, so no advice is given."

    out: dict[str, Any] = {
        "generatedAt": now.isoformat(),
        "overallAdvice": overall,
    }
    if note:
        out["note"] = note
    out["staleAfterSeconds"] = stale_after
    out["adviceKey"] = _ADVICE_KEY
    out["providers"] = result
    return out


def refresh_could_help(snapshot: Any, report: dict[str, Any], provider: str | None) -> bool:
    """Whether re-reading the providers could improve ``report``. A provider that the last
    refresh tried a moment ago and still left stale or failing (an unconfigured one, a
    signed-out one, a reading that is old at its source) would come back the same, so it
    is no reason to refresh again or to tell the agent to ask for it."""
    entries = report["providers"]
    if not entries or (provider is not None and provider not in entries):
        return True
    snap = snapshot if isinstance(snapshot, dict) else {}
    taken = _parse_time(snap.get("timestamp"))
    now = _parse_time(report["generatedAt"])
    config = snap.get("config")
    interval = _num(config.get("refreshIntervalMinutes")) if isinstance(config, dict) else None
    window = max(300.0, (interval or 0.0) * 120.0)
    just_ran = taken is not None and now is not None and 0 <= (now - taken).total_seconds() <= window
    diagnostics = snap.get("diagnostics")
    tried = diagnostics.get("refreshedProviders") if isinstance(diagnostics, dict) else None
    for key, entry in entries.items():
        if not entry["stale"] and entry["status"] == "ok":
            continue
        if just_ran and (not isinstance(tried, list) or key in tried):
            continue
        return True
    return False


def compact_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """The snapshot without the parts that are the desktop's business, not an agent's:
    config internals (file path, account and cookie setup), browser cookie-store diagnostics,
    notifications, and each account's browser profile."""
    out = {k: v for k, v in snapshot.items() if k != "notifications"}
    config = out.get("config")
    if isinstance(config, dict):
        out["config"] = {k: config[k] for k in _SNAPSHOT_CONFIG_KEYS if k in config}
    diagnostics = out.get("diagnostics")
    if isinstance(diagnostics, dict):
        out["diagnostics"] = {k: v for k, v in diagnostics.items() if k != "browser"}
    providers = out.get("providers")
    if isinstance(providers, dict):
        slim: dict[str, Any] = {}
        for key, prov in providers.items():
            accounts = prov.get("accounts") if isinstance(prov, dict) else None
            if not isinstance(accounts, list):
                slim[key] = prov
            elif len(accounts) <= 1:
                # A single account is the top-level reading over again.
                slim[key] = {k: v for k, v in prov.items() if k != "accounts"}
            else:
                slim[key] = {
                    **prov,
                    "accounts": [
                        {k: v for k, v in acct.items() if k not in _ACCOUNT_PRIVATE_KEYS}
                        if isinstance(acct, dict) else acct
                        for acct in accounts
                    ],
                }
        out["providers"] = slim
    return out


_PROJECT_KEYS = frozenset(("project", "path"))


def _collapse_home(value: Any, home: str, name: str) -> Any:
    if isinstance(value, str):
        return value.replace(home, "~") if home in value else value
    if isinstance(value, dict):
        return {
            # Work done in the home directory itself is filed under a project named after it.
            _collapse_home(k, home, name): "~" if k in _PROJECT_KEYS and v == name else _collapse_home(v, home, name)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_collapse_home(v, home, name) for v in value]
    return value


def redact_home(value: Any) -> Any:
    """``value`` with the home directory written as ``~`` in every string and key."""
    home = Path.home()
    if len(home.parts) < 2 or not home.name:
        return value
    return _collapse_home(value, str(home), home.name)


def _server_version() -> str:
    try:
        meta = json.loads(_METADATA_PATH.read_text(encoding="utf-8"))
        version = meta.get("KPlugin", {}).get("Version")
        if isinstance(version, str) and version.strip():
            return version.strip()
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return "0.0.0"


def _scrub(text: Any) -> str:
    return scrub_credentials(str(text))


def _tool_definitions(provider_order: tuple[str, ...]) -> list[dict[str, Any]]:
    providers_list = list(provider_order)

    def provider_arg(description: str) -> dict[str, Any]:
        return {"type": "string", "enum": providers_list, "description": description}

    refresh_arg = {
        "type": "boolean",
        "default": False,
        "description": (
            "Re-read providers over the network before answering (non-interactive, can take "
            "about 10 seconds, at most once every 2 minutes). Updates TallyBar's own cache."
        ),
    }
    return [
        {
            "name": "tallybar_headroom",
            "description": (
                "START HERE for any quota or pacing question, and before a large or long task. "
                "Small answer: per provider, each quota window's used/remaining percent, reset "
                "time, pace and an ok/watch/slow/stop/unknown advice level, plus overallAdvice. "
                "Reads TallyBar's cached reading; a stale or failing provider is reliable=false "
                "with advice unknown, never reported as having room. Pass provider for the one "
                "you run on, and refresh=true when the answer says the reading is stale."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": provider_arg("Optional provider key, e.g. the one you run on."),
                    "refresh": {
                        **refresh_arg,
                        "description": (
                            "Re-read providers over the network, only when the cached reading is "
                            "stale or failing (non-interactive, can take about 10 seconds, at "
                            "most once every 2 minutes). Updates TallyBar's own cache."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {**_READ_ONLY_ANNOTATIONS, "openWorldHint": True},
        },
        {
            "name": "tallybar_cost",
            "description": (
                "Pay-per-use spend and token totals from local logs: today, 7 and 30 days, per "
                "provider, or ranked by project or session."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": provider_arg("Optional provider key to filter cost output."),
                    "date_from": {
                        "type": "string",
                        "description": "Optional inclusive start date in YYYY-MM-DD format.",
                    },
                    "date_to": {
                        "type": "string",
                        "description": "Optional inclusive end date in YYYY-MM-DD format.",
                    },
                    "granularity": {
                        "type": "string",
                        "enum": ["day", "month"],
                        "default": "day",
                        "description": "Row granularity for date-filtered history (day or month).",
                    },
                    "group_by": {
                        "type": "string",
                        "enum": ["provider", "project", "session"],
                        "default": "provider",
                        "description": "Grouping dimension for cost output.",
                    },
                    "project": {
                        "type": "string",
                        "description": "Optional case-insensitive project name or path substring filter.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_COST_ROWS,
                        "description": (
                            f"Most project or session rows to return, costliest first (default "
                            f"{DEFAULT_COST_ROWS}). rowsOmitted says how many were left out."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "annotations": dict(_READ_ONLY_ANNOTATIONS),
        },
        {
            "name": "tallybar_blocks",
            "description": (
                "Return active 5-hour billing-block spend, token totals, hourly burn rate, "
                "and projected block cost from the cached TallyBar snapshot."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": provider_arg("Optional provider key to filter active billing blocks."),
                },
                "additionalProperties": False,
            },
            "annotations": dict(_READ_ONLY_ANNOTATIONS),
        },
        {
            "name": "tallybar_cost_history",
            "description": (
                "Query offline local historical cost and token buckets for one provider "
                "across a day (hourly), week (daily), or month (calendar) period."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": provider_arg("Provider key to query historical cost buckets for."),
                    "mode": {
                        "type": "string",
                        "enum": ["day", "week", "month"],
                        "default": "week",
                        "description": "Period granularity: day, week, or month.",
                    },
                    "date": {
                        "type": "string",
                        "description": "Optional anchor date in YYYY-MM-DD format (defaults to local today).",
                    },
                },
                "required": ["provider"],
                "additionalProperties": False,
            },
            "annotations": dict(_READ_ONLY_ANNOTATIONS),
        },
        {
            "name": "tallybar_snapshot",
            "description": (
                "Large raw dump of everything TallyBar tracks (several thousand tokens): every "
                "provider's limit rows, statuses, cost summaries and diagnostics. Use it only "
                "for a field the other tools lack; tallybar_headroom answers quota questions "
                "and tallybar_cost answers spend questions in a fraction of the size."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": provider_arg("Optional provider key to filter the returned providers map."),
                    "refresh": refresh_arg,
                    "include_charts": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Also return the hourly, weekly and monthly chart arrays (most of the "
                            "payload; tallybar_cost_history serves the same buckets)."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {**_READ_ONLY_ANNOTATIONS, "openWorldHint": True},
        },
        {
            "name": "tallybar_doctor",
            "description": (
                "Live health check that explains why a provider reads empty, stale or "
                "unauthorized (missing tools, keyring, browser sessions, hooks, pricing). "
                "Unlike the other tools it always contacts the providers and runs their "
                "command-line tools, so it can take about 10 seconds; call it only to debug."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": provider_arg("Optional provider key to focus the report on."),
                },
                "additionalProperties": False,
            },
            "annotations": {**_READ_ONLY_ANNOTATIONS, "openWorldHint": True},
        },
    ]


class _InvalidParamsError(ValueError):
    """Raised when a JSON-RPC request or MCP tool call has invalid parameters."""


def _validate_optional_provider(value: Any, provider_order: tuple[str, ...]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in provider_order:
        raise _InvalidParamsError(
            f"invalid provider {value!r}; expected one of {', '.join(provider_order)}"
        )
    return value


def _validate_optional_iso_date(value: Any, field_name: str) -> dt.date | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _InvalidParamsError(f"invalid {field_name} {value!r} (expected YYYY-MM-DD)")
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError as exc:
        raise _InvalidParamsError(
            f"invalid {field_name} {value!r} (expected YYYY-MM-DD): {exc}"
        ) from exc


def _validate_enum(value: Any, field_name: str, allowed: tuple[str, ...], default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str) or value not in allowed:
        raise _InvalidParamsError(
            f"invalid {field_name} {value!r}; expected one of {', '.join(allowed)}"
        )
    return value


def _validate_bool(arguments: dict[str, Any], field_name: str) -> bool:
    value = arguments.get(field_name, False)
    if not isinstance(value, bool):
        raise _InvalidParamsError(f"{field_name} must be a boolean")
    return value


class TallyBarMCPServer:
    """In-process JSON-RPC 2.0 dispatcher for TallyBar's read-only MCP tools."""

    def __init__(self, *, timeout: float = 12.0, no_network: bool = False) -> None:
        self.timeout = float(timeout)
        self.no_network = bool(no_network)
        self.initialized = False
        self._last_refresh: float | None = None

    def _backend(self) -> Any:
        import backend
        return backend

    def _dump_json(self, obj: Any) -> str:
        backend = self._backend()
        return str(backend._dump_json(obj, False))

    def _error_response(
        self,
        req_id: Any,
        code: int,
        message: str,
        *,
        data: Any = None,
    ) -> dict[str, Any]:
        err: dict[str, Any] = {"code": code, "message": _scrub(message)}
        if data is not None:
            err["data"] = _scrub(data) if isinstance(data, str) else data
        return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": err}

    def _result_response(self, req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}

    def _handle_initialize(self, params: Any) -> dict[str, Any]:
        if params is not None and not isinstance(params, dict):
            raise _InvalidParamsError("initialize params must be an object")
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
            protocol_version = requested
        else:
            protocol_version = DEFAULT_PROTOCOL_VERSION
        self.initialized = True
        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {"listChanged": False},
            },
            "serverInfo": {
                "name": "tallybar",
                "version": _server_version(),
            },
        }

    def _handle_tools_list(self, params: Any) -> dict[str, Any]:
        if params is not None and not isinstance(params, dict):
            raise _InvalidParamsError("tools/list params must be an object")
        backend = self._backend()
        return {"tools": _tool_definitions(backend.PROVIDER_ORDER)}

    def _refresh(self, provider: str | None) -> tuple[dict[str, Any] | None, str]:
        """Run one non-interactive refresh. Returns ``(snapshot, outcome)``; the snapshot is
        None when this server refreshed too recently to run another."""
        started = time.monotonic()
        if self._last_refresh is not None and started - self._last_refresh < REFRESH_MIN_GAP_SECONDS:
            return None, "throttled: this server refreshed less than 2 minutes ago"
        self._last_refresh = started
        backend = self._backend()
        # background=True so an agent's call can never raise a desktop wallet prompt, and a
        # non-"json" format so it never consumes the widget's one-shot alerts in notify_state.json.
        # → tests/test_mcp_server.py::test_mcp_refresh_forces_background_and_no_notifications
        ns = argparse.Namespace(
            once=True,
            watch=None,
            provider=provider,
            timeout=self.timeout,
            no_network=self.no_network,
            background=True,
            interactive=False,
            pretty=False,
            no_color=True,
            omit_charts=False,
            chart_history=False,
            last_snapshot=False,
            cost=False,
            blocks=False,
            cost_history=False,
            format="mcp",
        )
        snapshot = backend._collect_once_snapshot(ns)
        if not isinstance(snapshot, dict):
            return None, "failed"
        raw_diagnostics = snapshot.get("diagnostics")
        diagnostics = raw_diagnostics if isinstance(raw_diagnostics, dict) else {}
        if diagnostics.get("refresh_skipped"):
            return snapshot, f"skipped: {diagnostics['refresh_skipped']}"
        if diagnostics.get("fatal"):
            return snapshot, "failed"
        return snapshot, "refreshed"

    def _tool_snapshot(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        provider = _validate_optional_provider(arguments.get("provider"), backend.PROVIDER_ORDER)
        refresh = _validate_bool(arguments, "refresh")
        include_charts = _validate_bool(arguments, "include_charts")

        snapshot: dict[str, Any] | None = None
        outcome = ""
        if refresh:
            snapshot, outcome = self._refresh(provider)
        state = "ok"
        if snapshot is None:
            snapshot, state = backend.load_snapshot_with_status()
        if not snapshot:
            empty: dict[str, Any] = {"ok": False, "snapshotState": state, "providers": {}}
            if state != "ok":
                empty["note"] = (
                    "TallyBar has no readable cached snapshot; call again with refresh=true."
                )
            if outcome:
                empty["refresh"] = outcome
            return empty

        if not include_charts:
            snapshot = backend._omit_chart_arrays(snapshot)
        result = compact_snapshot(snapshot)
        providers = result.get("providers")
        if provider is not None and isinstance(providers, dict):
            result["providers"] = {provider: providers[provider]} if provider in providers else {}
        if outcome:
            result["refresh"] = outcome
        return result

    def _tool_cost(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        provider = _validate_optional_provider(arguments.get("provider"), backend.PROVIDER_ORDER)
        date_from = _validate_optional_iso_date(arguments.get("date_from"), "date_from")
        date_to = _validate_optional_iso_date(arguments.get("date_to"), "date_to")
        if date_from is not None and date_to is not None and date_from > date_to:
            raise _InvalidParamsError("date_from must be on or before date_to")
        granularity = _validate_enum(
            arguments.get("granularity"), "granularity", ("day", "month"), "day"
        )
        group_by = _validate_enum(
            arguments.get("group_by"), "group_by", ("provider", "project", "session"), "provider"
        )
        project = arguments.get("project")
        if project is not None and not isinstance(project, str):
            raise _InvalidParamsError("project must be a string")
        limit = arguments.get("limit")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_COST_ROWS
        ):
            raise _InvalidParamsError(f"limit must be an integer from 1 to {MAX_COST_ROWS}")

        snapshot = backend.load_snapshot()
        export: dict[str, Any] = backend.cost_export(
            snapshot,
            provider=provider,
            date_from=date_from,
            date_to=date_to,
            granularity=granularity,
            group_by=group_by,
            project=project,
        )
        rows = export.get("rows")
        cap = limit if limit is not None else DEFAULT_COST_ROWS
        if isinstance(rows, list) and len(rows) > cap:
            export = {
                **export,
                "rows": rows[:cap],
                "rowsTotal": len(rows),
                "rowsOmitted": len(rows) - cap,
            }
        return export

    def _tool_blocks(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        provider = _validate_optional_provider(arguments.get("provider"), backend.PROVIDER_ORDER)
        snapshot = backend.load_snapshot()
        blocks: dict[str, Any] = backend.blocks_export(snapshot, provider=provider)
        return blocks

    def _tool_cost_history(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        raw_provider = arguments.get("provider")
        if raw_provider is None:
            raise _InvalidParamsError("provider is required for tallybar_cost_history")
        provider = _validate_optional_provider(raw_provider, backend.PROVIDER_ORDER)
        assert provider is not None
        mode = _validate_enum(arguments.get("mode"), "mode", ("day", "week", "month"), "week")
        target_date = _validate_optional_iso_date(arguments.get("date"), "date")
        if target_date is None:
            target_date = dt.datetime.now(dt.UTC).astimezone().date()

        from providers.cost_history import query_cost_history

        return query_cost_history(provider, mode, target_date)

    def _tool_headroom(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        provider = _validate_optional_provider(arguments.get("provider"), backend.PROVIDER_ORDER)
        refresh = _validate_bool(arguments, "refresh")
        snapshot, state = backend.load_snapshot_with_status()
        report = build_headroom(snapshot, provider, snapshot_state=state)
        if not refresh_could_help(snapshot, report, provider):
            if refresh:
                report["refresh"] = "not needed: the cached reading is as fresh as a refresh would make it"
            return report
        if not refresh:
            report["hint"] = (
                "Call again with refresh=true to re-read the stale or failing providers."
            )
            return report
        fresh, outcome = self._refresh(provider)
        if fresh is not None:
            report = build_headroom(fresh, provider)
        report["refresh"] = outcome
        return report

    def _tool_doctor(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        provider = _validate_optional_provider(arguments.get("provider"), backend.PROVIDER_ORDER)
        ns = argparse.Namespace(
            provider=provider,
            timeout=self.timeout,
            no_network=self.no_network,
            background=True,
            interactive=False,
            offline=False,
        )
        report: dict[str, Any] = backend.build_doctor_report(ns)
        return report

    def _handle_tools_call(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise _InvalidParamsError("tools/call params must be an object")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _InvalidParamsError("tools/call requires a non-empty string 'name'")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        elif not isinstance(arguments, dict):
            raise _InvalidParamsError("tools/call 'arguments' must be an object")

        dispatch = {
            "tallybar_snapshot": self._tool_snapshot,
            "tallybar_cost": self._tool_cost,
            "tallybar_blocks": self._tool_blocks,
            "tallybar_cost_history": self._tool_cost_history,
            "tallybar_headroom": self._tool_headroom,
            "tallybar_doctor": self._tool_doctor,
        }
        handler = dispatch.get(name)
        if handler is None:
            raise _InvalidParamsError(f"unknown tool: {name}")

        try:
            definitions = _tool_definitions(self._backend().PROVIDER_ORDER)
            known = next(d["inputSchema"]["properties"] for d in definitions if d["name"] == name)
            unknown = sorted(str(key) for key in arguments if key not in known)
            if unknown:
                raise _InvalidParamsError(
                    f"unknown argument(s) {', '.join(unknown)[:120]}; "
                    f"{name} accepts: {', '.join(known)}"
                )
            payload = redact_home(handler(arguments))
        except _InvalidParamsError as exc:
            # A bad argument is the model's to correct, so it goes back as a tool result it
            # can read rather than as a protocol error the client may swallow.
            return {
                "content": [{"type": "text", "text": _scrub(f"Invalid arguments: {exc}")}],
                "isError": True,
            }
        except Exception as exc:
            err_text = redact_home(_scrub(f"{exc.__class__.__name__}: {exc}"))
            return {
                "content": [{"type": "text", "text": err_text}],
                "isError": True,
            }

        return {
            "content": [{"type": "text", "text": self._dump_json(payload)}],
            "isError": False,
        }

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Process one parsed JSON-RPC 2.0 message. Returns None for notifications."""
        if not isinstance(message, dict):
            return self._error_response(None, ERR_INVALID_REQUEST, "Request must be a JSON object")

        has_id = "id" in message
        req_id = message.get("id")

        if message.get("jsonrpc") != JSONRPC_VERSION:
            if not has_id:
                return None
            return self._error_response(req_id, ERR_INVALID_REQUEST, "Invalid jsonrpc version; expected '2.0'")

        method = message.get("method")
        if not isinstance(method, str) or not method:
            if not has_id:
                return None
            return self._error_response(req_id, ERR_INVALID_REQUEST, "Missing or invalid method")

        params = message.get("params")

        # Notifications carry no id and must never receive a response.
        if not has_id:
            if method == "notifications/initialized":
                self.initialized = True
            return None

        try:
            if method == "initialize":
                result = self._handle_initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = self._handle_tools_list(params)
            elif method == "tools/call":
                result = self._handle_tools_call(params)
            else:
                return self._error_response(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")
        except _InvalidParamsError as exc:
            return self._error_response(req_id, ERR_INVALID_PARAMS, str(exc))
        except Exception as exc:
            return self._error_response(
                req_id,
                ERR_INTERNAL_ERROR,
                redact_home(f"{exc.__class__.__name__}: {exc}"),
            )

        return self._result_response(req_id, result)

    def handle_line(self, line: str) -> str | None:
        """Process one raw JSON-RPC line. Returns a serialized response line or None."""
        stripped = line.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            return self._dump_json(
                self._error_response(None, ERR_PARSE_ERROR, f"Parse error: {exc.msg}")
            )
        except RecursionError:
            return self._dump_json(
                self._error_response(None, ERR_PARSE_ERROR, "Parse error: JSON nested too deeply")
            )
        # Protocol revision 2025-03-26 obliges a server to accept a JSON-RPC batch.
        if isinstance(parsed, list):
            if not parsed:
                return self._dump_json(
                    self._error_response(None, ERR_INVALID_REQUEST, "Empty batch")
                )
            replies = [r for r in (self.handle_message(item) for item in parsed) if r is not None]
            return self._dump_json(replies) if replies else None
        response = self.handle_message(parsed)
        if response is None:
            return None
        return self._dump_json(response)


def _claim_stdio() -> tuple[TextIO, TextIO]:
    """Move the JSON-RPC streams onto private descriptors and return them.

    A refresh runs provider CLIs and helper tools as child processes, which inherit
    descriptors 0 and 1: one that reads stdin would swallow the client's next request, and
    one that writes stdout (or a stray ``print``) would corrupt the response stream. After
    this, descriptor 0 is /dev/null and descriptor 1 is stderr."""
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    in_fd = os.dup(0)
    out_fd = os.dup(1)
    null_fd = os.open(os.devnull, os.O_RDWR)
    try:
        os.dup2(null_fd, 0)
        try:
            os.dup2(2, 1)
        except OSError:
            os.dup2(null_fd, 1)
    finally:
        os.close(null_fd)
    return (
        os.fdopen(in_fd, "r", encoding="utf-8", errors="replace", newline="\n"),
        os.fdopen(out_fd, "w", encoding="utf-8", newline="\n"),
    )


def run_stdio_server(
    *,
    timeout: float = 12.0,
    no_network: bool = False,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run the newline-delimited JSON-RPC 2.0 MCP server loop over stdio."""
    if stdin is None and stdout is None:
        in_stream, out_stream = _claim_stdio()
    else:
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr

    server = TallyBarMCPServer(timeout=timeout, no_network=no_network)

    prev_sigpipe = None
    if hasattr(signal, "SIGPIPE"):
        try:
            prev_sigpipe = signal.getsignal(signal.SIGPIPE)
            signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        except (ValueError, OSError):
            prev_sigpipe = None

    try:
        for raw_line in in_stream:
            try:
                reply = server.handle_line(raw_line)
            except Exception as exc:
                err_msg = _scrub(f"tallybar-mcp: unhandled error: {exc.__class__.__name__}: {exc}")
                print(err_msg, file=err_stream, flush=True)
                continue
            if reply is not None:
                out_stream.write(reply + "\n")
                out_stream.flush()
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    finally:
        if prev_sigpipe is not None and hasattr(signal, "SIGPIPE"):
            try:
                signal.signal(signal.SIGPIPE, prev_sigpipe)
            except (ValueError, OSError):
                pass
    return 0
