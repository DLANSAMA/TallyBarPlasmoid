"""Cursor usage, read from Cursor's local SQLite state DB and dashboard service."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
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

_CURSOR_COPY_FALLBACK_CODES = frozenset({
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_READONLY,
})


def _query_cursor_token_row(db: Path) -> Any:
    """Open ``db`` directly in read-only mode, fetch the token row, and close before decoding."""
    con = sqlite3.connect(f"file:{urllib.parse.quote(str(db))}?mode=ro", uri=True)
    try:
        con.execute("PRAGMA busy_timeout = 3000")
        return con.execute(
            "SELECT value FROM ItemTable WHERE key = ?",
            ("cursorAuth/accessToken",),
        ).fetchone()
    finally:
        con.close()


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


def discover_cursor_token(db_path: Path | None = None) -> str | None:
    """Read ``cursorAuth/accessToken`` from Cursor's live state.vscdb in read-only mode
    (``PRAGMA busy_timeout = 3000``), falling back to a streaming copy into a 0700 temp
    directory only on SQLite lock/read-only directory errors."""
    db = CURSOR_STATE_DB if db_path is None else db_path
    if not db.is_file():
        return None
    try:
        row = _query_cursor_token_row(db)
    except sqlite3.OperationalError as exc:
        if not _should_fallback_to_copy(exc):
            return None
        row = _copy_and_query_cursor_token_row(db)
    except sqlite3.Error:
        return None
    if not row or not row[0]:
        return None
    raw = row[0]
    token = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    token = token.strip()
    return token or None


def _base_result(**overrides: Any) -> dict[str, Any]:
    result = {**default_provider(CURSOR_LABEL, CURSOR_SOURCE), "accentColor": CURSOR_ACCENT}
    result.update(overrides)
    return result


def run_cursor_api(timeout: float) -> dict[str, Any]:
    """Query Cursor's GetCurrentPeriodUsage endpoint with the local access token."""
    token = discover_cursor_token()
    if not token:
        return _base_result(
            status="not-running",
            message="No local Cursor credentials found",
        )

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    status, payload = http_json(
        CURSOR_PERIOD_URL,
        CookieJar(),
        timeout=timeout,
        method="POST",
        body=b"{}",
        headers=headers,
    )

    if status in (401, 403):
        return _base_result(
            status="unauthorized",
            message="Cursor sign-in was rejected — open Cursor and sign in again.",
        )
    if status == 429:
        return _base_result(
            status="api-error",
            message="Cursor API rate limited (HTTP 429).",
        )
    if status < 200 or status >= 300:
        return _base_result(
            status="api-error",
            message=f"Cursor API returned HTTP {status}.",
        )
    if not isinstance(payload, dict):
        return _base_result(
            status="api-error",
            message="Cursor returned an unexpected response.",
        )

    parsed = parse_cursor_period_usage(payload)
    limits = parsed["limits"]
    tier = parsed["tier"]
    if not limits:
        return _base_result(
            status="api-empty",
            message="Cursor returned no usage data.",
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
