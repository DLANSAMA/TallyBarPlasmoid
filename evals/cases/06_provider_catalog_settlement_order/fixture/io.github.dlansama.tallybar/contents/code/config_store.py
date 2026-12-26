PROVIDER_ORDER = ["codex", "gemini", "claude", "antigravity", "grok"]
LEGACY_CATALOG = ["codex", "gemini", "claude", "antigravity", "grok"]


def public_config(raw: dict) -> dict:
    """Return normalized public config view.

    A saved ``providers`` list is the enabled set relative to ``providerCatalog``:
    every key in PROVIDER_ORDER is enabled if it is in raw["providers"] OR was not
    present in raw.get("providerCatalog", LEGACY_CATALOG).
    """
    saved_providers = raw.get("providers")
    if saved_providers is None:
        enabled = list(PROVIDER_ORDER)
    else:
        catalog = set(raw.get("providerCatalog", LEGACY_CATALOG))
        saved_set = set(saved_providers)
        enabled = [
            key
            for key in PROVIDER_ORDER
            if key in saved_set or key not in catalog
        ]
    out = dict(raw)
    out["providers"] = enabled
    return out


def update_config_values(raw: dict, updates: dict) -> dict:
    """Merge ``updates`` into ``raw`` and return the updated config dict to persist."""
    merged = dict(raw)
    merged.update(updates)
    return merged
