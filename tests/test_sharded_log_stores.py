"""Unified sharded log store and stateful tail parsing tests for Codex, Grok, and Gemini.

Verifies exact equivalence against uncached full parses across appends, model switches,
repeated token_count events, rotations/truncations, rewrites, DST boundaries, lazy Grok
session-model lookups, single-decode Codex parsing, out-of-window shard skipping, and
legacy monolithic cache migration.
"""
import datetime as dt
import json
import os
import random
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import accounting
from accounting import log_parsers as lp

_NOW = dt.datetime(2026, 5, 28, 12, 0, 0, tzinfo=dt.UTC)
_PRICES = {
    "input": 2.0,
    "output": 10.0,
    "cache_write": 2.5,
    "cache_write_1h": 4.0,
    "cache_read": 0.5,
    "long_context_threshold": 200_000,
    "long_input": 4.0,
    "long_output": 15.0,
    "long_cache_read": 1.0,
    "long_cache_write": 5.0,
    "long_cache_write_1h": 8.0,
}


def _bump_mtime(path: Path, delta_ns: int = 1_000_000_000) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + delta_ns))


def _codex_event(ts: dt.datetime, *, model: str | None = None,
                 last: dict | None = None, total: dict | None = None) -> str:
    payload: dict = {"type": "token_count"}
    if model is not None:
        payload["model"] = model
    info: dict = {}
    if last is not None:
        info["last_token_usage"] = last
    if total is not None:
        info["total_token_usage"] = total
    if info:
        payload["info"] = info
    return json.dumps({"timestamp": ts.isoformat().replace("+00:00", "Z"), "payload": payload})


def _grok_event(ts: dt.datetime, sid: str, msg: str, ctx: dict) -> str:
    return json.dumps({
        "ts": ts.isoformat().replace("+00:00", "Z"),
        "sid": sid,
        "msg": msg,
        "ctx": ctx,
    })


def _gemini_msg(ts: dt.datetime, msg_id: str | None, inp: int, out: int,
                model: str = "gemini-2.5-pro") -> dict:
    rec: dict = {
        "type": "gemini",
        "timestamp": ts.isoformat().replace("+00:00", "Z"),
        "model": model,
        "tokens": {
            "input": inp,
            "output": out,
            "cached": inp // 4,
            "thoughts": out // 2,
            "tool": 10,
            "total": inp + out + out // 2 + 10,
        },
    }
    if msg_id is not None:
        rec["id"] = msg_id
    return rec


# ---------------------------------------------------------------------------
# Randomized fuzz & equivalence tests (Codex, Grok, Gemini)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(5))
def test_codex_sharded_store_fuzz_equivalence(tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    root = tmp_path / "codex"
    cache = tmp_path / "cache"
    models = ["gpt-5-codex", "gpt-5.4", "o4-mini"]

    files: list[Path] = []
    for f_idx in range(4):
        d = root / "2026" / f"{(f_idx % 2) + 4:02d}"
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"rollout-{f_idx}.jsonl"
        lines = []
        cum_in = cum_out = 0
        for step in range(rng.randint(10, 25)):
            ts = _NOW - dt.timedelta(seconds=rng.randint(0, 45 * 86400))
            if rng.random() < 0.25:
                lines.append(_codex_event(ts, model=rng.choice(models)))
            inc_in = rng.randint(50, 5000)
            inc_out = rng.randint(10, 500)
            cum_in += inc_in
            cum_out += inc_out
            last = {"input_tokens": inc_in, "cached_input_tokens": inc_in // 5,
                    "output_tokens": inc_out, "total_tokens": inc_in + inc_out}
            tot = {"input_tokens": cum_in, "cached_input_tokens": cum_in // 5,
                   "output_tokens": cum_out, "total_tokens": cum_in + cum_out}
            mode = rng.choice(["both", "total_only", "last_only"])
            if mode == "both":
                lines.append(_codex_event(ts, last=last, total=tot))
                if rng.random() < 0.3:
                    # Repeated token_count event with identical cumulative total
                    lines.append(_codex_event(ts, last=last, total=tot))
            elif mode == "total_only":
                lines.append(_codex_event(ts, total=tot))
            else:
                lines.append(_codex_event(ts, last=last))
            if rng.random() < 0.1:
                lines.append("{corrupt json")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        files.append(path)

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 1)
        cold = accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=cache)
        truth = accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=None)
        assert cold == truth
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 256 * 1024)
        assert accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=cache) == truth

        # Append: model switch + repeated total + new turn + unterminated trailing line
        target = files[0]
        with target.open("a", encoding="utf-8") as h:
            h.write(_codex_event(_NOW, model=rng.choice(models)) + "\n")
            t_new = {"input_tokens": 999999, "output_tokens": 888, "total_tokens": 1000887}
            h.write(_codex_event(_NOW, last={"input_tokens": 500, "output_tokens": 50, "total_tokens": 550},
                                 total=t_new) + "\n")
            h.write(_codex_event(_NOW, last={"input_tokens": 500, "output_tokens": 50, "total_tokens": 550},
                                 total=t_new) + "\n")
            h.write('{"timestamp": "2026-05-28T12:00:01Z", "payload": {"truncated')
        _bump_mtime(target)
        assert accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=cache) == (
            accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=None)
        )

        # Truncation / rotation on files[1]
        files[1].write_text(
            _codex_event(_NOW, model="gpt-5-codex",
                         last={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}) + "\n",
            encoding="utf-8",
        )
        _bump_mtime(files[1])
        assert accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=cache) == (
            accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=None)
        )

        # Grown rewrite (different prefix before old offset -> CRC32 mismatch -> full reparse)
        orig_len = files[2].stat().st_size
        rewritten = [_codex_event(_NOW, model="gpt-5.4",
                                  last={"input_tokens": 300 + i, "output_tokens": 20, "total_tokens": 320 + i})
                     for i in range(40)]
        body = "\n".join(rewritten) + "\n"
        assert len(body.encode()) > orig_len
        files[2].write_text(body, encoding="utf-8")
        _bump_mtime(files[2])
        assert accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=cache) == (
            accounting.local_codex_token_summary(sessions_dir=root, now=_NOW, cache_dir=None)
        )


