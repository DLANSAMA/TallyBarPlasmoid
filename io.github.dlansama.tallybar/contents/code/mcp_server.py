"""Stdlib-only stdio JSON-RPC 2.0 MCP server for TallyBar.

Exposes four read-only tools backed by existing TallyBar helpers:
- ``tallybar_snapshot``: cached (or optional non-interactive live) telemetry snapshot
- ``tallybar_cost``: structured per-provider / project / session cost summary
- ``tallybar_blocks``: active 5-hour billing-block summary
- ``tallybar_cost_history``: local historical cost/token buckets (day, week, month)

Transport contract:
- Reads newline-delimited JSON-RPC 2.0 requests from stdin.
- Writes ONLY newline-delimited JSON-RPC 2.0 responses to stdout (strict JSON, no NaN/Inf).
- Sends all warnings or diagnostics to stderr and scrubs every error string through
  ``http_helpers.scrub_credentials``.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import signal
import sys
from pathlib import Path
from typing import Any, TextIO

from http_helpers import scrub_credentials

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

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
    return [
        {
            "name": "tallybar_snapshot",
            "description": (
                "Return TallyBar provider quotas, limits, statuses, and cost summaries "
                "from the local cached snapshot, or optionally run a non-interactive live refresh."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": {
                        "type": "string",
                        "enum": providers_list,
                        "description": "Optional provider key to filter the returned providers map.",
                    },
                    "refresh": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "When true, trigger a non-interactive background refresh instead of "
                            "reading only the local cached snapshot."
                        ),
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {
                **_READ_ONLY_ANNOTATIONS,
                "openWorldHint": True,
            },
        },
        {
            "name": "tallybar_cost",
            "description": (
                "Return structured pay-per-use spend and token summaries across providers, "
                "projects, or sessions from local TallyBar telemetry."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider": {
                        "type": "string",
                        "enum": providers_list,
                        "description": "Optional provider key to filter cost output.",
                    },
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
                    "provider": {
                        "type": "string",
                        "enum": providers_list,
                        "description": "Optional provider key to filter active billing blocks.",
                    },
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
                    "provider": {
                        "type": "string",
                        "enum": providers_list,
                        "description": "Provider key to query historical cost buckets for.",
                    },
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


class TallyBarMCPServer:
    """In-process JSON-RPC 2.0 dispatcher for TallyBar's read-only MCP tools."""

    def __init__(self, *, timeout: float = 12.0, no_network: bool = False) -> None:
        self.timeout = float(timeout)
        self.no_network = bool(no_network)
        self.initialized = False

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

    def _tool_snapshot(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        provider = _validate_optional_provider(arguments.get("provider"), backend.PROVIDER_ORDER)
        refresh = arguments.get("refresh", False)
        if not isinstance(refresh, bool):
            raise _InvalidParamsError("refresh must be a boolean")

        if refresh:
            # Always force background=True so MCP calls never trigger desktop wallet prompts,
            # and format="mcp" so they never consume one-shot desktop alerts from notify_state.json.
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
        else:
            snapshot = backend.load_snapshot()

        if provider is not None and isinstance(snapshot, dict):
            providers = snapshot.get("providers")
            if isinstance(providers, dict):
                filtered = {provider: providers[provider]} if provider in providers else {}
                return {**snapshot, "providers": filtered}
        return snapshot if isinstance(snapshot, dict) else {}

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

        snapshot = backend.load_snapshot()
        return backend.cost_export(
            snapshot,
            provider=provider,
            date_from=date_from,
            date_to=date_to,
            granularity=granularity,
            group_by=group_by,
            project=project,
        )

    def _tool_blocks(self, arguments: dict[str, Any]) -> dict[str, Any]:
        backend = self._backend()
        provider = _validate_optional_provider(arguments.get("provider"), backend.PROVIDER_ORDER)
        snapshot = backend.load_snapshot()
        return backend.blocks_export(snapshot, provider=provider)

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
        }
        handler = dispatch.get(name)
        if handler is None:
            raise _InvalidParamsError(f"unknown tool: {name}")

        try:
            payload = handler(arguments)
        except _InvalidParamsError:
            raise
        except Exception as exc:
            err_text = _scrub(f"{exc.__class__.__name__}: {exc}")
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
                f"{exc.__class__.__name__}: {exc}",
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
        response = self.handle_message(parsed)
        if response is None:
            return None
        return self._dump_json(response)


def run_stdio_server(
    *,
    timeout: float = 12.0,
    no_network: bool = False,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run the newline-delimited JSON-RPC 2.0 MCP server loop over stdio."""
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
