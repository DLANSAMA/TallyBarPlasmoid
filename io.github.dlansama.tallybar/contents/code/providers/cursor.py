"""Cursor usage, read from Cursor's local SQLite state DB and dashboard service."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import time
import urllib.parse
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

from accounting import default_provider, now_iso
from http_helpers import http_json
from parsers import parse_cursor_period_usage

CURSOR_ACCENT = "#38bdf8"
CURSOR_LABEL = "Cursor"
CURSOR_SOURCE = "cursor-api"
CURSOR_PERIOD_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"

# Module-level Path so tests/conftest.py isolates it under the per-test home.
CURSOR_STATE_DB = Path.home() / ".config" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
_CURSOR_STATE_SUFFIX = Path("Cursor") / "User" / "globalStorage" / "state.vscdb"

_CURSOR_COPY_FALLBACK_CODES = frozenset({
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_READONLY,
})


def _cursor_state_db_candidates(db_path: Path | None = None) -> list[Path]:
    if db_path is not None:
        return [db_path]
    candidates: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        if p not in seen:
            seen.add(p)
            candidates.append(p)

    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        _add(Path(xdg).expanduser() / _CURSOR_STATE_SUFFIX)
    _add(CURSOR_STATE_DB)
    _add(Path.home() / ".config" / _CURSOR_STATE_SUFFIX)

    flatpak_root = Path.home() / ".var" / "app"
    try:
        if flatpak_root.is_dir():
            for match in sorted(flatpak_root.glob("*/config/Cursor/User/globalStorage/state.vscdb")):
                _add(match)
    except OSError:
        pass
    return candidates


def _query_cursor_token_row_uri(db: Path, *, immutable: bool = False) -> Any:
    uri = f"file:{urllib.parse.quote(str(db.absolute()))}?mode=ro"
    if immutable:
        uri += "&immutable=1"
    con = sqlite3.connect(uri, uri=True)
    try:
        con.execute("PRAGMA busy_timeout = 3000")
        con.execute("PRAGMA query_only = ON")
        return con.execute(
            "SELECT value FROM ItemTable WHERE key = ?",
            ("cursorAuth/accessToken",),
        ).fetchone()
    finally:
        con.close()


def _query_cursor_token_row(db: Path) -> Any:
    """Open ``db`` directly in read-only mode, fetch the token row, and close before decoding."""
    return _query_cursor_token_row_uri(db, immutable=False)


def _should_fallback_to_copy(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return isinstance(code, int) and (code & 0xFF) in _CURSOR_COPY_FALLBACK_CODES


def _copy_and_query_cursor_token_row(db: Path) -> Any:
    with tempfile.TemporaryDirectory(prefix="tallybar-cursor-") as tmp:
        os.chmod(tmp, 0o700)
        copy = Path(tmp) / "state.vscdb"
        try:
            shutil.copyfile(db, copy)
        except OSError:
            return None
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{db}{suffix}")
            if sidecar.is_file():
                try:
                    shutil.copyfile(sidecar, Path(tmp) / f"state.vscdb{suffix}")
                except OSError:
                    pass
        try:
            return _query_cursor_token_row(copy)
        except sqlite3.Error:
            return None


def _decode_cursor_token_row(row: Any) -> str | None:
    if not row or not row[0]:
        return None
    raw = row[0]
    token = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    token = token.strip()
    return token or None


def discover_cursor_token(db_path: Path | None = None) -> str | None:
    """Read ``cursorAuth/accessToken`` from Cursor's live ``state.vscdb`` in read-only mode
    (``PRAGMA busy_timeout = 3000``), falling back to a streaming copy into a 0700 temp
    directory on SQLite lock/read-only directory errors (or ``immutable=1`` if no error code
    is attached)."""
    for db in _cursor_state_db_candidates(db_path):
        if not db.is_file():
            continue
        try:
            row = _query_cursor_token_row(db)
        except sqlite3.OperationalError as exc:
            if _should_fallback_to_copy(exc):
                row = _copy_and_query_cursor_token_row(db)
            elif getattr(exc, "sqlite_errorcode", None) is None:
                try:
                    row = _query_cursor_token_row_uri(db, immutable=True)
                except sqlite3.Error:
                    continue
            else:
                continue
        except sqlite3.Error:
            continue
        token = _decode_cursor_token_row(row)
        if token:
            return token
    return None


def _base_result(**overrides: Any) -> dict[str, Any]:
    result = {**default_provider(CURSOR_LABEL, CURSOR_SOURCE), "accentColor": CURSOR_ACCENT}
    result.update(overrides)
    if result.get("status") == "ok" and "messageKey" not in overrides:
        result.pop("messageKey", None)
    return result


def run_cursor_api(timeout: float) -> dict[str, Any]:
    """Query Cursor's GetCurrentPeriodUsage endpoint with the local access token."""
    deadline = time.monotonic() + max(0.1, float(timeout))
    token = discover_cursor_token()
    if not token:
        return _base_result(
            status="not-running",
            message="No local Cursor credentials found",
            messageKey="no-local-credentials",
        )

    def _call(access_token: str) -> tuple[int, Any]:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        return http_json(
            CURSOR_PERIOD_URL,
            CookieJar(),
            timeout=max(0.1, deadline - time.monotonic()),
            method="POST",
            body=b"{}",
            headers=headers,
        )

    status, payload = _call(token)

    if status in (401, 403):
        refreshed = discover_cursor_token()
        if refreshed and refreshed != token and (deadline - time.monotonic()) > 0.05:
            status, payload = _call(refreshed)

    if status in (401, 403):
        return _base_result(
            status="unauthorized",
            message="Cursor sign-in was rejected — open Cursor and sign in again.",
            messageKey="cursor-unauthorized",
        )
    if status == 429:
        return _base_result(
            status="api-error",
            message="Cursor API rate limited (HTTP 429).",
            messageKey="rate-limited",
        )
    if status < 200 or status >= 300:
        return _base_result(
            status="api-error",
            message=f"Cursor API returned HTTP {status}.",
            messageKey="service-unavailable",
        )
    if not isinstance(payload, dict):
        return _base_result(
            status="api-error",
            message="Cursor returned an unexpected response.",
            messageKey="parse-error",
        )

    parsed = parse_cursor_period_usage(payload)
    limits = parsed["limits"]
    tier = parsed["tier"]
    if not limits:
        return _base_result(
            status="api-empty",
            message="Cursor returned no usage data.",
            messageKey="no-usage-limits",
            tier=tier,
        )

    result = _base_result(
        status="ok",
        message="Read Cursor usage",
        limits=limits,
        fetchedAt=now_iso(),
    )
    if tier:
        result["tier"] = tier
    return result