@pytest.mark.parametrize("seed", range(5))
def test_grok_sharded_store_fuzz_equivalence(tmp_path, monkeypatch, seed):
    rng = random.Random(seed + 10)
    logs_dir = tmp_path / "logs"
    sessions_dir = tmp_path / "sessions"
    cache = tmp_path / "cache"
    logs_dir.mkdir(parents=True)
    sessions_dir.mkdir(parents=True)
    sids = ["sid-a", "sid-b", "sid-c"]
    models = ["grok-4.6", "grok-composer-2.5", "grok-build-0.1"]

    for sid in sids:
        sdir = sessions_dir / sid
        sdir.mkdir()
        (sdir / "summary.json").write_text(
            json.dumps({"current_model_id": rng.choice(models), "info": {"id": sid}}),
            encoding="utf-8",
        )

    files = [logs_dir / "unified.jsonl", logs_dir / "unified.jsonl.1"]
    for f_idx, path in enumerate(files):
        lines = []
        for step in range(rng.randint(12, 25)):
            ts = _NOW - dt.timedelta(seconds=rng.randint(0, 40 * 86400))
            sid = rng.choice(sids)
            if rng.random() < 0.25:
                lines.append(_grok_event(ts, sid, "model changed", {"model": rng.choice(models)}))
            elif rng.random() < 0.15:
                lines.append(_grok_event(ts, sid, "backend_search: model switch",
                                         {"new_model": rng.choice(models)}))
            prompt = rng.randint(100, 5000)
            lines.append(_grok_event(ts, sid, "shell.turn.inference_done", {
                "prompt_tokens": prompt,
                "cached_prompt_tokens": rng.randint(0, prompt),
                "completion_tokens": rng.randint(10, 400),
                "loop_index": step + f_idx * 100,
            }))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    week_start = _NOW - dt.timedelta(days=5)
    week_end = _NOW + dt.timedelta(days=2)

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 1)
        cold = accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW,
            cache_dir=cache, week_start=week_start, week_end=week_end,
        )
        truth = accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW,
            cache_dir=None, week_start=week_start, week_end=week_end,
        )
        assert cold == truth
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 256 * 1024)

        # Append to unified.jsonl: model switch for sid-a, then inference for sid-b (uses saved state)
        with files[0].open("a", encoding="utf-8") as h:
            h.write(_grok_event(_NOW, "sid-a", "model changed", {"model": "grok-composer-2.5"}) + "\n")
            h.write(_grok_event(_NOW, "sid-b", "shell.turn.inference_done", {
                "prompt_tokens": 1200, "cached_prompt_tokens": 200, "completion_tokens": 150,
                "loop_index": 999,
            }) + "\n")
            h.write(_grok_event(_NOW, "sid-a", "shell.turn.inference_done", {
                "prompt_tokens": 1500, "cached_prompt_tokens": 300, "completion_tokens": 250,
                "loop_index": 1000,
            }) + "\n")
        _bump_mtime(files[0])
        assert accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW,
            cache_dir=cache, week_start=week_start, week_end=week_end,
        ) == accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW,
            cache_dir=None, week_start=week_start, week_end=week_end,
        )

        # Rotate unified.jsonl (truncate to smaller file)
        files[0].write_text(
            _grok_event(_NOW, "sid-c", "shell.turn.inference_done", {
                "prompt_tokens": 800, "cached_prompt_tokens": 100, "completion_tokens": 80,
                "loop_index": 1,
            }) + "\n",
            encoding="utf-8",
        )
        _bump_mtime(files[0])
        assert accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW,
            cache_dir=cache, week_start=week_start, week_end=week_end,
        ) == accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW,
            cache_dir=None, week_start=week_start, week_end=week_end,
        )


