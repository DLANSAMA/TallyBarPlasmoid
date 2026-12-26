"""Sample provider module for async fetch-and-cache."""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any


def _fetch_sync(url: str) -> dict[str, Any]:
    """Blocking HTTP JSON fetch (runs in a worker thread)."""
    with urllib.request.urlopen(url, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data if isinstance(data, dict) else {"value": data}


async def fetch_and_cache(url: str, cache_path: str | Path) -> dict[str, Any]:
    """Run _fetch_sync(url) off the event loop, write JSON to cache_path, return the dict."""
    # TODO: implement
    return {}
