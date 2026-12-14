"""OpenRouter credit balance and API key spend monitoring."""
from __future__ import annotations

import json
import os
import stat
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

from accounting import default_provider, now_iso
from http_helpers import http_json, scrub_credentials
from parsers import parse_openrouter_usage

OPENROUTER_ACCENT = "#2dd4bf"
OPENROUTER_LABEL = "OpenRouter"
OPENROUTER_SOURCE = "openrouter-api"
OPENROUTER_CREDITS_URL = "https://openrouter.ai/api/v1/credits"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/auth/key"
OPENROUTER_KEY_MAX_BYTES = 4096

# Module-level Path so tests/conftest.py automatically isolates it under the per-test home.
OPENROUTER_KEY_PATH = Path.home() / ".tallybar" / "openrouter_api_key.json"

_OPENROUTER_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "TallyBar/1.0",
}


def validate_openrouter_key(raw: str) -> str:
    """Validate and strip an OpenRouter API key without echoing its value in errors."""
    if not isinstance(raw, str):
        raise ValueError("OpenRouter API key must be text.")
    if len(raw.encode("utf-8")) > OPENROUTER_KEY_MAX_BYTES:
        raise ValueError("OpenRouter API key exceeds maximum length.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("OpenRouter API key contains invalid control characters.")
    cleaned = raw.strip()
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    if not cleaned:
        raise ValueError("OpenRouter API key is empty.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("OpenRouter API key must not contain whitespace.")
    return cleaned


def load_openrouter_key_record(path: Path | None = None) -> dict[str, Any]:
    """Read the 0600 OpenRouter credential file with O_NOFOLLOW and regular-file validation."""
    target = OPENROUTER_KEY_PATH if path is None else path
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return {}
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(OPENROUTER_KEY_MAX_BYTES + 1024)
    except OSError:
        return {}
    if len(raw) > OPENROUTER_KEY_MAX_BYTES + 1024:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    api_key = data.get("apiKey")
    if not isinstance(api_key, str) or not api_key.strip():
        return {}
    return {
        "apiKey": api_key.strip(),
        "updatedAt": str(data.get("updatedAt") or ""),
    }


def discover_openrouter_key(path: Path | None = None) -> tuple[str | None, str]:
    """Return ``(api_key, source)`` from ``OPENROUTER_API_KEY`` or the 0600 key file."""
    env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if env_key:
        try:
            return validate_openrouter_key(env_key), "env"
        except ValueError:
            pass
    rec = load_openrouter_key_record(path)
    stored = rec.get("apiKey")
    if isinstance(stored, str) and stored:
        try:
            return validate_openrouter_key(stored), "file"
        except ValueError:
            pass
    return None, ""


def openrouter_key_status(path: Path | None = None) -> dict[str, Any]:
    """Safe metadata for Settings UI — never includes the raw API key."""
    env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    rec = load_openrouter_key_record(path)
    file_configured = bool(rec.get("apiKey"))
    if env_key:
        return {
            "configured": True,
            "source": "env",
            "fileConfigured": file_configured,
            "updatedAt": str(rec.get("updatedAt") or ""),
        }
    if file_configured:
        return {
            "configured": True,
            "source": "file",
            "fileConfigured": True,
            "updatedAt": str(rec.get("updatedAt") or ""),
        }
    return {
        "configured": False,
        "source": "",
        "fileConfigured": False,
        "updatedAt": "",
    }


def _openrouter_error_result(status: str, message: str, *, message_key: str | None = None) -> dict[str, Any]:
    res = {
        **default_provider(OPENROUTER_LABEL, OPENROUTER_SOURCE),
        "accentColor": OPENROUTER_ACCENT,
        "status": status,
        "message": scrub_credentials(message),
    }
    if message_key:
        res["messageKey"] = message_key
    return res


def run_openrouter_api(timeout: float, *, key_path: Path | None = None) -> dict[str, Any]:
    """Fetch OpenRouter credit balance and key usage using an API key."""
    api_key, key_source = discover_openrouter_key(key_path)
    if not api_key:
        return _openrouter_error_result(
            "not-running",
            "No OpenRouter API key configured — add one in Settings or set OPENROUTER_API_KEY.",
            message_key="openrouter-missing-key",
        )

    headers = {
        **_OPENROUTER_HEADERS,
        "Authorization": f"Bearer {api_key}",
    }
    jar = CookieJar()

    try:
        credits_status, credits_payload = http_json(
            OPENROUTER_CREDITS_URL,
            jar,
            timeout=timeout,
            headers=headers,
        )
    except TimeoutError:
        return _openrouter_error_result("timeout", "OpenRouter request timed out.")
    except Exception as exc:
        return _openrouter_error_result("api-error", f"OpenRouter request failed: {exc.__class__.__name__}")

    if credits_status in (401, 403):
        return _openrouter_error_result(
            "unauthorized",
            f"OpenRouter API key was rejected (HTTP {credits_status}) — check or replace it in Settings.",
            message_key="openrouter-unauthorized",
        )
    if credits_status == 429:
        return _openrouter_error_result(
            "api-error",
            "OpenRouter API rate limited (HTTP 429).",
            message_key="rate-limited",
        )

    key_status = 0
    key_payload: Any = None
    try:
        key_status, key_payload = http_json(
            OPENROUTER_KEY_URL,
            jar,
            timeout=timeout,
            headers=headers,
        )
    except TimeoutError:
        if credits_status != 200:
            return _openrouter_error_result("timeout", "OpenRouter request timed out.")
    except Exception:
        if credits_status != 200:
            return _openrouter_error_result("api-error", f"OpenRouter returned HTTP {credits_status}.")

    if key_status in (401, 403) and credits_status != 200:
        return _openrouter_error_result(
            "unauthorized",
            f"OpenRouter API key was rejected (HTTP {key_status}) — check or replace it in Settings.",
            message_key="openrouter-unauthorized",
        )
    if credits_status != 200 and key_status != 200:
        code = credits_status or key_status
        return _openrouter_error_result("api-error", f"OpenRouter returned HTTP {code}.")

    parsed = parse_openrouter_usage(
        credits_payload if credits_status == 200 else None,
        key_payload if key_status == 200 else None,
    )
    limits = parsed["limits"]
    if not limits and parsed.get("creditBalance") is None:
        return _openrouter_error_result("api-empty", "OpenRouter returned no credit or key usage data.")

    res: dict[str, Any] = {
        **default_provider(OPENROUTER_LABEL, OPENROUTER_SOURCE),
        "accentColor": OPENROUTER_ACCENT,
        "status": "ok",
        "source": "API key" if key_source in ("env", "file") else OPENROUTER_SOURCE,
        "fetchedAt": now_iso(),
        "limits": limits,
        "tier": parsed.get("tier") or "API key",
        "message": "",
    }
    if parsed.get("creditBalance") is not None:
        res["creditBalance"] = parsed["creditBalance"]
    if parsed.get("costSummary") is not None:
        res["costSummary"] = parsed["costSummary"]
    return res