@pytest.mark.parametrize("seed", range(5))
def test_gemini_sharded_store_fuzz_equivalence(tmp_path, monkeypatch, seed):
    rng = random.Random(seed + 20)
    root = tmp_path / "gemini"
    chats = root / "chats"
    chats.mkdir(parents=True)
    cache = tmp_path / "cache"

    # Mix .jsonl (tail-parsed with by_id max-token merge) and .json (always full-parsed)
    jl_path = chats / "session-live.jsonl"
    j_path = chats / "session-doc.json"
    ids = [f"m{i}" for i in range(10)]
    jl_lines = [json.dumps({"sessionId": "s1"})]
    for _ in range(25):
        ts = _NOW - dt.timedelta(seconds=rng.randint(0, 40 * 86400))
        msg_id = rng.choice(ids + [None])
        jl_lines.append(json.dumps(_gemini_msg(ts, msg_id, rng.randint(50, 2000), rng.randint(10, 500))))
    jl_path.write_text("\n".join(jl_lines) + "\n", encoding="utf-8")

    j_msgs = [_gemini_msg(_NOW - dt.timedelta(days=rng.randint(0, 35)),
                          rng.choice(ids), rng.randint(50, 2000), rng.randint(10, 500))
              for _ in range(8)]
    j_path.write_text(json.dumps({"messages": j_msgs}), encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 1)
        cold = accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW, cache_dir=cache)
        truth = accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW, cache_dir=None)
        assert cold == truth
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 256 * 1024)

        # Append amended higher-token message + lower-token message + new message to .jsonl
        with jl_path.open("a", encoding="utf-8") as h:
            h.write(json.dumps(_gemini_msg(_NOW, "m0", 9000, 1500)) + "\n")
            h.write(json.dumps(_gemini_msg(_NOW, "m1", 1, 1)) + "\n")
            h.write(json.dumps(_gemini_msg(_NOW, "m-brand-new", 400, 60)) + "\n")
        _bump_mtime(jl_path)

        # Rewrite .json document in place (must always full-parse)
        j_msgs.append(_gemini_msg(_NOW, "m-json-new", 700, 90))
        j_path.write_text(json.dumps({"messages": j_msgs}), encoding="utf-8")
        _bump_mtime(j_path)

        assert accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW, cache_dir=cache) == (
            accounting.local_gemini_token_summary(gemini_dir=root, now=_NOW, cache_dir=None)
        )


