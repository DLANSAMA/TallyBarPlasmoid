---
name: tallybar-dev
description: >-
  Project runbook for editing, testing, auditing, and shipping TallyBarPlasmoid (KDE Plasma 6 widget + Python 3.11 stdlib backend).
  Use when editing TallyBar providers, cost/pricing accounting, QML components, deploy tools, or running project verification gates.
---

# TallyBarPlasmoid Development Runbook

## Area Contracts (Read Before Editing Matching Files)

- `io.github.dlansama.tallybar/contents/ui/**/*` -> `.claude/rules/frontend.md`
  - Colours come from root's palette functions (`primaryTextColor`/`mutedTextColor`/`overlayColor`/`tone(dark, light)`), which follow the Plasma light or dark scheme; **NEVER** a bare white literal or `PlasmaCore.Theme`.
  - Usage bars stay `accentColor` at every percentage (opacity pulse only, **NEVER** red/amber warning recolor).
  - Every dynamic `Text` pins `textFormat: Text.PlainText`. Plasma 6 enums live on `PlasmaCore.Types`.
  - Keep `ui/lib/format.js` (`compactCount`) in lockstep with `accounting/formatting.py` (`compact_token_count`).
- `providers/grok.py`, `providers/grok_bot.py` -> `.claude/rules/grok.md`
  - Single `grok` tab (fold Grok Bot into `grok`, never add a top-level `grokbot` provider key).
  - Read non-expiring `key` only; never read or refresh `refresh_token`.
  - `x-cursor-checksum` mimics JS 32-bit shift (`t >> 40` == `t >> 8`).
- `providers/cost.py`, `providers/cost_history.py`, `accounting/`, `pricing_data.py` -> `.claude/rules/cost-pricing.md`
  - Log readers always pass `errors="replace"`.
  - Cache reads are billed per-entry (never peak-collapse).
  - "Last 30 days" = 30 inclusive local calendar days (`today - 29d`).
- `providers/antigravity.py`, `tlspin.py` -> `.claude/rules/antigravity.md`
  - Loopback HTTPS cert is SHA-256 pinned; never disable pinning or downgrade to plain HTTP on `CertPinError`.
- `backend.py`, `providers/*`, `cookies.py`, `parsers.py` -> `.claude/rules/providers.md`
  - Python 3.11+ stdlib-only. Daemon threads via `io_helpers.to_daemon_thread` (never `asyncio.to_thread`).
  - Atomic-0600 writes via `io_helpers.atomic_write_text` (never re-inline `.tmp` writes).
  - Status strings: no `'parse-error'` (reuse `'api-error'`); signed-out Google `/usage` is `'unauthorized'`.
  - Settle `config.providers` against the OLD `providerCatalog` BEFORE stamping `providerCatalog = PROVIDER_ORDER`.

## Verification & Shipping Gates

1. Wrap heavy full runs (`pytest tests/`, `make check`, `make build`) with `game-guard run <cmd>` when `game-guard` is on `PATH`.
2. After QML edits, verify with `make check` (`qmllint`) and `make render-baselines` (or project QML render check).
3. Run `tools/deploy_guard.sh` before `make upgrade`; never bypass a dirty/extra-file refusal blindly with `FORCE=1`.
4. Never silently modify files outside the repo (such as `~/.gemini/antigravity-cli/settings.json`); show the user the exact snippet instead.
5. On non-trivial diffs (>40 lines, >3 files, or auth/data/public API changes), run `opus-review` before claiming done.
