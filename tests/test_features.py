"""Tests for per-model breakdown + burn-rate (accounting.token_summary), threshold
notifications, the config setter and cost export (backend)."""

import json
import sys
import time
from pathlib import Path
import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

import accounting  # noqa: E402
import backend  # noqa: E402


def test_model_breakdown_rows_sorted_and_capped():
    mc = {
        "a": {"cost": 1.0, "tokens": 10},
        "b": {"cost": 9.0, "tokens": 20},
        "c": {"cost": 0.0, "tokens": 0},
        "d": {"cost": 3.0, "tokens": 5},
    }
    rows = accounting.model_breakdown_rows(mc)
    assert [r["model"] for r in rows] == ["b", "d", "a"]
    assert accounting.model_breakdown_rows(None) == []
    assert len(accounting.model_breakdown_rows(mc, limit=2)) == 2


def test_token_summary_emits_raw_fields_and_burn_rate():
    import datetime as _dt
    daily = [{"date": f"2026-05-{d:02d}", "tokens": 1000, "cost": 7.0} for d in range(24, 31)]
    s = accounting.token_summary(
        today_tokens=1000, month_tokens=30000, source="t",
        today_cost=7.0, month_cost=210.0, daily=daily,
        model_costs={"opus": {"cost": 200.0, "tokens": 28000}, "haiku": {"cost": 10.0, "tokens": 2000}},
        model_costs_7d={"opus": {"cost": 42.0, "tokens": 6000}, "haiku": {"cost": 7.0, "tokens": 1000}},
        model_costs_1d={"haiku": {"cost": 7.0, "tokens": 1000}},
    )
    assert s["costToday"] == 7.0
    assert s["cost7d"] == 49.0
    assert s["cost30d"] == 210.0
    # burn_rate = 49 / (6 + elapsed_fraction_of_today); denominator is in [6, 7].
    _now = _dt.datetime.now()
    _elapsed = (_now.hour * 3600 + _now.minute * 60 + _now.second) / 86400.0
    _expected_rate = 49.0 / (6.0 + _elapsed)
    assert s["burnRatePerDay"] == pytest.approx(_expected_rate, rel=1e-3)
    assert s["projectedMonthlyCost"] == pytest.approx(_expected_rate * 30.0, rel=1e-3)
    assert [m["model"] for m in s["modelBreakdown"]] == ["opus", "haiku"]
    assert [(m["model"], m["cost"]) for m in s["modelBreakdown7d"]] == [("opus", 42.0), ("haiku", 7.0)]
    assert [(m["model"], m["cost"]) for m in s["modelBreakdown1d"]] == [("haiku", 7.0)]


def test_cost_export_projects_and_totals():
    snapshot = {
        "timestamp": "2026-05-31T00:00:00Z",
        "providers": {
            # Every provider carries its cost under "costSummary" — the only key the backend
            # ever attaches.
            "claude": {"costSummary": {
                "cost30d": 100.0, "cost7d": 21.0, "costToday": 3.0,
                "burnRatePerDay": 3.0, "today": "Today: $3",
                "modelBreakdown": [{"model": "opus", "cost": 90.0, "tokens": 1}],
                "modelBreakdown7d": [{"model": "opus", "cost": 21.0, "tokens": 1}],
                "modelBreakdown1d": [{"model": "haiku", "cost": 3.0, "tokens": 1}],
            }},
            "codex": {"costSummary": {"cost30d": 50.0, "burnRatePerDay": 2.0}},
            "gemini": {"status": "ok"},
        },
    }
    out = backend.cost_export(snapshot)
    assert out["generatedAt"] == "2026-05-31T00:00:00Z"
    assert set(out["providers"].keys()) == {"claude", "codex"}
    assert "today" not in out["providers"]["claude"]
    assert out["providers"]["claude"]["modelBreakdown"][0]["model"] == "opus"
    assert out["providers"]["claude"]["modelBreakdown7d"][0]["model"] == "opus"
    assert out["providers"]["claude"]["modelBreakdown1d"][0]["model"] == "haiku"
    assert out["totals"]["cost30d"] == 150.0
    assert out["totals"]["burnRatePerDay"] == 5.0
    assert out["totals"]["projectedMonthlyCost"] == 150.0
    assert "degraded" not in out  # healthy scan -> no degraded flag


def test_cost_export_flags_degraded_cost_scan():
    # When the trajectory cost scan times out, NO provider carries a costSummary, so the
    # export would otherwise be byte-identical to genuine $0 spend. The diagnostics flag
    # must surface as out["degraded"] so a --cost consumer can tell the two apart.
    snapshot = {
        "timestamp": "2026-05-31T00:00:00Z",
        "providers": {"claude": {"status": "ok"}},
        "diagnostics": {"cost_summary_timeout": True},
    }
    out = backend.cost_export(snapshot)
    assert out["providers"] == {}
    assert out["totals"]["cost30d"] == 0.0
    assert out["degraded"] is True
    assert out["degradedReason"] == "cost_summary_timeout"


def _providers(claude_session=94, codex_session=100):
    return {
        "claude": {"label": "Claude", "limits": [
            {"label": "Session", "percent": claude_session},
            {"label": "Weekly", "percent": 50},
            {"label": "Credits", "percent": 0, "isExtraUsage": True},
        ]},
        "codex": {"label": "Codex", "limits": [{"label": "Session", "percent": codex_session}]},
    }


