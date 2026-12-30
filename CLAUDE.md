# CLAUDE.md

Guidance for contributors working in this repo. States the contracts the code relies on and the test guarding each. Keep present-tense; history belongs in commits and [`CHANGELOG.md`](CHANGELOG.md).

## What this is

TallyBar is a **KDE Plasma 6 widget (Plasmoid)** monitoring AI session usage (`PROVIDER_ORDER`: Codex/OpenAI, Gemini, Claude, Antigravity, Grok [with Grok Bot folded in], Copilot, Cursor, OpenRouter, OpenCode):
- **QML frontend** (`io.github.dlansama.tallybar/contents/ui/`)
- **Python backend** (`io.github.dlansama.tallybar/contents/code/`) — one-shot CLI (`backend.py --once ...`), prints JSON, exits.

Process boundary: QML's `Plasma5Support.DataSource` runs `python3 backend.py --once ...`, captures stdout, `JSON.parse`s it. No daemon, except the local cost scan runs in a detached worker (`cost_worker.py`, up to `COST_SCAN_HARD_SECONDS`, one at a time under `cost_scan.lock`) whose stdio is `/dev/null` so DataSource gets EOF when the backend exits. → `tests/test_cost_worker.py::test_worker_stdio_is_not_inherited`. (`-B` intentionally omitted — `__pycache__` speeds re-runs.)

## Commands

```bash
.venv/bin/pytest tests/                                        # full test suite (.venv = pytest only)
.venv/bin/pytest tests/test_backend.py::test_sqlite_copy       # single test
make check                                                     # flake8 --select=F + qmllint + mypy (same as CI/release)

python3 io.github.dlansama.tallybar/contents/code/backend.py --once --timeout 12 --background --pretty
python3 io.github.dlansama.tallybar/contents/code/backend.py --once --no-network --pretty

make build            # builds io.github.dlansama.tallybar.plasmoid (ZIP — required by KPackage 6)
make install          # first install
make upgrade          # dev reinstall; deploy_guard.sh refuses dirty/non-ancestor/extra-files (ALLOW_DIRTY=1 / FORCE=1)
                      # stamps contents/code/build_info.json (gitignored) reported by --version & diagnostics.build
make remove
make pot              # regenerate translation template after adding i18n() strings
make preview          # standalone UI window from tools/preview/mock-telemetry.json
make screenshots      # docs/screenshots/ from live snapshot (real spend — inspect each); MOCK=1 uses mock fixture
make render-baselines # tests/render-baselines/ from mock fixture (byte-stable; compared by test_qml_render)
```

Release: pushing a `v*` tag runs `.github/workflows/release-plasmoid.yml` (`make check` + tests + `make build` + GitHub release asset).

## Backend contracts