def test_dst_boundary_equivalence_across_providers(tmp_path, monkeypatch):
    """Records around spring-forward and fall-back DST transitions match uncached parses."""
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        # Spring-forward: 2026-03-08 02:00 EST -> 03:00 EDT; test summary on 2026-03-15
        spring_now = dt.datetime(2026, 3, 15, 12, 0, 0, tzinfo=dt.UTC)
        # Fall-back: 2026-11-01 02:00 EDT -> 01:00 EST; test summary on 2026-11-08
        fall_now = dt.datetime(2026, 11, 8, 12, 0, 0, tzinfo=dt.UTC)

        for label, now, edge in (
            ("spring", spring_now, dt.datetime(2026, 3, 8, 6, 30, 0, tzinfo=dt.UTC)),
            ("fall", fall_now, dt.datetime(2026, 11, 1, 5, 30, 0, tzinfo=dt.UTC)),
        ):
            base = tmp_path / label
            cache = base / "cache"
            codex_dir = base / "codex"
            codex_dir.mkdir(parents=True)
            lines = [_codex_event(edge + dt.timedelta(minutes=m * 30), model="gpt-5-codex",
                                  last={"input_tokens": 100 + m, "output_tokens": 20, "total_tokens": 120 + m})
                     for m in range(-2, 4)]
            (codex_dir / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

            grok_dir = base / "grok" / "logs"
            grok_dir.mkdir(parents=True)
            glines = [_grok_event(edge + dt.timedelta(minutes=m * 30), "s1", "shell.turn.inference_done",
                                  {"prompt_tokens": 200 + m, "completion_tokens": 30, "loop_index": m})
                      for m in range(-2, 4)]
            (grok_dir / "unified.jsonl").write_text("\n".join(glines) + "\n", encoding="utf-8")

            gem_dir = base / "gemini"
            gem_dir.mkdir(parents=True)
            gmlines = [json.dumps(_gemini_msg(edge + dt.timedelta(minutes=m * 30), f"g{m}", 150 + m, 25))
                       for m in range(-2, 4)]
            (gem_dir / "session-1.jsonl").write_text("\n".join(gmlines) + "\n", encoding="utf-8")

            with patch("accounting.pricing.model_pricing", return_value=_PRICES):
                assert accounting.local_codex_token_summary(sessions_dir=codex_dir, now=now, cache_dir=cache) == (
                    accounting.local_codex_token_summary(sessions_dir=codex_dir, now=now, cache_dir=None)
                )
                assert accounting.local_grok_token_summary(logs_dir=grok_dir, now=now, cache_dir=cache) == (
                    accounting.local_grok_token_summary(logs_dir=grok_dir, now=now, cache_dir=None)
                )
                assert accounting.local_gemini_token_summary(gemini_dir=gem_dir, now=now, cache_dir=cache) == (
                    accounting.local_gemini_token_summary(gemini_dir=gem_dir, now=now, cache_dir=None)
                )
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()


# ---------------------------------------------------------------------------
# Out-of-window monthly shard skipping
# ---------------------------------------------------------------------------

def test_warm_refresh_never_opens_out_of_window_monthly_shards(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    old_ts = dt.datetime(2026, 1, 15, 12, 0, 0, tzinfo=dt.UTC)

    # Codex: old Jan file + active May file
    codex_dir = tmp_path / "codex"
    codex_dir.mkdir()
    (codex_dir / "old.jsonl").write_text(
        _codex_event(old_ts, model="gpt-5-codex",
                     last={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}) + "\n",
        encoding="utf-8",
    )
    (codex_dir / "cur.jsonl").write_text(
        _codex_event(_NOW, model="gpt-5-codex",
                     last={"input_tokens": 200, "output_tokens": 20, "total_tokens": 220}) + "\n",
        encoding="utf-8",
    )

    # Grok: old Jan file + active May file
    grok_dir = tmp_path / "grok" / "logs"
    grok_dir.mkdir(parents=True)
    (grok_dir / "unified.jsonl.old").write_text(
        _grok_event(old_ts, "s0", "model changed", {"model": "grok-4.6"}) + "\n"
        + _grok_event(old_ts, "s0", "shell.turn.inference_done",
                      {"prompt_tokens": 100, "completion_tokens": 10, "loop_index": 0}) + "\n",
        encoding="utf-8",
    )
    (grok_dir / "unified.jsonl").write_text(
        _grok_event(_NOW, "s1", "model changed", {"model": "grok-4.6"}) + "\n"
        + _grok_event(_NOW, "s1", "shell.turn.inference_done",
                      {"prompt_tokens": 200, "completion_tokens": 20, "loop_index": 1}) + "\n",
        encoding="utf-8",
    )

    # Gemini: old Jan file + active May file
    gem_dir = tmp_path / "gemini"
    gem_dir.mkdir()
    (gem_dir / "session-old.jsonl").write_text(
        json.dumps(_gemini_msg(old_ts, "g-old", 100, 10)) + "\n", encoding="utf-8"
    )
    (gem_dir / "session-cur.jsonl").write_text(
        json.dumps(_gemini_msg(_NOW, "g-cur", 200, 20)) + "\n", encoding="utf-8"
    )

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 1)
        c_truth = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        g_truth = accounting.local_grok_token_summary(logs_dir=grok_dir, now=_NOW, cache_dir=cache)
        m_truth = accounting.local_gemini_token_summary(gemini_dir=gem_dir, now=_NOW, cache_dir=cache)
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 256 * 1024)

        for stem in ("codex_logs", "grok_logs", "gemini_logs"):
            assert (cache / f"{stem}.m2026-01.json").exists()
            assert (cache / f"{stem}.m2026-05.json").exists()
            assert (cache / f"{stem}.idx.json").exists()

        opened: list[str] = []
        real_read = lp._ShardedLogStore._read_file
        monkeypatch.setattr(
            lp._ShardedLogStore, "_read_file",
            lambda self, path: (opened.append(Path(path).name), real_read(self, path))[1],
        )
        writes: list[str] = []
        monkeypatch.setattr(
            lp, "atomic_write_text",
            lambda path, text, **kwargs: writes.append(Path(path).name),
        )

        assert accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache) == c_truth
        assert accounting.local_grok_token_summary(logs_dir=grok_dir, now=_NOW, cache_dir=cache) == g_truth
        assert accounting.local_gemini_token_summary(gemini_dir=gem_dir, now=_NOW, cache_dir=cache) == m_truth

    assert not any("m2026-01" in name for name in opened), f"old shard opened: {opened}"
    assert set(opened) == {
        "codex_logs.idx.json", "codex_logs.hot.json", "codex_logs.m2026-05.json",
        "grok_logs.idx.json", "grok_logs.hot.json", "grok_logs.m2026-05.json",
        "gemini_logs.idx.json", "gemini_logs.hot.json", "gemini_logs.m2026-05.json",
    }
    assert writes == []


# ---------------------------------------------------------------------------
# Single-decode regression for _parse_codex_file
# ---------------------------------------------------------------------------

