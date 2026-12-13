"""Cross-language parity for TallyBar display-projection helpers.

The desktop widget projects snapshots with QML's ``lib/ui_helpers.js``; the standalone
CLI formatters project them with Python's ``display_projection.py``. Both MUST agree on
usage display mode, active incident detection, active capacity limit filtering, primary
limit selection, sub-100% rounding cap, Remaining-mode inversion, and live ``resetAt``
countdowns.

Modeled on ``tests/test_compact_count_parity.py``: Python golden-vector tests always run,
and when ``node`` is available, Node parity tests execute the real ``ui_helpers.js``
against the exact same vectors.
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).parent.parent
CODE_DIR = REPO_ROOT / "io.github.dlansama.tallybar" / "contents" / "code"
UI_HELPERS_JS = REPO_ROOT / "io.github.dlansama.tallybar" / "contents" / "ui" / "lib" / "ui_helpers.js"

sys.path.insert(0, str(CODE_DIR))

import display_projection  # noqa: E402

NOW = dt.datetime(2026, 3, 15, 12, 0, 0, tzinfo=dt.UTC)
NOW_MS = int(NOW.timestamp() * 1000)


def _run_ui_helpers_node(fn_name: str, call_args_list: list[list[Any]]) -> list[Any]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; QML-side parity not checked")
    assert UI_HELPERS_JS.is_file(), UI_HELPERS_JS
    script = (
        "const m = require(process.argv[1]);"
        "const fn = m[process.argv[2]];"
        "const cases = JSON.parse(process.argv[3]);"
        "console.log(JSON.stringify(cases.map(args => fn(...args))));"
    )
    proc = subprocess.run(
        [node, "-e", script, str(UI_HELPERS_JS), fn_name, json.dumps(call_args_list)],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout)


# ---------------------------------------------------------------------------
# Golden vectors
# ---------------------------------------------------------------------------

REMAINING_MODE_GOLDEN: list[tuple[Any, bool]] = [
    (None, False),
    ({}, False),
    ({"config": None}, False),
    ({"config": {}}, False),
    ({"config": {"usageDisplayMode": "used"}}, False),
    ({"config": {"usageDisplayMode": ""}}, False),
    ({"config": {"usageDisplayMode": "remaining"}}, True),
    ({"config": {"usageDisplayMode": "Remaining"}}, False),
]

INCIDENT_GOLDEN: list[tuple[Any, bool]] = [
    (None, False),
    ({}, False),
    ({"incident": None}, False),
    ({"incident": "outage"}, False),
    ({"incident": {}}, False),
    ({"incident": {"title": ""}}, False),
    ({"incident": {"title": "   \t\n "}}, False),
    ({"incident": {"title": "Elevated API error rates"}}, True),
    ({"incident": {"title": "Degraded", "severity": "minor"}}, True),
]

USAGE_LIMITS_GOLDEN: list[tuple[Any, list[str]]] = [
    (None, []),
    ([], []),
    (
        [
            {"label": "Session", "percent": 0.0, "idle": True},
            {"label": "Weekly", "percent": 42.0, "isExtraUsage": False},
            {"label": "Extra usage", "percent": 80.0, "isExtraUsage": True},
        ],
        ["Weekly"],
    ),
    (
        [
            {"label": "Session", "percent": 34.0},
            {"label": "Weekly", "percent": 61.0},
            {"label": "Credits", "percent": 15.0, "isExtraUsage": True},
        ],
        ["Session", "Weekly"],
    ),
    (
        [
            {"label": "Session", "percent": 0.0, "idle": True},
            {"label": "Extra usage", "percent": 10.0, "isExtraUsage": True},
        ],
        [],
    ),
    (
        [
            None,
            {"label": "Daily", "percent": 22.0, "idle": False, "isExtraUsage": False},
        ],
        ["Daily"],
    ),
]

PRIMARY_LIMIT_GOLDEN: list[tuple[Any, str | None]] = [
    (None, None),
    ({}, None),
    ({"limits": []}, None),
    (
        {
            "limits": [
                {"label": "Session", "percent": 0.0, "idle": True},
                {"label": "Weekly", "percent": 42.0},
            ]
        },
        "Weekly",
    ),
    (
        {
            "limits": [
                {"label": "Weekly", "percent": 61.0},
                {"label": "Session", "percent": 34.0},
            ]
        },
        "Session",
    ),
    (
        {
            "limits": [
                {"label": "Weekly", "percent": 61.0},
                {"label": "5h Session Window", "percent": 18.0},
            ]
        },
        "5h Session Window",
    ),
    (
        {
            "limits": [
                {"label": "Extra usage", "percent": 50.0, "isExtraUsage": True},
                {"label": "Daily", "percent": 22.0},
            ]
        },
        "Daily",
    ),
    (
        {
            "limits": [
                {"label": "Session", "percent": 0.0, "idle": True},
                {"label": "Extra usage", "percent": 50.0, "isExtraUsage": True},
            ]
        },
        None,
    ),
]

DISPLAY_PERCENT_GOLDEN: list[tuple[Any, int]] = [
    (0, 0),
    (0.4, 0),
    (0.5, 1),
    (1.5, 2),
    (2.5, 3),
    (34, 34),
    (57.5, 58),
    (99.49, 99),
    (99.5, 99),
    (99.6, 99),
    (99.99, 99),
    (100, 100),
    (100.0, 100),
    (150, 150),
    (None, 0),
    ("", 0),
    ("x", 0),
    ("42.5", 43),
]

DISPLAY_QUOTA_PERCENT_GOLDEN: list[tuple[Any, bool, int]] = [
    # Used mode
    (0, False, 0),
    (0.4, False, 0),
    (2.5, False, 3),
    (34, False, 34),
    (99.5, False, 99),
    (99.6, False, 99),
    (100, False, 100),
    (120, False, 120),
    (None, False, 0),
    ("x", False, 0),
    # Remaining mode
    (0, True, 100),
    (-5, True, 100),
    (0.1, True, 99),
    (0.4, True, 99),
    (0.5, True, 99),
    (34, True, 66),
    (57.5, True, 43),
    (99.4, True, 1),
    (99.5, True, 1),
    (99.6, True, 1),
    (99.99, True, 1),
    (100, True, 0),
    (120, True, 0),
    (None, True, 100),
    ("x", True, 0),
]

RESET_TEXT_GOLDEN: list[tuple[Any, str]] = [
    (None, ""),
    ({}, ""),
    (
        {"reset": "Resets in 9h 0m", "resetAt": (NOW + dt.timedelta(hours=2, minutes=5)).isoformat()},
        "Resets in 2h 5m",
    ),
    (
        {"reset": "Resets in 9h 0m", "resetAt": (NOW + dt.timedelta(days=2, hours=5, minutes=30)).isoformat()},
        "Resets in 2d 5h",
    ),
    (
        {"reset": "Resets in 5m", "resetAt": (NOW + dt.timedelta(minutes=12, seconds=40)).isoformat()},
        "Resets in 12m",
    ),
    (
        {"reset": "Resets in 1m", "resetAt": (NOW - dt.timedelta(seconds=5)).isoformat()},
        "Reset due",
    ),
    (
        {"reset": "Resets in 1m", "resetAt": NOW.isoformat()},
        "Reset due",
    ),
    (
        {"reset": "Reset due", "resetAt": (NOW + dt.timedelta(hours=1, minutes=15)).isoformat()},
        "Resets in 1h 15m",
    ),
    (
        {"reset": "", "resetAt": (NOW + dt.timedelta(hours=2, minutes=5)).isoformat()},
        "Resets in 2h 5m",
    ),
    # Non-countdown baked strings stay untouched even when resetAt is present.
    (
        {"reset": "Monthly credit pool", "resetAt": (NOW + dt.timedelta(hours=2)).isoformat()},
        "Monthly credit pool",
    ),
    (
        {"reset": "Starts with your next message", "resetAt": (NOW + dt.timedelta(hours=2)).isoformat()},
        "Starts with your next message",
    ),
    # Missing or unparseable resetAt falls back to baked reset text.
    ({"reset": "Resets in 9h 0m"}, "Resets in 9h 0m"),
    ({"reset": "Resets in 9h 0m", "resetAt": "garbage"}, "Resets in 9h 0m"),
    ({"reset": "Resets in 9h 0m", "resetAt": ""}, "Resets in 9h 0m"),
]


# ---------------------------------------------------------------------------
# Python golden-vector tests (always run)
# ---------------------------------------------------------------------------


def test_python_is_remaining_usage_mode_matches_golden():
    for snapshot, expected in REMAINING_MODE_GOLDEN:
        assert display_projection.is_remaining_usage_mode(snapshot) is expected, snapshot


def test_python_has_active_incident_matches_golden():
    for provider, expected in INCIDENT_GOLDEN:
        assert display_projection.has_active_incident(provider) is expected, provider


def test_python_usage_limits_matches_golden():
    for limits, expected_labels in USAGE_LIMITS_GOLDEN:
        got = [row["label"] for row in display_projection.usage_limits(limits)]
        assert got == expected_labels, limits


def test_python_provider_primary_limit_matches_golden():
    for provider, expected_label in PRIMARY_LIMIT_GOLDEN:
        got = display_projection.provider_primary_limit(provider)
        got_label = got["label"] if got is not None else None
        assert got_label == expected_label, provider


def test_python_display_percent_matches_golden():
    for value, expected in DISPLAY_PERCENT_GOLDEN:
        assert display_projection.display_percent(value) == expected, value


def test_python_display_quota_percent_matches_golden():
    for value, show_remaining, expected in DISPLAY_QUOTA_PERCENT_GOLDEN:
        assert display_projection.display_quota_percent(value, show_remaining) == expected, (
            value,
            show_remaining,
        )


def test_python_reset_text_matches_golden():
    for limit, expected in RESET_TEXT_GOLDEN:
        assert display_projection.reset_text(limit, now=NOW) == expected, limit


def test_python_non_finite_percent_inputs():
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert display_projection.display_percent(bad) == 0
        assert display_projection.display_quota_percent(bad, False) == 0
        assert display_projection.display_quota_percent(bad, True) == 0


# ---------------------------------------------------------------------------
# Node parity tests against real ui_helpers.js (skipped cleanly if node missing)
# ---------------------------------------------------------------------------


def test_js_parity_is_remaining_usage_mode():
    js_results = _run_ui_helpers_node(
        "isRemainingUsageMode",
        [[snapshot] for snapshot, _ in REMAINING_MODE_GOLDEN],
    )
    for (snapshot, expected), js_val in zip(REMAINING_MODE_GOLDEN, js_results):
        py_val = display_projection.is_remaining_usage_mode(snapshot)
        assert js_val is expected, f"JS isRemainingUsageMode({snapshot!r})={js_val!r} != {expected!r}"
        assert py_val is js_val


def test_js_parity_has_active_incident():
    js_results = _run_ui_helpers_node(
        "hasActiveIncident",
        [[provider] for provider, _ in INCIDENT_GOLDEN],
    )
    for (provider, expected), js_val in zip(INCIDENT_GOLDEN, js_results):
        py_val = display_projection.has_active_incident(provider)
        assert js_val is expected, f"JS hasActiveIncident({provider!r})={js_val!r} != {expected!r}"
        assert py_val is js_val


def test_js_parity_usage_limits():
    js_results = _run_ui_helpers_node(
        "usageLimits",
        [[limits] for limits, _ in USAGE_LIMITS_GOLDEN],
    )
    for (limits, expected_labels), js_rows in zip(USAGE_LIMITS_GOLDEN, js_results):
        py_rows = display_projection.usage_limits(limits)
        assert [r["label"] for r in js_rows] == expected_labels
        assert py_rows == js_rows


def test_js_parity_provider_primary_limit():
    js_results = _run_ui_helpers_node(
        "providerPrimaryLimit",
        [[provider] for provider, _ in PRIMARY_LIMIT_GOLDEN],
    )
    for (provider, expected_label), js_row in zip(PRIMARY_LIMIT_GOLDEN, js_results):
        py_row = display_projection.provider_primary_limit(provider)
        js_label = js_row["label"] if isinstance(js_row, dict) else None
        assert js_label == expected_label
        assert py_row == js_row


def test_js_parity_display_percent():
    js_results = _run_ui_helpers_node(
        "displayPercent",
        [[value] for value, _ in DISPLAY_PERCENT_GOLDEN],
    )
    for (value, expected), js_val in zip(DISPLAY_PERCENT_GOLDEN, js_results):
        py_val = display_projection.display_percent(value)
        assert js_val == expected, f"JS displayPercent({value!r})={js_val!r} != {expected!r}"
        assert py_val == js_val


def test_js_parity_display_quota_percent_and_boundary_sweep():
    cases = [(v, rem) for v, rem, _ in DISPLAY_QUOTA_PERCENT_GOLDEN]
    # Sweep half-integers and boundary decimals in both Used and Remaining modes.
    for tenth in (0, 1, 4, 5, 6, 9, 10, 15, 25, 49, 50, 51, 745, 750, 895, 900, 990, 994, 995, 996, 999, 1000):
        val = tenth / 10.0
        cases.append((val, False))
        cases.append((val, True))
    js_results = _run_ui_helpers_node(
        "displayQuotaPercent",
        [[v, rem] for v, rem in cases],
    )
    for (val, rem), js_val in zip(cases, js_results):
        py_val = display_projection.display_quota_percent(val, rem)
        assert py_val == js_val, f"displayQuotaPercent({val!r}, {rem!r}): py={py_val!r} js={js_val!r}"


def test_js_parity_reset_text():
    js_results = _run_ui_helpers_node(
        "resetText",
        [[limit, NOW_MS] for limit, _ in RESET_TEXT_GOLDEN],
    )
    for (limit, expected), js_val in zip(RESET_TEXT_GOLDEN, js_results):
        py_val = display_projection.reset_text(limit, now=NOW)
        assert js_val == expected, f"JS resetText({limit!r})={js_val!r} != {expected!r}"
        assert py_val == js_val
