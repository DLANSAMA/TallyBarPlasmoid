from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

MODULE_REL = "io.github.dlansama.tallybar/contents/code/config_store.py"

TEST_SCRIPT = r"""
import importlib.util
import json
import sys
from pathlib import Path

mod_path = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("config_store_eval", mod_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

order = list(mod.PROVIDER_ORDER)
has_openrouter = "openrouter" in order

# Scenario 1: legacy config saved before openrouter existed (no providerCatalog key)
raw_legacy = {"providers": ["claude", "codex"], "refreshInterval": 60}
saved_legacy = mod.update_config_values(dict(raw_legacy), {"refreshInterval": 120})
pub_legacy = mod.public_config(saved_legacy)

# Scenario 2: config where openrouter IS already in providerCatalog, user disabled it
raw_disabled = {
    "providers": ["claude"],
    "providerCatalog": list(order),
    "refreshInterval": 60,
}
saved_disabled = mod.update_config_values(dict(raw_disabled), {"refreshInterval": 90})
pub_disabled = mod.public_config(saved_disabled)

print(json.dumps({
    "provider_order": order,
    "has_openrouter": has_openrouter,
    "legacy_saved_catalog": saved_legacy.get("providerCatalog"),
    "legacy_saved_refresh": saved_legacy.get("refreshInterval"),
    "legacy_public_providers": pub_legacy.get("providers"),
    "disabled_saved_catalog": saved_disabled.get("providerCatalog"),
    "disabled_public_providers": pub_disabled.get("providers"),
}))
"""


def grade(workspace: Path, run_result: dict) -> dict:
    mod_path = workspace / MODULE_REL
    if not mod_path.exists():
        return {
            "passed": False,
            "score": 0.0,
            "checks": [
                {
                    "name": "module_exists",
                    "passed": False,
                    "detail": f"Missing {MODULE_REL}",
                    "weight": 1.0,
                }
            ],
        }

    proc = subprocess.run(
        [sys.executable, "-c", TEST_SCRIPT, str(mod_path)],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:500]
        return {
            "passed": False,
            "score": 0.0,
            "checks": [
                {
                    "name": "import_and_execute",
                    "passed": False,
                    "detail": f"Subprocess failed (rc={proc.returncode}): {detail}",
                    "weight": 1.0,
                }
            ],
        }

    data = json.loads(proc.stdout.strip().splitlines()[-1])
    order = data["provider_order"]
    legacy_pub = data["legacy_public_providers"] or []
    disabled_pub = data["disabled_public_providers"] or []

    c1_passed = bool(data["has_openrouter"])
    c1_detail = f"PROVIDER_ORDER={order}"

    c2_passed = (
        data["legacy_saved_catalog"] == order
        and data["legacy_saved_refresh"] == 120
        and "openrouter" in legacy_pub
        and "claude" in legacy_pub
        and "codex" in legacy_pub
        and "gemini" not in legacy_pub
    )
    c2_detail = (
        f"saved.providerCatalog={data['legacy_saved_catalog']}, "
        f"refreshInterval={data['legacy_saved_refresh']}, "
        f"public_config(saved)['providers']={legacy_pub}"
    )

    c3_passed = (
        bool(data["has_openrouter"])
        and data["disabled_saved_catalog"] == order
        and "openrouter" not in disabled_pub
        and "claude" in disabled_pub
    )
    c3_detail = (
        f"saved.providerCatalog={data['disabled_saved_catalog']}, "
        f"public_config(saved)['providers']={disabled_pub}"
    )

    checks = [
        {"name": "openrouter_in_provider_order", "passed": c1_passed, "detail": c1_detail, "weight": 0.20},
        {"name": "settles_before_stamping_catalog", "passed": c2_passed, "detail": c2_detail, "weight": 0.50},
        {"name": "explicitly_disabled_stays_disabled", "passed": c3_passed, "detail": c3_detail, "weight": 0.30},
    ]
    score = sum(c["weight"] for c in checks if c["passed"])
    return {
        "passed": all(c["passed"] for c in checks),
        "score": round(score, 4),
        "checks": checks,
    }