def test_parse_codex_file_decodes_json_once_per_combined_line(tmp_path, monkeypatch):
    f = tmp_path / "combined.jsonl"
    line = _codex_event(
        _NOW,
        model="gpt-5-codex",
        last={"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100},
        total={"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100},
    )
    f.write_text(line + "\n", encoding="utf-8")

    calls = 0
    real_loads = lp.json.loads

    def counting_loads(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(lp.json, "loads", counting_loads)
    recs = lp._parse_codex_file(f)
    assert calls == 1
    assert recs is not None and len(recs) == 1
    assert recs[0]["m"] == "gpt-5-codex"
    assert recs[0]["u"]["input_tokens"] == 1000


# ---------------------------------------------------------------------------
# Lazy and mtime-cached _load_grok_session_models
# ---------------------------------------------------------------------------

def test_grok_session_models_lazy_and_mtime_cached(tmp_path, monkeypatch):
    logs_dir = tmp_path / "logs"
    sessions_dir = tmp_path / "sessions"
    cache = tmp_path / "cache"
    logs_dir.mkdir()
    s1 = sessions_dir / "sess-1"
    s1.mkdir(parents=True)
    summary_file = s1 / "summary.json"
    summary_file.write_text(json.dumps({"current_model_id": "grok-4.6", "info": {"id": "sess-1"}}),
                            encoding="utf-8")

    # Case 1: All in-window records already carry a model -> summary.json is NEVER opened.
    log_file = logs_dir / "unified.jsonl"
    log_file.write_text(
        _grok_event(_NOW, "sess-1", "model changed", {"model": "grok-4.6"}) + "\n"
        + _grok_event(_NOW, "sess-1", "shell.turn.inference_done",
                      {"prompt_tokens": 500, "completion_tokens": 50, "loop_index": 0}) + "\n",
        encoding="utf-8",
    )

    loader_calls = []
    real_loader = lp._load_grok_session_models
    monkeypatch.setattr(
        lp, "_load_grok_session_models",
        lambda d=None: (loader_calls.append(d), real_loader(d))[1],
    )
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        s_with_model = accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW, cache_dir=cache
        )
    assert s_with_model is not None
    assert loader_calls == []

    # Case 2: Record without model triggers fallback lookup; second refresh reuses cache without reopening.
    lp._GROK_SESSION_MODEL_CACHE.clear()
    log_file.write_text(
        _grok_event(_NOW, "sess-1", "shell.turn.inference_done",
                    {"prompt_tokens": 500, "completion_tokens": 50, "loop_index": 0}) + "\n",
        encoding="utf-8",
    )
    _bump_mtime(log_file)

    opened_summaries: list[str] = []
    real_open = Path.open

    def spy_open(self, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if self.name == "summary.json" and "r" in str(mode):
            opened_summaries.append(str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy_open)
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        first = accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW, cache_dir=cache
        )
        assert len(opened_summaries) == 1
        second = accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW, cache_dir=cache
        )
        assert len(opened_summaries) == 1   # served from mtime+size cache
        assert first == second

        # Updating summary.json invalidates the cache entry.
        summary_file.write_text(
            json.dumps({"current_model_id": "grok-composer-2.5", "info": {"id": "sess-1"}}),
            encoding="utf-8",
        )
        _bump_mtime(summary_file)
        third = accounting.local_grok_token_summary(
            logs_dir=logs_dir, sessions_dir=sessions_dir, now=_NOW, cache_dir=cache
        )
        assert len(opened_summaries) == 2
        assert third != second


# ---------------------------------------------------------------------------
# Legacy monolithic cache migration (Codex, Grok, Gemini)
# ---------------------------------------------------------------------------

def _write_legacy_single_file(cache_file: Path, parse_version: int, files_map: dict) -> None:
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps({"schema": lp._CACHE_SCHEMA_VERSION, "version": parse_version, "files": files_map}),
        encoding="utf-8",
    )