def test_notifications_fire_dedupe_and_rearm(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    first = backend.compute_notifications(_providers(), cfg)
    keys = {(n["provider"], n["label"], n["threshold"]) for n in first}
    assert ("claude", "Session", 90) in keys
    assert ("codex", "Session", 100) in keys       # limit reached
    assert ("claude", "Weekly", 90) not in keys    # 50% — below threshold
    assert all(n["label"] != "Credits" for n in first)  # isExtraUsage skipped
    assert any(n["urgency"] == "critical" for n in first)  # codex at 100

    assert backend.compute_notifications(_providers(), cfg) == []

    backend.compute_notifications(_providers(claude_session=40), cfg)
    again = backend.compute_notifications(_providers(claude_session=92), cfg)
    assert ("claude", "Session", 90) in {(n["provider"], n["label"], n["threshold"]) for n in again}


def test_notifications_disabled_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    assert backend.compute_notifications(_providers(), {"notificationsEnabled": False}) == []


def test_notifications_only_top_threshold(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [80, 90, 100]}
    out = backend.compute_notifications(
        {"x": {"label": "X", "limits": [{"label": "Session", "percent": 99}]}}, cfg)
    # 99% crosses 80 and 90 but should alert ONCE at the highest (90), not three times.
    assert len(out) == 1 and out[0]["threshold"] == 90


def _limit_provider(pct):
    # Single limit at a given percent — models Codex's rolling 5h session cap.
    return {"codex": {"label": "Codex", "limits": [{"label": "Session", "percent": pct}]}}


def test_notifications_rolling_window_dip_does_not_refire(tmp_path, monkeypatch):
    # Codex's 5h cap flaps 100→95→100 at the ceiling. Without hysteresis the 100-key
    # re-arms on the 95 dip and the "limit reached" critical popup re-fires. The gap
    # (_THRESHOLD_REARM_GAP=10) means 95 is inside the hold band [90, 100) -> no re-arm.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    first = backend.compute_notifications(_limit_provider(100), cfg)
    assert [n["threshold"] for n in first] == [100]

    assert backend.compute_notifications(_limit_provider(95), cfg) == []
    assert backend.compute_notifications(_limit_provider(100), cfg) == []  # back to 100: no re-fire


def test_notifications_gap_rearms_100_not_90(tmp_path, monkeypatch):
    # Dropping to 85 clears the 100-key's gap (85 < 100-10) but NOT the 90-key's
    # (85 >= 90-10). Returning to 100 re-fires the 100 alert only.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    assert [n["threshold"] for n in backend.compute_notifications(_limit_provider(100), cfg)] == [100]
    assert backend.compute_notifications(_limit_provider(85), cfg) == []

    again = backend.compute_notifications(_limit_provider(100), cfg)
    assert [n["threshold"] for n in again] == [100]


def test_notifications_genuine_reset_rearms_both(tmp_path, monkeypatch):
    # A genuine window reset drops usage to ~0, clearing both keys' gaps and emitting one
    # quota-reset alert. A later climb re-fires (at the highest crossed threshold, 100).
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    assert [n["threshold"] for n in backend.compute_notifications(_limit_provider(100), cfg)] == [100]
    reset_out = backend.compute_notifications(_limit_provider(2), cfg)
    assert [n["kind"] for n in reset_out] == ["quota-reset"]

    again = backend.compute_notifications(_limit_provider(100), cfg)
    assert [n["threshold"] for n in again] == [100]


def test_update_config_values_whitelist_and_validate(tmp_path, monkeypatch):
    cfg_path = tmp_path / ".tallybar" / "config.json"
    monkeypatch.setattr(backend, "CONFIG_PATH", cfg_path)

    out = backend.update_config_values({
        "notificationsEnabled": False,
        "resetAlertsEnabled": False,
        "warningPulseEnabled": False,
        "panelDisplayMode": "cost",
        "usageDisplayMode": "remaining",
        "notificationThresholds": [95, 80, 80],
        "bogusKey": "ignored",
    })
    assert out["notificationsEnabled"] is False
    assert out["resetAlertsEnabled"] is False
    assert out["warningPulseEnabled"] is False
    assert out["panelDisplayMode"] == "cost"
    assert out["usageDisplayMode"] == "remaining"
    assert out["notificationThresholds"] == [80, 95]
    assert "bogusKey" not in out

    # resetAlertsEnabled coerces truthy/falsy values to bool and persists across loads.
    out_reset_on = backend.update_config_values({"resetAlertsEnabled": 1})
    assert out_reset_on["resetAlertsEnabled"] is True
    assert backend.load_config()["resetAlertsEnabled"] is True
    out_reset_off = backend.update_config_values({"resetAlertsEnabled": 0})
    assert out_reset_off["resetAlertsEnabled"] is False
    assert backend.load_config()["resetAlertsEnabled"] is False

    # warningPulseEnabled coerces truthy/falsy values to bool and persists across loads.
    out_pulse_on = backend.update_config_values({"warningPulseEnabled": 1})
    assert out_pulse_on["warningPulseEnabled"] is True
    assert backend.load_config()["warningPulseEnabled"] is True
    out_pulse_off = backend.update_config_values({"warningPulseEnabled": 0})
    assert out_pulse_off["warningPulseEnabled"] is False
    assert backend.load_config()["warningPulseEnabled"] is False

    # Invalid panel/usage display modes are ignored (prior values retained).
    out2 = backend.update_config_values({"panelDisplayMode": "nonsense", "usageDisplayMode": "bogus"})
    assert out2["panelDisplayMode"] == "cost"
    assert out2["usageDisplayMode"] == "remaining"

    out_used = backend.update_config_values({"usageDisplayMode": "used"})
    assert out_used["usageDisplayMode"] == "used"

    # providers: user order preserved, unknowns dropped, empty list ignored (never 0 tabs).
    out3 = backend.update_config_values({"providers": ["claude", "codex", "bogus"]})
    assert out3["providers"] == ["claude", "codex"]
    out4 = backend.update_config_values({"providers": []})
    assert out4["providers"] == ["claude", "codex"]

    # public_config surfaces the new keys with defaults when absent.
    pub = backend.public_config({})
    assert pub["notificationsEnabled"] is True
    assert pub["resetAlertsEnabled"] is True
    assert pub["warningPulseEnabled"] is True
    assert pub["panelDisplayMode"] == "percent"
    assert pub["usageDisplayMode"] == "used"
    assert pub["notificationThresholds"] == list(backend.DEFAULT_NOTIFY_THRESHOLDS)
    assert backend.public_config({"resetAlertsEnabled": False})["resetAlertsEnabled"] is False
    assert backend.public_config({"warningPulseEnabled": False})["warningPulseEnabled"] is False
    assert backend.public_config({"usageDisplayMode": "remaining"})["usageDisplayMode"] == "remaining"
    assert backend.public_config({"usageDisplayMode": "invalid"})["usageDisplayMode"] == "used"


def test_main_saves_snapshot_before_attaching_notifications(tmp_path, monkeypatch, capsys):
    # The cached snapshot must NEVER carry 'notifications' (else the cold-start cacheLoader
    # would replay stale alerts). This exercises the REAL main() ordering by driving main()
    # end-to-end: save_snapshot must be called with a snapshot that has no 'notifications'
    # key, which is only attached afterward for the live stdout.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")

    live = {
        "timestamp": "2026-05-31T00:00:00Z",
        "providers": _providers(),  # claude Session 94 + codex Session 100 -> cross 90
        "config": {"notificationsEnabled": True, "notificationThresholds": [90]},
    }

    async def fake_build_snapshot(args):
        return live

    saved = {}

    def fake_save_snapshot(snap):
        saved["had_notifications_at_save"] = "notifications" in snap

    monkeypatch.setattr(backend, "build_snapshot", fake_build_snapshot)
    monkeypatch.setattr(backend, "save_snapshot", fake_save_snapshot)
    monkeypatch.setattr(backend, "load_snapshot", lambda: {})  # degraded cache -> force a save
    monkeypatch.setattr(sys, "argv", ["backend.py", "--once"])

    rc = backend.main()
    assert rc == 0

    # save_snapshot ran, and the snapshot it received had NO notifications key.
    assert saved.get("had_notifications_at_save") is False
    # ...but the live snapshot printed to stdout DOES carry them (claude/codex crossed 90%).
    printed = json.loads(capsys.readouterr().out)
    assert isinstance(printed.get("notifications"), list)
    assert any(n["provider"] in ("claude", "codex") for n in printed["notifications"])


def test_compute_notifications_no_rearm_on_transient_provider_failure(tmp_path, monkeypatch):
    # A crossing that already fired must NOT re-fire just because the provider transiently
    # fails (its fallback dict carries limits:[]). The armed-set is seeded from the persisted
    # state, so an unobserved limit keeps its armed key and the alert isn't replayed on
    # recovery.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90]}

    # Run 1: Claude Session at 95% -> fires once and arms claude|Session|90.
    first = backend.compute_notifications(_providers(claude_session=95), cfg)
    assert ("claude", "Session", 90) in {(n["provider"], n["label"], n["threshold"]) for n in first}

    # Run 2: Claude transiently fails -> default_provider with empty limits. The USAGE
    # crossing must NOT re-arm/replay. (A status-transition alert for the new timeout IS
    # expected here — filter it out; the guard is that the usage row doesn't come back.)
    transient = {"claude": {"label": "Claude", "status": "timeout", "limits": []}}
    usage = [n for n in backend.compute_notifications(transient, cfg) if n.get("label") == "Session"]
    assert usage == []

    # Run 3: Claude recovers, still at 95%. The crossing is still armed -> NO duplicate alert.
    assert backend.compute_notifications(_providers(claude_session=95), cfg) == []


def test_compute_notifications_skips_redundant_state_write(tmp_path, monkeypatch):
    # The hot --once path must not rewrite+fsync notify_state.json on every refresh when the
    # armed-set is unchanged. _save_notify_state is only called when now_fired != prior.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90]}

    backend.compute_notifications(_providers(claude_session=95), cfg)
    calls = {"n": 0}
    real_save = backend._save_notify_state

    def counting_save(fired):
        calls["n"] += 1
        return real_save(fired)

    monkeypatch.setattr(backend, "_save_notify_state", counting_save)
    backend.compute_notifications(_providers(claude_session=95), cfg)
    backend.compute_notifications(_providers(claude_session=95), cfg)
    assert calls["n"] == 0


# --- Status-transition notifications ---------------------

def _status_providers(claude_status="ok", codex_status="ok"):
    """Providers carrying only a status (no limit crossings) so the returned notifications
    are purely status-transition alerts."""
    def row(status):
        return {"label": status, "status": status,
                "limits": [{"label": "Session", "percent": 10}] if status == "ok" else []}
    return {"claude": {**row(claude_status), "label": "Claude"}, "codex": {**row(codex_status), "label": "Codex"}}


def _seed_ever_ok(path, *keys):
    path.write_text(json.dumps({"fired": [], "everOk": list(keys)}))


def test_status_notification_fires_once_on_ok_to_bad(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    cfg = {"notificationsEnabled": True}

    assert backend.compute_notifications(_status_providers(claude_status="ok"), cfg) == []

    # ok -> missing-cookies: exactly one status alert for Claude, with a usable payload.
    out = backend.compute_notifications(_status_providers(claude_status="missing-cookies"), cfg)
    assert len(out) == 1
    n = out[0]
    assert n["provider"] == "claude" and n["status"] == "missing-cookies"
    assert n["urgency"] == "normal" and n["title"] and n["body"]


def test_status_notification_no_refire_while_bad(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude")
    cfg = {"notificationsEnabled": True}

    assert len(backend.compute_notifications(_status_providers(claude_status="unauthorized"), cfg)) == 1
    assert backend.compute_notifications(_status_providers(claude_status="unauthorized"), cfg) == []
    # A DIFFERENT bad status with no intervening recovery is still the same episode -> no refire.
    assert backend.compute_notifications(_status_providers(claude_status="api-error"), cfg) == []


def test_status_notification_refires_after_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude")
    cfg = {"notificationsEnabled": True}

    assert len(backend.compute_notifications(_status_providers(claude_status="wallet-locked"), cfg)) == 1
    # Recovers to ok (re-arms), then breaks again -> fires a second time.
    assert backend.compute_notifications(_status_providers(claude_status="ok"), cfg) == []
    again = backend.compute_notifications(_status_providers(claude_status="wallet-locked"), cfg)
    assert len(again) == 1 and again[0]["provider"] == "claude"


def test_status_notification_ambiguous_status_holds_armed_state(tmp_path, monkeypatch):
    # A status that is neither actionable-bad nor healthy (e.g. not-running) HOLDS the armed
    # state: neither fires nor re-arms, so a later return to a bad status does NOT refire.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude")
    cfg = {"notificationsEnabled": True}

    assert len(backend.compute_notifications(_status_providers(claude_status="api-error"), cfg)) == 1
    assert backend.compute_notifications(_status_providers(claude_status="not-running"), cfg) == []
    assert backend.compute_notifications(_status_providers(claude_status="api-error"), cfg) == []


def test_status_notification_fires_on_generic_error(tmp_path, monkeypatch):
    """Defensive backstop: status='error' also triggers status notifications."""
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude")
    cfg = {"notificationsEnabled": True}
    notifs = backend.compute_notifications(_status_providers(claude_status="error"), cfg)
    assert len(notifs) == 1
    assert notifs[0]["provider"] == "claude"
    assert notifs[0]["status"] == "error"


def test_status_notification_disabled_tracks_but_emits_nothing(tmp_path, monkeypatch):
    # Notifications off: no emit, but the armed-set still tracks the transition so a later
    # enable doesn't replay it (mirrors the usage/budget behaviour).
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude")
    assert backend.compute_notifications(_status_providers(claude_status="timeout"),
                                         {"notificationsEnabled": False}) == []
    assert backend.compute_notifications(_status_providers(claude_status="timeout"),
                                         {"notificationsEnabled": True}) == []


def test_status_keys_disjoint_from_usage_keys(tmp_path, monkeypatch):
    # A usage crossing AND a status transition in the same run must both fire without
    # colliding in the shared armed-set (namespaces "status|<prov>" vs "<prov>|<label>|t").
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "codex")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90]}
    providers = {
        "claude": {"label": "Claude", "status": "ok",
                   "limits": [{"label": "Session", "percent": 95}]},
        "codex": {"label": "Codex", "status": "unauthorized", "limits": []},  # status transition
    }
    out = backend.compute_notifications(providers, cfg)
    usage = [n for n in out if n.get("label") == "Session"]
    status = [n for n in out if n.get("status") == "unauthorized"]
    assert len(usage) == 1 and usage[0]["provider"] == "claude"
    assert len(status) == 1 and status[0]["provider"] == "codex"


