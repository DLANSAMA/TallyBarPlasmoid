"""Cursor usage, read from Cursor's local SQLite state DB and dashboard service."""
from __future__ import annotations

import os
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


def discover_cursor_token(db_path: Path | None = None) -> str | None:
    """Copy Cursor's live state.vscdb into a 0700 temp directory, open it read-only with
    ``PRAGMA busy_timeout = 3000``, and return ``cursorAuth/accessToken`` (or None)."""
    db = CURSOR_STATE_DB if db_path is None else db_path
    if not db.is_file():
        return None
    with tempfile.TemporaryDirectory(prefix="tallybar-cursor-") as tmp:
        os.chmod(tmp, 0o700)
        copy = Path(tmp) / "state.vscdb"
        try:
            copy.write_bytes(db.read_bytes())
        except OSError:
            return None
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{db}{suffix}")
            if sidecar.is_file():
                try:
                    (Path(tmp) / f"state.vscdb{suffix}").write_bytes(sidecar.read_bytes())
                except OSError:
                    pass
        try:
            con = sqlite3.connect(f"file:{urllib.parse.quote(str(copy))}?mode=ro", uri=True)
            try:
                con.execute("PRAGMA busy_timeout = 3000")
                row = con.execute(
                    "SELECT value FROM ItemTable WHERE key = ?",
                    ("cursorAuth/accessToken",),
                ).fetchone()
            finally:
                con.close()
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
