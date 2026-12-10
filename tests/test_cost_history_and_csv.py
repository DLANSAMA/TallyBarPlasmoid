"""Tests for on-demand historical cost navigation, archive fallback, and RFC 4180 CSV export."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).parent.parent
APPLET = REPO / "io.github.dlansama.tallybar" / "contents"
CODE_DIR = APPLET / "code"
UI = APPLET / "ui"
sys.path.insert(0, str(CODE_DIR))

from accounting import buckets as bucketsmod  # noqa: E402
from accounting import log_parsers as lpmod  # noqa: E402
import backend  # noqa: E402
from providers import cost as costmod  # noqa: E402
from providers import cost_history as chmod  # noqa: E402


# ---------------------------------------------------------------------------
# Requirement 1: explicit target dates in accounting/buckets.py
# ---------------------------------------------------------------------------


def test_empty_buckets_accept_explicit_target_date():
    anchor = dt.datetime(2026, 9, 17, 15, 0, tzinfo=dt.timezone.utc)
    target = dt.date(2026, 2, 15)

    week = bucketsmod.empty_weekly_token_buckets(anchor, target_date=target)
    assert list(week.keys()) == [
        "2026-02-09",
        "2026-02-10",
        "2026-02-11",
        "2026-02-12",
        "2026-02-13",
        "2026-02-14",
        "2026-02-15",
    ]

    # Also accepts a bare dt.date as first argument.
    month = bucketsmod.empty_monthly_token_buckets(dt.date(2024, 2, 10))
    assert len(month) == 42
    in_month = [k for k, v in month.items() if v["inMonth"]]
    assert in_month[0] == "2024-02-01"
    assert in_month[-1] == "2024-02-29"  # leap year

    hourly = bucketsmod.empty_hourly_token_buckets(target)
    assert len(hourly) == 24
    assert hourly[0]["label"] == "12a"
    assert hourly[12]["label"] == "12p"


# ---------------------------------------------------------------------------
# Requirement 2 & 3: local-only history queries & Antigravity >35d archive fallback
# ---------------------------------------------------------------------------


def test_query_cost_history_reads_codex_parse_cache_without_network(monkeypatch, tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", cache_dir)
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", tmp_path / "cost_archive.json")

    ts1 = dt.datetime(2026, 2, 10, 9, 30, tzinfo=dt.timezone.utc).astimezone().isoformat()
    ts2 = dt.datetime(2026, 2, 10, 14, 15, tzinfo=dt.timezone.utc).astimezone().isoformat()
    cache_payload = {
        "schema": lpmod._CACHE_SCHEMA_VERSION,
        "version": lpmod._CODEX_PARSE_VERSION,
        "files": {
            "/fake/session.jsonl": {
                "mtime": 1,
                "size": 100,
                "r": [
                    {"t": ts1, "m": "gpt-5", "u": {"input_tokens": 1000, "output_tokens": 500}},
                    {"t": ts2, "m": "gpt-5", "u": {"input_tokens": 2000, "output_tokens": 500}},
                ],
            }
        },
    }
    (cache_dir / "codex_logs.json").write_text(json.dumps(cache_payload))

    res_day = chmod.query_cost_history("codex", "day", dt.date(2026, 2, 10))
    assert res_day["ok"] is True
    assert res_day["provider"] == "codex"
    assert res_day["mode"] == "day"
    assert res_day["totalTokens"] == 4000
    assert res_day["totalCost"] > 0
    assert len(res_day["buckets"]) == 24
    assert res_day["fromArchive"] is False

    res_week = chmod.query_cost_history("codex", "week", dt.date(2026, 2, 12))
    assert res_week["periodStart"] == "2026-02-06"
    assert res_week["periodEnd"] == "2026-02-12"
    assert res_week["totalTokens"] == 4000
    day_bucket = next(b for b in res_week["buckets"] if b["date"] == "2026-02-10")
    assert day_bucket["tokens"] == 4000
    assert day_bucket["models"][0]["model"] == "gpt-5"


def test_query_cost_history_antigravity_past_35d_reads_v2_archive_and_partial(monkeypatch, tmp_path):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(costmod, "ANTIGRAVITY_LEDGER_PATH", tmp_path / "antigravity_token_ledger.json")
    monkeypatch.setattr(costmod, "ANTIGRAVITY_CLI_USAGE_PATH", tmp_path / "antigravity_cli_usage.json")

    # Archive has a frozen January month (older than 35-day retention) with partial=True.
    archive = {
        "version": 2,
        "months": {
            "2026-01": {
                "partial": True,
                "antigravity": {
                    "cost": 4.5,
                    "tokens": 50000,
                    "days": {
                        "2026-01-18": {
                            "cost": 3.0,
                            "tokens": 30000,
                            "models": [{"model": "Gemini 3.1 Pro", "cost": 3.0, "tokens": 30000}],
                        },
                        "2026-01-25": {
                            "cost": 1.5,
                            "tokens": 20000,
                            "models": [{"model": "Claude Opus 4.6", "cost": 1.5, "tokens": 20000}],
                        },
                    },
                    "models": [
                        {"model": "Gemini 3.1 Pro", "cost": 3.0, "tokens": 30000},
                        {"model": "Claude Opus 4.6", "cost": 1.5, "tokens": 20000},
                    ],
                },
            }
        },
    }
    arc_path.write_text(json.dumps(archive))

    res = chmod.query_cost_history(
        "antigravity",
        "month",
        dt.date(2026, 1, 15),
        now=dt.datetime(2026, 4, 1, 12, 0, tzinfo=dt.timezone.utc),
    )
    assert res["ok"] is True
    assert res["fromArchive"] is True
    assert res["partial"] is True
    assert res["totalTokens"] == 50000
    assert res["totalCost"] == 4.5
    assert len(res["buckets"]) == 42
    d18 = next(b for b in res["buckets"] if b["date"] == "2026-01-18")
    assert d18["inMonth"] is True
    assert d18["tokens"] == 30000
    assert d18["models"][0]["model"] == "Gemini 3.1 Pro"
    assert res["models"][0]["model"] == "Gemini 3.1 Pro"


def test_cli_cost_history_prints_valid_json_without_network(monkeypatch, tmp_path, capsys):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(
        backend,
        "build_snapshot",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("build_snapshot must not run")),
    )
    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-03": {
                "claude": {
                    "cost": 2.25,
                    "tokens": 12000,
                    "days": {"2026-03-05": {"cost": 2.25, "tokens": 12000}},
                }
            }
        },
    }))

    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost-history", "--provider", "claude", "--mode", "month", "--date", "2026-03-10"],
    )
    rc = backend.main()
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["totalTokens"] == 12000
    assert payload["totalCost"] == 2.25
    assert payload["fromArchive"] is True


# ---------------------------------------------------------------------------
# Requirement 4: --cost --format csv & date/granularity/provider filtering
# ---------------------------------------------------------------------------


def test_cli_cost_csv_export_daily_and_monthly(monkeypatch, tmp_path, capsys):
    arc_path = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc_path)
    monkeypatch.setattr(lpmod, "_PARSE_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "last_snapshot.json")
    monkeypatch.setattr(
        backend,
        "build_snapshot",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("build_snapshot must not run for CSV")),
    )

    arc_path.write_text(json.dumps({
        "version": 2,
        "months": {
            "2026-01": {
                "claude": {
                    "cost": 3.5,
                    "tokens": 10000,
                    "days": {
                        "2026-01-10": {"cost": 1.5, "tokens": 4000},
                        "2026-01-20": {"cost": 2.0, "tokens": 6000},
                    },
                },
                "codex": {
                    "cost": 1.0,
                    "tokens": 2500,
                    "days": {"2026-01-15": {"cost": 1.0, "tokens": 2500}},
                },
            },
            "2026-02": {
                "claude": {
                    "cost": 4.0,
                    "tokens": 15000,
                    "days": {"2026-02-05": {"cost": 4.0, "tokens": 15000}},
                },
            },
        },
    }))

    # Daily CSV filtered to Jan 12 .. Feb 10.
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--from", "2026-01-12", "--to", "2026-02-10"],
    )
    rc = backend.main()
    assert rc == 0
    out = capsys.readouterr().out
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[0] == ["date", "provider", "tokens", "cost_usd"]
    assert rows[1:] == [
        ["2026-01-15", "codex", "2500", "1.000000"],
        ["2026-01-20", "claude", "6000", "2.000000"],
        ["2026-02-05", "claude", "15000", "4.000000"],
    ]

    # Monthly CSV filtered to provider claude.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backend.py", "--cost", "--format", "csv",
            "--from", "2026-01-01", "--to", "2026-03-31",
            "--granularity", "month", "--provider", "claude",
        ],
    )
    rc = backend.main()
    assert rc == 0
    out = capsys.readouterr().out
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[0] == ["date", "provider", "tokens", "cost_usd"]
    assert rows[1:] == [
        ["2026-01", "claude", "10000", "3.500000"],
        ["2026-02", "claude", "15000", "4.000000"],
    ]


def test_cli_cost_invalid_date_range_exits_2(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        ["backend.py", "--cost", "--format", "csv", "--from", "2026-03-01", "--to", "2026-02-01"],
    )
    rc = backend.main()
    assert rc == 2
    assert "--from must be on or before --to" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Requirement 5 & 6: JS helpers + QML structural & accessibility contracts
# ---------------------------------------------------------------------------


def test_ui_helpers_period_stepping_and_csv_formatting():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    helpers_js = UI / "lib" / "ui_helpers.js"
    script = (
        "const h = require(process.argv[1]);"
        "const out = {"
        "  prevDay: h.stepPeriodDate('2026-03-01', 'day', -1),"
        "  prevWeek: h.stepPeriodDate('2026-03-10', 'week', -1),"
        "  prevMonthFrom31: h.stepPeriodDate('2026-03-31', 'month', -1),"
        "  nextMonth: h.stepPeriodDate('2026-01-31', 'month', 1),"
        "  isCurMonthSame: h.isPeriodCurrent('2026-03-01', '2026-03-15', 'month'),"
        "  isCurMonthPast: h.isPeriodCurrent('2026-02-28', '2026-03-15', 'month'),"
        "  weekCsv: h.formatPeriodCsv('claude', 'week', ["
        "    {date: '2026-03-01', tokens: 1200, cost: 0.25},"
        "    {date: '2026-03-02', tokens: 0, cost: 0}"
        "  ], '2026-03-02'),"
        "  monthCsv: h.formatPeriodCsv('antigravity', 'month', ["
        "    {date: '2026-02-28', inMonth: false, tokens: 99, cost: 9},"
        "    {date: '2026-03-01', inMonth: true, tokens: 500, cost: 0.125}"
        "  ], '2026-03-01'),"
        "  dayCsv: h.formatPeriodCsv('codex', 'day', ["
        "    {hour: 9, tokens: 300, cost: 0.05}"
        "  ], '2026-03-05')"
        "};"
        "console.log(JSON.stringify(out));"
    )
    proc = subprocess.run([node, "-e", script, str(helpers_js)], capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout)

    assert data["prevDay"] == "2026-02-28"
    assert data["prevWeek"] == "2026-03-03"
    assert data["prevMonthFrom31"] == "2026-02-01"
    assert data["nextMonth"] == "2026-02-01"
    assert data["isCurMonthSame"] is True
    assert data["isCurMonthPast"] is False

    week_rows = list(csv.reader(io.StringIO(data["weekCsv"])))
    assert week_rows == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-03-01", "claude", "1200", "0.250000"],
        ["2026-03-02", "claude", "0", "0.000000"],
    ]
    month_rows = list(csv.reader(io.StringIO(data["monthCsv"])))
    assert month_rows == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-03-01", "antigravity", "500", "0.125000"],
    ]
    day_rows = list(csv.reader(io.StringIO(data["dayCsv"])))
    assert day_rows == [
        ["date", "provider", "tokens", "cost_usd"],
        ["2026-03-05T09:00", "codex", "300", "0.050000"],
    ]


def test_qml_history_datasource_controls_and_mode_persistence():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")
    cost_qml = (UI / "CostPopout.qml").read_text(encoding="utf-8")

    # main.qml: dedicated historyExecutable DataSource with watchdog & stale-response guard.
    assert "id: historyExecutable" in main_qml
    assert "id: historyWatchdog" in main_qml
    assert "--cost-history" in main_qml
    assert "sourceName !== root.costHistoryActiveSource" in main_qml

    # FullRepresentation.qml: toggleCostPopout preserves costGraphMode (does not reset to week).
    toggle_fn = re.search(r"function\s+toggleCostPopout\s*\([^)]*\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert toggle_fn is not None
    assert 'costGraphMode = "week"' not in toggle_fn.group(1)

    # FullRepresentation.qml: costPeriodControlHeight mirrored in drawerHeightFor().
    assert re.search(r"readonly\s+property\s+int\s+costPeriodControlHeight\s*:\s*\d+", full_qml)
    drawer_fn = re.search(r"function\s+drawerHeightFor\s*\(\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert drawer_fn is not None
    assert "root.costPeriodControlHeight + 10" in drawer_fn.group(1)

    # CostPopout.qml: periodControlRow + ActivateArea controls with Accessible.role and Accessible.name.
    assert "id: periodControlRow" in cost_qml
    assert "Layout.preferredHeight: root.costPeriodControlHeight" in cost_qml
    for btn_id in ("prevPeriodButton", "currentPeriodButton", "nextPeriodButton", "copyCsvButton"):
        assert f"id: {btn_id}" in cost_qml
    assert 'i18n("Previous period")' in cost_qml
    assert 'i18n("Current period")' in cost_qml
    assert 'i18n("Next period")' in cost_qml
    assert 'i18n("Copy CSV")' in cost_qml
    assert "tokenCard.copyBucketText(root.costCsvForCurrentPeriod())" in cost_qml


def test_qml_history_debounce_lru_cache_and_loading_retention():
    main_qml = (UI / "main.qml").read_text(encoding="utf-8")
    full_qml = (UI / "FullRepresentation.qml").read_text(encoding="utf-8")

    # 1. Single-shot debounce timer (150-180 ms) and bounded 32-entry LRU cache in main.qml.
    debounce_ms = re.search(r"readonly\s+property\s+int\s+historyDebounceMs\s*:\s*(\d+)", main_qml)
    assert debounce_ms is not None
    assert 150 <= int(debounce_ms.group(1)) <= 180
    assert "id: historyDebounceTimer" in main_qml
    assert "UIHelpers.createCostHistoryCache(32)" in main_qml

    # requestCostHistory checks cache first, restarts debounce on miss, and never spawns directly.
    req_fn = re.search(r"function\s+requestCostHistory\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert req_fn is not None
    req_body = req_fn.group(1)
    assert "UIHelpers.costHistoryCacheGet(" in req_body
    assert "historyDebounceTimer.stop()" in req_body
    assert "historyDebounceTimer.restart()" in req_body
    assert "historyExecutable.exec(" not in req_body
    # On cache hit, data is assigned before loading flips to false.
    assert req_body.index("root.costHistoryData = cached") < req_body.index("root.costHistoryLoading = false")

    # clearCostHistory cancels debounce and pending fields while preserving costHistoryCache.
    clear_fn = re.search(r"function\s+clearCostHistory\s*\([^)]*\)\s*\{(.*?)\n    \}", main_qml, re.S)
    assert clear_fn is not None
    clear_body = clear_fn.group(1)
    assert "historyDebounceTimer.stop()" in clear_body
    assert 'root.costHistoryPendingDate = ""' in clear_body
    assert "costHistoryCache =" not in clear_body

    # historyDebounceTimer.onTriggered dispatches historyExecutable.exec after bumping seq & watchdog.
    debounce_block = re.search(r"Timer\s*\{\s*id:\s*historyDebounceTimer(.*?)\n    \}", main_qml, re.S)
    assert debounce_block is not None
    db_body = debounce_block.group(1)
    assert "repeat: false" in db_body
    assert "++root.costHistorySeq" in db_body
    assert "historyWatchdog.restart()" in db_body
    assert "historyExecutable.exec(cmd)" in db_body

    # historyExecutable.onNewData caches only completed past periods and assigns data before clearing loading.
    exec_block = re.search(r"id:\s*historyExecutable(.*?)\n    \}", main_qml, re.S)
    assert exec_block is not None
    exec_body = exec_block.group(1)
    assert "!UIHelpers.isPeriodCurrent(" in exec_body
    assert "UIHelpers.costHistoryCacheSet(" in exec_body
    assert exec_body.index("root.costHistoryData = parsed") < exec_body.rindex("root.costHistoryLoading = false")

    # 2. FullRepresentation.qml retains displayed buckets while costHistoryLoading is true.
    for fn_name in ("costWeekHistory", "costMonthHistory", "costHourHistory"):
        fn = re.search(rf"function\s+{fn_name}\s*\([^)]*\)\s*\{{(.*?)\n    \}}", full_qml, re.S)
        assert fn is not None
        assert "root.costHistoryLoading" in fn.group(1)
        assert "root.retainedHistoryBuckets(" in fn.group(1)

    # 3. costCsvForCurrentPeriod guards history export with activeHistoryMatch().
    csv_fn = re.search(r"function\s+costCsvForCurrentPeriod\s*\([^)]*\)\s*\{(.*?)\n    \}", full_qml, re.S)
    assert csv_fn is not None
    csv_body = csv_fn.group(1)
    assert "if (root.isViewingHistory())" in csv_body
    assert "root.activeHistoryMatch()" in csv_body


def test_cost_history_debounce_coalescing_cache_revisit_and_cancel_via_node():
    """Exercise the debounce, cache hit, and cancel state machine with real ui_helpers.js."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")

    helpers_js = UI / "lib" / "ui_helpers.js"
    script = """
    const UIHelpers = require(process.argv[1]);
    const today = "2026-06-15";
    const execCalls = [];
    const disconnected = [];
    let debounceTimer = null;
    let watchdogRunning = false;

    const root = {
        providerOrder: ["claude", "codex"],
        costHistoryLoading: false,
        costHistoryError: "",
        costHistoryData: null,
        costHistorySeq: 0,
        costHistoryActiveSource: "",
        costHistoryPendingProvider: "",
        costHistoryPendingMode: "",
        costHistoryPendingDate: "",
        costHistoryCache: UIHelpers.createCostHistoryCache(32),
    };

    const historyDebounceTimer = {
        running: false,
        restart() {
            this.running = true;
            debounceTimer = () => {
                this.running = false;
                const provider = root.costHistoryPendingProvider;
                const mode = root.costHistoryPendingMode;
                const dateIso = root.costHistoryPendingDate;
                root.costHistoryPendingProvider = "";
                root.costHistoryPendingMode = "";
                root.costHistoryPendingDate = "";
                if (!provider || !mode || !dateIso) return;
                if (root.costHistoryActiveSource) {
                    disconnected.push(root.costHistoryActiveSource);
                    root.costHistoryActiveSource = "";
                }
                const seq = ++root.costHistorySeq;
                const cmd = `seq=${seq} ${provider} ${mode} ${dateIso}`;
                root.costHistoryActiveSource = cmd;
                watchdogRunning = true;
                execCalls.push({ provider, mode, dateIso, cmd });
            };
        },
        stop() {
            this.running = false;
            debounceTimer = null;
        },
        fire() {
            if (debounceTimer) {
                const fn = debounceTimer;
                debounceTimer = null;
                fn();
            }
        }
    };

    function requestCostHistory(provider, mode, dateIso) {
        const cached = UIHelpers.costHistoryCacheGet(root.costHistoryCache, provider, mode, dateIso, today);
        if (cached !== null) {
            historyDebounceTimer.stop();
            root.costHistoryPendingProvider = "";
            root.costHistoryPendingMode = "";
            root.costHistoryPendingDate = "";
            watchdogRunning = false;
            if (root.costHistoryActiveSource) {
                disconnected.push(root.costHistoryActiveSource);
                root.costHistoryActiveSource = "";
            }
            ++root.costHistorySeq;
            root.costHistoryData = cached;
            root.costHistoryError = "";
            root.costHistoryLoading = false;
            return;
        }
        root.costHistoryLoading = true;
        root.costHistoryError = "";
        root.costHistoryPendingProvider = provider;
        root.costHistoryPendingMode = mode;
        root.costHistoryPendingDate = dateIso;
        historyDebounceTimer.restart();
    }

    function clearCostHistory() {
        ++root.costHistorySeq;
        historyDebounceTimer.stop();
        root.costHistoryPendingProvider = "";
        root.costHistoryPendingMode = "";
        root.costHistoryPendingDate = "";
        watchdogRunning = false;
        if (root.costHistoryActiveSource) {
            disconnected.push(root.costHistoryActiveSource);
            root.costHistoryActiveSource = "";
        }
        root.costHistoryLoading = false;
        root.costHistoryError = "";
        root.costHistoryData = null;
    }

    function completeActive(payload) {
        const src = root.costHistoryActiveSource;
        watchdogRunning = false;
        root.costHistoryActiveSource = "";
        if (!UIHelpers.isPeriodCurrent(payload.date, today, payload.mode)) {
            UIHelpers.costHistoryCacheSet(root.costHistoryCache, payload, today);
        }
        root.costHistoryData = payload;
        root.costHistoryError = "";
        root.costHistoryLoading = false;
        return src;
    }

    // 1. Rapid 5-step backward navigation coalesces into 1 exec for the final period.
    const dates = ["2026-05-01", "2026-04-01", "2026-03-01", "2026-02-01", "2026-01-01"];
    for (const d of dates) requestCostHistory("claude", "month", d);
    const loadingBeforeFire = root.costHistoryLoading;
    const execCountBeforeFire = execCalls.length;
    historyDebounceTimer.fire();
    const execCountAfterBurst = execCalls.length;
    const burstTarget = execCalls[0].dateIso;

    completeActive({ ok: true, provider: "claude", mode: "month", date: "2026-01-01", buckets: [{ date: "2026-01-01", tokens: 42 }] });

    // 2. Returning to Current (clearCostHistory) preserves cache; revisiting serves synchronously with 0 execs.
    clearCostHistory();
    requestCostHistory("claude", "month", "2026-01-01");
    const revisitLoading = root.costHistoryLoading;
    const revisitDate = root.costHistoryData && root.costHistoryData.date;
    const execCountAfterRevisit = execCalls.length;

    // 3. Stepping then clicking Current cancels pending debounce so 0 new subprocesses launch.
    requestCostHistory("claude", "month", "2025-12-01");
    clearCostHistory();
    historyDebounceTimer.fire();
    const execCountAfterCancel = execCalls.length;

    console.log(JSON.stringify({
        loadingBeforeFire,
        execCountBeforeFire,
        execCountAfterBurst,
        burstTarget,
        revisitLoading,
        revisitDate,
        execCountAfterRevisit,
        execCountAfterCancel,
        watchdogRunning,
    }));
    """
    proc = subprocess.run([node, "-e", script, str(helpers_js)], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout.strip())
    assert res["loadingBeforeFire"] is True
    assert res["execCountBeforeFire"] == 0
    assert res["execCountAfterBurst"] == 1
    assert res["burstTarget"] == "2026-01-01"
    assert res["revisitLoading"] is False
    assert res["revisitDate"] == "2026-01-01"
    assert res["execCountAfterRevisit"] == 1
    assert res["execCountAfterCancel"] == 1
    assert res["watchdogRunning"] is False

