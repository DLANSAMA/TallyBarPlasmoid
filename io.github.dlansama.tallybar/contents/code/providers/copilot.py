"""GitHub Copilot usage, read from local editor credentials."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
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

GH_CLI_BINARY: str | None = "gh"
GH_CLI_TIMEOUT = 2.0
MAX_COPILOT_TOKEN_ATTEMPTS = 4

_COPILOT_HEADERS = {
    "Accept": "application/json",
    "Editor-Version": "vscode/1.95.0",
    "Editor-Plugin-Version": "copilot-chat/0.26.7",
    "User-Agent": "GitHubCopilotChat/0.26.7",
    "X-Github-Api-Version": "2025-04-01",
}

_GH_OAUTH_TOKEN_RE = re.compile(r"^\s+oauth_token\s*:\s*(.+)$")


def _xdg_config_home() -> Path | None:
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def _copilot_credential_paths(paths: tuple[Path, ...] | None = None) -> tuple[Path, ...]:
    if paths is not None:
        return paths
    xdg = _xdg_config_home()
    if xdg is None:
        return COPILOT_CREDENTIAL_PATHS
    ordered: list[Path] = []
    seen: set[Path] = set()
    for candidate in (
        xdg / "github-copilot" / "apps.json",
        xdg / "github-copilot" / "hosts.json",
        *COPILOT_CREDENTIAL_PATHS,
    ):
        if candidate not in seen:
            seen.add(candidate)
            ordered.append(candidate)
    return tuple(ordered)


def _is_github_com_key(key: str) -> bool:
    host = key.strip().lower()
    for prefix in ("https://", "http://"):
        if host.startswith(prefix):
            host = host[len(prefix):]
    host = host.split("/", 1)[0].split(":", 1)[0]
    return host == "github.com"


def _extract_json_tokens(data: Any) -> tuple[list[str], list[str]]:
    """Return ``(primary_tokens, other_host_tokens)`` in deterministic FIFO order.

    ``primary_tokens`` holds ``github.com`` entries and hostless flat dicts;
    ``other_host_tokens`` holds entries under non-``github.com`` host keys.
    """
    primary: list[str] = []
    other: list[str] = []

    def _walk(node: Any, in_other_host: bool) -> None:
        if isinstance(node, dict):
            tok = node.get("oauth_token") or node.get("token")
            if isinstance(tok, str) and tok.strip():
                target = other if in_other_host else primary
                target.append(tok.strip())
            gh_items: list[tuple[str, Any]] = []
            rest_items: list[tuple[str, Any]] = []
            for k, v in node.items():
                if isinstance(k, str) and _is_github_com_key(k):
                    gh_items.append((k, v))
                else:
                    rest_items.append((k, v))
            for _, v in gh_items:
                _walk(v, False)
            for k, v in rest_items:
                # Dict children keyed by another hostname (e.g. "ghe.corp.com:Iv1...") are
                # deprioritized behind github.com entries.
                child_other = in_other_host or (
                    isinstance(k, str) and isinstance(v, dict) and "." in k and not _is_github_com_key(k)
                )
                _walk(v, child_other)
        elif isinstance(node, list):
            for item in node:
                _walk(item, in_other_host)

    _walk(data, False)
    return primary, other


def _parse_gh_hosts_yml(text: str) -> list[str]:
    """Extract OAuth tokens from ``gh/hosts.yml`` without third-party YAML deps."""
    primary: list[str] = []
    other: list[str] = []
    current_host = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line[0].isspace() and ":" in line:
            raw_host = line.split(":", 1)[0].strip().strip("'\"")
            current_host = raw_host
            continue
        match = _GH_OAUTH_TOKEN_RE.match(line)
        if not match:
            continue
        val = match.group(1).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1].strip()
        else:
            val = val.split("#", 1)[0].strip()
        if not val or val.lower() in ("null", "~"):
            continue
        if _is_github_com_key(current_host):
            primary.append(val)
        else:
            other.append(val)
    return _dedupe_tokens(primary + other)


def _dedupe_tokens(tokens: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def _gh_hosts_paths() -> tuple[Path, ...]:
    xdg = _xdg_config_home()
    default_path = Path.home() / ".config" / "gh" / "hosts.yml"
    if xdg is None:
        return (default_path,)
    xdg_path = xdg / "gh" / "hosts.yml"
    return (xdg_path,) if xdg_path == default_path else (xdg_path, default_path)


def discover_gh_tokens(timeout: float = GH_CLI_TIMEOUT) -> list[str]:
    """Read GitHub tokens from non-interactive ``gh auth token`` and ``gh/hosts.yml``."""
    tokens: list[str] = []
    if GH_CLI_BINARY:
        env = {**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
        try:
            proc = subprocess.run(
                [GH_CLI_BINARY, "auth", "token"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=max(0.1, float(timeout)),
                env=env,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                first_line = next((ln.strip() for ln in proc.stdout.splitlines() if ln.strip()), "")
                if first_line and not any(ch.isspace() for ch in first_line):
                    tokens.append(first_line)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    for hosts_path in _gh_hosts_paths():
        if not hosts_path.is_file():
            continue
        try:
            text = hosts_path.read_text(encoding="utf-8")
        except OSError:
            continue
        tokens.extend(_parse_gh_hosts_yml(text))

    return _dedupe_tokens(tokens)


def discover_copilot_tokens(
    paths: tuple[Path, ...] | None = None,
    *,
    include_gh: bool | None = None,
    gh_timeout: float = GH_CLI_TIMEOUT,
) -> list[str]:
    """Return ordered, deduplicated OAuth candidate tokens from local Copilot configs
    (prioritizing ``github.com`` entries before other hosts) and optional ``gh`` CLI fallback."""
    primary: list[str] = []
    other: list[str] = []
    for path in _copilot_credential_paths(paths):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        file_primary, file_other = _extract_json_tokens(data)
        primary.extend(file_primary)
        other.extend(file_other)

    tokens = _dedupe_tokens(primary + other)
    use_gh = (paths is None) if include_gh is None else include_gh
    if use_gh:
        tokens = _dedupe_tokens(tokens + discover_gh_tokens(timeout=gh_timeout))
    return tokens


def discover_copilot_token(paths: tuple[Path, ...] | None = None) -> str | None:
    """Return the first non-empty OAuth token found in local Copilot config files, or None."""
    tokens = discover_copilot_tokens(paths)
    return tokens[0] if tokens else None


def _base_result(**overrides: Any) -> dict[str, Any]:
    result = {**default_provider(COPILOT_LABEL, COPILOT_SOURCE), "accentColor": COPILOT_ACCENT}
    result.update(overrides)
    if result.get("status") == "ok" and "messageKey" not in overrides:
        result.pop("messageKey", None)
    return result


def _result_from_copilot_response(status: int, payload: Any) -> dict[str, Any]:
    if status == 429:
        return _base_result(
            status="api-error",
            message="GitHub Copilot API rate limited (HTTP 429).",
            messageKey="rate-limited",
        )
    if status < 200 or status >= 300:
        return _base_result(
            status="api-error",
            message=f"GitHub Copilot API returned HTTP {status}.",
            messageKey="service-unavailable",
        )
    if not isinstance(payload, dict):
        return _base_result(
            status="api-error",
            message="GitHub Copilot returned an unexpected response.",
            messageKey="parse-error",
        )

    parsed = parse_copilot_usage(payload)
    limits = parsed["limits"]
    tier = parsed["tier"]
    if not limits and not parsed["unlimitedOnly"]:
        return _base_result(
            status="api-empty",
            message="GitHub Copilot returned no quota data.",
            messageKey="no-usage-limits",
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


def run_copilot_api(timeout: float) -> dict[str, Any]:
    """Query GitHub Copilot's internal user endpoint, trying unique candidate tokens on 401/403."""
    deadline = time.monotonic() + max(0.1, float(timeout))
    tried: set[str] = set()
    attempts = 0
    auth_rejected = False

    def _try_tokens(candidates: list[str]) -> dict[str, Any] | None:
        nonlocal attempts, auth_rejected
        for token in candidates:
            if token in tried:
                continue
            if attempts >= MAX_COPILOT_TOKEN_ATTEMPTS:
                break
            remaining = deadline - time.monotonic()
            if attempts > 0 and remaining <= 0.05:
                break
            tried.add(token)
            attempts += 1
            headers = {**_COPILOT_HEADERS, "Authorization": f"token {token}"}
            status, payload = http_json(
                COPILOT_USER_URL,
                CookieJar(),
                timeout=max(0.1, remaining),
                method="GET",
                headers=headers,
            )
            if status in (401, 403):
                auth_rejected = True
                continue
            return _result_from_copilot_response(status, payload)
        return None

    json_tokens = discover_copilot_tokens(include_gh=False)
    result = _try_tokens(json_tokens)
    if result is not None:
        return result

    if attempts < MAX_COPILOT_TOKEN_ATTEMPTS:
        remaining = deadline - time.monotonic()
        if attempts == 0 or remaining > 0.1:
            gh_tokens = discover_gh_tokens(timeout=min(GH_CLI_TIMEOUT, max(0.1, remaining)))
            result = _try_tokens(gh_tokens)
            if result is not None:
                return result

    if auth_rejected:
        return _base_result(
            status="unauthorized",
            message="GitHub Copilot sign-in was rejected — sign in again in your editor or run gh auth login.",
            messageKey="copilot-unauthorized",
        )
    return _base_result(
        status="not-running",
        message="No local GitHub Copilot credentials found",
        messageKey="no-local-credentials",
    )