def test_legacy_single_file_caches_migrate_without_reparsing(tmp_path, monkeypatch):
    cache = tmp_path / "cache"

    # Codex
    codex_dir = tmp_path / "codex"
    codex_dir.mkdir()
    cf = codex_dir / "s.jsonl"
    cf.write_text(
        _codex_event(_NOW, model="gpt-5-codex",
                     last={"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}) + "\n",
        encoding="utf-8",
    )
    c_recs = lp._parse_codex_file(cf)
    assert c_recs is not None
    # Tamper output_tokens in legacy cache so we prove migrated records (not reparse) were used
    c_tampered = [{**r, "u": {**r["u"], "output_tokens": 999}} for r in c_recs]
    cst = cf.stat()
    _write_legacy_single_file(
        cache / "codex_logs.json", lp._CODEX_PARSE_VERSION,
        {str(cf): {"mtime": cst.st_mtime_ns, "size": cst.st_size, "records": c_tampered}},
    )

    # Grok
    grok_dir = tmp_path / "grok" / "logs"
    grok_dir.mkdir(parents=True)
    gf = grok_dir / "unified.jsonl"
    gf.write_text(
        _grok_event(_NOW, "s1", "model changed", {"model": "grok-4.6"}) + "\n"
        + _grok_event(_NOW, "s1", "shell.turn.inference_done",
                      {"prompt_tokens": 1000, "completion_tokens": 100, "loop_index": 0}) + "\n",
        encoding="utf-8",
    )
    g_recs = lp._parse_grok_file(gf)
    assert g_recs is not None
    g_tampered = [{**r, "u": {**r["u"], "output_tokens": 888}} for r in g_recs]
    gst = gf.stat()
    _write_legacy_single_file(
        cache / "grok_logs.json", lp._GROK_PARSE_VERSION,
        {str(gf): {"mtime": gst.st_mtime_ns, "size": gst.st_size, "records": g_tampered}},
    )

    # Gemini
    gem_dir = tmp_path / "gemini"
    gem_dir.mkdir()
    mf = gem_dir / "session-1.jsonl"
    mf.write_text(json.dumps(_gemini_msg(_NOW, "m1", 1000, 100)) + "\n", encoding="utf-8")
    m_recs = lp._parse_gemini_file(mf)
    assert m_recs is not None
    m_tampered = [{**r, "u": {**r["u"], "output": 777, "thoughts": 0}} for r in m_recs]
    mst = mf.stat()
    _write_legacy_single_file(
        cache / "gemini_logs.json", lp._GEMINI_PARSE_VERSION,
        {str(mf): {"mtime": mst.st_mtime_ns, "size": mst.st_size, "records": m_tampered}},
    )

    parsed: list[str] = []
    monkeypatch.setattr(lp, "_parse_codex_file", lambda *a, **k: parsed.append("codex"))
    monkeypatch.setattr(lp, "_parse_grok_file", lambda *a, **k: parsed.append("grok"))
    monkeypatch.setattr(lp, "_parse_gemini_file", lambda *a, **k: parsed.append("gemini"))

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        cs = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        gs = accounting.local_grok_token_summary(logs_dir=grok_dir, now=_NOW, cache_dir=cache)
        ms = accounting.local_gemini_token_summary(gemini_dir=gem_dir, now=_NOW, cache_dir=cache)

    assert parsed == []
    assert cs is not None and cs["typeBreakdown"]["30d"]["output"]["tokens"] == 999
    assert gs is not None and gs["typeBreakdown"]["30d"]["output"]["tokens"] == 888
    assert ms is not None and ms["typeBreakdown"]["30d"]["output"]["tokens"] == 777
    assert not (cache / "codex_logs.json").exists()
    assert not (cache / "grok_logs.json").exists()
    assert not (cache / "gemini_logs.json").exists()
    assert (cache / "codex_logs.hot.json").exists()
    assert (cache / "grok_logs.hot.json").exists()
    assert (cache / "gemini_logs.hot.json").exists()


def test_cut_legacy_migration_keeps_legacy_file_until_complete(tmp_path, monkeypatch):
    codex_dir = tmp_path / "codex"
    codex_dir.mkdir()
    cache = tmp_path / "cache"
    files_map = {}
    for i in range(4):
        f = codex_dir / f"s{i}.jsonl"
        f.write_text(
            _codex_event(_NOW, model="gpt-5-codex",
                         last={"input_tokens": 100 + i, "output_tokens": 10, "total_tokens": 110 + i}) + "\n",
            encoding="utf-8",
        )
        st = f.stat()
        files_map[str(f)] = {"mtime": st.st_mtime_ns, "size": st.st_size,
                             "records": lp._parse_codex_file(f)}
    _write_legacy_single_file(cache / "codex_logs.json", lp._CODEX_PARSE_VERSION, files_map)

    clock = [1000.0]

    class _Clock:
        @staticmethod
        def time():
            clock[0] += 1.0
            return clock[0]

    monkeypatch.setattr(lp, "time", _Clock)
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        with pytest.raises(lp.LogScanIncomplete):
            accounting.local_codex_token_summary(
                sessions_dir=codex_dir, now=_NOW, cache_dir=cache,
                deadline=clock[0] + 2 + lp._CHECKPOINT_MARGIN_SECONDS,
            )
        assert (cache / "codex_logs.json").exists()
        assert (cache / "codex_logs.hot.json").exists()
        # Completing the walk removes the legacy file
        res = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        truth = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=None)
    assert res == truth
    assert not (cache / "codex_logs.json").exists()


def test_codex_hot_delta_append_rewrites_only_hot_file_and_recovers_from_crash(tmp_path, monkeypatch):
    codex_dir = tmp_path / "codex"
    codex_dir.mkdir()
    cache = tmp_path / "cache"
    f = codex_dir / "active.jsonl"
    lines = [_codex_event(_NOW, model="gpt-5-codex")]
    for i in range(50):
        t = {"input_tokens": (i + 1) * 100, "output_tokens": (i + 1) * 10, "total_tokens": (i + 1) * 110}
        lines.append(_codex_event(_NOW - dt.timedelta(seconds=60 - i),
                                  last={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
                                  total=t))
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 1)
        accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 256 * 1024)

        # Append 1 line -> only hot.json written, containing a delta with "base"
        writes: list[str] = []
        real_write = lp.atomic_write_text
        monkeypatch.setattr(
            lp, "atomic_write_text",
            lambda path, text, **kwargs: (
                writes.append(Path(path).name),
                real_write(path, text, **kwargs),
            )[1],
        )
        with f.open("a", encoding="utf-8") as h:
            t51 = {"input_tokens": 5100, "output_tokens": 510, "total_tokens": 5610}
            h.write(_codex_event(_NOW, last={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
                                 total=t51) + "\n")
        _bump_mtime(f)
        assert accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache) == (
            accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=None)
        )
        assert writes == ["codex_logs.hot.json"]
        stale_hot = (cache / "codex_logs.hot.json").read_text(encoding="utf-8")
        assert '"base"' in stale_hot

        # Fold into cold shard, then simulate crash leaving stale hot.json behind
        with f.open("a", encoding="utf-8") as h:
            t52 = {"input_tokens": 5200, "output_tokens": 520, "total_tokens": 5720}
            h.write(_codex_event(_NOW, last={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
                                 total=t52) + "\n")
        _bump_mtime(f)
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 1)
        accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        (cache / "codex_logs.hot.json").write_text(stale_hot, encoding="utf-8")
        monkeypatch.setattr(lp, "_LOG_HOT_LIMIT", 256 * 1024)
        assert accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache) == (
            accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=None)
        )