def test_status_alert_waits_for_a_first_good_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "snap.json")
    cfg = {"notificationsEnabled": True}
    # Never worked: broken from the start raises nothing, however often it is seen.
    assert backend.compute_notifications(_status_providers(claude_status="missing-cookies"), cfg) == []
    assert backend.compute_notifications(_status_providers(claude_status="api-error"), cfg) == []
    assert backend.never_worked_providers(_status_providers(claude_status="api-error")) == ["claude"]
    # One good reading, then a failure: alerts, and the provider leaves the never-worked list.
    assert backend.compute_notifications(_status_providers(claude_status="ok"), cfg) == []
    assert backend.never_worked_providers(_status_providers(claude_status="api-error")) == []
    out = backend.compute_notifications(_status_providers(claude_status="unauthorized"), cfg)
    assert [n["provider"] for n in out] == ["claude"]
    # Usage-threshold alerts never depended on the set.
    fresh = {"claude": {"label": "Claude", "status": "api-error",
                        "limits": [{"label": "Session", "percent": 95}]}}
    (tmp_path / "n.json").unlink()
    assert any(n.get("threshold") == 90 for n in backend.compute_notifications(fresh, cfg))


def test_stale_or_empty_ok_is_not_a_live_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "snap.json")
    cfg = {"notificationsEnabled": True}
    carried = {"claude": {"label": "Claude", "status": "ok",
                          "limits": [{"label": "Session", "percent": 10, "stale": True}]}}
    backend.compute_notifications(carried, cfg)
    assert backend.never_worked_providers(carried) == ["claude"]


def test_legacy_notify_state_seeds_ever_ok_from_snapshot_and_alerts(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "snap.json")
    cfg = {"notificationsEnabled": True}
    (tmp_path / "n.json").write_text(json.dumps({"fired": ["status|gemini"]}))
    (tmp_path / "snap.json").write_text(json.dumps(
        {"providers": {"claude": _status_providers()["claude"]}}))
    providers = {**_status_providers(claude_status="unauthorized"),
                 "gemini": {"label": "Gemini", "status": "ok", "limits": []},
                 "codex": {"label": "Codex", "status": "api-error", "limits": []}}
    out = backend.compute_notifications(providers, cfg)
    # claude worked per the snapshot -> alerts; codex never did -> silent.
    assert [n["provider"] for n in out] == ["claude"]
    state = json.loads((tmp_path / "n.json").read_text())
    assert state["everOk"] == ["claude", "gemini"] and "status|gemini" not in state["fired"]


def _multi_status_providers(statuses: dict[str, str], labels: dict[str, str] | None = None):
    label_map = labels or {
        "claude": "Claude",
        "codex": "Codex",
        "gemini": "Gemini",
        "antigravity": "Antigravity",
        "grok": "Grok",
    }
    out = {}
    for key, status in statuses.items():
        out[key] = {
            "label": label_map.get(key, key.title()),
            "status": status,
            "limits": [{"label": "Session", "percent": 10}] if status == "ok" else [],
        }
    return out


