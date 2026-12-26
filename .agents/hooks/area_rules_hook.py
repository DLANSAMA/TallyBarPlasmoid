#!/usr/bin/env python3
"""Area-rule auto-injector for Antigravity (mirrors Claude Code .claude/rules/*.md path scoping).

- `post` (PostToolUse): records which TallyBar rule areas were touched by read/edit/write tool calls.
- `pre` (PreInvocation): injects a concise, one-time-per-area systemMessage pointing to the matching
  `.claude/rules/<area>.md` contract (debounced per conversationId in artifactDirectoryPath/scratch/).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

AREA_SUMMARIES: dict[str, tuple[tuple[str, ...], str]] = {
    "frontend.md": (
        ("contents/ui/", "test_qml_render.py"),
        "Area rule triggered (.claude/rules/frontend.md): Use fixed light-on-dark palette (NEVER PlasmaCore.Theme/Kirigami.Theme); usage bars ALWAYS stay accentColor (never red/amber recolor — opacity pulse only); every dynamic Text MUST set `textFormat: Text.PlainText`; Plasma 6 enums live on `PlasmaCore.Types`; verify UI changes via qmllint/render-baselines.",
    ),
    "grok.md": (
        ("providers/grok.py", "providers/grok_bot.py", "test_grok"),
        "Area rule triggered (.claude/rules/grok.md): Single `grok` tab only (NEVER add a top-level `grokbot` provider key in snapshot — fold Grok Bot into `grok`); `load_grok_token` reads non-expiring `key` and NEVER reads or refreshes `refresh_token`; `x-cursor-checksum` uses JS 32-bit shift semantics (`t >> 40` == `t >> 8`). Read `.claude/rules/grok.md` for full details.",
    ),
    "cost-pricing.md": (
        ("providers/cost.py", "providers/cost_history.py", "cost_worker.py", "pricing_data.py", "accounting/"),
        "Area rule triggered (.claude/rules/cost-pricing.md): Log readers ALWAYS use `errors='replace'`; cache reads are billed PER ENTRY (never peak-collapse); 'Last 30 days' = 30 inclusive local calendar dates (`today - 29d`); keep `accounting.compact_token_count` and `ui/lib/format.js` `compactCount` in sync. Read `.claude/rules/cost-pricing.md` for full details.",
    ),
    "antigravity.md": (
        ("providers/antigravity.py", "providers/antigravity_rpc.py", "providers/cost.py", "accounting/", "tlspin.py", "proto_wire.py"),
        "Area rule triggered (.claude/rules/antigravity.md): Loopback HTTPS cert is SHA-256 pinned (never disable pinning or downgrade to plain HTTP on CertPinError); ledger uses `.bak`/`.corrupt` pair; SQLite scans fetch rows & close before parsing. Read `.claude/rules/antigravity.md` for full details.",
    ),
    "providers.md": (
        ("contents/code/backend.py", "http_helpers.py", "crypto.py", "providers/gemini", "providers/claude", "providers/codex", "providers/copilot", "providers/cursor", "providers/openrouter", "cookies.py", "parsers.py", "config_store.py"),
        "Area rule triggered (.claude/rules/providers.md): No `'parse-error'` status (reuse `'api-error'`); logged-out Google `/usage` HTML returns `status='unauthorized'` with an actionable sign-in string in the `message` field (not `error`); settle `config.providers` against OLD `providerCatalog` BEFORE stamping `providerCatalog = PROVIDER_ORDER`; single unexpired browser cookie profile only.",
    ),
}


def state_path(payload: dict) -> Path | None:
    art = payload.get("artifactDirectoryPath")
    if not art:
        return None
    p = Path(art) / "scratch" / ".tallybar_area_rules.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def load_state(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"pending": [], "injected": []}


def handle_post(payload: dict) -> None:
    sp = state_path(payload)
    if sp is None:
        print("{}")
        return
    tc = payload.get("toolCall") or {}
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    target = str(args.get("Path") or args.get("AbsolutePath") or args.get("TargetFile") or "").replace("\\", "/")
    if not target:
        print("{}")
        return

    st = load_state(sp)
    pending = set(st.get("pending") or [])
    injected = set(st.get("injected") or [])
    changed = False
    for rule_name, (patterns, _) in AREA_SUMMARIES.items():
        if rule_name in injected or rule_name in pending:
            continue
        if any(pat in target for pat in patterns):
            pending.add(rule_name)
            changed = True
    if changed:
        sp.write_text(json.dumps({"pending": sorted(pending), "injected": sorted(injected)}), encoding="utf-8")
    print("{}")


def handle_pre(payload: dict) -> None:
    sp = state_path(payload)
    if sp is None or not sp.exists():
        print("{}")
        return
    st = load_state(sp)
    pending = list(st.get("pending") or [])
    if not pending:
        print("{}")
        return
    injected = set(st.get("injected") or [])
    msgs = []
    for rule_name in pending:
        if rule_name not in injected and rule_name in AREA_SUMMARIES:
            msgs.append(AREA_SUMMARIES[rule_name][1])
            injected.add(rule_name)
    sp.write_text(json.dumps({"pending": [], "injected": sorted(injected)}), encoding="utf-8")
    if not msgs:
        print("{}")
        return
    print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(msgs)}}]}))


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return
    if mode == "post":
        handle_post(payload)
    elif mode == "pre":
        handle_pre(payload)
    else:
        print("{}")


if __name__ == "__main__":
    main()