# ---------------------------------------------------------------------------
# Lane-grouped pricing & pure helper LRU cache regressions
# ---------------------------------------------------------------------------

def test_warm_non_claude_summaries_use_lane_pricing_and_helper_caches(tmp_path, monkeypatch):
    """Warm Codex, Grok, and Gemini summaries group integer lanes before pricing
    (never calling usage_split per record) and hit bounded LRU caches on path/model helpers."""
    cache = tmp_path / "cache"
    codex_dir = tmp_path / "codex"
    grok_logs = tmp_path / "grok" / "logs"
    grok_sessions = tmp_path / "grok" / "sessions"
    gem_dir = tmp_path / "gemini"
    for d in (codex_dir, grok_logs, grok_sessions, gem_dir):
        d.mkdir(parents=True)

    # Codex: 20 turns in one session, mixing standard (<200k) and long-context (>200k) prompts
    codex_lines = [
        json.dumps({"type": "session_meta", "payload": {"id": "c-sess", "cwd": "/home/user/proj-alpha"}}),
        _codex_event(_NOW, model="gpt-5-codex"),
    ]
    for i in range(20):
        inp = 250_000 if i % 5 == 0 else 1_000
        ts = _NOW - dt.timedelta(seconds=20 - i)
        codex_lines.append(_codex_event(ts, last={"input_tokens": inp, "output_tokens": 100, "total_tokens": inp + 100}))
    (codex_dir / "rollout.jsonl").write_text("\n".join(codex_lines) + "\n", encoding="utf-8")

    # Grok: 20 turns across 2 sessions with session summary.json projects
    for sid in ("g-s1", "g-s2"):
        sdir = grok_sessions / "%2Fhome%2Fuser%2Fproj-beta" / sid
        sdir.mkdir(parents=True)
        (sdir / "summary.json").write_text(
            json.dumps({"current_model_id": "grok-4.6", "info": {"id": sid}}),
            encoding="utf-8",
        )
    grok_lines = [
        _grok_event(_NOW - dt.timedelta(seconds=30), "g-s1", "model changed", {"model": "grok-4.6"}),
        _grok_event(_NOW - dt.timedelta(seconds=30), "g-s2", "model changed", {"model": "grok-composer-2.5-fast"}),
    ]
    for i in range(20):
        sid = "g-s1" if i % 2 == 0 else "g-s2"
        grok_lines.append(_grok_event(
            _NOW - dt.timedelta(seconds=20 - i),
            sid,
            "shell.turn.inference_done",
            {"prompt_tokens": 1_500, "cached_prompt_tokens": 500, "completion_tokens": 150, "loop_index": i},
        ))
    (grok_logs / "unified.jsonl").write_text("\n".join(grok_lines) + "\n", encoding="utf-8")

    # Gemini: 20 turns in one session
    gem_lines = [
        json.dumps(_gemini_msg(_NOW - dt.timedelta(seconds=20 - i), f"g-{i}", 2_000, 200))
        for i in range(20)
    ]
    (gem_dir / "session-1.jsonl").write_text("\n".join(gem_lines) + "\n", encoding="utf-8")

    week_start = _NOW - dt.timedelta(days=3)
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        # Warm disk caches
        c_cold = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        g_cold = accounting.local_grok_token_summary(
            logs_dir=grok_logs, sessions_dir=grok_sessions, now=_NOW, cache_dir=cache, week_start=week_start
        )
        m_cold = accounting.local_gemini_token_summary(gemini_dir=gem_dir, now=_NOW, cache_dir=cache)

        # Clear helper caches before warm run so hits come strictly from the warm refresh
        for helper in (
            lp._project_display_name,
            lp._display_grok_model,
            lp._grok_cli_pricing_model,
            lp._grok_pricing_model,
        ):
            helper.cache_clear()
            assert helper.cache_info().maxsize is not None

        split_calls = 0
        rate_calls = 0
        lane_price_calls = 0
        real_usage_split = lp.usage_split
        real_resolve_rates = lp._resolve_rates
        real_split_from_lanes = lp._split_from_lanes

        def _counting_usage_split(*args, **kwargs):
            nonlocal split_calls
            split_calls += 1
            return real_usage_split(*args, **kwargs)

        def _counting_resolve_rates(*args, **kwargs):
            nonlocal rate_calls
            rate_calls += 1
            return real_resolve_rates(*args, **kwargs)

        def _counting_split_from_lanes(*args, **kwargs):
            nonlocal lane_price_calls
            lane_price_calls += 1
            return real_split_from_lanes(*args, **kwargs)

        monkeypatch.setattr(lp, "usage_split", _counting_usage_split)
        monkeypatch.setattr(lp, "_resolve_rates", _counting_resolve_rates)
        monkeypatch.setattr(lp, "_split_from_lanes", _counting_split_from_lanes)

        c_warm = accounting.local_codex_token_summary(sessions_dir=codex_dir, now=_NOW, cache_dir=cache)
        g_warm = accounting.local_grok_token_summary(
            logs_dir=grok_logs, sessions_dir=grok_sessions, now=_NOW, cache_dir=cache, week_start=week_start
        )
        m_warm = accounting.local_gemini_token_summary(gemini_dir=gem_dir, now=_NOW, cache_dir=cache)

    assert c_warm == c_cold
    assert g_warm == g_cold
    assert m_warm == m_cold

    # 60 total records across 3 providers: usage_split must not be called per record
    assert split_calls == 0
    # Rates resolved once per distinct (model, day_key): 1 Codex + 2 Grok + 1 Gemini = 4
    assert rate_calls == 4
    # Grouped lanes priced far fewer times than 60 individual records
    # (Codex splits into 2 prompt tiers, Grok into 2 sessions/models, Gemini into 1 group)
    assert lane_price_calls == 5

    # Verify long-context tier cost was preserved for Codex (4 long turns @ $4/$15 + 16 base turns @ $2/$10)
    expected_codex_cost = (
        4 * (250_000 * 4.0 + 100 * 15.0) / 1_000_000.0
        + 16 * (1_000 * 2.0 + 100 * 10.0) / 1_000_000.0
    )
    assert c_warm is not None
    assert abs(c_warm["costToday"] - round(expected_codex_cost, 6)) <= 1e-6

    # Bounded LRU caches on pure path & Grok model helpers must record hits
    assert lp._project_display_name.cache_info().hits > 0
    assert lp._display_grok_model.cache_info().hits > 0
    assert lp._grok_cli_pricing_model.cache_info().hits > 0
    # _grok_pricing_model was populated on the _grok_cli_pricing_model misses; a direct lookup hits it
    assert lp._grok_pricing_model("grok-4.6") == "grok-4.6"
    assert lp._grok_pricing_model.cache_info().hits > 0