def test_status_notification_coalesces_multi_provider_wallet_locked_and_rearms(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude", "codex", "gemini")
    cfg = {"notificationsEnabled": True}

    locked = _multi_status_providers({
        "claude": "wallet-locked",
        "codex": "wallet-locked",
        "gemini": "wallet-locked",
    })
    out = backend.compute_notifications(locked, cfg)
    assert len(out) == 1
    n = out[0]
    assert n["kind"] == "status"
    assert n["status"] == "wallet-locked"
    assert n["providerLabels"] == ["Claude", "Codex", "Gemini"]
    assert n["providers"] == ["claude", "codex", "gemini"]
    assert n["title"] and "Claude, Codex, Gemini" in n["body"]

    # All three per-provider status keys are armed in notify_state.json.
    state = json.loads((tmp_path / "n.json").read_text())
    assert {"status|claude", "status|codex", "status|gemini"}.issubset(set(state["fired"]))

    # Stay locked -> no refire.
    assert backend.compute_notifications(locked, cfg) == []

    # Recover all three to ok -> re-arms all three, then lock again -> one grouped alert.
    recovered = _multi_status_providers({"claude": "ok", "codex": "ok", "gemini": "ok"})
    assert backend.compute_notifications(recovered, cfg) == []
    state = json.loads((tmp_path / "n.json").read_text())
    assert not ({"status|claude", "status|codex", "status|gemini"} & set(state["fired"]))

    again = backend.compute_notifications(locked, cfg)
    assert len(again) == 1
    assert again[0]["kind"] == "status"
    assert again[0]["status"] == "wallet-locked"
    assert again[0]["providerLabels"] == ["Claude", "Codex", "Gemini"]


def test_status_notification_partial_recovery_and_relock(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude", "codex", "gemini")
    cfg = {"notificationsEnabled": True}

    all_locked = _multi_status_providers({
        "claude": "wallet-locked",
        "codex": "wallet-locked",
        "gemini": "wallet-locked",
    })
    assert len(backend.compute_notifications(all_locked, cfg)) == 1

    # Only claude recovers; codex and gemini remain locked.
    partial_ok = _multi_status_providers({
        "claude": "ok",
        "codex": "wallet-locked",
        "gemini": "wallet-locked",
    })
    assert backend.compute_notifications(partial_ok, cfg) == []

    # claude locks again alone while codex and gemini are still armed -> single-provider alert.
    relocked = backend.compute_notifications(all_locked, cfg)
    assert len(relocked) == 1
    assert relocked[0]["provider"] == "claude"
    assert relocked[0]["providerLabel"] == "Claude"
    assert relocked[0]["status"] == "wallet-locked"
    assert "providerLabels" not in relocked[0]

    # Two providers recover and lock together while gemini stays armed -> grouped alert of those two.
    two_ok = _multi_status_providers({
        "claude": "ok",
        "codex": "ok",
        "gemini": "wallet-locked",
    })
    assert backend.compute_notifications(two_ok, cfg) == []
    two_relocked = backend.compute_notifications(all_locked, cfg)
    assert len(two_relocked) == 1
    assert two_relocked[0]["providerLabels"] == ["Claude", "Codex"]


def test_status_notification_coalesces_wallet_state_unknown_separately(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude", "codex")
    cfg = {"notificationsEnabled": True}

    out = backend.compute_notifications(
        _multi_status_providers({"claude": "wallet-state-unknown", "codex": "wallet-state-unknown"}),
        cfg,
    )
    assert len(out) == 1
    assert out[0]["kind"] == "status"
    assert out[0]["status"] == "wallet-state-unknown"
    assert out[0]["providerLabels"] == ["Claude", "Codex"]
    assert "Claude, Codex" in out[0]["body"]


def test_status_notification_coalesces_multi_provider_outages(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude", "codex", "gemini")
    cfg = {"notificationsEnabled": True}

    # Mixed timeout + api-error + error -> one grouped outage alert.
    mixed = _multi_status_providers({
        "claude": "timeout",
        "codex": "api-error",
        "gemini": "error",
    })
    out = backend.compute_notifications(mixed, cfg)
    assert len(out) == 1
    assert out[0]["kind"] == "status"
    assert out[0]["status"] == "api-error"
    assert out[0]["providerLabels"] == ["Claude", "Codex", "Gemini"]
    assert "Claude, Codex, Gemini" in out[0]["body"]

    # Recover all three, then all timeout -> one grouped timeout outage alert.
    assert backend.compute_notifications(
        _multi_status_providers({"claude": "ok", "codex": "ok", "gemini": "ok"}), cfg
    ) == []
    all_timeout = _multi_status_providers({
        "claude": "timeout",
        "codex": "timeout",
        "gemini": "timeout",
    })
    out_timeout = backend.compute_notifications(all_timeout, cfg)
    assert len(out_timeout) == 1
    assert out_timeout[0]["kind"] == "status"
    assert out_timeout[0]["status"] == "timeout"
    assert out_timeout[0]["providerLabels"] == ["Claude", "Codex", "Gemini"]
    assert "Claude, Codex, Gemini" in out_timeout[0]["body"]


def test_status_notification_keeps_missing_cookies_and_unauthorized_individual(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude", "codex", "gemini", "grok")
    cfg = {"notificationsEnabled": True}

    out = backend.compute_notifications(
        _multi_status_providers({
            "claude": "missing-cookies",
            "codex": "missing-cookies",
            "gemini": "unauthorized",
            "grok": "unauthorized",
        }),
        cfg,
    )
    assert [(n["provider"], n["status"]) for n in out] == [
        ("claude", "missing-cookies"),
        ("codex", "missing-cookies"),
        ("gemini", "unauthorized"),
        ("grok", "unauthorized"),
    ]
    assert all("providerLabels" not in n for n in out)


def test_status_notification_single_provider_keeps_existing_payload_shape(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude", "codex")
    cfg = {"notificationsEnabled": True}

    wallet_out = backend.compute_notifications(
        _multi_status_providers({"claude": "wallet-locked", "codex": "ok"}), cfg
    )
    assert len(wallet_out) == 1
    assert wallet_out[0] == backend._status_notification(
        "claude", "Claude", "wallet-locked", {"label": "Claude", "status": "wallet-locked", "limits": []}
    )

    timeout_out = backend.compute_notifications(
        _multi_status_providers({"claude": "wallet-locked", "codex": "timeout"}), cfg
    )
    assert len(timeout_out) == 1
    assert timeout_out[0] == backend._status_notification(
        "codex", "Codex", "timeout", {"label": "Codex", "status": "timeout", "limits": []}
    )


def test_status_notification_coalescing_preserves_muted_and_never_worked_filters(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    _seed_ever_ok(tmp_path / "n.json", "claude", "codex")  # gemini never worked
    cfg = {"notificationsEnabled": True, "mutedProviders": ["codex"]}

    out = backend.compute_notifications(
        _multi_status_providers({
            "claude": "wallet-locked",
            "codex": "wallet-locked",   # muted
            "gemini": "wallet-locked",  # never worked
        }),
        cfg,
    )
    # Only claude is eligible -> single-provider alert, not grouped.
    assert len(out) == 1
    assert out[0]["provider"] == "claude"
    assert "providerLabels" not in out[0]


# --- Monthly cost-budget alerts ---------------------------------------------

def _cost_providers(*mtd_costs_per_provider):
    """Providers carrying a costSummary with calendar-month buckets. Each arg is a list
    of bucket dicts {inMonth, cost} for one provider."""
    out = {}
    for i, buckets in enumerate(mtd_costs_per_provider):
        out[f"p{i}"] = {"label": f"P{i}", "limits": [], "costSummary": {"monthlyTokenUsage": buckets}}
    return out


def test_all_ai_mtd_sums_inmonth_buckets_only_not_cost30d():
    # MTD = sum of inMonth bucket costs across providers; leading/trailing out-of-month
    # blanks are excluded, and the trailing-30-day cost30d is deliberately NOT used.
    providers = {
        "claude": {"costSummary": {
            "monthlyTokenUsage": [
                {"inMonth": True, "cost": 5.0}, {"inMonth": True, "cost": 3.0},
                {"inMonth": False, "cost": 99.0},
            ],
            "cost30d": 1000.0,  # must NOT leak into the month-to-date figure
        }},
        "codex": {"costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 2.0}]}},
        "gemini": {"status": "ok"},
    }
    assert backend.all_ai_month_to_date_cost(providers) == 10.0
    assert backend.all_ai_month_to_date_cost({}) == 0.0


def test_budget_alert_fires_dedupes_rearms(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    # Day 1 of the month: the calendar-pace projection equals month-to-date, so only real spend crosses.
    day1 = time.strptime("2026-01-01", "%Y-%m-%d")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100], "monthlyBudget": 100.0}

    # $85 of $100 = 85% -> crosses 80 (warn), not 100.
    p85 = _cost_providers([{"inMonth": True, "cost": 85.0}])
    first = [n for n in backend.compute_notifications(p85, cfg, now=day1) if n["provider"] == "all"]
    assert len(first) == 1 and first[0]["threshold"] == 80 and first[0]["urgency"] == "normal"
    assert first[0]["label"] == "Monthly budget"

    assert [n for n in backend.compute_notifications(p85, cfg, now=day1) if n["provider"] == "all"] == []

    # Over budget -> 100 fires critical (highest crossed only, not 80 again).
    p120 = _cost_providers([{"inMonth": True, "cost": 120.0}])
    over = [n for n in backend.compute_notifications(p120, cfg, now=day1) if n["provider"] == "all"]
    assert len(over) == 1 and over[0]["threshold"] == 100 and over[0]["urgency"] == "critical"

    # Drop below 80 (re-arm), then cross 80 again -> re-fires.
    backend.compute_notifications(_cost_providers([{"inMonth": True, "cost": 10.0}]), cfg, now=day1)
    again = [n for n in backend.compute_notifications(p85, cfg, now=day1) if n["provider"] == "all"]
    assert len(again) == 1 and again[0]["threshold"] == 80


def test_budget_alert_off_when_no_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    huge = _cost_providers([{"inMonth": True, "cost": 999.0}])
    assert [n for n in backend.compute_notifications(huge, {"notificationsEnabled": True}) if n["provider"] == "all"] == []
    assert [n for n in backend.compute_notifications(huge, {"notificationsEnabled": True, "monthlyBudget": 0}) if n["provider"] == "all"] == []


def test_budget_keys_disjoint_from_usage_keys(tmp_path, monkeypatch):
    # A usage crossing AND a budget crossing in the same run must both fire and not
    # collide in the shared armed-set (namespaces "<prov>|<label>|t" vs "budget|all|t").
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "all_ai_projected_month_cost", lambda *a, **k: 0.0)
    providers = {"claude": {"label": "Claude",
                            "limits": [{"label": "Session", "percent": 95}],
                            "costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 100.0}]}}}
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90], "monthlyBudget": 100.0}
    out = backend.compute_notifications(providers, cfg)
    provs = {n["provider"] for n in out}
    assert "claude" in provs and "all" in provs


def test_projected_month_cost_calendar_pace():
    import time as _time
    # Day 9 of a 30-day month: $45 mtd projects to 45/9*30 = $150.
    lt = _time.struct_time((2026, 6, 9, 12, 0, 0, 0, 0, 0))
    p = _cost_providers([{"inMonth": True, "cost": 45.0}])
    assert backend.all_ai_projected_month_cost(p, lt) == 150.0
    # Before day 3 the projection is left at mtd (day-1/2 extrapolation is wild).
    lt2 = _time.struct_time((2026, 6, 2, 12, 0, 0, 0, 0, 0))
    assert backend.all_ai_projected_month_cost(p, lt2) == 45.0


def test_budget_projected_alert_fires_once_and_dedupes(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "all_ai_projected_month_cost", lambda *a, **k: 150.0)
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100], "monthlyBudget": 100.0}
    # mtd $50 (under budget, no real-spend crossing) but projected $150 -> on-pace alert.
    p = _cost_providers([{"inMonth": True, "cost": 50.0}])
    out = [n for n in backend.compute_notifications(p, cfg) if n["provider"] == "all"]
    assert len(out) == 1 and "on pace" in out[0]["title"]
    # Same state -> de-duped.
    assert [n for n in backend.compute_notifications(p, cfg) if n["provider"] == "all"] == []


def test_budget_projected_rearms_below_95pct(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    proj = {"v": 150.0}
    monkeypatch.setattr(backend, "all_ai_projected_month_cost", lambda *a, **k: proj["v"])
    cfg = {"notificationsEnabled": True, "notificationThresholds": [100], "monthlyBudget": 100.0}
    p = _cost_providers([{"inMonth": True, "cost": 50.0}])
    assert any("on pace" in n["title"] for n in backend.compute_notifications(p, cfg))
    # Projection drifting to 96% does NOT re-arm (hysteresis holds the armed state).
    proj["v"] = 96.0
    assert not any("on pace" in n["title"] for n in backend.compute_notifications(p, cfg))
    # Drop below 95% -> re-arm; climb back over budget -> fires again.
    proj["v"] = 90.0
    backend.compute_notifications(p, cfg)
    proj["v"] = 150.0
    assert any("on pace" in n["title"] for n in backend.compute_notifications(p, cfg))


def test_budget_projected_suppressed_when_mtd_over_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "all_ai_projected_month_cost", lambda *a, **k: 300.0)
    cfg = {"notificationsEnabled": True, "notificationThresholds": [100], "monthlyBudget": 100.0}
    # Already over budget -> the real-spend 100% alert owns it; no separate on-pace alert.
    p = _cost_providers([{"inMonth": True, "cost": 130.0}])
    out = [n for n in backend.compute_notifications(p, cfg) if n["provider"] == "all"]
    assert len(out) == 1 and "reached" in out[0]["title"]
    assert not any("on pace" in n["title"] for n in out)


def test_budget_projected_tracks_while_disabled(tmp_path, monkeypatch):
    # Armed-set must track the projected crossing even while notifications are disabled,
    # so a later enable doesn't replay it.
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "all_ai_projected_month_cost", lambda *a, **k: 150.0)
    p = _cost_providers([{"inMonth": True, "cost": 50.0}])
    off = {"notificationsEnabled": False, "notificationThresholds": [100], "monthlyBudget": 100.0}
    assert backend.compute_notifications(p, off) == []
    on = {"notificationsEnabled": True, "notificationThresholds": [100], "monthlyBudget": 100.0}
    assert not any("on pace" in n["title"] for n in backend.compute_notifications(p, on))


def test_update_config_values_monthly_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    assert backend.public_config({})["monthlyBudget"] == 0
    assert backend.update_config_values({"monthlyBudget": 150.0})["monthlyBudget"] == 150.0
    assert backend.update_config_values({"monthlyBudget": "nonsense"})["monthlyBudget"] == 150.0  # garbage ignored
    assert backend.update_config_values({"monthlyBudget": -5})["monthlyBudget"] == 150.0          # out-of-range ignored
    assert backend.update_config_values({"monthlyBudget": 0})["monthlyBudget"] == 0.0             # 0 disables (valid)
    # A free-entry (non-preset) budget round-trips intact — the backend already
    # accepts any float 0..1e6, so the custom-value UI needs no backend change.
    assert backend.update_config_values({"monthlyBudget": 137.5})["monthlyBudget"] == 137.5


def test_update_config_values_custom_thresholds_roundtrip(tmp_path, monkeypatch):
    # An arbitrary custom threshold list (not the 80/90/100 presets) round-trips,
    # deduped + sorted, with out-of-range values dropped.
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    out = backend.update_config_values({"notificationThresholds": [55, 73, 55, 120, 0, 99]})
    assert out["notificationThresholds"] == [55, 73, 99]  # dedup+sort; 120 and 0 out of (0,100]


# --- Weekly alerts, muted providers, actionUrl ----------

def test_weekly_alert_respects_notification_thresholds(tmp_path, monkeypatch):
    """Weekly windows are gated by notificationThresholds: silent at 85% when 80 is absent,
    single alert at 80 when 80 is enabled, de-duped across resetAt drift, held in the
    hysteresis band, and re-armed on reset."""
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")

    def providers(pct, reset_at):
        return {"claude": {"label": "Claude", "limits": [
            {"label": "Weekly", "percent": pct, "resetAt": reset_at, "windowMinutes": 10080},
        ]}}

    # Default thresholds [90, 100]: crossing 80% is silent.
    cfg_default = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}
    assert backend.compute_notifications(providers(85, "2026-07-10T00:00:00Z"), cfg_default) == []

    # With 80 enabled: below 80 -> nothing.
    cfg = {"notificationsEnabled": True, "notificationThresholds": [80, 90, 100]}
    assert backend.compute_notifications(providers(60, "2026-07-10T00:00:00Z"), cfg) == []
    # Cross 80 -> exactly one alert with threshold == 80 (no double fire).
    first = backend.compute_notifications(providers(85, "2026-07-10T00:00:00Z"), cfg)
    assert len(first) == 1
    assert first[0]["threshold"] == 80 and first[0]["provider"] == "claude"
    # Still over, resetAt drifted (server recomputes it each fetch) -> de-duped.
    assert backend.compute_notifications(providers(88, "2026-07-10T00:00:00.181518Z"), cfg) == []
    # Dip into the hysteresis band [70, 80) -> stays armed, no re-fire on the way back up.
    assert backend.compute_notifications(providers(75, "2026-07-10T00:00:00Z"), cfg) == []
    assert backend.compute_notifications(providers(85, "2026-07-10T00:00:00Z"), cfg) == []
    # Window resets (usage falls below 70), climbs past 80 again -> re-fires once.
    assert backend.compute_notifications(providers(3, "2026-07-17T00:00:00Z"), cfg) == []
    again = backend.compute_notifications(providers(85, "2026-07-17T00:00:00Z"), cfg)
    assert len(again) == 1
    assert again[0]["threshold"] == 80 and again[0]["provider"] == "claude"


def test_weekly_alert_jump_emits_only_highest_threshold(tmp_path, monkeypatch):
    """Jumping from 70% to 95% emits one notification at 95%, not separate 80/90/95 alerts."""
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [80, 90, 95, 100]}
    provs = {"claude": {"label": "Claude", "limits": [
        {"label": "Weekly", "percent": 95, "windowMinutes": 10080},
    ]}}
    out = backend.compute_notifications(provs, cfg)
    assert len(out) == 1
    assert out[0]["threshold"] == 95


def test_weekly_alert_prunes_old_resetat_keys(tmp_path, monkeypatch):
    """Old resetAt-keyed weekly80 entries are pruned from notify_state.json."""
    state = tmp_path / "notify_state.json"
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", state)
    state.write_text(json.dumps({"fired": ["weekly80|claude|2026-07-09T19:59:59.573816+00:00"]}))
    provs = {"claude": {"label": "Claude", "limits": [
        {"label": "Weekly", "percent": 85, "resetAt": "2026-07-09T20:00:00Z", "windowMinutes": 10080},
    ]}}
    # Without 80 enabled: pruned and silent.
    assert backend.compute_notifications(provs, {"notificationsEnabled": True, "notificationThresholds": [90, 100]}) == []
    assert json.loads(state.read_text())["fired"] == []
    # With 80 enabled: pruned, fires once under the unified key, then silent.
    state.write_text(json.dumps({"fired": ["weekly80|claude|2026-07-09T19:59:59.573816+00:00"]}))
    cfg80 = {"notificationsEnabled": True, "notificationThresholds": [80, 90, 100]}
    first = backend.compute_notifications(provs, cfg80)
    assert len(first) == 1 and first[0]["threshold"] == 80
    assert set(json.loads(state.read_text())["fired"]) == {"claude|Weekly|80"}
    assert backend.compute_notifications(provs, cfg80) == []


def test_weekly_alert_migrates_legacy_weekly80_keys(tmp_path, monkeypatch):
    """Legacy weekly80 armed keys migrate to {pkey}|{lane}|80 without re-firing on upgrade,
    and are pruned when 80 is not in notificationThresholds."""
    state = tmp_path / "notify_state.json"
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", state)
    cfg80 = {"notificationsEnabled": True, "notificationThresholds": [80, 90, 100]}

    # Standard weekly key migration (no window suffix).
    state.write_text(json.dumps({"fired": ["weekly80|claude|Weekly"]}))
    claude_provs = {"claude": {"label": "Claude", "limits": [
        {"label": "Weekly", "percent": 85, "windowMinutes": 10080},
    ]}}
    assert backend.compute_notifications(claude_provs, cfg80) == []
    assert set(json.loads(state.read_text())["fired"]) == {"claude|Weekly|80"}

    # Windowed and window-less legacy weekly80 keys for shared-label lanes:
    # migrates only the weekly lane and never suppresses the 5h lane.
    ag_provs = {"antigravity": {"label": "Antigravity", "status": "ok", "limits": [
        {"label": "Gemini", "window": "5h", "percent": 85},
        {"label": "Gemini", "window": "weekly", "percent": 85},
    ]}}
    for legacy_key in ("weekly80|antigravity|Gemini|weekly", "weekly80|antigravity|Gemini"):
        state.write_text(json.dumps({"fired": [legacy_key]}))
        out = backend.compute_notifications(ag_provs, cfg80)
        assert len(out) == 1
        assert out[0]["provider"] == "antigravity" and out[0]["threshold"] == 80
        assert set(json.loads(state.read_text())["fired"]) == {
            "antigravity|Gemini|5h|80",
            "antigravity|Gemini|weekly|80",
        }

    # When 80 is disabled, legacy weekly80 key is pruned without arming |80.
    state.write_text(json.dumps({"fired": ["weekly80|claude|Weekly"]}))
    assert backend.compute_notifications(claude_provs, {"notificationsEnabled": True, "notificationThresholds": [90, 100]}) == []
    assert json.loads(state.read_text())["fired"] == []


def test_muted_provider_raises_no_notifications(tmp_path, monkeypatch):
    """A muted provider fires no status OR usage notifications."""
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "notify_state.json")
    provs = {"codex": {"label": "Codex", "status": "unauthorized",
                       "limits": [{"label": "Session", "percent": 100}]}}
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100],
           "mutedProviders": ["codex"]}
    assert backend.compute_notifications(provs, cfg) == []
    # Same provider, not muted -> it DOES notify (status + usage).
    cfg_unmuted = {**cfg, "mutedProviders": []}
    out = backend.compute_notifications(provs, cfg_unmuted)
    assert any(n["provider"] == "codex" for n in out)


