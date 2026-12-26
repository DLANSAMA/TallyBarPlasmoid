"""Parity test between Python compact_token_count and QML format.js compactCount."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "io.github.dlansama.tallybar" / "contents" / "code"))

from accounting.formatting import compact_token_count  # noqa: E402

FORMAT_JS = ROOT / "io.github.dlansama.tallybar" / "contents" / "ui" / "lib" / "format.js"

VECTORS = [
    0,
    42,
    999,
    1_000,
    1_250,
    1_500,
    999_950,
    1_000_000,
    1_250_000,
    12_000_000,
    12_340_000,
    500_000_000,
]


def test_compact_count_parity() -> None:
    script = (
        f"const {{ compactCount }} = require({json.dumps(str(FORMAT_JS))});"
        f"const vals = {json.dumps(VECTORS)};"
        "console.log(JSON.stringify(vals.map(compactCount)));"
    )
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=10)
    js_results = json.loads(proc.stdout)
    py_results = [compact_token_count(v) for v in VECTORS]
    assert py_results == js_results, f"mismatch:\npy={py_results}\njs={js_results}"
