"""Grok provider helpers."""
from __future__ import annotations


def merge_grok_snapshot(
    snapshot: dict,
    grok_reading: dict,
    grok_bot_reading: dict | None,
) -> dict:
    """Merge Grok CLI and optional Grok Bot readings into top-level snapshot dict ({provider_name: reading})."""
    raise NotImplementedError


def compute_cursor_checksum_shift(t: int) -> int:
    """Return the high-byte shifted value matching Cursor's x-cursor-checksum (JS t >> 40 behavior)."""
    raise NotImplementedError


def load_grok_token(auth_data: dict) -> str | None:
    """Extract an active bearer token from a single auth profile dict (e.g. {'key': ...})."""
    raise NotImplementedError
