"""Monthly cost-rollup archive.

Drives the REAL loader/saver/lock/change-gate (not mocks) so a regression that drops the
.bak recovery, the change-gate, or the past-month freeze fails here instead of silently.
The archive must survive the 35-day Antigravity ledger prune (past months freeze once
written) and follow the same atomic-0600 + .bak + never-load-into-empty discipline.
"""

import datetime as dt
import json
import sys
from pathlib import Path

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
sys.path.insert(0, str(CODE_DIR))

from providers import cost as costmod  # noqa: E402


def _point_at(monkeypatch, tmp_path):
    arc = tmp_path / "cost_archive.json"
    monkeypatch.setattr(costmod, "COST_ARCHIVE_PATH", arc)
    return arc


def _summary(*month_buckets):
    """A provider cost summary carrying monthlyTokenUsage buckets {inMonth, cost, tokens}."""
    return {"monthlyTokenUsage": list(month_buckets)}


def _now(year, month, day):
    return dt.datetime(year, month, day, 12, 0, 0, tzinfo=dt.UTC)


def test_current_month_upsert_sums_inmonth_buckets(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    summaries = {
        "codex": _summary({"inMonth": True, "cost": 1.5, "tokens": 100},
                          {"inMonth": True, "cost": 0.5, "tokens": 50},
                          {"inMonth": False, "cost": 99.0, "tokens": 9}),  # out-of-month excluded
        "claude": _summary({"inMonth": True, "cost": 2.0, "tokens": 200}),
        "gemini": None,  # no summary -> not recorded
    }
    costmod.update_cost_archive(summaries, now=_now(2026, 6, 9))
    data = json.loads(arc.read_text())
    assert data["version"] == 2
    june = data["months"]["2026-06"]
    assert june["codex"] == {"cost": 2.0, "tokens": 150}
    assert june["claude"] == {"cost": 2.0, "tokens": 200}
    assert "gemini" not in june
    assert june.get("partial") is True  # first month ever written


def test_v2_archive_stores_frozen_days_and_top_models(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    summaries = {
        "antigravity": {
            "monthlyTokenUsage": [
                {
                    "date": "2026-06-01",
                    "inMonth": True,
                    "cost": 1.25,
                    "tokens": 1200,
                    "models": [{"model": "Gemini 3.1 Pro", "cost": 1.25, "tokens": 1200}],
                },
                {
                    "date": "2026-06-02",
                    "inMonth": True,
                    "cost": 0.75,
                    "tokens": 800,
                    "models": [{"model": "Claude Opus 4.6", "cost": 0.75, "tokens": 800}],
                },
                {
                    "date": "2026-05-31",
                    "inMonth": False,
                    "cost": 99.0,
                    "tokens": 9999,
                },
            ],
        },
    }
    costmod.update_cost_archive(summaries, now=_now(2026, 6, 9))
    data = json.loads(arc.read_text())
    assert data["version"] == 2
    ag = data["months"]["2026-06"]["antigravity"]
    assert ag["cost"] == 2.0
    assert ag["tokens"] == 2000
    assert ag["days"]["2026-06-01"]["tokens"] == 1200
    assert ag["days"]["2026-06-01"]["models"] == [{"model": "Gemini 3.1 Pro", "cost": 1.25, "tokens": 1200}]
    assert "2026-05-31" not in ag["days"]
    assert ag["models"][0]["model"] == "Gemini 3.1 Pro"
    assert ag["models"][1]["model"] == "Claude Opus 4.6"


def test_change_gate_skips_rewrite_when_unchanged(monkeypatch, tmp_path):
    _point_at(monkeypatch, tmp_path)
    summaries = {"codex": _summary({"inMonth": True, "cost": 1.0, "tokens": 10})}
    costmod.update_cost_archive(summaries, now=_now(2026, 6, 9))
    saves = []
    monkeypatch.setattr(costmod, "_save_cost_archive", lambda a: saves.append(a))
    # Identical data on a later run -> change-gated, no write.
    costmod.update_cost_archive(summaries, now=_now(2026, 6, 9))
    assert saves == []
    # Changed data -> a write happens.
    costmod.update_cost_archive({"codex": _summary({"inMonth": True, "cost": 5.0, "tokens": 50})},
                                now=_now(2026, 6, 9))
    assert len(saves) == 1


def test_past_month_freezes_when_current_advances(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    # June has real data.
    costmod.update_cost_archive({"codex": _summary({"inMonth": True, "cost": 3.0, "tokens": 30})},
                                now=_now(2026, 6, 28))
    # July run: even if the (pruned) Antigravity ledger now reports nothing for June, the
    # July upsert must NOT touch the frozen June entry.
    costmod.update_cost_archive({"codex": _summary({"inMonth": True, "cost": 1.0, "tokens": 10})},
                                now=_now(2026, 7, 2))
    months = json.loads(arc.read_text())["months"]
    assert months["2026-06"]["codex"] == {"cost": 3.0, "tokens": 30}  # frozen, untouched
    assert months["2026-07"]["codex"] == {"cost": 1.0, "tokens": 10}
    # June was the first month written -> partial; July is NOT (archive already had months).
    assert months["2026-06"].get("partial") is True
    assert "partial" not in months["2026-07"]


def test_last_inmonth_write_wins_then_freezes(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    # Several same-month refreshes: the latest in-month total wins (upsert, not append).
    for cost in (1.0, 2.5, 4.0):
        costmod.update_cost_archive({"codex": _summary({"inMonth": True, "cost": cost, "tokens": int(cost * 10)})},
                                    now=_now(2026, 6, 9))
    june = json.loads(arc.read_text())["months"]["2026-06"]
    assert june["codex"] == {"cost": 4.0, "tokens": 40}


def test_save_mirrors_main_to_bak(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    costmod.update_cost_archive({"codex": _summary({"inMonth": True, "cost": 1.0, "tokens": 10})},
                                now=_now(2026, 6, 9))
    bak = arc.with_name(arc.name + ".bak")
    assert arc.exists() and bak.exists()
    assert arc.read_text() == bak.read_text()


def test_load_recovers_from_bak_and_quarantines_corrupt_main(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    good = {"version": 1, "months": {"2026-05": {"codex": {"cost": 9.0, "tokens": 90}}}}
    bak = arc.with_name(arc.name + ".bak")
    bak.write_text(json.dumps(good))
    arc.write_text("{ this is not json")  # corrupt main
    loaded = costmod._load_cost_archive()
    assert loaded == good                                   # recovered from .bak
    assert arc.with_name(arc.name + ".corrupt").exists()    # corrupt main quarantined


def test_load_into_empty_only_when_truly_absent(monkeypatch, tmp_path):
    _point_at(monkeypatch, tmp_path)
    assert costmod._load_cost_archive() == {"version": 2, "months": {}}


def test_v1_archive_loads_and_preserves_frozen_past_months(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    v1 = {"version": 1, "months": {"2026-05": {"codex": {"cost": 9.0, "tokens": 90}, "partial": True}}}
    arc.write_text(json.dumps(v1))
    costmod.update_cost_archive(
        {"codex": _summary({"date": "2026-06-01", "inMonth": True, "cost": 1.5, "tokens": 150})},
        now=_now(2026, 6, 9),
    )
    data = json.loads(arc.read_text())
    assert data["version"] == 2
    assert data["months"]["2026-05"] == v1["months"]["2026-05"]
    assert data["months"]["2026-06"]["codex"]["cost"] == 1.5
    assert data["months"]["2026-06"]["codex"]["days"]["2026-06-01"]["tokens"] == 150


def test_flock_contention_returns_without_write(monkeypatch, tmp_path):
    _point_at(monkeypatch, tmp_path)
    saves = []
    monkeypatch.setattr(costmod, "_save_cost_archive", lambda a: saves.append(a))
    monkeypatch.setattr(costmod, "flock_with_timeout", lambda fd, budget: False)  # lock held elsewhere
    costmod.update_cost_archive({"codex": _summary({"inMonth": True, "cost": 1.0, "tokens": 10})},
                                now=_now(2026, 6, 9))
    assert saves == []  # contention -> skip this refresh's write, no block


def test_deadline_bounds_lock_budget(monkeypatch, tmp_path):
    _point_at(monkeypatch, tmp_path)
    seen = {}
    monkeypatch.setattr(costmod, "flock_with_timeout",
                        lambda fd, budget: seen.setdefault("budget", budget) or True)
    import time as _time
    costmod.update_cost_archive({"codex": _summary({"inMonth": True, "cost": 1.0, "tokens": 10})},
                                now=_now(2026, 6, 9), deadline=_time.time() + 0.05)
    assert 0.0 <= seen["budget"] <= 0.1  # bounded by the (near-expired) deadline, not the 2s default


def test_completed_non_partial_past_months_are_sealed_on_rollover(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    # Month 1 (June): first month ever written -> partial=True.
    costmod.update_cost_archive(
        {"claude": _summary({"date": "2026-06-15", "inMonth": True, "cost": 2.0, "tokens": 200})},
        now=_now(2026, 6, 20),
    )
    # Month 2 (July): full month -> not partial.
    costmod.update_cost_archive(
        {"claude": _summary({"date": "2026-07-10", "inMonth": True, "cost": 3.0, "tokens": 300})},
        now=_now(2026, 7, 25),
    )
    months_july = json.loads(arc.read_text())["months"]
    assert months_july["2026-06"].get("partial") is True
    assert not months_july["2026-06"].get("sealed")
    assert not months_july["2026-07"].get("partial")
    assert not months_july["2026-07"].get("sealed")

    # Month 3 (August): rollover seals July, leaves partial June and current August unsealed.
    aug_summary = {"claude": _summary({"date": "2026-08-01", "inMonth": True, "cost": 1.0, "tokens": 100})}
    costmod.update_cost_archive(aug_summary, now=_now(2026, 8, 2))
    months_aug = json.loads(arc.read_text())["months"]
    assert not months_aug["2026-06"].get("sealed")
    assert months_aug["2026-07"].get("sealed") is True
    assert not months_aug["2026-08"].get("sealed")

    # Subsequent unchanged August run hits the change gate (no rewrite).
    saves = []
    monkeypatch.setattr(costmod, "_save_cost_archive", lambda a: saves.append(a))
    costmod.update_cost_archive(aug_summary, now=_now(2026, 8, 2))
    assert saves == []



def _day(iso, tokens, model="gpt-5"):
    cost = tokens / 100
    return {"date": iso, "inMonth": True, "cost": cost, "tokens": tokens,
            "models": [{"model": model, "cost": cost, "tokens": tokens}]}


def _june(arc):
    return json.loads(arc.read_text())["months"]["2026-06"]


def test_deleted_logs_do_not_shrink_the_recorded_month(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    costmod.update_cost_archive({"codex": _summary(_day("2026-06-01", 300, "old"), _day("2026-06-02", 200)),
                                 "claude": _summary(_day("2026-06-01", 50))}, now=_now(2026, 6, 9))
    # The 1st's logs are gone, the 2nd lost some, the 9th is new; every Claude log is gone.
    later = {"codex": _summary(_day("2026-06-02", 80), _day("2026-06-09", 40)), "claude": None}
    costmod.update_cost_archive(later, now=_now(2026, 6, 9))
    june = _june(arc)
    assert {d: r["tokens"] for d, r in june["codex"]["days"].items()} == {
        "2026-06-01": 300, "2026-06-02": 200, "2026-06-09": 40}
    assert (june["codex"]["tokens"], june["codex"]["cost"]) == (540, 5.4)
    assert {m["model"]: m["tokens"] for m in june["codex"]["models"]} == {"old": 300, "gpt-5": 240}
    assert june["claude"]["tokens"] == 50
    # The merged month is stable: the same scan again writes nothing.
    saves = []
    monkeypatch.setattr(costmod, "_save_cost_archive", lambda a: saves.append(a))
    costmod.update_cost_archive(later, now=_now(2026, 6, 9))
    assert saves == []


def test_reprice_of_unchanged_usage_still_updates_the_month(monkeypatch, tmp_path):
    arc = _point_at(monkeypatch, tmp_path)
    costmod.update_cost_archive({"codex": _summary(_day("2026-06-01", 300))}, now=_now(2026, 6, 9))
    cheaper = {**_day("2026-06-01", 300), "cost": 1.0}
    costmod.update_cost_archive({"codex": _summary(cheaper)}, now=_now(2026, 6, 9))
    assert _june(arc)["codex"]["cost"] == 1.0


def test_time_zone_change_does_not_count_usage_twice(monkeypatch, tmp_path):
    import time
    arc = _point_at(monkeypatch, tmp_path)
    try:
        monkeypatch.setenv("TZ", "America/New_York")
        time.tzset()
        costmod.update_cost_archive({"codex": _summary(_day("2026-06-01", 300), _day("2026-06-02", 100))},
                                    now=_now(2026, 6, 9))
        monkeypatch.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        # The same 400 tokens, 100 of them now on the next local day.
        moved = {"codex": _summary(_day("2026-06-01", 200), _day("2026-06-02", 200))}
        costmod.update_cost_archive(moved, now=_now(2026, 6, 9))
        june = _june(arc)
        assert june["codex"]["tokens"] == 400
        assert june["utcOffsets"] == {"codex": 540}
        # Fewer tokens than recorded in another zone: the recorded entry stays whole, zone included.
        monkeypatch.setenv("TZ", "America/New_York")
        time.tzset()
        costmod.update_cost_archive({"codex": _summary(_day("2026-06-01", 390))}, now=_now(2026, 6, 9))
        assert _june(arc) == june
    finally:
        monkeypatch.undo()
        time.tzset()