def test_lane_accumulator_fallback_when_explicit_total_smaller_than_typed_tokens(monkeypatch):
    """When explicit_total < typed_total or usage is not a dict, _LaneGroupAccumulator
    falls back to usage_split to preserve exact parity."""
    acc = lp._SummaryAccumulator(_NOW)
    lane_acc = lp._LaneGroupAccumulator(acc, skip_zero_tokens=True)
    ts = int(_NOW.timestamp())

    fallback_calls = 0
    real_usage_split = lp.usage_split

    def _counting_split(*args, **kwargs):
        nonlocal fallback_calls
        fallback_calls += 1
        return real_usage_split(*args, **kwargs)

    monkeypatch.setattr(lp, "usage_split", _counting_split)
    with patch("accounting.pricing.model_pricing", return_value=_PRICES):
        # explicit_total (50) < typed_total (100 + 20 = 120) -> must fall back
        lane_acc.add({"input_tokens": 100, "output_tokens": 20, "total_tokens": 50}, "gpt-5-codex", ts)
        # non-dict usage -> must fall back (and skip zero tokens)
        lane_acc.add(None, "gpt-5-codex", ts)
        # normal dict usage -> grouped without calling usage_split
        lane_acc.add({"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}, "gpt-5-codex", ts)
        lane_acc.flush()

    assert fallback_calls == 2
    summary = acc.build("local-codex-logs")
    assert summary is not None
    assert summary["tokensToday"] == 50 + 120