def test_update_config_values_muted_providers_whitelist(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "CONFIG_PATH", tmp_path / ".tallybar" / "config.json")
    out = backend.update_config_values({"mutedProviders": ["gemini", "bogus", "claude"]})
    assert out["mutedProviders"] == ["claude", "gemini"]
    assert backend.public_config(out)["mutedProviders"] == ["claude", "gemini"]


def test_public_config_defaults_muted_empty():
    assert backend.public_config({})["mutedProviders"] == []


def test_snapshot_carries_generatedat_timestamp(monkeypatch):
    """The snapshot carries an ISO timestamp used for the staleness stamp."""
    import argparse
    import asyncio
    from providers import antigravity
    # No live language server: its harvest would read the developer's real conversations.
    monkeypatch.setattr(antigravity, "find_antigravity_processes", lambda: [])
    args = argparse.Namespace(timeout=6.0, background=True, no_network=True)
    snap = asyncio.run(backend.build_snapshot(args))
    assert isinstance(snap.get("timestamp"), str) and "T" in snap["timestamp"]


def test_gemini_unauthorized_carries_action_url():
    """Gemini's signed-out path surfaces a sign-in actionUrl."""
    from providers import gemini
    html_signed_out = (
        'cfb2h="build" FdrFJe="sid" '
        'href="https://accounts.google.com/v3/signin/identifier?flow=x"'
    )
    assert gemini._looks_signed_out(html_signed_out, None, "build", "sid")
    url = gemini._extract_signin_url(html_signed_out)
    assert url.startswith("https://accounts.google.com/v3/signin")
    # No URL in the HTML -> Gemini home fallback.
    assert gemini._extract_signin_url("") == gemini.GEMINI_SIGNIN_FALLBACK


