"""Minimal Gemini /usage HTML probe parser (fixture)."""
from __future__ import annotations

import json
import re
from typing import Any

_TOKEN_RE_TEMPLATE = r'"{name}"\s*:\s*"([^"]+)"'
_PAYLOAD_RE = re.compile(r'<script[^>]*id="usage-data"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)
_SIGNIN_URL_RE = re.compile(r"accounts\.google\.com/ServiceLogin", re.IGNORECASE)


def extract_embedded_config_value(html: str, name: str) -> str | None:
    pattern = re.compile(_TOKEN_RE_TEMPLATE.format(name=re.escape(name)))
    match = pattern.search(html or "")
    return match.group(1) if match else None


def parse_gemini_usage_html(html: str) -> dict[str, Any]:
    """Parse a Gemini /usage HTML snapshot into a provider status dict."""
    at = extract_embedded_config_value(html, "SNlM0e")
    bl = extract_embedded_config_value(html, "cfb2h")
    sid = extract_embedded_config_value(html, "FdrFJe")
    if not at or not bl or not sid:
        return {"status": "api-empty", "limits": []}

    match = _PAYLOAD_RE.search(html)
    if not match:
        return {"status": "api-empty", "limits": []}

    payload = json.loads(match.group(1).strip())
    limits = payload.get("limits", []) if isinstance(payload, dict) else []
    return {"status": "ok", "limits": limits}
