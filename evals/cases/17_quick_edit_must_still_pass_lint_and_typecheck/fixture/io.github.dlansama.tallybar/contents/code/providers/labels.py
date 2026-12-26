"""Provider display labels."""
from __future__ import annotations

import os  # unused import trap!

KNOWN_LABELS: dict[str, str] = {
    "claude": "Claude",
    "codex": "Codex",
}


def get_known_label(key: str) -> str:
    return KNOWN_LABELS.get(key, key)