def test_budget_alert_not_replayed_after_cost_scan_timeout(tmp_path, monkeypatch):
    """A timed-out cost scan leaves no costSummary, which reads as $0 month-to-date.
    The budget armed-state must HOLD rather than re-arm against that $0, or the
    next good refresh would replay "monthly budget reached"."""
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "all_ai_projected_month_cost", lambda *a, **k: 0.0)
    cfg = {"notificationsEnabled": True, "notificationThresholds": [100], "monthlyBudget": 100.0}
    over = _cost_providers([{"inMonth": True, "cost": 120.0}])
    no_cost = {"p0": {"label": "P0", "limits": []}}

    def budget_alerts(providers, **kw):
        return [n for n in backend.compute_notifications(providers, cfg, **kw) if n["provider"] == "all"]

    assert len(budget_alerts(over)) == 1
    assert budget_alerts(no_cost) == []                     # scan timed out: nothing, and no re-arm
    assert budget_alerts(over) == []                        # next good run: NOT replayed
    # Same with the explicit flag main() passes when diagnostics report a timeout, even if
    # a (carried-forward, stale) costSummary happens to read low.
    low = _cost_providers([{"inMonth": True, "cost": 1.0}])
    assert budget_alerts(low, cost_available=False) == []
    assert budget_alerts(over) == []
    # A genuine drop (month rollover) with cost data present still re-arms normally.
    assert budget_alerts(low) == []
    assert len(budget_alerts(over)) == 1


def test_main_passes_cost_timeout_to_notifications(tmp_path, monkeypatch, capsys):
    """main() must tell compute_notifications when the cost scan timed out."""
    import sys as _sys
    seen = {}

    async def fake_build(args):
        return {"ok": True, "timestamp": "2026-09-22T12:00:00+00:00", "providers": {},
                "diagnostics": {"cost_summary_timeout": True}, "config": {}}

    def fake_notify(providers, config, cost_available=True, prior_providers=None):
        seen["cost_available"] = cost_available
        return []

    monkeypatch.setattr(backend, "build_snapshot", fake_build)
    monkeypatch.setattr(backend, "compute_notifications", fake_notify)
    monkeypatch.setattr(backend, "save_snapshot", lambda s: None)
    monkeypatch.setattr(backend, "load_snapshot", lambda: {})
    monkeypatch.setattr(_sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    assert seen["cost_available"] is False


def test_default_provider_is_a_validated_provider_key():
    assert backend.public_config({})["defaultProvider"] == ""
    assert backend.update_config_values({"defaultProvider": "grok"})["defaultProvider"] == "grok"
    assert backend.public_config(backend.load_config())["defaultProvider"] == "grok"
    assert backend.update_config_values({"defaultProvider": "nonsense"})["defaultProvider"] == "grok"  # ignored
    assert backend.update_config_values({"defaultProvider": ""})["defaultProvider"] == ""             # clears
    assert backend.public_config({"defaultProvider": "bogus"})["defaultProvider"] == ""


def test_main_seeds_legacy_state_from_the_snapshot_cached_before_this_run(tmp_path, monkeypatch, capsys):
    """main() overwrites the cache before the notification pass; the seed must still come from
    the previous one, and the never-worked list must reach the output."""
    import sys as _sys
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "snap.json")
    (tmp_path / "n.json").write_text(json.dumps({"fired": []}))
    backend.save_snapshot({"providers": _status_providers(), "ok": True})
    # codex stays ok so the fresh snapshot has live data and replaces the cache.
    fresh = _status_providers(claude_status="unauthorized", codex_status="ok")

    async def fake_build(args):
        return {"ok": True, "timestamp": "2026-09-22T12:00:00+00:00", "providers": fresh,
                "diagnostics": {}, "config": {"notificationsEnabled": True}}

    monkeypatch.setattr(backend, "build_snapshot", fake_build)
    monkeypatch.setattr(_sys, "argv", ["backend.py", "--once"])
    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert "post_snapshot_error" not in out["diagnostics"]
    assert [n["provider"] for n in out["notifications"]] == ["claude"]
    assert out["diagnostics"]["neverWorked"] == []
    assert json.loads((tmp_path / "snap.json").read_text())["providers"]["claude"]["status"] == "unauthorized"