- **Python 3.11+ stdlib-only.** `asyncio.TaskGroup` and `asyncio.timeout` are load-bearing. Don't add non-stdlib runtime imports.
- **Daemon threads via `io_helpers.to_daemon_thread`, never `asyncio.to_thread`.** Non-daemon threads hang one-shot exit on stuck DNS/I/O. Route every provider/cookie/pricing/cost-scan fetch through `to_daemon_thread`. → `tests/test_backend.py::test_run_threaded_provider_timeout_orphans_a_daemon_thread`.
- **Backend must ALWAYS print parseable JSON.** `main()` catches `BaseException` and emits last cached snapshot (or minimal degraded JSON).
- **`status` strings are the QML contract.** Values: `ok`, `missing-cookies`, `unauthorized`, `api-error`, `api-empty`, `timeout`, `not-running`, `wallet-locked`, etc. New statuses must be handled in QML (`emptyStateMessage`/`tabStatusBad`/`degradedText`). No `parse-error` status (reuse `api-error`). Signed-out Google HTML (no `SNlM0e` + sign-in URL, `gemini._looks_signed_out`) returns `status="unauthorized"` with actionable `"sign in"` in `message` (not `error`), NOT `api-empty`.
- **One atomic-0600 write recipe (`io_helpers.atomic_write_text`).** All `.bak`-mirroring savers (`io_helpers.save_json_with_backup`/`load_json_with_backup`) and cache savers delegate to it; never re-inline. → `tests/test_io_durability.py::test_no_duplicate_atomic_write_definitions`.
- **Preserve durability & security primitives:** `mkstemp(0600) → fsync → os.replace`, `chmod(0700)` parent, `fcntl.flock` on `.config.lock`, `os.open(O_NOFOLLOW)` for cookie copies. Never revert to `.tmp` `write_text().replace()`.
- **Keep compact-count formatters in sync:** Python `accounting.compact_token_count` and QML `Fmt.compactCount` (`ui/lib/format.js`) — carry at 1000-of-unit, trim trailing zeros, half-UP rounding (`int(x + 0.5)` / `Math.round`). → `tests/test_accounting.py::test_compact_token_count`, `tests/test_compact_count_parity.py`.
- **`config.providers` is relative to `providerCatalog`.** `public_config` enables saved keys plus any new `PROVIDER_ORDER` keys absent from the saved catalog (absent catalog = 5 pre-Grok-Bot keys). `update_config_values` must settle against the old catalog BEFORE stamping `providerCatalog = PROVIDER_ORDER`. → `tests/test_backend.py::test_public_config_*`, `::test_update_config_values_settles_*`.
- **Antigravity loopback HTTPS cert is pinned, never skipped.** `antigravity._connect_pinned_loopback_https` (`auto_open = 0`) verifies peer SHA-256 against certs embedded in `/proc/<pid>/exe` before sending any bytes; missing pin or mismatch raises `CertPinError` and suppresses plain HTTP fallback for that server. → `tests/test_antigravity_tls_pin.py::test_mismatched_cert_receives_no_request`, `::test_pin_failure_does_not_downgrade_to_plain_http`, `::test_daemon_endpoints_pin_failure_suppresses_http_port`.

## Area rules

Per-area contracts live in `.claude/rules/*.md` (auto-loaded by Claude Code on matching paths; other agents must read the matching file before editing):
- `antigravity.md` — Antigravity ledger, RPC watermarks, SQLite/`gen_metadata` scans, agy CLI capture, model names.
- `cost-pricing.md` — cost scan worker, token semantics, `typeBreakdown`, cost archive, parse caches, price tiers.
- `providers.md` — orchestrator, screen-lock gate, tiers, cookies, Claude/Codex quirks, statusLine fallback.
- `grok.md` — Grok Build bar + log fallback, Grok Bot.
- `frontend.md` — `main.qml` state, light/dark palette, Plasma 6 traps, QML helpers, accessibility, cost popout.

## Frontend verify & deploy

- **Verify UI by rendering:** tests/lint/qmllint can pass on a blank UI. After QML edits, render (`make render-baselines` or live widget) across tabs and error states and inspect. → `tests/test_qml_render.py`.
- **Deploy:** `make upgrade && systemctl --user restart plasma-plasmashell.service`, then reopen the popup (window placement can only be verified live).

## Comments

Explain *why* code can't be simpler (external constraint, Qt/Plasma/KWin, OS, third-party API/format, security, measured cost) — never narrate code, history ("used to", dates, audit/ticket IDs), line numbers, or other files' internals. Enforced rules end with `→ tests/<file>::<test>`. Update or delete comments when code changes.

## Misc

- `--background` skips GUI credential prompts (e.g. KWallet unlock; always passed by widget). `--no-network` skips remote calls.
- Backend state lives under `~/.tallybar/` (`config.json`, `last_snapshot.json`, ledgers, archives, `cache/`, `cost_scan.lock`, `cost_scan_result.json`).
- Imports inside `contents/code/` are flat (`from cookies import ...`), matching Plasma runtime; tests add `contents/code` to `sys.path`.
- `tests/conftest.py` isolates `Path.home()` and module path constants to a per-test temp dir (subprocesses keep real `HOME`, so pass scratch `HOME` explicitly).
- `integrations/` changes outside the repo (e.g. `~/.gemini/antigravity-cli/settings.json`) require explicit user approval — never edit silently.
- Published metadata, README, release assets, and commits must use the project identity in `metadata.json` — never a contributor's personal address.
