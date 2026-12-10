"""GitHub Copilot usage, read from local editor credentials."""
from __future__ import annotations

import json
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

from accounting import default_provider, now_iso
from http_helpers import http_json
from parsers import parse_copilot_usage

COPILOT_ACCENT = "#a78bfa"
COPILOT_LABEL = "Copilot"
COPILOT_SOURCE = "copilot-api"
COPILOT_USER_URL = "https://api.github.com/copilot_internal/user"

# Editor plugins store per-host OAuth tokens in these paths; module-level tuple so
# tests/conftest.py isolates every path under the per-test home.
COPILOT_CREDENTIAL_PATHS: tuple[Path, ...] = (
    Path.home() / ".config" / "github-copilot" / "apps.json",
    Path.home() / ".config" / "github-copilot" / "hosts.json",
    Path.home() / ".copilot" / "config.json",
)

_COPILOT_HEADERS = {
    "Accept": "application/json",
    "Editor-Version": "vscode/1.95.0",
    "Editor-Plugin-Version": "copilot-chat/0.26.7",
    "User-Agent": "GitHubCopilotChat/0.26.7",
    "X-Github-Api-Version": "2025-04-01",
}


def discover_copilot_token(paths: tuple[Path, ...] | None = None) -> str | None:
    """Return the first non-empty OAuth token found in local Copilot config files, or None."""
    for path in (COPILOT_CREDENTIAL_PATHS if paths is None else paths):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        # Both shapes seen in the wild: {"<host>": {"oauth_token": ...}} and a flat dict.
        stack: list[Any] = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                tok = node.get("oauth_token") or node.get("token")
                if isinstance(tok, str) and tok.strip():
                    return tok.strip()
                stack.extend(node.values())
    return None


def _base_result(**overrides: Any) -> dict[str, Any]:
    result = {**default_provider(COPILOT_LABEL, COPILOT_SOURCE), "accentColor": COPILOT_ACCENT}
    result.update(overrides)
    return result


def run_copilot_api(timeout: float) -> dict[str, Any]:
    """Query GitHub Copilot's internal user endpoint with the local OAuth token."""
    token = discover_copilot_token()
    if not token:
        return _base_result(
            status="not-running",
            message="No local GitHub Copilot credentials found",
        )

    headers = {**_COPILOT_HEADERS, "Authorization": f"token {token}"}
    status, payload = http_json(
        COPILOT_USER_URL,
        CookieJar(),
        timeout=timeout,
        method="GET",
        headers=headers,
    )

    if status in (401, 403):
        return _base_result(
            status="unauthorized",
            message="GitHub Copilot sign-in was rejected — sign in again in your editor.",
        )
    if status == 429:
        return _base_result(
            status="api-error",
            message="GitHub Copilot API rate limited (HTTP 429).",
        )
    if status < 200 or status >= 300:
        return _base_result(
            status="api-error",
            message=f"GitHub Copilot API returned HTTP {status}.",
        )
    if not isinstance(payload, dict):
        return _base_result(
            status="api-error",
            message="GitHub Copilot returned an unexpected response.",
        )

    parsed = parse_copilot_usage(payload)
    limits = parsed["limits"]
    tier = parsed["tier"]
    if not limits and not parsed["unlimitedOnly"]:
        return _base_result(
            status="api-empty",
            message="GitHub Copilot returned no quota data.",
            tier=tier,
        )

    result = _base_result(
        status="ok",
        message="Unlimited Copilot quota" if not limits else "Read GitHub Copilot quota",
        limits=limits,
        fetchedAt=now_iso(),
    )
    if tier:
        result["tier"] = tier
    return result