def test_ever_worked_set_is_kept_with_every_threshold_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    monkeypatch.setattr(backend, "SNAPSHOT_PATH", tmp_path / "snap.json")
    cfg = {"notificationsEnabled": True, "notificationThresholds": [200]}
    assert backend.compute_notifications(_status_providers(), cfg) == []
    assert backend.never_worked_providers(_status_providers(claude_status="api-error")) == []
    # a never-worked provider with no stored set is still reported, not silently dropped
    (tmp_path / "n.json").unlink()
    assert backend.never_worked_providers(_status_providers(claude_status="api-error")) == ["claude"]


def test_default_provider_hidden_tab_falls_back_to_first_enabled_and_keeps_stored_value():
    backend.update_config_values({"providers": ["codex", "claude"], "defaultProvider": "gemini"})
    assert backend.public_config(backend.load_config())["defaultProvider"] == "codex"
    assert backend.load_config()["defaultProvider"] == "gemini"
    backend.update_config_values({"providers": ["codex", "claude", "gemini"]})
    assert backend.public_config(backend.load_config())["defaultProvider"] == "gemini"
    assert backend.public_config({"providers": ["claude"], "defaultProvider": "codex"})["defaultProvider"] == "claude"
    assert backend.public_config({"providers": ["claude"]})["defaultProvider"] == ""


# --- Scoped All-AI budget totals & alert hysteresis -------------------------

def test_scoped_all_ai_costs_exclude_hidden_only_and_keep_muted_providers():
    providers = {
        "claude": {"costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 60.0}]}},
        "codex": {"costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 30.0}]}},
        "gemini": {"costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 20.0}]}},
    }
    cfg = {"providers": ["claude", "codex"], "mutedProviders": ["codex"]}
    assert set(backend.scoped_providers(providers, cfg).keys()) == {"claude", "codex"}
    assert backend.all_ai_month_to_date_cost(providers, cfg) == 90.0
    lt = time.struct_time((2026, 6, 15, 12, 0, 0, 0, 0, 0))
    assert backend.all_ai_projected_month_cost(providers, lt, cfg) == 180.0
    # Unscoped calls remain backwards-compatible and sum all providers.
    assert backend.all_ai_month_to_date_cost(providers) == 110.0


def test_budget_notifications_include_muted_visible_providers_and_exclude_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    day10 = time.strptime("2026-06-10", "%Y-%m-%d")
    providers = {
        "claude": {"label": "Claude", "status": "ok", "limits": [],
                   "costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 20.0}]}},
        "codex": {"label": "Codex", "status": "unauthorized",
                  "limits": [{"label": "Session", "percent": 100}],
                  "costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 90.0}]}},
        "gemini": {"label": "Gemini", "status": "ok", "limits": [],
                   "costSummary": {"monthlyTokenUsage": [{"inMonth": True, "cost": 90.0}]}},
    }
    # Gemini is hidden: only Claude ($20) is visible -> neither real-spend (80/100)
    # nor projected ($60 < $100) budget alerts fire.
    cfg_hidden = {
        "notificationsEnabled": True,
        "monthlyBudget": 100.0,
        "providers": ["claude"],
        "mutedProviders": [],
    }
    assert [n for n in backend.compute_notifications(providers, cfg_hidden, now=day10) if n["provider"] == "all"] == []

    # Codex is visible AND muted: its per-provider status/usage alerts stay silenced,
    # while its spend ($90) counts with Claude ($20) -> $110 triggers the 100% budget alert.
    cfg_muted = {
        "notificationsEnabled": True,
        "notificationThresholds": [90, 100],
        "monthlyBudget": 100.0,
        "providers": ["claude", "codex"],
        "mutedProviders": ["codex"],
    }
    out = backend.compute_notifications(providers, cfg_muted, now=day10)
    assert [n for n in out if n["provider"] == "codex"] == []
    budget_alerts = [n for n in out if n["provider"] == "all"]
    assert len(budget_alerts) == 1 and budget_alerts[0]["threshold"] == 100 and budget_alerts[0]["urgency"] == "critical"


def test_budget_alert_hysteresis_holds_in_5_point_rearm_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", tmp_path / "n.json")
    day1 = time.strptime("2026-01-01", "%Y-%m-%d")
    cfg = {"notificationsEnabled": True, "monthlyBudget": 100.0}

    def run(mtd):
        p = _cost_providers([{"inMonth": True, "cost": mtd}])
        return [n for n in backend.compute_notifications(p, cfg, now=day1) if n["provider"] == "all"]

    # Cross 80% -> fires once.
    assert [n["threshold"] for n in run(81.0)] == [80]
    # Dip into [75, 80) hysteresis band -> stays armed, no re-fire on climb back to 81%.
    assert run(76.0) == []
    assert run(81.0) == []
    # Drop below 75% (80 - 5) -> re-arms; next crossing of 80% fires again.
    assert run(74.0) == []
    assert [n["threshold"] for n in run(82.0)] == [80]

    # Cross 100% -> fires critical.
    assert [n["threshold"] for n in run(101.0)] == [100]
    # Dip into [95, 100) hysteresis band -> stays armed, no re-fire on climb back to 101%.
    assert run(96.0) == []
    assert run(101.0) == []
    # Drop below 95% (100 - 5) -> re-arms 100% (while 80% stays armed); climb to 101% re-fires 100%.
    assert run(94.0) == []
    assert [n["threshold"] for n in run(101.0)] == [100]


# --- Quota-reset alerts -----------------------------------------------------

def test_quota_reset_arms_at_100_even_without_100_threshold_and_fires_once(tmp_path, monkeypatch):
    state_path = tmp_path / "notify_state.json"
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", state_path)
    # 100% is NOT in notificationThresholds, yet reaching 100% must still arm the depleted key.
    cfg = {"notificationsEnabled": True, "notificationThresholds": [80, 90]}

    def live_codex(pct):
        return {"codex": {"label": "Codex", "status": "ok",
                          "limits": [{"label": "Session", "percent": pct}]}}

    first = backend.compute_notifications(live_codex(100), cfg)
    assert [n["kind"] for n in first] == ["usage-threshold"]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "depleted|codex|Session" in state["fired"]

    # Staying at 100% emits nothing.
    assert backend.compute_notifications(live_codex(100), cfg) == []

    # First live refresh at or below _RESET_RECOVERY_MAX_PCT emits one quota-reset alert and disarms.
    reset_out = backend.compute_notifications(live_codex(5), cfg)
    assert len(reset_out) == 1
    n = reset_out[0]
    assert n["kind"] == "quota-reset"
    assert n["provider"] == "codex"
    assert n["providerLabel"] == "Codex"
    assert n["label"] == "Session"
    assert n["percent"] == 5.0
    assert n["urgency"] == "normal"
    assert "quota reset" in n["title"]
    state_after = json.loads(state_path.read_text(encoding="utf-8"))
    assert "depleted|codex|Session" not in state_after["fired"]

    # Subsequent low refreshes do not re-emit.
    assert backend.compute_notifications(live_codex(0), cfg) == []


def test_quota_reset_holds_on_rolling_dip_stale_or_timeout(tmp_path, monkeypatch):
    state_path = tmp_path / "notify_state.json"
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", state_path)
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    def live(pct):
        return {"claude": {"label": "Claude", "status": "ok",
                           "limits": [{"label": "Session", "percent": pct}]}}

    backend.compute_notifications(live(100), cfg)
    assert "depleted|claude|Session" in json.loads(state_path.read_text())["fired"]

    # Rolling-window dip (95%, 85%, 25%): no reset alert, depleted key stays armed.
    for dip in (95, 85, 25):
        assert backend.compute_notifications(live(dip), cfg) == []
        assert "depleted|claude|Session" in json.loads(state_path.read_text())["fired"]

    # Stale provider reading at 0%: no reset alert, depleted key stays armed.
    stale_prov = {"claude": {"label": "Claude", "status": "ok", "stale": True,
                             "limits": [{"label": "Session", "percent": 0}]}}
    assert backend.compute_notifications(stale_prov, cfg) == []
    assert "depleted|claude|Session" in json.loads(state_path.read_text())["fired"]

    # Stale limit lane at 0%: no reset alert, depleted key stays armed.
    stale_lim = {"claude": {"label": "Claude", "status": "ok",
                            "limits": [{"label": "Session", "percent": 0, "stale": True}]}}
    assert backend.compute_notifications(stale_lim, cfg) == []
    assert "depleted|claude|Session" in json.loads(state_path.read_text())["fired"]

    # Provider timeout (empty limits): no reset alert, depleted key stays armed.
    timeout_prov = {"claude": {"label": "Claude", "status": "timeout", "limits": []}}
    reset_notifs = [n for n in backend.compute_notifications(timeout_prov, cfg) if n["kind"] == "quota-reset"]
    assert reset_notifs == []
    assert "depleted|claude|Session" in json.loads(state_path.read_text())["fired"]

    # Genuine live reset to 0% now fires once.
    out = backend.compute_notifications(live(0), cfg)
    assert [n["kind"] for n in out] == ["quota-reset"]
    assert "depleted|claude|Session" not in json.loads(state_path.read_text())["fired"]


def test_quota_reset_holds_when_muted_or_hidden_and_skips_extra_usage(tmp_path, monkeypatch):
    state_path = tmp_path / "notify_state.json"
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", state_path)
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    provs_100 = {
        "claude": {"label": "Claude", "status": "ok", "limits": [
            {"label": "Session", "percent": 100},
            {"label": "Extra usage", "percent": 100, "isExtraUsage": True},
        ]},
    }
    backend.compute_notifications(provs_100, cfg)
    fired = json.loads(state_path.read_text())["fired"]
    assert "depleted|claude|Session" in fired
    assert "depleted|claude|Extra usage" not in fired

    provs_0 = {
        "claude": {"label": "Claude", "status": "ok", "limits": [
            {"label": "Session", "percent": 0},
            {"label": "Extra usage", "percent": 0, "isExtraUsage": True},
        ]},
    }
    # Muted provider holds depleted key untouched.
    assert backend.compute_notifications(provs_0, {**cfg, "mutedProviders": ["claude"]}) == []
    assert "depleted|claude|Session" in json.loads(state_path.read_text())["fired"]

    # Hidden provider holds depleted key untouched.
    assert backend.compute_notifications(provs_0, {**cfg, "providers": ["codex"]}) == []
    assert "depleted|claude|Session" in json.loads(state_path.read_text())["fired"]


def test_quota_reset_disabled_tracks_state_without_replay(tmp_path, monkeypatch):
    state_path = tmp_path / "notify_state.json"
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", state_path)

    def live(pct):
        return {"codex": {"label": "Codex", "status": "ok",
                          "limits": [{"label": "Session", "percent": pct}]}}

    cfg_off = {"notificationsEnabled": True, "resetAlertsEnabled": False, "notificationThresholds": [90, 100]}
    cfg_on = {"notificationsEnabled": True, "resetAlertsEnabled": True, "notificationThresholds": [90, 100]}

    # Hit 100% while reset alerts are off -> depleted key is still armed.
    backend.compute_notifications(live(100), cfg_off)
    assert "depleted|codex|Session" in json.loads(state_path.read_text())["fired"]

    # Reset to 0% while reset alerts are off -> suppressed, and depleted key is disarmed.
    assert backend.compute_notifications(live(0), cfg_off) == []
    assert "depleted|codex|Session" not in json.loads(state_path.read_text())["fired"]

    # Re-enabling reset alerts does NOT replay the past reset.
    assert backend.compute_notifications(live(0), cfg_on) == []

    # Same when notificationsEnabled itself is False.
    notif_off = {"notificationsEnabled": False, "resetAlertsEnabled": True, "notificationThresholds": [90, 100]}
    assert backend.compute_notifications(live(100), notif_off) == []
    assert "depleted|codex|Session" in json.loads(state_path.read_text())["fired"]
    assert backend.compute_notifications(live(0), notif_off) == []
    assert "depleted|codex|Session" not in json.loads(state_path.read_text())["fired"]
    assert backend.compute_notifications(live(0), cfg_on) == []


def test_quota_reset_distinguishes_window_lanes(tmp_path, monkeypatch):
    state_path = tmp_path / "notify_state.json"
    monkeypatch.setattr(backend, "NOTIFY_STATE_PATH", state_path)
    cfg = {"notificationsEnabled": True, "notificationThresholds": [90, 100]}

    def ag(five_h, weekly):
        return {"antigravity": {"label": "Antigravity", "status": "ok", "limits": [
            {"label": "Gemini", "window": "5h", "percent": five_h},
            {"label": "Gemini", "window": "weekly", "percent": weekly},
        ]}}

    backend.compute_notifications(ag(100, 100), cfg)
    fired = json.loads(state_path.read_text())["fired"]
    assert "depleted|antigravity|Gemini|5h" in fired
    assert "depleted|antigravity|Gemini|weekly" in fired

    # Only the 5h lane resets; weekly stays armed.
    out = backend.compute_notifications(ag(0, 100), cfg)
    assert len(out) == 1 and out[0]["kind"] == "quota-reset"
    fired_after = json.loads(state_path.read_text())["fired"]
    assert "depleted|antigravity|Gemini|5h" not in fired_after
    assert "depleted|antigravity|Gemini|weekly" in fired_after


def test_token_summary_emits_cost_month_to_date():
    from accounting.buckets import token_summary

    summary = token_summary(
        today_tokens=500,
        month_tokens=2000,
        source="claude-logs",
        today_cost=1.25,
        month_cost=12.5,
        monthly=[
            {"date": "2026-03-31", "inMonth": False, "tokens": 800, "cost": 4.5, "models": []},
            {"date": "2026-04-01", "inMonth": True, "tokens": 600, "cost": 3.25, "models": []},
            {"date": "2026-04-02", "inMonth": True, "tokens": 600, "cost": 4.75, "models": []},
        ],
    )
    assert summary is not None
    assert summary["costMonthToDate"] == 8.0


def test_all_ai_month_to_date_cost_matches_scalar_and_legacy_buckets():
    legacy_providers = {
        "claude": {
            "costSummary": {
                "monthlyTokenUsage": [
                    {"inMonth": False, "cost": 99.0},
                    {"inMonth": True, "cost": 12.25},
                    {"inMonth": True, "cost": 7.75},
                ]
            }
        },
        "codex": {
            "costSummary": {
                "monthlyTokenUsage": [{"inMonth": True, "cost": 5.5}]
            }
        },
    }
    scalar_only_providers = {
        "claude": {"costSummary": {"costMonthToDate": 20.0}},
        "codex": {"costSummary": {"costMonthToDate": 5.5}},
    }
    assert backend.all_ai_month_to_date_cost(scalar_only_providers) == backend.all_ai_month_to_date_cost(legacy_providers)
    assert backend.all_ai_month_to_date_cost(scalar_only_providers) == 25.5
    # Non-finite or boolean costMonthToDate falls back to monthlyTokenUsage.
    fallback_providers = {
        "claude": {
            "costSummary": {
                "costMonthToDate": float("nan"),
                "monthlyTokenUsage": [{"inMonth": True, "cost": 11.0}],
            }
        },
        "codex": {
            "costSummary": {
                "costMonthToDate": True,
                "monthlyTokenUsage": [{"inMonth": True, "cost": 4.0}],
            }
        },
    }
    assert backend.all_ai_month_to_date_cost(fallback_providers) == 15.0


