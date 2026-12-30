#!/usr/bin/env python3
"""TallyBar Plasma telemetry backend — orchestrator and CLI entry point.

This is the entry point invoked by the Plasma DataSource. All domain logic
lives in submodules; this file re-exports every public name so that
``import backend`` continues to work for tests and any other consumer.
"""
from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import stat
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from io_helpers import (
    atomic_write_text as _atomic_write_text,
    flock_with_timeout,
    load_json_with_backup,
    save_json_with_backup,
    to_daemon_thread,
)
if TYPE_CHECKING:
    from collections.abc import Iterator
    import argparse
    import asyncio
    import calendar
    import copy
    import math
    import re
    import shutil
    import signal
    import subprocess
    import cost_worker
    import pricing_data
    import providers.claude as _claude_provider
    from accounting import default_provider, enrich_ui_formatting, now_iso, set_provider_status
    from claude_statusline import (
        inspect_claude_statusline,
        install_claude_statusline,
        remove_claude_statusline,
    )
    from cookies import (
        BrowserCookie,
        collect_browser_sessions,
        has_undecrypted_cookies,
        host_matches_any,
        pygobject_blocks_cookies,
        select_session_cookies,
    )
    from crypto import OpenSslEvp
    from http_helpers import bounded_provider, run_threaded_provider, scrub_credentials
    from integrations_status import probe_integrations_status
    from provider_status import STATUS_FETCH_TIMEOUT, has_status_feeds, load_cached_statuses, poll_provider_statuses
    from providers import (
        GEMINI_DOMAINS,
        GEMINI_PRIMARY_DOMAINS,
        OPENAI_COOKIE_DOMAINS,
        apply_claude_oauth_fallback,
        apply_claude_statusline_fallback,
        apply_cost_summaries,
        apply_google_one_credits,
        apply_google_tier_to_gemini,
        choose_antigravity_result,
        claude_needs_oauth,
        collect_cost_history_rows,
        compute_local_cost_summaries,
        fold_grok_bot,
        format_cost_csv,
        google_one_credit_fresh,
        load_claude_statusline,
        query_cost_history,
        read_claude_statusline_provider,
        run_antigravity_local,
        run_antigravity_remote,
        run_claude_api,
        run_claude_oauth,
        run_codex_rpc,
        run_copilot_api,
        run_cursor_api,
        run_gemini_web,
        run_google_one_credits,
        run_grok_bot,
        run_grok_local,
        run_openai_cookie_api,
        run_openrouter_api,
    )

# Heavy modules deferred off fast IPC paths (--version, --last-snapshot, --set-config,
# --set-refresh-interval, screen-locked --once --background skips). Exposed via PEP 562
# __getattr__/__dir__ and populated with globals().setdefault so test monkeypatches survive.
# → tests/test_fast_path_dispatch.py::test_fast_commands_skip_heavy_imports
_LAZY_IMPORTS: dict[str, tuple[str, str | None]] = {
    "argparse": ("argparse", None),
    "asyncio": ("asyncio", None),
    "calendar": ("calendar", None),
    "copy": ("copy", None),
    "math": ("math", None),
    "re": ("re", None),
    "shutil": ("shutil", None),
    "signal": ("signal", None),
    "subprocess": ("subprocess", None),
    "cost_worker": ("cost_worker", None),
    "pricing_data": ("pricing_data", None),
    "_claude_provider": ("providers.claude", None),
    "default_provider": ("accounting", "default_provider"),
    "enrich_ui_formatting": ("accounting", "enrich_ui_formatting"),
    "now_iso": ("accounting", "now_iso"),
    "set_provider_status": ("accounting", "set_provider_status"),
    "inspect_claude_statusline": ("claude_statusline", "inspect_claude_statusline"),
    "install_claude_statusline": ("claude_statusline", "install_claude_statusline"),
    "remove_claude_statusline": ("claude_statusline", "remove_claude_statusline"),
    "BrowserCookie": ("cookies", "BrowserCookie"),
    "collect_browser_sessions": ("cookies", "collect_browser_sessions"),
    "format_profile_id": ("cookies", "format_profile_id"),
    "has_undecrypted_cookies": ("cookies", "has_undecrypted_cookies"),
    "host_matches_any": ("cookies", "host_matches_any"),
    "parse_profile_id": ("cookies", "parse_profile_id"),
    "pygobject_blocks_cookies": ("cookies", "pygobject_blocks_cookies"),
    "select_session_cookies": ("cookies", "select_session_cookies"),
    "OpenSslEvp": ("crypto", "OpenSslEvp"),
    "bounded_provider": ("http_helpers", "bounded_provider"),
    "run_threaded_provider": ("http_helpers", "run_threaded_provider"),
    "scrub_credentials": ("http_helpers", "scrub_credentials"),
    "probe_integrations_status": ("integrations_status", "probe_integrations_status"),
    "STATUS_FETCH_TIMEOUT": ("provider_status", "STATUS_FETCH_TIMEOUT"),
    "has_status_feeds": ("provider_status", "has_status_feeds"),
    "load_cached_statuses": ("provider_status", "load_cached_statuses"),
    "poll_provider_statuses": ("provider_status", "poll_provider_statuses"),
    "GEMINI_DOMAINS": ("providers", "GEMINI_DOMAINS"),
    "GEMINI_PRIMARY_DOMAINS": ("providers", "GEMINI_PRIMARY_DOMAINS"),
    "OPENAI_COOKIE_DOMAINS": ("providers", "OPENAI_COOKIE_DOMAINS"),
    "apply_claude_oauth_fallback": ("providers", "apply_claude_oauth_fallback"),
    "apply_claude_statusline_fallback": ("providers", "apply_claude_statusline_fallback"),
    "apply_cost_summaries": ("providers", "apply_cost_summaries"),
    "apply_google_one_credits": ("providers", "apply_google_one_credits"),
    "apply_google_tier_to_gemini": ("providers", "apply_google_tier_to_gemini"),
    "choose_antigravity_result": ("providers", "choose_antigravity_result"),
    "claude_needs_oauth": ("providers", "claude_needs_oauth"),
    "collect_cost_history_rows": ("providers", "collect_cost_history_rows"),
    "compute_local_cost_summaries": ("providers", "compute_local_cost_summaries"),
    "fold_grok_bot": ("providers", "fold_grok_bot"),
    "format_cost_csv": ("providers", "format_cost_csv"),
    "google_one_credit_fresh": ("providers", "google_one_credit_fresh"),
    "load_claude_statusline": ("providers", "load_claude_statusline"),
    "query_cost_history": ("providers", "query_cost_history"),
    "read_claude_statusline_provider": ("providers", "read_claude_statusline_provider"),
    "run_antigravity_local": ("providers", "run_antigravity_local"),
    "run_antigravity_remote": ("providers", "run_antigravity_remote"),
    "run_claude_api": ("providers", "run_claude_api"),
    "run_claude_oauth": ("providers", "run_claude_oauth"),
    "run_codex_rpc": ("providers", "run_codex_rpc"),
    "run_copilot_api": ("providers", "run_copilot_api"),
    "run_cursor_api": ("providers", "run_cursor_api"),
    "run_gemini_web": ("providers", "run_gemini_web"),
    "run_google_one_credits": ("providers", "run_google_one_credits"),
    "run_grok_bot": ("providers", "run_grok_bot"),
    "run_grok_local": ("providers", "run_grok_local"),
    "run_openai_cookie_api": ("providers", "run_openai_cookie_api"),
    "run_openrouter_api": ("providers", "run_openrouter_api"),
}


def _load_lazy_symbol(name: str) -> Any:
    if name in globals():
        return globals()[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    mod = importlib.import_module(mod_name)
    value = mod if attr_name is None else getattr(mod, attr_name)
    return globals().setdefault(name, value)


def _ensure_runtime_imports() -> None:
    loaded_mods: dict[str, Any] = {}
    g = globals()
    for name, (mod_name, attr_name) in _LAZY_IMPORTS.items():
        if name in g:
            continue
        mod = loaded_mods.get(mod_name)
        if mod is None:
            mod = loaded_mods[mod_name] = importlib.import_module(mod_name)
        g.setdefault(name, mod if attr_name is None else getattr(mod, attr_name))


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _load_lazy_symbol(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS) | set(__all__))

__all__ = [
    "CONFIG_PATH",
    "DEFAULT_NOTIFY_THRESHOLDS",
    "GEMINI_DOMAINS",
    "MANUAL_COOKIES_PATH",
    "NOTIFY_STATE_PATH",
    "PROVIDER_ORDER",
    "PROVIDER_SOURCE_OPTIONS",
    "SNAPSHOT_PATH",
    "all_ai_month_to_date_cost",
    "all_ai_projected_month_cost",
    "scoped_providers",
    "apply_claude_oauth_fallback",
    "apply_claude_statusline_fallback",
    "apply_cost_summaries",
    "apply_google_tier_to_gemini",
    "apply_google_one_credits",
    "bounded_provider",
    "build_doctor_report",
    "build_snapshot",
    "carry_forward_partial_antigravity_lanes",
    "carry_forward_provider_last_good",
    "choose_antigravity_result",
    "clear_manual_cookie",
    "collect_browser_sessions",
    "collect_cost_history_rows",
    "compute_local_cost_summaries",
    "compute_notifications",
    "never_worked_providers",
    "cost_export",
    "default_provider",
    "enrich_ui_formatting",
    "flock_with_timeout",
    "format_cost_csv",
    "google_one_credit_fresh",
    "host_matches_any",
    "inspect_claude_statusline",
    "install_claude_statusline",
    "load_claude_statusline",
    "load_config",
    "load_manual_cookies",
    "load_snapshot",
    "main",
    "manual_cookie_status",
    "manual_cookies_for_provider",
    "now_iso",
    "parse_manual_cookie_header",
    "poll_provider_statuses",
    "probe_integrations_status",
    "public_config",
    "query_cost_history",
    "read_claude_statusline_provider",
    "refresh_worst_case_seconds",
    "remove_claude_statusline",
    "run_antigravity_local",
    "run_antigravity_remote",
    "claude_needs_oauth",
    "run_claude_api",
    "run_claude_oauth",
    "run_codex_rpc",
    "run_copilot_api",
    "run_cursor_api",
    "run_gemini_web",
    "run_google_one_credits",
    "run_grok_bot",
    "run_grok_local",
    "run_openai_cookie_api",
    "run_openrouter_api",
    "run_threaded_provider",
    "save_config",
    "save_snapshot",
    "scrub_credentials",
    "set_manual_cookie",
    "set_openrouter_key",
    "clear_openrouter_key",
    "openrouter_key_status",
    "OPENROUTER_KEY_PATH",
    "to_daemon_thread",
    "update_config_values",
    "update_refresh_interval",
]

PROVIDER_ORDER = ("codex", "claude", "gemini", "antigravity", "grok", "copilot", "cursor", "openrouter", "opencode")
PROVIDER_SOURCE_OPTIONS: dict[str, tuple[str, ...]] = {
    "claude": ("auto", "browser", "oauth", "statusline"),
    "codex": ("auto", "cli", "browser"),
    "grok": ("auto", "billing", "local", "grok-bot"),
}
# The cost scan runs in a detached worker process (cost_worker.py); True keeps it in a
# daemon thread of this process (the fallback when the worker cannot be spawned, and what
# the suite's patched-scan tests run).
COST_SCAN_IN_PROCESS = False
# The provider keys of a config written before `providerCatalog` existed. A saved
# `providers` list is the ENABLED set, so a key missing from it means "turned off" only
# if the catalog the list was saved under knew that key (see _enabled_providers).
_LEGACY_PROVIDER_CATALOG = ("codex", "claude", "gemini", "antigravity", "grok")
# Off until the user turns them on: reading these sends an editor's or the `gh` CLI's sign-in
# token, which nobody chose to share by installing the widget. ui_helpers.js mirrors this set.
# → tests/test_copilot_cursor.py::test_new_setup_leaves_copilot_and_cursor_off
OPT_IN_PROVIDERS = frozenset(("copilot", "cursor"))
CONFIG_PATH = Path.home() / ".tallybar" / "config.json"
MANUAL_COOKIES_PATH = Path.home() / ".tallybar" / "manual_cookies.json"
OPENROUTER_KEY_PATH = Path.home() / ".tallybar" / "openrouter_api_key.json"
SNAPSHOT_PATH = Path.home() / ".tallybar" / "last_snapshot.json"
NOTIFY_STATE_PATH = Path.home() / ".tallybar" / "notify_state.json"
MANUAL_COOKIE_MAX_BYTES = 32 * 1024
OPENROUTER_KEY_MAX_BYTES = 4096
MANUAL_COOKIE_BROWSER = "Manual"
_MANUAL_COOKIE_NAME_RE: re.Pattern[str] | None = None


def _manual_cookie_name_re() -> re.Pattern[str]:
    global _MANUAL_COOKIE_NAME_RE
    if _MANUAL_COOKIE_NAME_RE is None:
        _load_lazy_symbol("re")
        _MANUAL_COOKIE_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
    return _MANUAL_COOKIE_NAME_RE
_MANUAL_PROVIDER_DOMAINS: dict[str, tuple[str, ...]] = {
    "claude": ("claude.ai",),
    "gemini": ("gemini.google.com", "one.google.com", "google.com", "accounts.google.com"),
    "codex": ("chatgpt.com", "openai.com"),
}
DEFAULT_NOTIFY_THRESHOLDS = (90, 100)
# Hysteresis gap for re-arming usage-threshold keys. A rolling-window limit (e.g. Codex's
# 5h session cap) flaps 100→98→100 at the ceiling; without a gap the 100-key re-arms on
# each dip and the critical popup re-fires every few minutes. Re-arm only when usage drops
# meaningfully below the threshold — a genuine window reset drops to ~0 and always re-arms.
_THRESHOLD_REARM_GAP = 10
# Low-water threshold for quota-reset alerts: a live limit reaching 100% arms a
# "depleted|<provider>|<lane>" key that stays armed until usage drops to or below this
# percent, so rolling-window ceiling dips never trigger false reset notifications.
_RESET_RECOVERY_MAX_PCT = 20
# The projected-budget alert re-arms once the projection falls below this share of the budget.
_PROJECTED_REARM_RATIO = 0.95
# Monthly-budget alert levels, as a percent of total spend (not per-limit usage %).
_BUDGET_THRESHOLDS = (80, 100)
# Hysteresis gap for re-arming month-to-date budget keys (budget|all|<t>): hold armed in
# [t - _BUDGET_REARM_GAP, t) so spend hovering near 80% or 100% does not flap alerts.
_BUDGET_REARM_GAP = 5

MISSING_PYGOBJECT_MESSAGE = (
    "PyGObject and libsecret tools are not installed, so TallyBar can't decrypt your browser's cookies. "
    "Install python-gobject (Arch), python3-gi (Debian/Ubuntu), python3-gobject (Fedora), or libsecret-tools, then refresh."
)
COOKIE_DECRYPT_FAILED_MESSAGE = (
    "Browser cookies could not be decrypted. Check KWallet or Secret Service and your browser profile "
    "(native, Flatpak, or Snap), then retry."
)


def _scrub_browser_keyring_diagnostics(browser_diag: dict[str, Any]) -> None:
    """Scrub keyring diagnostic messages in-place so no D-Bus error string leaks credentials."""
    for key in ("kwallet", "secretService", "keyring"):
        entry = browser_diag.get(key)
        if isinstance(entry, dict) and isinstance(entry.get("message"), str):
            entry["message"] = scrub_credentials(entry["message"])


def _browser_keyring_lock_state(browser_diag: dict[str, Any]) -> tuple[str, str]:
    """Return (status, message) when neither KWallet nor Secret Service is unlocked and at
    least one reports wallet-locked or wallet-state-unknown; otherwise ('', '')."""
    raw_kw = browser_diag.get("kwallet")
    raw_ss = browser_diag.get("secretService")
    raw_kr = browser_diag.get("keyring")
    kw: dict[str, Any] = raw_kw if isinstance(raw_kw, dict) else {}
    ss: dict[str, Any] = raw_ss if isinstance(raw_ss, dict) else {}
    kr: dict[str, Any] = raw_kr if isinstance(raw_kr, dict) else {}

    if ss:
        kw_status = str(kw.get("status") or "")
        ss_status = str(ss.get("status") or "")
        if kw_status == "ok" or ss_status == "ok":
            return "", ""

        kw_locked = kw_status == "wallet-locked"
        ss_locked = ss_status == "wallet-locked"
        if kw_locked and ss_locked:
            return (
                "wallet-locked",
                "KWallet and Secret Service are locked; background refresh skipped credential access",
            )
        if kw_locked:
            return "wallet-locked", "KWallet is locked; background refresh skipped credential access"
        if ss_locked:
            return "wallet-locked", "Secret Service keyring is locked; background refresh skipped credential access"

        kw_unknown = kw_status == "wallet-state-unknown"
        ss_unknown = ss_status == "wallet-state-unknown"
        if kw_unknown and ss_unknown:
            return (
                "wallet-state-unknown",
                "Desktop keyring lock state could not be checked during background refresh",
            )
        if kw_unknown:
            return "wallet-state-unknown", "KWallet lock state could not be checked during background refresh"
        if ss_unknown:
            return (
                "wallet-state-unknown",
                "Secret Service keyring lock state could not be checked during background refresh",
            )
        return "", ""

    keyring_diag = kr or kw
    status = str(keyring_diag.get("status") or "")
    backend = str(keyring_diag.get("backend") or "")
    is_secret_service = backend in ("secret-service", "secret-service-cli")
    if status == "wallet-locked":
        return (
            "wallet-locked",
            "Desktop keyring is locked; background refresh skipped credential access"
            if is_secret_service
            else "KWallet is locked; background refresh skipped credential access",
        )
    if status == "wallet-state-unknown":
        return (
            "wallet-state-unknown",
            "Desktop keyring lock state could not be checked during background refresh"
            if is_secret_service
            else "KWallet lock state could not be checked during background refresh",
        )
    return "", ""


def _cookie_decrypt_failed_message(browser_diag: dict[str, Any]) -> str:
    active = str(browser_diag.get("activeKeyring") or "").strip()
    if not active:
        raw_kw = browser_diag.get("kwallet")
        raw_ss = browser_diag.get("secretService")
        kw: dict[str, Any] = raw_kw if isinstance(raw_kw, dict) else {}
        ss: dict[str, Any] = raw_ss if isinstance(raw_ss, dict) else {}
        kw_ok = str(kw.get("status") or "") == "ok"
        ss_ok = str(ss.get("status") or "") == "ok"
        if kw_ok and ss_ok:
            active = "KWallet / Secret Service"
        elif kw_ok:
            active = "KWallet"
        elif ss_ok:
            active = "Secret Service"
    if active:
        return scrub_credentials(
            f"Browser cookies could not be decrypted using {active}. Check {active} and your browser profile "
            "(native, Flatpak, or Snap), then retry."
        )
    return COOKIE_DECRYPT_FAILED_MESSAGE

# Provider statuses that mean the provider needs user action (sign-in / unlock) or hit a
# transient outage worth surfacing. compute_notifications fires ONE desktop notification per
# provider when it first enters one of these, re-armed only when it returns to a healthy
# status (_LIVE_PROVIDER_STATUSES) — so an outage alerts once per episode, never every refresh.
# wallet-state-unknown rides alongside wallet-locked (see the build_snapshot relabel): both mean
# the browser cookies were unreadable this run, not that the user signed out.
_ACTIONABLE_BAD_STATUSES = frozenset((
    "missing-cookies", "unauthorized", "wallet-locked", "wallet-state-unknown",
    "timeout", "api-error", "error",
))

# Statuses that represent a shared failure across providers and coalesce into one desktop
# notification when two or more providers enter the same group in a single refresh.
# missing-cookies and unauthorized are intentionally excluded so each account keeps its own
# sign-in alert.
_COALESCED_STATUS_GROUPS: dict[str, str] = {
    "wallet-locked": "wallet-locked",
    "wallet-state-unknown": "wallet-state-unknown",
    "timeout": "outage",
    "api-error": "outage",
    "error": "outage",
}


def refresh_worst_case_seconds(timeout: float) -> float:
    """Upper bound on build_snapshot's wall time for a given per-provider ``timeout``.

    The cookie branch runs browser-cookie collection (bounded at ``timeout + 1``) followed by
    cookie-dependent providers (``timeout + 1``) concurrently with the non-cookie provider
    TaskGroup (``timeout + 1``); then the lazy OpenAI cookie fallback is capped to whatever
    remains of this budget (at most ``timeout``). When eager cookie collection is skipped,
    lazy cookie collection (at most ``timeout + 1``) and the OpenAI fallback (at most
    ``timeout``) share the same remaining budget after the non-cookie branch (at most
    ``timeout + 1``), preserving the ``3 * timeout + 2`` bound. The cost scan overlaps them
    and is bounded from the start (by the same ``timeout``, whether it runs in a thread or its
    worker is awaited). The widget's refresh watchdog (main.qml ``refreshWatchdogMs``) must
    exceed this plus interpreter startup — otherwise a slow-but-healthy refresh is declared
    dead and its result dropped. → tests/test_backend.py::test_refresh_watchdog_*"""
    return 3 * timeout + 2


def _open_lock_0600(lock_path: Path):
    """Open ``lock_path`` for append at 0600 (owner-only) for flock use.

    A plain ``lock_path.open("a")`` creates the lockfile at 0644 under the default umask,
    leaving these ~/.tallybar coordination files group/world-readable. Create with an
    explicit 0600 mode via ``os.open`` (O_APPEND, never truncate), and best-effort
    tighten a pre-existing lockfile to 0600. flock semantics are unchanged."""
    fd = os.open(str(lock_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    return os.fdopen(fd, "a")


@contextmanager
def _exclusive_state_lock(
    lock_path: Path,
    timeout: float,
    timeout_message: str,
    *,
    ensure_parent: bool = True,
) -> Iterator[None]:
    """Acquire an exclusive flock on ``lock_path`` (0600) with a bounded wait and release on exit."""
    import fcntl
    if ensure_parent:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            lock_path.parent.chmod(0o700)
        except OSError:
            pass
    with _open_lock_0600(lock_path) as lock_fh:
        lock_fd = lock_fh.fileno()
        if not flock_with_timeout(lock_fd, timeout):
            raise TimeoutError(timeout_message)
        try:
            yield
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)


def _hidden_providers(providers: dict[str, Any], config: dict[str, Any] | None) -> set[str]:
    """Provider keys hidden from the enabled provider list (excluded from alerts and
    scoped All-AI budget totals)."""
    if not isinstance(config, dict):
        return set()
    saved_providers = config.get("providers")
    if isinstance(saved_providers, list):
        shown = (set(_enabled_providers(config)) if "providerCatalog" in config
                 else {str(p) for p in saved_providers})
        return {p for p in providers if p not in shown}
    return set()


def _excluded_providers(providers: dict[str, Any], config: dict[str, Any] | None) -> set[str]:
    """Provider keys excluded from per-provider usage and status alerts: muted in settings
    or hidden from the enabled provider list."""
    if not isinstance(config, dict):
        return set()
    raw_muted = config.get("mutedProviders")
    muted = {str(m) for m in raw_muted} if isinstance(raw_muted, (list, tuple)) else set()
    return muted | _hidden_providers(providers, config)


def scoped_providers(providers: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return only providers in scope for All-AI totals and monthly budget tracking
    (visible in ``config.providers``; muted visible providers remain included)."""
    if not config:
        return dict(providers)
    hidden = _hidden_providers(providers, config)
    return {k: v for k, v in providers.items() if k not in hidden}


def all_ai_month_to_date_cost(providers: dict[str, Any], config: dict[str, Any] | None = None) -> float:
    """Total month-to-date pay-per-use cost across in-scope providers, summed from each
    costSummary's calendar-month buckets (``monthlyTokenUsage[].cost`` where ``inMonth``).

    When ``config`` is passed, hidden providers are excluded via ``scoped_providers`` while
    muted visible providers remain included. This is the true MONTH-to-date figure —
    deliberately NOT ``cost30d``, which is a trailing-30-day window and would mislabel a
    "monthly" budget near month boundaries. Guarded so a provider with no costSummary (or a
    degraded scan) contributes 0 rather than raising."""
    _load_lazy_symbol("math")
    total = 0.0
    for provider in scoped_providers(providers, config).values():
        if not isinstance(provider, dict):
            continue
        cost = provider.get("costSummary")
        if not isinstance(cost, dict):
            continue
        mtd = cost.get("costMonthToDate")
        if isinstance(mtd, (int, float)) and not isinstance(mtd, bool) and math.isfinite(mtd):
            total += float(mtd)
            continue
        for bucket in cost.get("monthlyTokenUsage") or []:
            if isinstance(bucket, dict) and bucket.get("inMonth"):
                try:
                    total += float(bucket.get("cost") or 0.0)
                except (TypeError, ValueError):
                    pass
    return total


def all_ai_projected_month_cost(
    providers: dict[str, Any],
    now: time.struct_time | None = None,
    config: dict[str, Any] | None = None,
) -> float:
    """Calendar-pace projection of full-month spend: ``mtd / day_of_month * days_in_month``.

    Deliberately uses the SAME calendar-month window and provider scope as
    ``all_ai_month_to_date_cost`` (and the budget machinery), NOT each provider's
    ``projectedMonthlyCost`` — that figure is a trailing-7d burn × 30, a different basis
    that would clash with a calendar-month budget. Returns mtd unchanged before day 3 of
    the month (day-1/2 extrapolation is wild — the caller skips the alert then anyway)."""
    _load_lazy_symbol("calendar")
    lt = now or time.localtime()
    day_of_month = lt.tm_mday
    days_in_month = calendar.monthrange(lt.tm_year, lt.tm_mon)[1]
    mtd = all_ai_month_to_date_cost(providers, config)
    if day_of_month < 3:
        return mtd
    return mtd / day_of_month * days_in_month


# ---------------------------------------------------------------------------
# Config persistence
# ---------------------------------------------------------------------------

def load_config() -> dict[str, Any]:
    """The saved config, falling back to its ``.bak`` mirror when the main file is unreadable
    (kept as ``.corrupt`` and restored from the mirror), so a corrupt file never reads as "no
    settings" and gets overwritten by the next single-key save. A missing file is always deliberate (writes are
    atomic replaces), so it reads as defaults, never as the backup."""
    if not CONFIG_PATH.exists():
        return {}
    try:
        data = load_json_with_backup(CONFIG_PATH, lambda d: isinstance(d, dict), {})
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _has_cost_summary(provider: Any) -> bool:
    if not isinstance(provider, dict):
        return False
    cost = provider.get("costSummary")
    return isinstance(cost, dict) and bool(cost)


def _is_active_provider(provider: Any) -> bool:
    return _has_live_reading(provider) or _has_cost_summary(provider)


def _unused_opt_in_providers() -> set[str]:
    """Opt-in providers that have never produced a reading on this machine. One that has was
    in use before it became opt-in, so it stays on until the user turns it off."""
    fired, ever = _load_notify_state()
    if ever is None:
        cached = load_snapshot()
        ever = _ever_ok_seed(fired, (cached.get("providers") if isinstance(cached, dict) else None) or {})
    return set(OPT_IN_PROVIDERS - ever)


def _enabled_providers(config: dict[str, Any], providers: dict[str, Any] | None = None) -> list[str]:
    """The enabled provider tabs, in the user's saved order.

    A saved ``providers`` list is the enabled set as of the catalog it was saved under
    (``providerCatalog``; absent = the five pre-catalog keys). A provider that catalog did
    not know is NEW, not switched off, so it is appended; one the catalog knew and the list
    omits stays off. Without a saved list, auto-detect active providers (live reading or
    local costSummary) when ``providers`` is supplied, falling back to every provider
    when none are active. An OPT_IN_PROVIDERS key never used here is not enabled by any of
    these defaults, only by the saved list."""
    saved = config.get("providers")
    if not isinstance(saved, list):
        if isinstance(providers, dict):
            active = [p for p in PROVIDER_ORDER if _is_active_provider(providers.get(p))]
            if active:
                return active
        unused = _unused_opt_in_providers()
        return [p for p in PROVIDER_ORDER if p not in unused]
    catalog = config.get("providerCatalog")
    if not isinstance(catalog, list):
        catalog = list(_LEGACY_PROVIDER_CATALOG)
    known = set(PROVIDER_ORDER)
    seen: set[str] = set()
    enabled: list[str] = []
    unused = _unused_opt_in_providers() if OPT_IN_PROVIDERS.difference(catalog, saved) else set()
    # Grok Bot was its own tab before all Grok usage shared one limit; keeping it on keeps Grok on.
    for raw in saved:
        p = "grok" if raw == "grokbot" else raw
        if isinstance(p, str) and p in known and p not in seen:
            seen.add(p)
            enabled.append(p)
    for p in PROVIDER_ORDER:
        if p not in catalog and p not in seen and p not in unused:
            # Local-only OpenCode stays hidden when no session files exist unless explicitly enabled.
            if p == "opencode" and isinstance(providers, dict) and not _is_active_provider(providers.get(p)):
                continue
            seen.add(p)
            enabled.append(p)
    return enabled or [p for p in PROVIDER_ORDER if p not in OPT_IN_PROVIDERS]


def _effective_default_provider(config: dict[str, Any], enabled: list[str]) -> str:
    """The tab the widget opens on: the saved choice, or the first enabled tab when the saved
    one is hidden (or 'all' when fewer than two providers are enabled). The stored value is
    untouched, so re-enabling providers restores it."""
    saved = config.get("defaultProvider")
    if saved == "all":
        return "all" if len(enabled) >= 2 else enabled[0]
    if saved not in PROVIDER_ORDER:
        return ""
    return saved if saved in enabled else enabled[0]


def _normalize_browser_profile(value: Any) -> str:
    """Canonical ``<browser>:<profile>`` string, or ``""`` for Auto."""
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 256 or "\n" in cleaned or "\r" in cleaned or "\x00" in cleaned:
        return ""
    browser, sep, profile = cleaned.partition(":")
    if not sep or not browser or not profile:
        return ""
    return f"{browser}:{profile}"


def _effective_panel_provider(config: dict[str, Any], enabled: list[str]) -> str:
    """The provider tracked by the compact panel icon: 'all' (default when two or more
    providers are enabled, or the sole enabled provider when only one is enabled), or a
    specific enabled provider key. A hidden pinned provider falls back to the default
    without erasing the stored key so re-enabling it restores the pin."""
    default_target = "all" if len(enabled) >= 2 else enabled[0]
    saved = config.get("panelProvider")
    if saved == "all":
        return default_target
    if saved not in PROVIDER_ORDER:
        return default_target
    return saved if saved in enabled else default_target


def _provider_sources(config: dict[str, Any]) -> dict[str, str]:
    """Per-provider data-source selection, defaulting every configurable provider to ``auto``."""
    raw = config.get("providerSources")
    saved = raw if isinstance(raw, dict) else {}
    out: dict[str, str] = {}
    for provider, allowed in PROVIDER_SOURCE_OPTIONS.items():
        val = saved.get(provider)
        out[provider] = val if isinstance(val, str) and val in allowed else "auto"
    return out


COOKIE_SOURCE_PROVIDERS = ("claude", "gemini", "codex")
MAX_ACCOUNTS_PER_PROVIDER = 5
DEFAULT_ACCOUNT_ID = "default"
DEFAULT_ACCOUNT_LABEL = "Default"
_ACCOUNT_SOURCE_MODES = ("auto", "profile", "manual")
_ACCOUNT_ID_RE: re.Pattern[str] | None = None


def _account_id_re() -> re.Pattern[str]:
    global _ACCOUNT_ID_RE
    if _ACCOUNT_ID_RE is None:
        _load_lazy_symbol("re")
        _ACCOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
    return _ACCOUNT_ID_RE


def _normalize_account_id(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip().lower()
    if not cleaned or not _account_id_re().fullmatch(cleaned):
        return ""
    return cleaned


def _normalize_account_label(value: Any, fallback: str = DEFAULT_ACCOUNT_LABEL) -> str:
    if not isinstance(value, str):
        return fallback
    cleaned = " ".join(value.split()).strip()
    if not cleaned or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        return fallback
    return cleaned[:60]


def _account_from_legacy_cookie_source(source: Any) -> dict[str, Any]:
    norm = _normalize_cookie_source_entry(source)
    if norm == "manual":
        return {"id": DEFAULT_ACCOUNT_ID, "label": DEFAULT_ACCOUNT_LABEL, "sourceMode": "manual"}
    if isinstance(norm, dict):
        return {
            "id": DEFAULT_ACCOUNT_ID,
            "label": DEFAULT_ACCOUNT_LABEL,
            "sourceMode": "profile",
            "browser": norm["browser"],
            "profile": norm["profile"],
        }
    return {"id": DEFAULT_ACCOUNT_ID, "label": DEFAULT_ACCOUNT_LABEL, "sourceMode": "auto"}


def _cookie_source_from_account(account: dict[str, Any]) -> str | dict[str, str]:
    mode = account.get("sourceMode")
    if mode == "manual":
        return "manual"
    if mode == "profile" and isinstance(account.get("browser"), str) and isinstance(account.get("profile"), str):
        return {"browser": account["browser"], "profile": account["profile"]}
    return "auto"


def _normalize_account_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    acct_id = _normalize_account_id(raw.get("id"))
    if not acct_id:
        return None
    label = _normalize_account_label(raw.get("label"), acct_id.replace("-", " ").replace("_", " ").title())
    raw_mode = raw.get("sourceMode")
    mode = raw_mode if isinstance(raw_mode, str) and raw_mode in _ACCOUNT_SOURCE_MODES else "auto"
    entry: dict[str, Any] = {"id": acct_id, "label": label, "sourceMode": mode}
    if mode == "profile":
        pin = _normalize_cookie_source_entry({"browser": raw.get("browser"), "profile": raw.get("profile")})
        if isinstance(pin, dict):
            entry["browser"] = pin["browser"]
            entry["profile"] = pin["profile"]
        else:
            entry["sourceMode"] = "auto"
    return entry


def _normalize_provider_accounts(config: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Return normalized per-provider account lists for COOKIE_SOURCE_PROVIDERS.

    Migrates legacy configs without an ``accounts`` field by synthesizing a single
    ``default`` account from ``cookieSources[provider]`` with zero data loss."""
    raw_accounts = config.get("accounts")
    legacy_sources = _normalize_cookie_sources(config.get("cookieSources"))
    out: dict[str, list[dict[str, Any]]] = {}
    for provider in COOKIE_SOURCE_PROVIDERS:
        raw_list = raw_accounts.get(provider) if isinstance(raw_accounts, dict) else None
        if isinstance(raw_list, list):
            seen: set[str] = set()
            normalized: list[dict[str, Any]] = []
            for item in raw_list:
                entry = _normalize_account_entry(item)
                if entry is None or entry["id"] in seen:
                    continue
                seen.add(entry["id"])
                normalized.append(entry)
                if len(normalized) >= MAX_ACCOUNTS_PER_PROVIDER:
                    break
            out[provider] = normalized if normalized else [_account_from_legacy_cookie_source(legacy_sources.get(provider))]
        else:
            out[provider] = [_account_from_legacy_cookie_source(legacy_sources.get(provider))]
    return out


def _normalize_active_account_ids(
    config: dict[str, Any],
    accounts_map: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, str]:
    accts = _normalize_provider_accounts(config) if accounts_map is None else accounts_map
    raw_active = config.get("activeAccountId")
    out: dict[str, str] = {}
    for provider in COOKIE_SOURCE_PROVIDERS:
        plist = accts.get(provider) or []
        valid_ids = {a["id"] for a in plist}
        chosen = _normalize_account_id(raw_active.get(provider)) if isinstance(raw_active, dict) else ""
        if chosen and chosen in valid_ids:
            out[provider] = chosen
        else:
            out[provider] = plist[0]["id"] if plist else DEFAULT_ACCOUNT_ID
    return out


def _active_account_for_provider(
    accounts_map: dict[str, list[dict[str, Any]]],
    active_ids: dict[str, str],
    provider: str,
) -> dict[str, Any]:
    plist = accounts_map.get(provider) or []
    target_id = active_ids.get(provider)
    for acct in plist:
        if acct["id"] == target_id:
            return acct
    return plist[0] if plist else {"id": DEFAULT_ACCOUNT_ID, "label": DEFAULT_ACCOUNT_LABEL, "sourceMode": "auto"}


def _manual_cookie_key(provider: str, account_id: str | None = None) -> str:
    acct = _normalize_account_id(account_id) if account_id is not None else DEFAULT_ACCOUNT_ID
    return f"{provider}:{acct or DEFAULT_ACCOUNT_ID}"


def _account_cookie_pin(provider: str, account: dict[str, Any]) -> tuple[str, str] | None:
    mode = account.get("sourceMode")
    if mode == "manual":
        return (MANUAL_COOKIE_BROWSER, _manual_cookie_key(provider, account.get("id")))
    if mode == "profile":
        browser = account.get("browser")
        profile = account.get("profile")
        if isinstance(browser, str) and isinstance(profile, str) and browser and profile:
            return (browser, profile)
    return None


def parse_manual_cookie_header(raw: str) -> list[tuple[str, str]]:
    """Validate and parse a manual HTTP Cookie header into (name, value) pairs.

    Rejects empty input, headers exceeding 32 KiB, control characters, and malformed
    segments. Error messages never echo raw cookie values."""
    if not isinstance(raw, str):
        raise ValueError("Cookie header must be text.")
    if len(raw.encode("utf-8")) > MANUAL_COOKIE_MAX_BYTES:
        raise ValueError("Cookie header exceeds 32 KiB limit.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("Cookie header contains invalid control characters.")
    _load_lazy_symbol("re")
    text = raw.strip(" ")
    text = re.sub(r"(?i)^cookie\s*:\s*", "", text).strip(" ")
    if not text:
        raise ValueError("Cookie header is empty.")
    pairs: dict[str, str] = {}
    name_re = _manual_cookie_name_re()
    for segment in text.split(";"):
        part = segment.strip(" ")
        if not part:
            continue
        if "=" not in part:
            raise ValueError("Malformed cookie header: expected semicolon-separated name=value pairs.")
        name, value = part.split("=", 1)
        name = name.strip(" ")
        value = value.strip(" ")
        if not name or not name_re.fullmatch(name):
            raise ValueError("Malformed cookie header: invalid cookie name.")
        if not value:
            continue
        pairs[name] = value
    if not pairs:
        raise ValueError("Malformed cookie header: no valid cookie values found.")
    return list(pairs.items())


def load_manual_cookies() -> dict[str, dict[str, Any]]:
    """Read ~/.tallybar/manual_cookies.json with O_NOFOLLOW and regular-file validation.

    Entries are keyed by ``<provider>:<account_id>``. Legacy flat ``<provider>``
    entries are automatically mapped to ``<provider>:default`` on load."""
    path = MANUAL_COOKIES_PATH
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return {}
        max_file_bytes = (
            MANUAL_COOKIE_MAX_BYTES * len(COOKIE_SOURCE_PROVIDERS) * MAX_ACCOUNTS_PER_PROVIDER
            + 65536
        )
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(max_file_bytes + 1)
    except OSError:
        return {}
    if len(raw) > max_file_bytes:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    legacy_entries: dict[str, dict[str, Any]] = {}
    for raw_key, entry in data.items():
        if not isinstance(raw_key, str) or not isinstance(entry, dict):
            continue
        header = entry.get("header")
        if not isinstance(header, str) or not header:
            continue
        try:
            parsed = parse_manual_cookie_header(header)
        except ValueError:
            continue
        updated_at = entry.get("updatedAt")
        record = {
            "header": header,
            "cookieCount": len(parsed),
            "updatedAt": str(updated_at) if isinstance(updated_at, str) else "",
        }
        if raw_key in COOKIE_SOURCE_PROVIDERS:
            legacy_entries[raw_key] = record
        elif ":" in raw_key:
            provider, sep, acct_raw = raw_key.partition(":")
            acct_id = _normalize_account_id(acct_raw)
            if sep and provider in COOKIE_SOURCE_PROVIDERS and acct_id:
                cleaned[f"{provider}:{acct_id}"] = record
    # Map legacy flat <provider> entries to <provider>:default unless already present.
    for provider, record in legacy_entries.items():
        default_key = _manual_cookie_key(provider, DEFAULT_ACCOUNT_ID)
        if default_key not in cleaned:
            cleaned[default_key] = record
    return cleaned


def manual_cookie_status(
    store_data: dict[str, dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return non-secret manual cookie metadata per provider (active account) and per
    ``<provider>:<account_id>`` key (configured, cookieCount, updatedAt)."""
    data = load_manual_cookies() if store_data is None else store_data
    cfg = load_config() if config is None else config
    accounts_map = _normalize_provider_accounts(cfg)
    active_ids = _normalize_active_account_ids(cfg, accounts_map)
    status: dict[str, dict[str, Any]] = {}

    def _entry_status(entry: Any) -> dict[str, Any]:
        if isinstance(entry, dict) and int(entry.get("cookieCount") or 0) > 0:
            return {
                "configured": True,
                "cookieCount": int(entry["cookieCount"]),
                "updatedAt": str(entry.get("updatedAt") or ""),
            }
        return {"configured": False, "cookieCount": 0, "updatedAt": ""}

    for provider in COOKIE_SOURCE_PROVIDERS:
        active_id = active_ids.get(provider, DEFAULT_ACCOUNT_ID)
        active_key = _manual_cookie_key(provider, active_id)
        entry = None
        if isinstance(data, dict):
            entry = data.get(active_key)
            if entry is None and active_id == DEFAULT_ACCOUNT_ID:
                entry = data.get(provider)
        status[provider] = _entry_status(entry)
        for acct in accounts_map.get(provider) or []:
            key = _manual_cookie_key(provider, acct["id"])
            acct_entry = data.get(key) if isinstance(data, dict) else None
            if acct_entry is None and acct["id"] == DEFAULT_ACCOUNT_ID and isinstance(data, dict):
                acct_entry = data.get(provider)
            status[key] = _entry_status(acct_entry)
    return status


def _save_manual_cookies(data: dict[str, dict[str, Any]]) -> None:
    _atomic_write_text(
        MANUAL_COOKIES_PATH,
        json.dumps(data, indent=2, sort_keys=True) + "\n",
        mode=0o600,
    )


def set_manual_cookie(
    provider: str,
    raw_header: str,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Validate and save a manual Cookie header for ``provider`` (and optional ``account_id``)
    at 0600, then select manual mode for that account."""
    if provider not in COOKIE_SOURCE_PROVIDERS:
        raise ValueError(f"Unsupported manual cookie provider: {provider}")
    _load_lazy_symbol("now_iso")
    pairs = parse_manual_cookie_header(raw_header)
    canonical_header = "; ".join(f"{name}={value}" for name, value in pairs)
    cfg = load_config()
    accounts_map = _normalize_provider_accounts(cfg)
    active_ids = _normalize_active_account_ids(cfg, accounts_map)
    if account_id is not None:
        target_id = _normalize_account_id(account_id)
        if not target_id:
            raise ValueError("Invalid account id.")
    else:
        target_id = active_ids.get(provider, DEFAULT_ACCOUNT_ID)
    store_key = _manual_cookie_key(provider, target_id)

    lock_path = MANUAL_COOKIES_PATH.with_name(".manual_cookies.lock")
    with _exclusive_state_lock(lock_path, 2.0, "Timed out waiting for manual cookie lock"):
        data = load_manual_cookies()
        data[store_key] = {
            "header": canonical_header,
            "cookieCount": len(pairs),
            "updatedAt": now_iso(),
        }
        _save_manual_cookies(data)

    plist = [dict(a) for a in accounts_map.get(provider) or []]
    found = False
    for acct in plist:
        if acct["id"] == target_id:
            acct["sourceMode"] = "manual"
            acct.pop("browser", None)
            acct.pop("profile", None)
            found = True
            break
    if not found:
        if len(plist) >= MAX_ACCOUNTS_PER_PROVIDER:
            raise ValueError(f"Maximum of {MAX_ACCOUNTS_PER_PROVIDER} accounts per provider reached.")
        plist.append({
            "id": target_id,
            "label": _normalize_account_label(target_id.replace("-", " ").replace("_", " ").title()),
            "sourceMode": "manual",
        })
    updates: dict[str, Any] = {"accounts": {provider: plist}}
    if target_id == active_ids.get(provider, DEFAULT_ACCOUNT_ID):
        updates["cookieSources"] = {provider: "manual"}
    return update_config_values(updates)


def clear_manual_cookie(provider: str, account_id: str | None = None) -> dict[str, Any]:
    """Delete the saved manual Cookie header for ``provider`` (and optional ``account_id``)
    and resume Auto if that account was manual."""
    if provider not in COOKIE_SOURCE_PROVIDERS:
        raise ValueError(f"Unsupported manual cookie provider: {provider}")
    cfg = load_config()
    accounts_map = _normalize_provider_accounts(cfg)
    active_ids = _normalize_active_account_ids(cfg, accounts_map)
    if account_id is not None:
        target_id = _normalize_account_id(account_id)
        if not target_id:
            raise ValueError("Invalid account id.")
    else:
        target_id = active_ids.get(provider, DEFAULT_ACCOUNT_ID)
    store_key = _manual_cookie_key(provider, target_id)

    if MANUAL_COOKIES_PATH.parent.exists():
        lock_path = MANUAL_COOKIES_PATH.with_name(".manual_cookies.lock")
        with _exclusive_state_lock(
            lock_path,
            2.0,
            "Timed out waiting for manual cookie lock",
            ensure_parent=False,
        ):
            data = load_manual_cookies()
            if store_key in data:
                del data[store_key]
                _save_manual_cookies(data)
    plist = [dict(a) for a in accounts_map.get(provider) or []]
    changed = False
    for acct in plist:
        if acct["id"] == target_id and acct.get("sourceMode") == "manual":
            acct["sourceMode"] = "auto"
            acct.pop("browser", None)
            acct.pop("profile", None)
            changed = True
            break
    if changed:
        return update_config_values({"accounts": {provider: plist}})
    return cfg


def _validate_openrouter_api_key(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("OpenRouter API key must be text.")
    if len(raw.encode("utf-8")) > OPENROUTER_KEY_MAX_BYTES:
        raise ValueError("OpenRouter API key exceeds maximum length.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("OpenRouter API key contains invalid control characters.")
    cleaned = raw.strip()
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    if not cleaned:
        raise ValueError("OpenRouter API key is empty.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("OpenRouter API key must not contain whitespace.")
    return cleaned


def _load_openrouter_key_record() -> dict[str, Any]:
    path = OPENROUTER_KEY_PATH
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return {}
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(OPENROUTER_KEY_MAX_BYTES + 1024)
    except OSError:
        return {}
    if len(raw) > OPENROUTER_KEY_MAX_BYTES + 1024:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    api_key = data.get("apiKey")
    if not isinstance(api_key, str) or not api_key.strip():
        return {}
    return {
        "apiKey": api_key.strip(),
        "updatedAt": str(data.get("updatedAt") or ""),
    }


def openrouter_key_status() -> dict[str, Any]:
    """Safe metadata for Settings UI — never includes the raw API key."""
    env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    rec = _load_openrouter_key_record()
    file_configured = bool(rec.get("apiKey"))
    if env_key:
        return {
            "configured": True,
            "source": "env",
            "fileConfigured": file_configured,
            "updatedAt": str(rec.get("updatedAt") or ""),
        }
    if file_configured:
        return {
            "configured": True,
            "source": "file",
            "fileConfigured": True,
            "updatedAt": str(rec.get("updatedAt") or ""),
        }
    return {
        "configured": False,
        "source": "",
        "fileConfigured": False,
        "updatedAt": "",
    }


def set_openrouter_key(raw_key: str) -> dict[str, Any]:
    """Validate and store the OpenRouter API key atomically at mode 0600."""
    _load_lazy_symbol("now_iso")
    cleaned = _validate_openrouter_api_key(raw_key)
    import fcntl
    OPENROUTER_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        OPENROUTER_KEY_PATH.parent.chmod(0o700)
    except OSError:
        pass
    lock_path = OPENROUTER_KEY_PATH.with_name(".openrouter_api_key.lock")
    with _open_lock_0600(lock_path) as lock_fh:
        lock_fd = lock_fh.fileno()
        if not flock_with_timeout(lock_fd, 2.0):
            raise TimeoutError("Timed out waiting for OpenRouter key lock")
        try:
            payload = {
                "apiKey": cleaned,
                "updatedAt": now_iso(),
            }
            _atomic_write_text(
                OPENROUTER_KEY_PATH,
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
                mode=0o600,
            )
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    return load_config()


def clear_openrouter_key() -> dict[str, Any]:
    """Delete the saved OpenRouter API key file."""
    import fcntl
    if OPENROUTER_KEY_PATH.parent.exists():
        lock_path = OPENROUTER_KEY_PATH.with_name(".openrouter_api_key.lock")
        with _open_lock_0600(lock_path) as lock_fh:
            lock_fd = lock_fh.fileno()
            if not flock_with_timeout(lock_fd, 2.0):
                raise TimeoutError("Timed out waiting for OpenRouter key lock")
            try:
                try:
                    OPENROUTER_KEY_PATH.unlink()
                except FileNotFoundError:
                    pass
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
    return load_config()


def manual_cookies_for_provider(
    provider: str,
    store_data: dict[str, dict[str, Any]] | None = None,
    account_id: str | None = None,
) -> list[BrowserCookie]:
    """Build domain-scoped BrowserCookie records for a provider account's saved manual Cookie header."""
    if provider not in _MANUAL_PROVIDER_DOMAINS:
        return []
    data = load_manual_cookies() if store_data is None else store_data
    acct = _normalize_account_id(account_id) if account_id is not None else DEFAULT_ACCOUNT_ID
    store_key = _manual_cookie_key(provider, acct)
    entry = data.get(store_key)
    if entry is None and acct == DEFAULT_ACCOUNT_ID:
        entry = data.get(provider)
    if not isinstance(entry, dict):
        return []
    header = entry.get("header")
    if not isinstance(header, str):
        return []
    try:
        pairs = parse_manual_cookie_header(header)
    except ValueError:
        return []
    _load_lazy_symbol("BrowserCookie")
    now_ts = time.time()
    cookie_profile = store_key if account_id is not None else provider
    out: list[BrowserCookie] = []
    for domain in _MANUAL_PROVIDER_DOMAINS[provider]:
        for name, value in pairs:
            out.append(
                BrowserCookie(
                    browser=MANUAL_COOKIE_BROWSER,
                    profile=cookie_profile,
                    host=domain,
                    name=name,
                    path="/",
                    value=value,
                    secure=True,
                    expires_utc=None,
                    expires_unix=None,
                    last_used_unix=now_ts,
                )
            )
    return out


def _read_clipboard_text() -> str:
    """Read plain text from the desktop clipboard using Wayland, X11, or KDE Klipper helpers."""
    _load_lazy_symbol("shutil")
    _load_lazy_symbol("subprocess")
    candidates: list[list[str]] = [
        ["wl-paste", "--no-newline"],
        ["xclip", "-o", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--output"],
        ["qdbus6", "org.kde.klipper", "/klipper", "getClipboardContents"],
    ]
    any_tool = False
    for cmd in candidates:
        if shutil.which(cmd[0]) is None:
            continue
        any_tool = True
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3.0)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            return proc.stdout
    if not any_tool:
        raise ValueError("No clipboard helper found (install wl-clipboard, xclip, or xsel).")
    raise ValueError("Clipboard is empty or unreadable.")


def _clipboard_text_matches(observed: str, expected: str) -> bool:
    if observed == expected:
        return True
    expected_stripped = expected.rstrip("\r\n")
    return bool(expected_stripped) and observed.rstrip("\r\n") == expected_stripped


def _clear_klipper_if_matches(expected_text: str) -> None:
    """Best-effort clear of active Klipper clipboard and matching history entry."""
    try:
        clear_proc = subprocess.run(
            ["qdbus6", "org.kde.klipper", "/klipper", "clearClipboardContents"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if clear_proc.returncode != 0:
        return

    history_changed = False
    idx = 0
    for _ in range(5):
        try:
            item_proc = subprocess.run(
                ["qdbus6", "org.kde.klipper", "/klipper", "getClipboardHistoryItem", str(idx)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=2.0,
            )
        except (OSError, subprocess.SubprocessError):
            break
        if item_proc.returncode != 0 or not item_proc.stdout:
            break
        if not _clipboard_text_matches(item_proc.stdout, expected_text):
            idx += 1
            continue
        try:
            rm_proc: subprocess.CompletedProcess[bytes] | None = subprocess.run(
                ["qdbus6", "org.kde.klipper", "/klipper", "removeClipboardHistoryItem", str(idx)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
        except (OSError, subprocess.SubprocessError):
            rm_proc = None
        if rm_proc is not None and rm_proc.returncode == 0:
            history_changed = True
            continue
        # Plasma Klipper versions without per-item D-Bus removal require clearing history to avoid persisting secrets in history2.lst.
        try:
            clr_hist = subprocess.run(
                ["qdbus6", "org.kde.klipper", "/klipper", "clearClipboardHistory"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
            if clr_hist.returncode == 0:
                history_changed = True
        except (OSError, subprocess.SubprocessError):
            pass
        break

    if history_changed:
        try:
            subprocess.run(
                ["qdbus6", "org.kde.klipper", "/klipper", "saveClipboardHistory"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
        except (OSError, subprocess.SubprocessError):
            pass


def _clear_clipboard_if_matches(expected_text: str) -> None:
    """Clear the desktop clipboard and KDE Klipper history only if it still holds expected_text."""
    if not expected_text:
        return
    _load_lazy_symbol("shutil")
    _load_lazy_symbol("subprocess")
    try:
        current = _read_clipboard_text()
    except (ValueError, OSError, subprocess.SubprocessError):
        return
    if not _clipboard_text_matches(current, expected_text):
        return

    # DEVNULL stdout/stderr prevents xclip's background selection holder from keeping pipes open until timeout.
    clear_commands: list[tuple[list[str], str | None]] = [
        (["wl-copy", "--clear"], None),
        (["xclip", "-i", "-selection", "clipboard"], ""),
        (["xsel", "--clipboard", "--clear"], None),
    ]
    for cmd, stdin_data in clear_commands:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            if stdin_data is None:
                subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
            else:
                subprocess.run(
                    cmd,
                    input=stdin_data,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=2.0,
                )
        except (OSError, subprocess.SubprocessError):
            continue

    if shutil.which("qdbus6") is not None:
        _clear_klipper_if_matches(expected_text)


MANUAL_COOKIE_HANDOFF_DIRNAME = "tallybar-handoff"
MANUAL_COOKIE_HANDOFF_TIMEOUT_SECONDS = 10.0


def _manual_cookie_handoff_root() -> Path:
    """Return the validated realpath of $XDG_RUNTIME_DIR owned by the current user."""
    base = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not base or "\x00" in base:
        raise ValueError("XDG_RUNTIME_DIR is not set; cannot use private handoff.")
    try:
        st = os.stat(base)
    except OSError as exc:
        raise ValueError("XDG_RUNTIME_DIR is not accessible for private handoff.") from exc
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise ValueError("XDG_RUNTIME_DIR is not a user-owned directory.")
    return Path(os.path.realpath(base))


def _manual_cookie_handoff_dir() -> Path:
    """Return the 0700 private handoff directory under $XDG_RUNTIME_DIR and sweep stale files."""
    runtime_root = _manual_cookie_handoff_root()
    handoff_dir = runtime_root / MANUAL_COOKIE_HANDOFF_DIRNAME
    try:
        st = os.lstat(handoff_dir)
    except FileNotFoundError:
        os.mkdir(handoff_dir, 0o700)
        os.chmod(handoff_dir, 0o700)
    else:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise ValueError("Private handoff directory is invalid or not user-owned.")
        if (stat.S_IMODE(st.st_mode) & 0o077) != 0:
            os.chmod(handoff_dir, 0o700)
    # Best-effort sweep of abandoned handoff files older than 5 minutes.
    cutoff = time.time() - 300.0
    try:
        for name in os.listdir(handoff_dir):
            if not name.startswith("handoff-"):
                continue
            candidate = handoff_dir / name
            try:
                cst = os.lstat(candidate)
                if stat.S_ISREG(cst.st_mode) and cst.st_uid == os.getuid() and cst.st_mtime < cutoff:
                    os.unlink(candidate)
            except OSError:
                continue
    except OSError:
        pass
    return handoff_dir


def create_manual_cookie_handoff_file() -> Path:
    """Create an empty 0600 transient handoff file inside $XDG_RUNTIME_DIR with O_NOFOLLOW."""
    import secrets

    handoff_dir = _manual_cookie_handoff_dir()
    for _ in range(8):
        candidate = handoff_dir / f"handoff-{secrets.token_hex(16)}.tmp"
        try:
            fd = os.open(
                str(candidate),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
        except FileExistsError:
            continue
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        return candidate
    raise OSError("Could not allocate private manual cookie handoff file.")


def _validate_handoff_path_in_runtime_dir(path_str: str) -> Path:
    if not path_str or "\x00" in path_str:
        raise ValueError("Invalid manual cookie handoff path.")
    runtime_root = _manual_cookie_handoff_root()
    path = Path(path_str)
    if not path.is_absolute():
        raise ValueError("Manual cookie handoff file must be an absolute path inside XDG_RUNTIME_DIR.")
    parent_real = Path(os.path.realpath(path.parent))
    if parent_real != runtime_root and runtime_root not in parent_real.parents:
        raise ValueError("Manual cookie handoff file must reside inside XDG_RUNTIME_DIR.")
    return path


def read_and_unlink_manual_cookie_handoff(path_str: str) -> str:
    """Read a 0600 transient handoff file in $XDG_RUNTIME_DIR using O_NOFOLLOW and unlink immediately."""
    import errno

    path = _validate_handoff_path_in_runtime_dir(path_str)
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("Refusing symlink for manual cookie handoff file.") from exc
        raise ValueError("Manual cookie handoff file could not be opened.") from exc

    should_unlink = False
    fd_owned = True
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Manual cookie handoff path is not a regular file.")
        if st.st_uid != os.getuid():
            raise ValueError("Manual cookie handoff file is not owned by the current user.")
        should_unlink = True
        if (stat.S_IMODE(st.st_mode) & 0o077) != 0:
            raise ValueError("Manual cookie handoff file must have 0600 permissions.")
        fd_owned = False
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(MANUAL_COOKIE_MAX_BYTES + 64)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Manual cookie handoff file is not valid UTF-8.") from exc
    finally:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        if should_unlink:
            try:
                os.unlink(path)
            except OSError:
                pass


def _write_manual_cookie_handoff_file(path_str: str, payload: bytes) -> None:
    """Write ``payload`` into an existing 0600 $XDG_RUNTIME_DIR handoff file using O_NOFOLLOW."""
    import errno

    path = _validate_handoff_path_in_runtime_dir(path_str)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("Refusing symlink for manual cookie handoff file.") from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (stat.S_IMODE(st.st_mode) & 0o077) != 0:
            raise ValueError("Manual cookie handoff file failed ownership or permission check.")
        view = memoryview(payload)
        written = 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("Short write to manual cookie handoff file.")
            written += n
    finally:
        os.close(fd)


def prepare_manual_cookie_handoff() -> dict[str, Any]:
    """Create a 0600 $XDG_RUNTIME_DIR handoff file and spawn a one-shot loopback receiver."""
    import secrets
    import select

    _load_lazy_symbol("subprocess")
    handoff_path = create_manual_cookie_handoff_file()
    token = secrets.token_hex(32)
    proc = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--manual-cookie-handoff-receiver",
            "--from-file",
            str(handoff_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
        close_fds=True,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(token + "\n")
        proc.stdin.flush()
        proc.stdin.close()
        ready, _, _ = select.select([proc.stdout], [], [], 5.0)
        if not ready:
            raise TimeoutError("Timed out starting private manual cookie handoff receiver.")
        line = proc.stdout.readline().strip()
        proc.stdout.close()
        info = json.loads(line)
        port = int(info["port"])
        if port <= 0 or port > 65535:
            raise ValueError("Invalid handoff receiver port.")
        return {
            "ok": True,
            "port": port,
            "token": token,
            "handoffPath": str(handoff_path),
        }
    except Exception:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            os.unlink(handoff_path)
        except OSError:
            pass
        raise


def _run_manual_cookie_handoff_receiver(handoff_path: str) -> int:
    """Accept one authenticated loopback POST and write it into the 0600 $XDG_RUNTIME_DIR file."""
    import hmac
    import http.server

    expected_token = sys.stdin.readline().strip()
    if len(expected_token) < 32:
        try:
            os.unlink(handoff_path)
        except OSError:
            pass
        return 2

    received = False
    max_body = MANUAL_COOKIE_MAX_BYTES + 64

    class _HandoffHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            nonlocal received
            if self.path != "/handoff":
                self.send_response(404)
                self.end_headers()
                return
            supplied = self.headers.get("X-TallyBar-Handoff-Token", "")
            if not hmac.compare_digest(supplied, expected_token):
                self.send_response(403)
                self.end_headers()
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return
            if length < 0 or length > max_body:
                self.send_response(413)
                self.end_headers()
                return
            body = self.rfile.read(length) if length > 0 else b""
            try:
                _write_manual_cookie_handoff_file(handoff_path, body)
            except (ValueError, OSError):
                self.send_response(500)
                self.end_headers()
                return
            received = True
            resp = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    server = http.server.HTTPServer(("127.0.0.1", 0), _HandoffHandler)
    try:
        port = int(server.server_address[1])
        sys.stdout.write(json.dumps({"port": port}) + "\n")
        sys.stdout.flush()
        # Detach stdio so Plasma's executable DataSource sees EOF from the parent immediately.
        devnull_fd = os.open(os.devnull, os.O_RDWR)
        try:
            os.dup2(devnull_fd, 0)
            os.dup2(devnull_fd, 1)
            os.dup2(devnull_fd, 2)
        finally:
            if devnull_fd > 2:
                os.close(devnull_fd)
        deadline = time.monotonic() + MANUAL_COOKIE_HANDOFF_TIMEOUT_SECONDS
        while not received:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            server.timeout = min(remaining, 1.0)
            server.handle_request()
    finally:
        server.server_close()
        if not received:
            try:
                path = _validate_handoff_path_in_runtime_dir(handoff_path)
                st = os.lstat(path)
                if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid():
                    os.unlink(path)
            except (ValueError, OSError):
                pass
    return 0


def _normalize_cookie_source_entry(value: Any) -> str | dict[str, str]:
    if value == "auto" or value is None:
        return "auto"
    if value == "manual":
        return "manual"
    if isinstance(value, dict):
        browser = value.get("browser")
        profile = value.get("profile")
        if (isinstance(browser, str) and isinstance(profile, str)
                and "\x00" not in browser and "\x00" not in profile):
            b = browser.strip()
            p = profile.strip()
            if b and p and len(b) <= 200 and len(p) <= 200:
                return {"browser": b, "profile": p}
    return "auto"


def _normalize_cookie_sources(raw: Any) -> dict[str, str | dict[str, str]]:
    result: dict[str, str | dict[str, str]] = {p: "auto" for p in COOKIE_SOURCE_PROVIDERS}
    if not isinstance(raw, dict):
        return result
    for provider in COOKIE_SOURCE_PROVIDERS:
        if provider in raw:
            result[provider] = _normalize_cookie_source_entry(raw[provider])
    return result


def _cookie_source_pin(value: Any) -> tuple[str, str] | None:
    norm = _normalize_cookie_source_entry(value)
    if isinstance(norm, dict):
        return (norm["browser"], norm["profile"])
    return None


def _provider_cookie_pin(sources: dict[str, str | dict[str, str]], provider: str) -> tuple[str, str] | None:
    entry = sources.get(provider)
    if entry == "manual":
        return (MANUAL_COOKIE_BROWSER, provider)
    return _cookie_source_pin(entry)


def _browser_profile_store(value: Any) -> tuple[str, str] | None:
    """Parse a normalized ``<browser>:<profile>`` config value into ``(browser, profile)``."""
    normalized = _normalize_browser_profile(value)
    if not normalized:
        return None
    browser, sep, profile = normalized.partition(":")
    if not sep or not browser or not profile:
        return None
    return (browser, profile)


def _pinned_cookie_stores_for_snapshot(
    config: dict[str, Any],
    target_providers: set[str] | None = None,
) -> set[tuple[str, str]] | None:
    """Return the exact set of (browser, profile) stores to scan when every account across
    targeted browser-backed providers has an explicit pin, inherits a global browserProfile
    default, or uses manual cookies; or None when any targeted account is in Auto mode with
    no global browserProfile fallback."""
    enabled = set(_enabled_providers(config)) if target_providers is None else target_providers
    accounts_map = _normalize_provider_accounts(config)
    provider_sources = _provider_sources(config)
    global_fallback = _browser_profile_store(config.get("browserProfile"))
    needed: list[str] = []
    if "claude" in enabled and provider_sources["claude"] in ("auto", "browser"):
        needed.append("claude")
    if "gemini" in enabled or "antigravity" in enabled:
        needed.append("gemini")
    if "codex" in enabled and provider_sources["codex"] in ("auto", "browser"):
        needed.append("codex")
    if not needed:
        return set()
    pins: set[tuple[str, str]] = set()
    for provider in needed:
        for acct in accounts_map.get(provider) or []:
            mode = acct.get("sourceMode")
            if mode == "manual":
                continue
            pin = _account_cookie_pin(provider, acct)
            if pin is None:
                if global_fallback is None:
                    return None
                pins.add(global_fallback)
            else:
                pins.add(pin)
    return pins


def public_config(config: dict[str, Any], providers: dict[str, Any] | None = None) -> dict[str, Any]:
    enabled = _enabled_providers(config, providers)
    accounts_map = _normalize_provider_accounts(config)
    active_ids = _normalize_active_account_ids(config, accounts_map)
    synced_sources = {
        p: _cookie_source_from_account(_active_account_for_provider(accounts_map, active_ids, p))
        for p in COOKIE_SOURCE_PROVIDERS
    }
    return {
        "path": str(CONFIG_PATH),
        "providers": enabled,
        "refreshIntervalMinutes": config.get("refreshIntervalMinutes"),
        "notificationsEnabled": config.get("notificationsEnabled", True),
        "resetAlertsEnabled": config.get("resetAlertsEnabled", True),
        "warningPulseEnabled": config.get("warningPulseEnabled", True),
        "notificationThresholds": config.get("notificationThresholds", list(DEFAULT_NOTIFY_THRESHOLDS)),
        "panelDisplayMode": config.get("panelDisplayMode", "percent"),
        "usageDisplayMode": config.get("usageDisplayMode") if config.get("usageDisplayMode") in _USAGE_DISPLAY_MODES else "used",
        "monthlyBudget": config.get("monthlyBudget", 0),
        "defaultProvider": _effective_default_provider(config, enabled),
        "panelProvider": _effective_panel_provider(config, enabled),
        "claudeSignInFallback": config.get("claudeSignInFallback") is True,
        "offlinePricing": config.get("offlinePricing") is True,
        "browserProfile": _normalize_browser_profile(config.get("browserProfile")),
        "providerSources": _provider_sources(config),
        "cookieSources": synced_sources,
        "accounts": accounts_map,
        "activeAccountId": active_ids,
        "manualCookieStatus": manual_cookie_status(config=config),
        "openrouterKeyStatus": openrouter_key_status(),
        # Per-provider mute. A muted provider is dropped from the panel's
        # attention/badge logic and from desktop notifications, but stays visible in the popup.
        "mutedProviders": config.get("mutedProviders", []),
    }


# Legacy weekly keys ended in the limit's resetAt ISO timestamp, not a label.
_RESET_TIMESTAMP_KEY: re.Pattern[str] | None = None


def _reset_timestamp_re() -> re.Pattern[str]:
    global _RESET_TIMESTAMP_KEY
    if _RESET_TIMESTAMP_KEY is None:
        _load_lazy_symbol("re")
        _RESET_TIMESTAMP_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}T")
    return _RESET_TIMESTAMP_KEY


def _is_weekly_limit(limit: dict[str, Any]) -> bool:
    """A weekly-reset usage window. Matches the QML pace detector: an exact 'weekly' label,
    a label starting 'week', or a 7-day (10080-minute) window."""
    if not isinstance(limit, dict):
        return False
    label = str(limit.get("label") or "").strip().lower()
    if label == "weekly" or label.startswith("week"):
        return True
    if str(limit.get("window") or "").strip().lower() == "weekly":
        return True
    wm = limit.get("windowMinutes")
    return isinstance(wm, (int, float)) and int(wm) == 10080


def _load_notify_state() -> tuple[set[str], set[str] | None]:
    """The notification state: the set of (provider|label|threshold) crossings already
    notified, and the providers that have ever returned a live reading (None when the file
    predates that set). A crossing stays 'fired' until usage drops back below the threshold
    (which removes it and re-arms it) — so the user is alerted once per crossing, not every
    refresh."""
    try:
        data = json.loads(NOTIFY_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return set(), None
    if not isinstance(data, dict):
        return set(), None
    fired = data.get("fired")
    ever = data.get("everOk")
    return (set(str(k) for k in fired) if isinstance(fired, list) else set(),
            set(str(k) for k in ever) if isinstance(ever, list) else None)


def _save_notify_state(fired: set[str], ever_ok: set[str]) -> None:
    try:
        _atomic_write_text(NOTIFY_STATE_PATH, json.dumps({"fired": sorted(fired), "everOk": sorted(ever_ok)}))
    except Exception:
        pass


def _has_live_reading(provider: Any) -> bool:
    """A healthy status carrying at least one fresh (not carried-forward) limit row."""
    if not isinstance(provider, dict) or provider.get("status") != "ok" or provider.get("stale"):
        return False
    return any(isinstance(lim, dict) and not lim.get("stale") for lim in provider.get("limits") or [])


def _ever_ok_seed(fired: set[str], prior_providers: Any = None) -> set[str]:
    """Providers (and provider:account keys) known to have worked before the notification state tracked it:
    those with live data in the previous snapshot (``prior_providers``, else the cached one), plus those
    already alerted as broken (their armed status key proves they once worked or were alerted on). Keeps
    an existing user's currently-broken provider alerting after upgrade."""
    cached = prior_providers if prior_providers is not None else load_snapshot().get("providers")
    seeded: set[str] = set()
    if isinstance(cached, dict):
        for k, p in cached.items():
            if _has_live_reading(p):
                seeded.add(k)
            if isinstance(p, dict) and isinstance(p.get("accounts"), list):
                for acct in p["accounts"]:
                    if isinstance(acct, dict) and acct.get("id") and _has_live_reading(acct):
                        seeded.add(f"{k}:{acct['id']}")
    return seeded | {k.split("|", 1)[1] for k in fired if k.startswith("status|")}


def never_worked_providers(providers: dict[str, Any], prior_providers: Any = None) -> list[str]:
    """Providers in the snapshot that have never produced a live reading on this machine,
    for the widget's first-run hint."""
    fired, ever = _load_notify_state()
    if ever is None:
        ever = _ever_ok_seed(fired, prior_providers)
    return sorted(k for k in providers if k not in ever and not _has_live_reading(providers[k]))


def _status_notification(pkey: str, plabel: str, status: str, provider: dict[str, Any]) -> dict[str, Any]:
    """Desktop-notification payload for a provider that just entered an actionable-bad
    status. The wording lives here so it stays in one place; the QML side only reads
    title/body/urgency. Shape mirrors the usage/budget notifications (provider/label/urgency)
    so a caller can filter uniformly."""
    msg = str(provider.get("message") or "").strip()
    if status == "wallet-locked":
        title = f"{plabel}: KWallet locked"
        body = f"Unlock KWallet so TallyBar can read {plabel}'s session usage."
    elif status == "wallet-state-unknown":
        title = f"{plabel}: KWallet unavailable"
        body = f"TallyBar couldn't check KWallet, so {plabel}'s session usage is unavailable."
    elif status == "missing-cookies":
        title = f"{plabel}: sign-in needed"
        body = f"TallyBar can't read {plabel}'s browser session — sign in, then refresh."
    elif status == "unauthorized":
        title = f"{plabel}: sign-in needed"
        body = msg or f"{plabel} rejected the saved session — sign in again to restore usage."
    elif status == "timeout":
        title = f"{plabel}: not responding"
        body = f"The {plabel} usage request timed out."
    else:  # api-error
        title = f"{plabel}: usage error"
        body = msg or f"Couldn't load {plabel} usage."
    notif: dict[str, Any] = {
        "kind": "status",
        "provider": pkey,
        "providerLabel": plabel,
        "label": "Status",
        "status": status,
        "message": msg,
        "urgency": "normal",
        "title": title,
        "body": body,
    }
    message_key = str(provider.get("messageKey") or "").strip()
    if message_key and message_key != "no-usage-data" and (
        message_key != "missing-cookies" or status == "missing-cookies"
    ):
        notif["messageKey"] = message_key
    return notif


def _grouped_status_notification(group: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Desktop-notification payload coalescing two or more providers that entered a shared
    failure group in the same refresh."""
    provider_keys = [str(item.get("provider") or "") for item in items]
    provider_labels = [str(item.get("providerLabel") or item.get("provider") or "") for item in items]
    joined = ", ".join(provider_labels)
    if group == "wallet-locked":
        status = "wallet-locked"
        title = "KWallet locked"
        body = f"Unlock KWallet so TallyBar can read session usage for {joined}."
    elif group == "wallet-state-unknown":
        status = "wallet-state-unknown"
        title = "KWallet unavailable"
        body = f"TallyBar couldn't check KWallet, so session usage is unavailable for {joined}."
    elif all(str(item.get("status") or "") == "timeout" for item in items):
        status = "timeout"
        title = "Providers not responding"
        body = f"Usage requests timed out for {joined}."
    else:
        status = "api-error"
        title = "Multiple providers unavailable"
        body = f"Couldn't load usage for {joined}."
    urgency = "critical" if any(item.get("urgency") == "critical" for item in items) else "normal"
    return {
        "kind": "status",
        "provider": "all",
        "providers": provider_keys,
        "providerLabel": joined,
        "providerLabels": provider_labels,
        "label": "Status",
        "status": status,
        "message": "",
        "urgency": urgency,
        "title": title,
        "body": body,
    }


def _coalesce_status_notifications(notifications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse newly emitted status alerts that share a common failure group in the same
    refresh into a single notification, preserving single-provider payloads and order."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for notif in notifications:
        if notif.get("kind") != "status":
            continue
        group = _COALESCED_STATUS_GROUPS.get(str(notif.get("status") or ""))
        if group:
            grouped.setdefault(group, []).append(notif)

    emitted_groups: set[str] = set()
    coalesced: list[dict[str, Any]] = []
    for notif in notifications:
        if notif.get("kind") == "status":
            group = _COALESCED_STATUS_GROUPS.get(str(notif.get("status") or ""))
            if group and len(grouped.get(group, ())) >= 2:
                if group not in emitted_groups:
                    emitted_groups.add(group)
                    coalesced.append(_grouped_status_notification(group, grouped[group]))
                continue
        coalesced.append(notif)
    return coalesced


def compute_notifications(providers: dict[str, Any], config: dict[str, Any],
                          cost_available: bool = True,
                          now: time.struct_time | None = None,
                          prior_providers: Any = None) -> list[dict[str, Any]]:
    """Detect usage-limit threshold crossings and return only the NEWLY-crossed ones
    (de-duped via NOTIFY_STATE_PATH so each crossing alerts once). The QML side fires
    these via notify-send. Returns [] when notifications are disabled — but still keeps
    the armed-set tracking current usage so toggling notifications off→on neither
    replays old crossings nor suppresses a fresh one.

    ``cost_available=False`` (the cost scan timed out or errored this run) HOLDS the
    budget armed-state untouched, exactly like a transiently-failed provider holds its
    usage keys: a missing costSummary reads as $0 month-to-date, and evaluating the budget
    against that would re-arm every crossing and replay the alert on the next good run.

    ``prior_providers`` is the providers map of the snapshot cached BEFORE this run; a state
    file without the ever-worked set is seeded from it (main() overwrites the cache first)."""
    enabled = config.get("notificationsEnabled", True) is not False
    reset_alerts_enabled = config.get("resetAlertsEnabled", True) is not False
    raw_thresholds = config.get("notificationThresholds") or list(DEFAULT_NOTIFY_THRESHOLDS)
    if not isinstance(raw_thresholds, (list, tuple)):
        # A hand-edited config.json can hold a scalar here; iterating it would raise and
        # (before the main() tail guard) kill the whole refresh's stdout.
        raw_thresholds = list(DEFAULT_NOTIFY_THRESHOLDS)
    thresholds = sorted({int(t) for t in raw_thresholds if isinstance(t, (int, float)) and 0 < t <= 100})
    lock_path = NOTIFY_STATE_PATH.parent / ".notify.lock"
    # Bounded wait so two concurrent --once invocations can't lost-update the armed-set
    # (the loser raises, caught by main()'s post-snapshot tail guard: notifications=[]).
    with _exclusive_state_lock(
        lock_path,
        5.0,
        "could not acquire notify-state lock (another write in progress)",
    ):
        previously_fired, ever_ok_saved = _load_notify_state()
        ever_ok: set[str] = (_ever_ok_seed(previously_fired, prior_providers) if ever_ok_saved is None
                             else set(ever_ok_saved))
        if not thresholds:
            # No alerts to raise, but the ever-worked set still has to be kept for the hint.
            ever_ok |= {k for k, p in providers.items() if _has_live_reading(p)}
            if ever_ok != ever_ok_saved:
                _save_notify_state(previously_fired, ever_ok)
            return []
        # Seed from the persisted armed-set: a timed-out provider returns limits:[] and must
        # not re-arm its crossings.
        # → tests/test_features.py::test_compute_notifications_no_rearm_on_transient_provider_failure
        now_fired: set[str] = set(previously_fired)
        notifications: list[dict[str, Any]] = []
        # Muted or hidden providers raise no per-provider usage/status notifications;
        # their armed-set keys are left untouched (like a transient failure), so
        # unmuting doesn't replay old crossings. Monthly budget checks below exclude
        # only hidden providers so muted visible providers still count toward totals.
        muted = _excluded_providers(providers, config)
        budget_providers = scoped_providers(providers, config)
        # Armed keys written before lanes carried their window in the key: a lane that was
        # armed under the old key stays armed under its new one on the first run.
        migrated: set[str] = set()
        for pkey, provider in providers.items():
            if not isinstance(provider, dict):
                continue
            if _has_live_reading(provider):
                ever_ok.add(pkey)
            raw_accounts = provider.get("accounts")
            valid_accounts = [
                a for a in raw_accounts
                if isinstance(a, dict) and isinstance(a.get("id"), str) and a.get("id")
            ] if isinstance(raw_accounts, list) else []
            plabel = str(provider.get("label") or pkey.title())
            if valid_accounts:
                is_multi = len(valid_accounts) > 1
                eval_targets: list[tuple[str, dict[str, Any], str, str, bool]] = [
                    (
                        f"{pkey}:{a['id']}",
                        a,
                        str(a["id"]),
                        str(a.get("label") or a["id"]),
                        is_multi,
                    )
                    for a in valid_accounts
                ]
            else:
                eval_targets = [(pkey, provider, "", "", False)]

            for acct_key, target, acct_id, acct_label, is_multi in eval_targets:
                if _has_live_reading(target):
                    ever_ok.add(acct_key)
                    ever_ok.add(pkey)
                if pkey in muted:
                    continue
                display_label = f"{plabel} ({acct_label})" if (is_multi and acct_label) else plabel
                migrate_legacy_provider_key = bool(acct_id) and (not is_multi or acct_id == DEFAULT_ACCOUNT_ID)
                # Status-transition alerts: fire ONCE when a provider/account first enters an
                # actionable-bad status (sign-in / unlock / timeout / api-error), re-armed only
                # when it returns to a healthy status.
                status = str(target.get("status") or "")
                skey = f"status|{acct_key}"
                legacy_skey = f"status|{pkey}" if migrate_legacy_provider_key else ""
                target_ever_ok = (acct_key in ever_ok) or (migrate_legacy_provider_key and pkey in ever_ok)
                if legacy_skey and legacy_skey in previously_fired and skey not in previously_fired:
                    migrated.add(skey)
                    now_fired.add(skey)
                if legacy_skey:
                    now_fired.discard(legacy_skey)
                if status in _ACTIONABLE_BAD_STATUSES and target_ever_ok:
                    if skey not in previously_fired and skey not in migrated and enabled:
                        snotif = _status_notification(pkey, display_label, status, target)
                        if acct_id:
                            snotif["accountId"] = acct_id
                            snotif["accountLabel"] = acct_label
                        notifications.append(snotif)
                    now_fired.add(skey)
                elif status in _LIVE_PROVIDER_STATUSES:
                    now_fired.discard(skey)  # recovered -> re-arm for the next outage
                target_live = (not status or status in _LIVE_PROVIDER_STATUSES) and not target.get("stale")
                for limit in target.get("limits", []) or []:
                    if not isinstance(limit, dict) or limit.get("isExtraUsage"):
                        continue
                    label = str(limit.get("label") or "").strip() or "Usage"
                    try:
                        pct = float(limit.get("percent") or 0.0)
                    except (TypeError, ValueError):
                        continue
                    # Antigravity's 5-hour and weekly lanes share a label and differ in window,
                    # so the window is part of every armed key.
                    window = str(limit.get("window") or "").strip().lower()
                    lane = f"{label}|{window}" if window else label
                    if target_live and not limit.get("stale"):
                        depleted_key = f"depleted|{acct_key}|{lane}"
                        legacy_depleted_key = f"depleted|{pkey}|{lane}" if migrate_legacy_provider_key else ""
                        was_depleted = (
                            depleted_key in previously_fired
                            or (bool(legacy_depleted_key) and legacy_depleted_key in previously_fired)
                        )
                        if legacy_depleted_key:
                            now_fired.discard(legacy_depleted_key)
                        if pct >= 100.0:
                            now_fired.add(depleted_key)
                        elif pct <= _RESET_RECOVERY_MAX_PCT and was_depleted:
                            now_fired.discard(depleted_key)
                            if enabled and reset_alerts_enabled:
                                rnotif: dict[str, Any] = {
                                    "kind": "quota-reset",
                                    "provider": pkey,
                                    "providerLabel": plabel,
                                    "label": label,
                                    "percent": round(pct, 1),
                                    "urgency": "normal",
                                    "title": f"{display_label}: {label} quota reset",
                                    "body": f"{label} usage reset ({pct:.0f}% used) — ready to resume.",
                                }
                                if acct_id:
                                    rnotif["accountId"] = acct_id
                                    rnotif["accountLabel"] = acct_label
                                notifications.append(rnotif)
                    if _is_weekly_limit(limit):
                        legacy_weekly_keys = [f"weekly80|{acct_key}|{lane}"]
                        if window:
                            legacy_weekly_keys.append(f"weekly80|{acct_key}|{label}")
                        if migrate_legacy_provider_key:
                            legacy_weekly_keys.append(f"weekly80|{pkey}|{lane}")
                            if window:
                                legacy_weekly_keys.append(f"weekly80|{pkey}|{label}")
                        if 80 in thresholds and pct >= 80 - _THRESHOLD_REARM_GAP:
                            key80 = f"{acct_key}|{lane}|80"
                            if (key80 not in previously_fired
                                    and any(lk in previously_fired for lk in legacy_weekly_keys)):
                                migrated.add(key80)
                                now_fired.add(key80)
                        for lk in legacy_weekly_keys:
                            now_fired.discard(lk)
                        for stale in [k for k in now_fired
                                      if (k.startswith(f"weekly80|{acct_key}|")
                                          or (migrate_legacy_provider_key and k.startswith(f"weekly80|{pkey}|")))
                                      and _reset_timestamp_re().match(k.rsplit("|", 1)[-1])]:
                            now_fired.discard(stale)
                    # Arm each threshold this limit currently exceeds; re-arm only below
                    # t - _THRESHOLD_REARM_GAP, holding the armed state in the gap band.
                    for t in thresholds:
                        key = f"{acct_key}|{lane}|{t}"
                        legacy_keys: list[str] = []
                        if window:
                            legacy_keys.append(f"{acct_key}|{label}|{t}")
                        if migrate_legacy_provider_key:
                            legacy_keys.append(f"{pkey}|{lane}|{t}")
                            if window:
                                legacy_keys.append(f"{pkey}|{label}|{t}")
                        for lk in legacy_keys:
                            if (pct >= t - _THRESHOLD_REARM_GAP and lk in previously_fired
                                    and key not in previously_fired):
                                migrated.add(key)
                                now_fired.add(key)
                            now_fired.discard(lk)
                        if pct >= t:
                            now_fired.add(key)
                        elif pct < t - _THRESHOLD_REARM_GAP:
                            now_fired.discard(key)
                    # Notify on the HIGHEST threshold this limit currently exceeds, so a jump
                    # straight past 90→100 alerts once at 100, not twice.
                    crossed = [t for t in thresholds if pct >= t]
                    if not crossed:
                        continue
                    top = max(crossed)
                    key = f"{acct_key}|{lane}|{top}"
                    if key in previously_fired or key in migrated:
                        continue
                    if not enabled:
                        continue  # state still tracks the crossing
                    at_limit = top >= 100
                    notif_item: dict[str, Any] = {
                        "kind": "usage-threshold",
                        "provider": pkey,
                        "providerLabel": plabel,
                        "label": label,
                        "percent": round(pct, 1),
                        "threshold": top,
                        "urgency": "critical" if at_limit else "normal",
                        "title": f"{display_label}: {label} {'limit reached' if at_limit else f'{top}% used'}",
                        "body": (f"{label} is at {pct:.0f}% — limit reached." if at_limit
                                 else f"{label} usage has passed {top}% ({pct:.0f}%)."),
                    }
                    if acct_id:
                        notif_item["accountId"] = acct_id
                        notif_item["accountLabel"] = acct_label
                    label_key = str(limit.get("labelKey") or "").strip()
                    if label_key:
                        notif_item["labelKey"] = label_key
                    notifications.append(notif_item)
        # Monthly-budget crossings: total month-to-date spend vs the user's optional budget.
        # Shares the same armed-set + de-dup as the usage crossings above — its keys are
        # namespaced "budget|all|<pct>", disjoint from the "<provider>|<label>|<pct>" usage
        # keys, so a single state write covers both and neither re-fires the other. As with
        # usage, the armed-set tracks the crossing even while notifications are disabled (so a
        # later enable doesn't replay it), and only EMITS while enabled.
        try:
            budget = float(config.get("monthlyBudget") or 0.0)
        except (TypeError, ValueError):
            budget = 0.0
        # No cost data this run -> hold (don't evaluate against a phantom $0). Also holds
        # when no in-scope provider carries a costSummary at all (nothing to compare against).
        has_cost = cost_available and any(
            isinstance(p, dict) and isinstance(p.get("costSummary"), dict) for p in budget_providers.values())
        if budget > 0.0 and has_cost:
            mtd = all_ai_month_to_date_cost(budget_providers)
            pct = (mtd / budget) * 100.0
            for t in _BUDGET_THRESHOLDS:
                key = f"budget|all|{t}"
                if pct >= t:
                    now_fired.add(key)
                elif pct < t - _BUDGET_REARM_GAP:
                    now_fired.discard(key)
            crossed = [t for t in _BUDGET_THRESHOLDS if pct >= t]
            if crossed:
                top = max(crossed)
                key = f"budget|all|{top}"
                if key not in previously_fired and enabled:
                    at_limit = top >= 100
                    notifications.append({
                        "kind": "budget-threshold",
                        "provider": "all",
                        "providerLabel": "All AI",
                        "label": "Monthly budget",
                        "percent": round(pct, 1),
                        "threshold": top,
                        "mtd": round(mtd, 2),
                        "budget": round(budget, 2),
                        "urgency": "critical" if at_limit else "normal",
                        "title": ("All AI: monthly budget reached" if at_limit
                                  else f"All AI: {top}% of monthly budget"),
                        "body": f"${mtd:,.2f} of ${budget:,.0f} this month ({pct:.0f}%).",
                    })
            # Predictive crossing: warn ONCE when projected full-month spend first
            # crosses the budget while actual spend is still under it — the real-spend 100%
            # alert above owns the crossing once mtd reaches budget. Calendar-pace projection
            # (all_ai_projected_month_cost). Hysteresis: arm at projected >= budget, re-arm
            # (discard) only once projected falls back below _PROJECTED_REARM_RATIO of budget, so a projection
            # hovering at the boundary doesn't flap. Day-of-month < 3 → projection == mtd, so
            # the arm condition (projected >= budget while mtd < budget) can't trip early.
            proj_key = "budget|all|projected"
            lt = now or time.localtime()
            projected = all_ai_projected_month_cost(budget_providers, lt)
            if mtd < budget and projected >= budget:
                if proj_key not in previously_fired and enabled:
                    _load_lazy_symbol("calendar")
                    dim = calendar.monthrange(lt.tm_year, lt.tm_mon)[1]
                    elapsed_pct = lt.tm_mday / dim * 100.0
                    notifications.append({
                        "kind": "budget-projected",
                        "provider": "all",
                        "providerLabel": "All AI",
                        "label": "Monthly budget",
                        "percent": round((projected / budget) * 100.0, 1),
                        "threshold": 100,
                        "projected": round(projected, 2),
                        "budget": round(budget, 2),
                        "elapsedPct": round(elapsed_pct, 1),
                        "urgency": "normal",
                        "title": "All AI: on pace to exceed monthly budget",
                        "body": (f"Projected ${projected:,.2f} vs ${budget:,.0f} budget "
                                 f"({elapsed_pct:.0f}% of month elapsed)."),
                    })
                now_fired.add(proj_key)
            elif projected < budget * _PROJECTED_REARM_RATIO:
                now_fired.discard(proj_key)
            # else (between the re-arm ratio and 100% of budget, or mtd >= budget): hold the current armed state.
        if now_fired != previously_fired or ever_ok != ever_ok_saved:
            _save_notify_state(now_fired, ever_ok)
    return _coalesce_status_notifications(notifications)


def save_config(config: dict[str, Any]) -> dict[str, Any]:
    save_json_with_backup(CONFIG_PATH, config, indent=2, sort_keys=True, strict=True)
    return config


def save_snapshot(snapshot: dict[str, Any]) -> None:
    """Atomically cache the latest snapshot so the widget can paint last-known
    values instantly on cold start. Best-effort: never let a write failure
    affect the snapshot that is being printed to stdout."""
    try:
        _atomic_write_text(SNAPSHOT_PATH, _dump_json(snapshot, False))
    except Exception:
        pass


def load_snapshot_with_status() -> tuple[dict[str, Any], str]:
    """Load the cached snapshot along with its state: 'ok', 'missing', or 'corrupt'."""
    try:
        with SNAPSHOT_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}, "missing"
    except Exception:
        return {}, "corrupt"
    if not isinstance(data, dict):
        return {}, "corrupt"
    return data, "ok"


def load_snapshot() -> dict[str, Any]:
    data, _ = load_snapshot_with_status()
    return data


# Statuses that mean a provider actually produced usable data this run. build_snapshot
# always returns top-level ok=True (per-provider fallbacks carry the real status), so
# the cache-quality gate keys off these instead.
_LIVE_PROVIDER_STATUSES = frozenset(("ok", "cookies-ready"))


def _snapshot_has_live_data(snapshot: Any, names: Any = None) -> bool:
    """True if any provider in the snapshot reached a healthy status. Used to avoid
    overwriting the last-known-GOOD cache with a fully-degraded snapshot (every
    provider timed out/errored during a transient network/KWallet outage), which
    would make cold start paint a wall of 'timed out' until the next live refresh. ``names``
    limits it to those providers (the ones a refresh actually fetched)."""
    if not isinstance(snapshot, dict):
        return False
    providers = snapshot.get("providers")
    if not isinstance(providers, dict):
        return False
    return any(isinstance(p, dict) and p.get("status") in _LIVE_PROVIDER_STATUSES
               for k, p in providers.items() if names is None or k in names)


def _provider_has_live_data(snapshot: Any, provider: str) -> bool:
    """True if ``provider`` in ``snapshot`` reached a healthy status."""
    if not isinstance(snapshot, dict):
        return False
    providers = snapshot.get("providers")
    if not isinstance(providers, dict):
        return False
    entry = providers.get(provider)
    return isinstance(entry, dict) and entry.get("status") in _LIVE_PROVIDER_STATUSES


def _parse_iso_utc(value: Any) -> dt.datetime | None:
    try:
        ts = dt.datetime.fromisoformat(str(value))
    except Exception:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=dt.UTC)


def _stale_origin(cached: dict[str, Any], entry: dict[str, Any]) -> tuple[str, float] | None:
    """``(staleAsOf, age_seconds)`` of a cached reading: an ``entry`` that was itself carried
    keeps its original ``staleAsOf`` (so repeated carries cannot ratchet the age), else the
    entry's own ``fetchedAt`` (else the cached snapshot's timestamp). None when neither parses."""
    prior = entry.get("staleAsOf")
    if isinstance(prior, str) and prior:
        origin = _parse_iso_utc(prior)
        if origin is not None:
            return prior, (dt.datetime.now(dt.UTC) - origin).total_seconds()
    origin_ts = _reading_time(cached, entry)
    ts = _parse_iso_utc(origin_ts)
    if ts is None:
        return None
    return str(origin_ts), (dt.datetime.now(dt.UTC) - ts).total_seconds()


def _reading_time(cached: dict[str, Any], entry: dict[str, Any]) -> Any:
    """When ``entry`` was fetched: its own ``fetchedAt``, else the cached snapshot's timestamp.
    A provider the refresh did not target is copied forward under a newer snapshot timestamp,
    so only ``fetchedAt`` dates it. → tests/test_backend.py::test_carry_forward_ages_from_entry_fetched_at"""
    fetched = entry.get("fetchedAt")
    if isinstance(fetched, str) and _parse_iso_utc(fetched) is not None:
        return fetched
    return cached.get("timestamp")


_COST_CARRY_MAX_SECONDS = 6 * 3600


def carry_forward_cost_summaries(providers: dict[str, Any], cached: Any,
                                 names: Any = None) -> None:
    """Copy the cached snapshot's ``costSummary`` onto ``providers`` (flagged ``stale`` with
    the original ``staleAsOf``) for a cost scan that timed out or failed, so one slow scan
    does not blank every provider's cost. Only readings under six hours old and from the same
    local calendar day are carried; ``names`` limits it to those providers. A provider that
    exists only through its cost summary (Grok) is recreated from the cached entry."""
    if not isinstance(cached, dict) or not isinstance(cached.get("providers"), dict):
        return
    today = dt.datetime.now().astimezone().date()
    for name, entry in cached["providers"].items():
        if names is not None and name not in names:
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("costSummary"), dict):
            continue
        origin = _stale_origin(cached, entry["costSummary"])
        if origin is None or not 0 <= origin[1] <= _COST_CARRY_MAX_SECONDS:
            continue
        origin_dt = _parse_iso_utc(origin[0])
        if origin_dt is None or origin_dt.astimezone().date() != today:
            continue
        target = providers.get(name)
        if not isinstance(target, dict):
            _load_lazy_symbol("default_provider")
            target = providers[name] = default_provider(
                str(entry.get("label") or name.title()), str(entry.get("source") or name))
        elif isinstance(target.get("costSummary"), dict):
            continue
        _load_lazy_symbol("copy")
        summary = copy.deepcopy(entry["costSummary"])
        summary["stale"] = True
        summary["staleAsOf"] = origin[0]
        target["costSummary"] = summary


def fill_cost_from_finished_run(providers: dict[str, Any], doc: Any, names: Any,
                                cached: Any) -> set[str]:
    """Fill ``names`` that have no ``costSummary`` from ``doc``, a finished scan run that the
    current refresh's own scan did not replace (it timed out first), flagged ``stale`` with
    the run's start as ``staleAsOf``. Same limits as the carry (under six hours old, same local
    calendar day), and a cached summary whose origin is newer than the run wins. Returns the
    names filled."""
    filled: set[str] = set()
    if not isinstance(doc, dict) or not isinstance(doc.get("summaries"), dict):
        return filled
    started = doc.get("startedAt")
    _load_lazy_symbol("math")
    if isinstance(started, bool) or not isinstance(started, (int, float)) or not math.isfinite(started):
        return filled
    if not 0 <= time.time() - started <= _COST_CARRY_MAX_SECONDS:
        return filled
    started_dt = dt.datetime.fromtimestamp(started, dt.UTC)
    if started_dt.astimezone().date() != dt.datetime.now().astimezone().date():
        return filled
    stamp = started_dt.astimezone().isoformat(timespec="seconds")
    errors: dict[str, Any] = doc["errors"] if isinstance(doc.get("errors"), dict) else {}
    cached_providers = cached.get("providers") if isinstance(cached, dict) else None
    for name in names:
        summary = doc["summaries"].get(name)
        if not isinstance(summary, dict) or name in errors:
            continue
        target = providers.get(name)
        if isinstance(target, dict) and isinstance(target.get("costSummary"), dict):
            continue
        entry = cached_providers.get(name) if isinstance(cached_providers, dict) else None
        if isinstance(entry, dict) and isinstance(entry.get("costSummary"), dict):
            origin = _stale_origin(cached, entry["costSummary"])
            origin_dt = _parse_iso_utc(origin[0]) if origin else None
            if origin_dt is not None and origin_dt > started_dt:
                continue
        if not isinstance(target, dict):
            _load_lazy_symbol("default_provider")
            label = entry.get("label") if isinstance(entry, dict) else None
            source = entry.get("source") if isinstance(entry, dict) else None
            target = providers[name] = default_provider(
                str(label or name.title()), str(source or name))
        _load_lazy_symbol("copy")
        filled_summary = copy.deepcopy(summary)
        filled_summary.pop("_activeBlockContext", None)
        filled_summary["stale"] = True
        filled_summary["staleAsOf"] = stamp
        target["costSummary"] = filled_summary
        filled.add(name)
    return filled


def carry_forward_partial_antigravity_lanes(provider: dict[str, Any],
                                            cached: Any,
                                            *, max_stale_seconds: int = 900) -> dict[str, Any]:
    """Freeze last-known Antigravity session lanes across a ``partial`` cloud read.

    A ``partial`` Antigravity result is authenticated but carries NO session lanes — the full
    per-model quota endpoint 403'd and only the Gemini-only daily quota answered. Because the OTHER
    providers are live, ``_snapshot_has_live_data`` is True and this snapshot overwrites the cache,
    so the last-known lanes would simply vanish (blank bars). Graft the previous snapshot's lanes
    and tag them ``stale`` so the widget shows the frozen prior reading instead — never mistaken for
    a fresh confident read (the status stays ``partial``). A later full ``ok`` read replaces them
    wholesale. The grafted lanes carry ``staleAsOf`` (the original read time, preserved across
    carries) and are dropped once older than ``max_stale_seconds``. No-op for any other status or
    when the cache has no Antigravity lanes. Mutates and returns ``provider``."""
    if not isinstance(provider, dict):
        return provider
    if provider.get("status") != "partial" or provider.get("limits"):
        return provider
    prev = ((cached or {}).get("providers") or {}).get("antigravity") or {} if isinstance(cached, dict) else {}
    prev_limits = prev.get("limits")
    if isinstance(prev_limits, list) and prev_limits and isinstance(cached, dict):
        origin = _stale_origin(cached, prev)
        if origin is not None and 0 <= origin[1] <= max_stale_seconds:
            provider["limits"] = prev_limits
            provider["stale"] = True
            provider["staleAsOf"] = origin[0]
            provider["message"] = (
                "Full Antigravity session limits are temporarily unavailable — showing cached session limits."
            )
    return provider


# Provider statuses that represent a TRANSIENT failure (network blip, Cloudflare
# challenge, one-off timeout) — safe to paper over with the last-known-good reading for
# a bounded grace window. A genuinely-expired cookie also surfaces as "unauthorized",
# so the window is deliberately short: after it elapses the real error resurfaces.
_TRANSIENT_PROVIDER_STATUSES = frozenset(("timeout", "api-error", "unauthorized", "error"))


def _cached_grok_bot_view(cached: Any) -> dict[str, Any]:
    """``cached`` reshaped so ``carry_forward_provider_last_good`` finds Grok Bot's last reading,
    which rides on the Grok provider as ``grokBotReading``."""
    providers = cached.get("providers") if isinstance(cached, dict) else None
    grok = providers.get("grok") if isinstance(providers, dict) else None
    reading = grok.get("grokBotReading") if isinstance(grok, dict) else None
    return {"timestamp": (cached or {}).get("timestamp") if isinstance(cached, dict) else None,
            "providers": {"grokbot": reading}}


def carry_forward_provider_last_good(provider: dict[str, Any], cached: Any, key: str,
                                     *, max_stale_seconds: int = 900) -> dict[str, Any]:
    """Freeze the last-known-good reading over a TRANSIENT provider failure.

    Claude's internal API occasionally trips a Cloudflare challenge / rate limit, surfacing as
    a 403 (``unauthorized``) or 429 (``api-error``) even though the cookie is valid — a rare,
    intermittent blip. Because the OTHER providers are live, ``_snapshot_has_live_data`` is True
    and the failing snapshot overwrites the cache, so Claude's good numbers would flip to an
    error card on every such blip. Guard: when ``provider`` has a transient-failure status AND no
    usable limits, and the cached snapshot holds a HEALTHY entry (live status + non-empty limits)
    that is younger than ``max_stale_seconds``, return a copy of the CACHED-good provider with its
    ``status`` forced to ``"ok"`` (so the card renders normally) plus ``stale: True`` /
    ``staleAsOf: <original good fetch time>``.

    The staleness clock is the cached entry's ``fetchedAt`` (else the CACHED snapshot's top-level
    ``timestamp``) — the moment that reading was fetched. Crucially, once carried forward the cached entry itself already carries
    ``staleAsOf`` (set on the PRIOR run), so we PRESERVE any pre-existing ``staleAsOf`` rather than
    resetting it to the current cache timestamp. That stops the window from ratcheting: repeated
    carry-forwards keep pointing at the ORIGINAL good fetch, so age keeps growing and the 15-min
    grace truly expires. Beyond the window (or with no healthy cache) we return ``provider``
    unchanged, so a real expired cookie surfaces its "sign in" error after the grace period.

    No-op for any non-transient status, when the provider already has limits, or when the cache
    lacks a healthy entry for this provider key. Never mutates ``cached``.
    """
    if not isinstance(provider, dict):
        return provider
    if provider.get("status") not in _TRANSIENT_PROVIDER_STATUSES:
        return provider
    if provider.get("limits"):
        return provider
    if not isinstance(cached, dict):
        return provider
    providers = cached.get("providers")
    if not isinstance(providers, dict):
        return provider
    cached_entry = providers.get(key)
    if not isinstance(cached_entry, dict):
        return provider
    if cached_entry.get("status") not in _LIVE_PROVIDER_STATUSES:
        return provider
    cached_limits = cached_entry.get("limits")
    if not (isinstance(cached_limits, list) and cached_limits):
        return provider

    cached_ts = _reading_time(cached, cached_entry)
    try:
        ts = dt.datetime.fromisoformat(str(cached_ts))
    except Exception:
        return provider
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.UTC)
    age = (dt.datetime.now(dt.UTC) - ts).total_seconds()

    # Age is measured from the ORIGINAL good fetch (a staleAsOf already stamped by a prior
    # carry-forward, else the cache timestamp) so the window can't ratchet.
    prior_stale_as_of = cached_entry.get("staleAsOf")
    if isinstance(prior_stale_as_of, str) and prior_stale_as_of:
        try:
            origin = dt.datetime.fromisoformat(prior_stale_as_of)
            if origin.tzinfo is None:
                origin = origin.replace(tzinfo=dt.UTC)
            age = (dt.datetime.now(dt.UTC) - origin).total_seconds()
            stale_as_of = prior_stale_as_of
        except Exception:
            stale_as_of = str(cached_ts)
    else:
        stale_as_of = str(cached_ts)

    if age < 0 or age > max_stale_seconds:
        return provider

    _load_lazy_symbol("copy")
    frozen = copy.deepcopy(cached_entry)
    # The cost summary is LOCAL data (parsed from ~/.claude, ~/.codex, … this run), not part
    # of the network reading being frozen — carrying the cached one would shadow this run's
    # fresh scan for the whole grace window. apply_cost_summaries attaches the fresh one.
    frozen.pop("costSummary", None)
    frozen["status"] = "ok"
    frozen["stale"] = True
    frozen["staleAsOf"] = stale_as_of
    # The back-off must outlive the frozen reading, or the next refresh polls through the 429.
    frozen.pop("rateLimitedUntil", None)
    if provider.get("rateLimitedUntil"):
        frozen["rateLimitedUntil"] = provider["rateLimitedUntil"]
    return frozen


_COST_EXPORT_KEYS = (
    "costToday", "cost7d", "cost30d", "tokensToday", "tokens7d", "tokens30d",
    "burnRatePerDay", "projectedMonthlyCost", "activeBlock",
    "modelBreakdown", "modelBreakdown7d", "modelBreakdown1d",
    "projectBreakdown", "projectBreakdown7d", "projectBreakdown1d",
    "sessionBreakdown", "sessionBreakdown7d", "sessionBreakdown1d",
    "typeBreakdown", "stale", "staleAsOf",
)


def blocks_export(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Project a snapshot down to active 5-hour billing-block summaries for ``--blocks --format json``."""
    out: dict[str, Any] = {"generatedAt": snapshot.get("timestamp"), "providers": {}}
    ref_now = now if now is not None else dt.datetime.now(dt.UTC)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=dt.UTC)
    total_cost = 0.0
    total_tokens = 0
    total_burn = 0.0
    total_projected = 0.0
    any_projected = False
    for name, prov_data in (snapshot.get("providers") or {}).items():
        if provider is not None and name != provider:
            continue
        cost = prov_data.get("costSummary") if isinstance(prov_data, dict) else None
        block = cost.get("activeBlock") if isinstance(cost, dict) else None
        if not isinstance(block, dict):
            continue
        if int(block.get("tokens") or 0) <= 0 and float(block.get("cost") or 0.0) <= 0.0:
            continue
        end_dt = _parse_iso_utc(block.get("endTime"))
        if end_dt is not None:
            remaining_seconds = (end_dt - ref_now).total_seconds()
            if remaining_seconds <= 0:
                continue
            live_block = {**block, "remainingMinutes": max(0, int(remaining_seconds // 60))}
        else:
            raw_rem = block.get("remainingMinutes")
            if not (
                isinstance(raw_rem, (int, float))
                and not isinstance(raw_rem, bool)
                and raw_rem > 0
                and raw_rem != float("inf")
            ):
                continue
            live_block = dict(block)
        out["providers"][name] = live_block
        total_cost += float(live_block.get("cost") or 0.0)
        total_tokens += int(live_block.get("tokens") or 0)
        total_burn += float(live_block.get("burnRatePerHour") or 0.0)
        proj = live_block.get("projectedCost")
        if isinstance(proj, (int, float)) and not isinstance(proj, bool):
            total_projected += float(proj)
            any_projected = True
    out["totals"] = {
        "cost": round(total_cost, 6),
        "tokens": int(total_tokens),
        "burnRatePerHour": round(total_burn, 6),
        "projectedCost": round(total_projected, 6) if any_projected else None,
    }
    diags = snapshot.get("diagnostics")
    if isinstance(diags, dict):
        for reason in ("cost_summary_timeout", "cost_summary_error"):
            if diags.get(reason):
                out["degraded"] = True
                out["degradedReason"] = reason
                break
    return out


def _parse_timezone(raw_tz: str | None) -> dt.tzinfo | None:
    """Validate an IANA timezone name via ``zoneinfo.ZoneInfo`` (or return None when omitted)."""
    if raw_tz is None:
        return None
    tz_name = raw_tz.strip()
    if not tz_name:
        raise ValueError("invalid --timezone '' (expected an IANA timezone name like UTC or America/New_York)")
    import zoneinfo

    try:
        return zoneinfo.ZoneInfo(tz_name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(
            f"invalid --timezone {raw_tz!r} (expected an IANA timezone name like UTC or America/New_York)"
        ) from exc


def cost_export(
    snapshot: dict[str, Any],
    *,
    provider: str | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    granularity: str = "day",
    group_by: str = "provider",
    project: str | None = None,
    live_summaries_authoritative: bool = False,
    tz: dt.tzinfo | None = None,
    order: str | None = None,
    breakdown: bool = False,
) -> dict[str, Any]:
    """Project a snapshot down to a clean per-provider cost/token summary for the
    `--cost` flag — a stable, script-friendly contract (ccusage-style) carrying only
    the raw numeric cost fields, not the formatted display strings or the full snapshot."""
    out: dict[str, Any] = {"generatedAt": snapshot.get("timestamp"), "providers": {}}
    total_cost30 = total_burn = 0.0
    live_summaries: dict[str, Any] = {}
    project_q = project.strip().lower() if isinstance(project, str) and project.strip() else None

    def _matches_project(row: Any) -> bool:
        if project_q is None:
            return True
        if not isinstance(row, dict):
            return False
        return (
            project_q in str(row.get("project") or "").lower()
            or project_q in str(row.get("path") or "").lower()
        )

    for name, prov_data in (snapshot.get("providers") or {}).items():
        if provider is not None and name != provider:
            continue
        cost = prov_data.get("costSummary") if isinstance(prov_data, dict) else None
        if not isinstance(cost, dict):
            continue
        live_summaries[name] = cost
        entry = {k: cost.get(k) for k in _COST_EXPORT_KEYS if k in cost}
        if not entry:
            continue
        if project_q is not None:
            for bkey in (
                "projectBreakdown", "projectBreakdown7d", "projectBreakdown1d",
                "sessionBreakdown", "sessionBreakdown7d", "sessionBreakdown1d",
            ):
                bval = entry.get(bkey)
                if isinstance(bval, list):
                    entry[bkey] = [r for r in bval if _matches_project(r)]
        out["providers"][name] = entry
        total_cost30 += float(cost.get("cost30d") or 0.0)
        total_burn += float(cost.get("burnRatePerDay") or 0.0)
    out["totals"] = {
        "cost30d": round(total_cost30, 6),
        "burnRatePerDay": round(total_burn, 6),
        "projectedMonthlyCost": round(total_burn * 30.0, 6),
    }
    out["totalsScope"] = "filtered" if project_q is not None else "global"
    # Surface a degraded run: if the (slow) trajectory cost scan timed out, no provider
    # carries a costSummary, so {providers:{}, totals: all-zero} would be byte-identical to
    # a legitimate no-spend result. Flag it so a script reading --cost can tell a timed-out
    # scan from genuine $0 spend (the --cost branch also exits non-zero when this is set).
    diags = snapshot.get("diagnostics")
    if isinstance(diags, dict):
        for reason in ("cost_summary_timeout", "cost_summary_error"):
            if diags.get(reason):
                out["degraded"] = True
                out["degradedReason"] = reason
                break
    target_providers = [provider] if provider is not None else list(PROVIDER_ORDER)
    authoritative = bool(live_summaries_authoritative and not out.get("degraded"))
    extra_hist_kwargs: dict[str, Any] = {}
    if tz is not None:
        extra_hist_kwargs["tz"] = tz
    if order is not None:
        extra_hist_kwargs["order"] = order
    if breakdown:
        extra_hist_kwargs["include_breakdown"] = True
    if group_by != "provider" or project_q is not None:
        _load_lazy_symbol("collect_cost_history_rows")
        rows = collect_cost_history_rows(
            target_providers,
            date_from=date_from,
            date_to=date_to,
            granularity=granularity,
            live_summaries=live_summaries,
            group_by=group_by,
            project=project,
            live_summaries_authoritative=authoritative,
            **extra_hist_kwargs,
        )
        out["groupBy"] = group_by
        if project_q is not None:
            out["projectFilter"] = project
        out["rows"] = rows
        if project_q is not None:
            out["totals"]["tokens"] = sum(int(r.get("tokens") or 0) for r in rows)
            out["totals"]["cost_usd"] = round(sum(float(r.get("cost_usd") or 0.0) for r in rows), 6)
    elif date_from is not None or date_to is not None:
        _load_lazy_symbol("collect_cost_history_rows")
        out["history"] = collect_cost_history_rows(
            target_providers,
            date_from=date_from,
            date_to=date_to,
            granularity=granularity,
            live_summaries=live_summaries,
            live_summaries_authoritative=authoritative,
            **extra_hist_kwargs,
        )
    return out


def update_refresh_interval(minutes: float) -> dict[str, Any]:
    value = float(minutes)
    allowed = (1.0, 2.0, 5.0, 15.0, 30.0)
    if value not in allowed:
        raise ValueError("refresh interval must be one of 1, 2, 5, 15, or 30 minutes")

    lock_path = CONFIG_PATH.parent / ".config.lock"
    # Bounded wait so a stuck holder can't hang this one-shot config-write process.
    with _exclusive_state_lock(
        lock_path,
        5.0,
        "could not acquire config lock (another write in progress)",
    ):
        config = load_config()
        config["refreshIntervalMinutes"] = int(value) if value.is_integer() else value
        return save_config(config)


_PANEL_DISPLAY_MODES = ("percent", "reset", "cost", "pace")
_USAGE_DISPLAY_MODES = ("used", "remaining")


def update_config_values(updates: dict[str, Any]) -> dict[str, Any]:
    """Whitelisted, validated load-modify-save of the user-tunable config keys
    (notifications, resetAlertsEnabled, warningPulseEnabled, panel display, usage display, providers, mutedProviders, monthlyBudget,
    defaultProvider, panelProvider, claudeSignInFallback, offlinePricing, browserProfile, refreshIntervalMinutes), under the same exclusive flock as
    update_refresh_interval so concurrent writes can't lost-update config.json.
    Unknown/invalid keys are ignored rather than raising."""
    lock_path = CONFIG_PATH.parent / ".config.lock"
    with _exclusive_state_lock(
        lock_path,
        5.0,
        "could not acquire config lock (another write in progress)",
    ):
        config = load_config()
        # Settle a saved enabled-list against the catalog it was written under BEFORE
        # this save stamps the current catalog below — otherwise any unrelated save would
        # turn a provider added since (absent from the old list) into "switched off".
        if isinstance(config.get("providers"), list):
            config["providers"] = _enabled_providers(config)
        if "notificationsEnabled" in updates:
            config["notificationsEnabled"] = bool(updates["notificationsEnabled"])
        if "resetAlertsEnabled" in updates:
            config["resetAlertsEnabled"] = bool(updates["resetAlertsEnabled"])
        if "warningPulseEnabled" in updates:
            config["warningPulseEnabled"] = bool(updates["warningPulseEnabled"])
        if "panelDisplayMode" in updates:
            mode = str(updates["panelDisplayMode"])
            if mode in _PANEL_DISPLAY_MODES:
                config["panelDisplayMode"] = mode
        if "usageDisplayMode" in updates:
            mode = str(updates["usageDisplayMode"])
            if mode in _USAGE_DISPLAY_MODES:
                config["usageDisplayMode"] = mode
        if "notificationThresholds" in updates:
            raw = updates["notificationThresholds"]
            if isinstance(raw, list):
                vals = sorted({int(x) for x in raw if isinstance(x, (int, float)) and 0 < x <= 100})
                if vals:
                    config["notificationThresholds"] = vals
        if "refreshIntervalMinutes" in updates:
            try:
                mv = float(updates["refreshIntervalMinutes"])
                if mv in (1.0, 2.0, 5.0, 15.0, 30.0):
                    config["refreshIntervalMinutes"] = int(mv) if mv.is_integer() else mv
            except (TypeError, ValueError):
                pass
        if "providers" in updates:
            raw = updates["providers"]
            if isinstance(raw, list):
                # Preserve user order, unknowns/dupes dropped; non-empty (else no tabs).
                known = set(PROVIDER_ORDER)
                seen: set[str] = set()
                chosen: list[str] = []
                for p in raw:
                    if isinstance(p, str) and p in known and p not in seen:
                        seen.add(p)
                        chosen.append(p)
                if chosen:
                    config["providers"] = chosen
        if "mutedProviders" in updates:
            raw = updates["mutedProviders"]
            if isinstance(raw, list):
                config["mutedProviders"] = [p for p in PROVIDER_ORDER if p in raw]
        if "defaultProvider" in updates:
            # "" clears it (the widget then opens on Claude); "all" opens on the merged overview.
            key = updates["defaultProvider"]
            if key == "" or key == "all" or key in PROVIDER_ORDER:
                config["defaultProvider"] = key
        if "panelProvider" in updates:
            # "" follows the active popup tab; "all" pins the merged overview; a provider key pins that provider.
            key = updates["panelProvider"]
            if isinstance(key, str) and (key == "" or key == "all" or key in PROVIDER_ORDER):
                config["panelProvider"] = key
        if "claudeSignInFallback" in updates:
            config["claudeSignInFallback"] = updates["claudeSignInFallback"] is True
        if "offlinePricing" in updates:
            config["offlinePricing"] = updates["offlinePricing"] is True
        if "browserProfile" in updates:
            raw_bp = updates["browserProfile"]
            if isinstance(raw_bp, str):
                cleaned_bp = raw_bp.strip()
                if cleaned_bp == "":
                    config["browserProfile"] = ""
                else:
                    normalized_bp = _normalize_browser_profile(cleaned_bp)
                    if normalized_bp:
                        config["browserProfile"] = normalized_bp
        if "providerSources" in updates:
            raw = updates["providerSources"]
            if isinstance(raw, dict):
                merged = _provider_sources(config)
                for provider, allowed in PROVIDER_SOURCE_OPTIONS.items():
                    val = raw.get(provider)
                    if isinstance(val, str) and val in allowed:
                        merged[provider] = val
                config["providerSources"] = merged
        if "cookieSources" in updates and isinstance(updates["cookieSources"], dict):
            current_sources = _normalize_cookie_sources(config.get("cookieSources"))
            accounts_map = _normalize_provider_accounts(config)
            active_ids = _normalize_active_account_ids(config, accounts_map)
            for provider, raw_source in updates["cookieSources"].items():
                if provider not in COOKIE_SOURCE_PROVIDERS:
                    continue
                updated_src: str | dict[str, str] | None = None
                if raw_source in ("auto", "manual"):
                    updated_src = raw_source
                elif isinstance(raw_source, dict):
                    norm = _normalize_cookie_source_entry(raw_source)
                    if isinstance(norm, dict):
                        updated_src = norm
                if updated_src is not None:
                    current_sources[provider] = updated_src
                    active_id = active_ids.get(provider, DEFAULT_ACCOUNT_ID)
                    for acct in accounts_map[provider]:
                        if acct["id"] == active_id:
                            if updated_src == "manual":
                                acct["sourceMode"] = "manual"
                                acct.pop("browser", None)
                                acct.pop("profile", None)
                            elif isinstance(updated_src, dict):
                                acct["sourceMode"] = "profile"
                                acct["browser"] = updated_src["browser"]
                                acct["profile"] = updated_src["profile"]
                            else:
                                acct["sourceMode"] = "auto"
                                acct.pop("browser", None)
                                acct.pop("profile", None)
                            break
            config["cookieSources"] = current_sources
            if "accounts" in config:
                config["accounts"] = accounts_map
        if "accounts" in updates and isinstance(updates["accounts"], dict):
            accounts_map = _normalize_provider_accounts(config)
            for provider, raw_list in updates["accounts"].items():
                if provider not in COOKIE_SOURCE_PROVIDERS or not isinstance(raw_list, list):
                    continue
                seen_ids: set[str] = set()
                cleaned_list: list[dict[str, Any]] = []
                for item in raw_list:
                    entry = _normalize_account_entry(item)
                    if entry is None or entry["id"] in seen_ids:
                        continue
                    seen_ids.add(entry["id"])
                    cleaned_list.append(entry)
                    if len(cleaned_list) >= MAX_ACCOUNTS_PER_PROVIDER:
                        break
                if cleaned_list:
                    accounts_map[provider] = cleaned_list
            config["accounts"] = accounts_map
            active_ids = _normalize_active_account_ids(config, accounts_map)
            config["activeAccountId"] = active_ids
            config["cookieSources"] = {
                p: _cookie_source_from_account(_active_account_for_provider(accounts_map, active_ids, p))
                for p in COOKIE_SOURCE_PROVIDERS
            }
        if "activeAccountId" in updates and isinstance(updates["activeAccountId"], dict):
            accounts_map = _normalize_provider_accounts(config)
            active_ids = _normalize_active_account_ids(config, accounts_map)
            for provider, raw_id in updates["activeAccountId"].items():
                if provider not in COOKIE_SOURCE_PROVIDERS:
                    continue
                acct_id = _normalize_account_id(raw_id)
                if acct_id and any(a["id"] == acct_id for a in accounts_map.get(provider) or []):
                    active_ids[provider] = acct_id
            config["activeAccountId"] = active_ids
            config["cookieSources"] = {
                p: _cookie_source_from_account(_active_account_for_provider(accounts_map, active_ids, p))
                for p in COOKIE_SOURCE_PROVIDERS
            }
        if "monthlyBudget" in updates:
            # 0 (or absent) disables the budget alert.
            try:
                budget = float(updates["monthlyBudget"])
                if 0.0 <= budget <= 1_000_000.0:
                    config["monthlyBudget"] = budget
            except (TypeError, ValueError):
                pass
        # The saved `providers` list is now relative to today's catalog: a provider added
        # in a later release shows up as new; one the user turns off here stays off.
        config["providerCatalog"] = list(PROVIDER_ORDER)
        return save_config(config)


# ---------------------------------------------------------------------------
# Snapshot orchestrator
# ---------------------------------------------------------------------------

async def build_snapshot(args: argparse.Namespace) -> dict[str, Any]:
    _ensure_runtime_imports()
    cost_only = getattr(args, "cost", False) is True
    blocks_mode = getattr(args, "blocks", False) is True
    config = load_config()
    pricing_offline = getattr(args, "offline", False) is True or config.get("offlinePricing") is True
    raw_provider = getattr(args, "provider", None)
    selected_provider: str | None = (
        raw_provider if isinstance(raw_provider, str) and raw_provider in PROVIDER_ORDER else None
    )
    target_providers: set[str] = (
        {selected_provider} if selected_provider is not None else set(_enabled_providers(config))
    )
    skip_cost_scan = selected_provider is not None and not cost_only and not blocks_mode
    providers = {
        "antigravity": {**default_provider("Antigravity", "local-antigravity"), "accentColor": "#30b795"},
        "gemini": {**default_provider("Gemini", "gemini-web"), "accentColor": "#2f74f5"},
        "codex": {**default_provider("Codex", "json-rpc"), "accentColor": "#218df4"},
        "claude": {**default_provider("Claude", "browser-api"), "accentColor": "#c07f63"},
        # Grok: the weekly credit bar (live from the billing endpoint, else the grok CLI's
        # log) + token/cost history from ~/.grok logs. run_grok_local fills limits;
        # apply_cost_summaries adds the card.
        "grok": {**default_provider("Grok", "local-grok-logs"), "accentColor": "#1d9bf0"},
        "copilot": {**default_provider("Copilot", "copilot-api"), "accentColor": "#a78bfa"},
        "cursor": {**default_provider("Cursor", "cursor-api"), "accentColor": "#38bdf8"},
        "openrouter": {**default_provider("OpenRouter", "openrouter-api"), "accentColor": "#2dd4bf"},
        "opencode": {**default_provider("OpenCode", "local-opencode-logs"), "accentColor": "#8b5cf6"},
    }
    if not cost_only:
        # Grok Bot's own reading (Cursor's dashboard service, through the Grok Bot desktop
        # app's sign-in). Folded into "grok" and dropped before the snapshot is emitted.
        providers["grokbot"] = default_provider("Grok Bot", "grok-bot")
    diagnostics: dict[str, Any] = {}
    if pricing_offline:
        diagnostics["pricing_offline"] = True

    # Per-phase wall clock, surfaced as diagnostics.timings. Monotonic, so a clock step can't
    # produce a negative. These do NOT sum to `total`: the cost scan deliberately overlaps the provider
    # fetches, and `cost_scan` measures launch -> clean await, not CPU time.
    phase_start = time.monotonic()
    snapshot_deadline = phase_start + refresh_worst_case_seconds(args.timeout)
    timings: dict[str, int] = {}

    def mark(name: str, since: float) -> None:
        timings[name] = int((time.monotonic() - since) * 1000)

    # Load the last-known-good snapshot ONCE and reuse it for the Claude credit throttle, the
    # Antigravity partial-lane carry-forward, the Google One throttle, untargeted provider
    # merging, and the transient-failure carry-forward below.
    cached_snapshot = load_snapshot()

    # Kick off the local cost scan NOW so its CPU/disk work (parsing ~/.claude, ~/.codex,
    # ~/.gemini logs + the Antigravity ledger) overlaps the network provider fetches below
    # instead of running serially after them. It never touches `providers` and returns a
    # separate {provider: summary} map, so a timeout can't tear a write (the merge happens
    # only after the await). The scan normally runs in a detached worker process (a thread
    # here would hold the GIL against the cookie decryption every fetch waits on): this
    # refresh spawns or joins it and waits at most `timeout`; the worker outlives a timed-out
    # wait and the next refresh uses its result. In-process it is double-bounded: the outer
    # asyncio.wait_for(timeout) plus a cooperative wall-clock `deadline`. Single-provider
    # refreshes skip the scan and keep the cached costSummary so header refreshes stay fast.
    # → tests/test_cost_worker.py::test_wait_is_bounded_by_the_refresh_timeout
    cost_deadline = time.time() + args.timeout
    cost_scan_start = time.monotonic()

    async def _worker_scan(handle: cost_worker.ScanHandle) -> tuple[Any, Any]:
        outcome = await cost_worker.await_scan(handle, cost_scan_start + args.timeout)
        if not outcome.cannot_lock:
            return outcome, None
        # A filesystem that cannot flock scans in-process, started as soon as the worker gives
        # up so it still overlaps the provider fetches.
        # → tests/test_cost_worker.py::test_a_filesystem_that_cannot_lock_scans_in_process
        diagnostics["cost_scan_worker_error"] = outcome.worker_error
        remaining = max(0.1, cost_scan_start + args.timeout - time.monotonic())
        return outcome, await asyncio.wait_for(
            to_daemon_thread(compute_local_cost_summaries, time.time() + remaining),
            timeout=remaining)
    scan_handle: cost_worker.ScanHandle | None = None
    cost_scan: Any = None
    if not skip_cost_scan:
        if not COST_SCAN_IN_PROCESS:
            try:
                scan_handle = cost_worker.start_scan()
                cost_scan = asyncio.ensure_future(_worker_scan(scan_handle))
            except Exception as exc:
                scan_handle = None
                diagnostics["cost_scan_worker_error"] = scrub_credentials(
                    f"{exc.__class__.__name__}: {exc}")[:160]
        if scan_handle is None:
            cost_scan = asyncio.ensure_future(
                asyncio.wait_for(
                    to_daemon_thread(compute_local_cost_summaries, cost_deadline),
                    timeout=args.timeout,
                )
            )

    prev_providers = cached_snapshot.get("providers") if isinstance(cached_snapshot, dict) else None
    if not cost_only:
        prev_claude = prev_providers.get("claude") if isinstance(prev_providers, dict) else None
        prev_antigravity = prev_providers.get("antigravity") if isinstance(prev_providers, dict) else None
        provider_sources = _provider_sources(config)
        claude_source = provider_sources["claude"]
        codex_source = provider_sources["codex"]
        grok_source = provider_sources["grok"]
        claude_uses_cookies = claude_source in ("auto", "browser")
        codex_uses_cookies = codex_source in ("auto", "browser")
        # Reuse a Google One balance younger than GOOGLE_ONE_REFRESH_SECONDS and skip the RPC; its
        # fetchedAt is not re-stamped, so the carry stays age-bounded.
        # → tests/test_backend.py::test_build_snapshot_google_one_carried_when_fresh
        carried_g1 = google_one_credit_fresh(prev_antigravity)
        accounts_map = _normalize_provider_accounts(config)
        active_account_ids = _normalize_active_account_ids(config, accounts_map)
        codex_multi_cookies = (
            "codex" in target_providers
            and codex_uses_cookies
            and len(accounts_map["codex"]) > 1
        )
        # Skip eager browser cookie collection when no targeted provider reads cookies upfront
        # (e.g. grok alone, Claude on oauth/statusline, Codex on cli, or single-account Codex
        # on auto which collects lazily only if its local RPC fails).
        needs_cookies = (
            "gemini" in target_providers
            or ("claude" in target_providers and claude_uses_cookies)
            or ("codex" in target_providers and codex_source == "browser")
            or codex_multi_cookies
            or (not args.no_network and "antigravity" in target_providers and carried_g1 is None)
        )

        gemini_active_acct = _active_account_for_provider(accounts_map, active_account_ids, "gemini")
        codex_active_acct = _active_account_for_provider(accounts_map, active_account_ids, "codex")
        gemini_pin = _account_cookie_pin("gemini", gemini_active_acct)
        codex_pin = _account_cookie_pin("codex", codex_active_acct)
        only_stores = _pinned_cookie_stores_for_snapshot(config, target_providers)
        manual_accounts: dict[str, list[str]] = {}
        for _mp in COOKIE_SOURCE_PROVIDERS:
            for _acct in accounts_map[_mp]:
                if _acct.get("sourceMode") == "manual":
                    manual_accounts.setdefault(_mp, []).append(_acct["id"])

        cookies: list[Any] = []
        cookies_collected = False
        api_tasks: dict[str, asyncio.Task[Any]] = {}
        account_api_tasks: dict[tuple[str, str], asyncio.Task[Any]] = {}
        local_tasks: dict[str, asyncio.Task[Any]] = {}
        pricing_task: asyncio.Task[Any] | None = None
        status_task: asyncio.Task[dict[str, dict[str, str]]] | None = None
        non_cookie_to_expired = False
        cookie_to_expired = False
        orchestrator_errors: list[str] = []

        def _collect_exception_leaves(group: BaseExceptionGroup) -> None:  # flatten nested groups
            for e in group.exceptions:
                if isinstance(e, BaseExceptionGroup):
                    _collect_exception_leaves(e)
                else:
                    orchestrator_errors.append(f"{e.__class__.__name__}: {e}")

        async def _run_non_cookie_branch() -> None:
            nonlocal pricing_task, status_task, non_cookie_to_expired
            try:
                async with asyncio.timeout(args.timeout + 1.0) as to:
                    async with asyncio.TaskGroup() as group:
                        if "antigravity" in target_providers:
                            local_tasks["antigravity"] = group.create_task(
                                run_threaded_provider(
                                    run_antigravity_local,
                                    args.timeout,
                                    timeout=args.timeout,
                                    fallback=providers["antigravity"],
                                )
                            )
                        if "codex" in target_providers and codex_source in ("auto", "cli"):
                            local_tasks["codex"] = group.create_task(
                                bounded_provider(run_codex_rpc(args.timeout), args.timeout, providers["codex"])
                            )
                        if "grok" in target_providers and grok_source != "grok-bot":
                            def _run_grok(timeout: float) -> dict[str, Any]:
                                if grok_source == "local":
                                    return run_grok_local(timeout, network=False)
                                if grok_source == "billing":
                                    return run_grok_local(timeout, network=not args.no_network, billing_only=True)
                                return run_grok_local(timeout, network=not args.no_network)

                            local_tasks["grok"] = group.create_task(
                                run_threaded_provider(
                                    _run_grok,
                                    args.timeout,
                                    timeout=args.timeout,
                                    fallback=providers["grok"],
                                )
                            )
                        if not args.no_network:
                            if "claude" in target_providers and claude_source == "oauth":
                                api_tasks["claude_oauth"] = group.create_task(
                                    bounded_provider(
                                        run_claude_oauth(args.timeout, prev_claude),
                                        args.timeout,
                                        {"label": "Claude", "source": "claude-oauth", "limits": []},
                                    )
                                )
                            if "antigravity" in target_providers:
                                api_tasks["antigravity_remote"] = group.create_task(
                                    run_threaded_provider(
                                        run_antigravity_remote,
                                        args.timeout,
                                        timeout=args.timeout,
                                        fallback=providers["antigravity"],
                                    )
                                )

                            if "grok" in target_providers and grok_source in ("auto", "grok-bot"):
                                # Grok Bot opens its own KWallet handle, so it needs --background to
                                # know whether an unlock prompt is allowed.
                                def _run_grok_bot(timeout: float) -> dict[str, Any]:
                                    return run_grok_bot(timeout, background=bool(args.background))

                                api_tasks["grokbot"] = group.create_task(
                                    run_threaded_provider(
                                        _run_grok_bot,
                                        args.timeout,
                                        timeout=args.timeout,
                                        fallback=providers["grokbot"],
                                    )
                                )
                            if "copilot" in target_providers:
                                api_tasks["copilot"] = group.create_task(
                                    run_threaded_provider(
                                        run_copilot_api,
                                        args.timeout,
                                        timeout=args.timeout,
                                        fallback=providers["copilot"],
                                    )
                                )
                            if "cursor" in target_providers:
                                api_tasks["cursor"] = group.create_task(
                                    run_threaded_provider(
                                        run_cursor_api,
                                        args.timeout,
                                        timeout=args.timeout,
                                        fallback=providers["cursor"],
                                    )
                                )
                            if "openrouter" in target_providers:
                                api_tasks["openrouter"] = group.create_task(
                                    run_threaded_provider(
                                        run_openrouter_api,
                                        args.timeout,
                                        timeout=args.timeout,
                                        fallback=providers["openrouter"],
                                    )
                                )
                            # Missing, expired or pre-upgrade pricing cache (one get_pricing refuses,
                            # see pricing_data.PRICING_CACHE_VERSION): refresh concurrently in the
                            # TaskGroup during full refreshes unless offline pricing mode is active.
                            if selected_provider is None and not pricing_offline:
                                from pricing_data import cache_is_current, refresh_pricing
                                if not cache_is_current():
                                    # Its result isn't read this run, and a failure must NEVER propagate
                                    # out of the TaskGroup (that would cancel every sibling provider task).
                                    async def _safe_refresh_pricing(t: float) -> None:
                                        try:
                                            if not await refresh_pricing(t):
                                                reason = pricing_data.last_fetch_error or "price list fetch failed"
                                                diagnostics["pricing_refresh_error"] = scrub_credentials(reason)[:160]
                                        except Exception as exc:
                                            diagnostics["pricing_refresh_error"] = scrub_credentials(f"{exc.__class__.__name__}: {str(exc)}")[:160]
                                    pricing_task = group.create_task(_safe_refresh_pricing(args.timeout))

                            if has_status_feeds(target_providers):
                                async def _safe_poll_statuses(t: float) -> dict[str, dict[str, str]]:
                                    try:
                                        incidents, poll_err = await poll_provider_statuses(
                                            t, providers=target_providers
                                        )
                                        if poll_err:
                                            diagnostics["status_poll_error"] = scrub_credentials(poll_err)[:160]
                                        return incidents
                                    except Exception as exc:
                                        diagnostics["status_poll_error"] = scrub_credentials(
                                            f"{exc.__class__.__name__}: {str(exc)}")[:160]
                                        return {}

                                status_task = group.create_task(
                                    _safe_poll_statuses(min(STATUS_FETCH_TIMEOUT, args.timeout))
                                )
            except TimeoutError:
                non_cookie_to_expired = True
            except BaseExceptionGroup as eg:
                # asyncio.TaskGroup bundles child failures into a group. An ExceptionGroup (all-Exception
                # leaves) subclasses Exception, but a BaseExceptionGroup (any BaseException leaf — e.g.
                # CancelledError, KeyboardInterrupt) does NOT, so it would slip past a plain `except
                # Exception` and crash build_snapshot. Catch the group base, record the Exception
                # leaves as diagnostics, and re-raise any BaseException leaves so cancellation/shutdown
                # still propagates correctly instead of being silently dropped.
                if "to" in locals():
                    non_cookie_to_expired = to.expired()
                exc_part, base_part = eg.split(Exception)
                if exc_part is not None:
                    _collect_exception_leaves(exc_part)
                if base_part is not None:
                    raise base_part
            except Exception as exc:
                orchestrator_errors.append(f"{exc.__class__.__name__}: {str(exc)}")

        preferred_profile: str | None = _normalize_browser_profile(config.get("browserProfile")) or None
        preferred_store: tuple[str, str] | None = _browser_profile_store(preferred_profile)

        async def _collect_cookies(budget: float) -> None:
            nonlocal cookies, cookies_collected
            cookie_start = time.monotonic()
            needs_browser_scan = only_stores is None or bool(only_stores)
            if needs_browser_scan:
                try:
                    if only_stores is not None and (
                        preferred_store is None or only_stores != {preferred_store}
                    ):
                        collect_coro = collect_browser_sessions(
                            args.timeout, args.background, only_stores=only_stores
                        )
                    elif preferred_profile is not None:
                        collect_coro = collect_browser_sessions(
                            args.timeout, args.background, preferred_profile=preferred_profile
                        )
                    else:
                        collect_coro = collect_browser_sessions(args.timeout, args.background)
                    cookies, browser_stats = await asyncio.wait_for(
                        collect_coro,
                        timeout=budget,
                    )
                    diagnostics["browser"] = browser_stats
                except TimeoutError:
                    cookies = []
                    diagnostics["browser"] = {"status": "timeout", "message": "Browser cookie collection timed out"}
                except Exception as exc:
                    cookies = []
                    diagnostics["browser"] = {"status": "error", "message": scrub_credentials(str(exc))[:160]}
            else:
                cookies = []
                diagnostics["browser"] = {
                    "status": "skipped",
                    "message": "Skipped browser scan (manual cookies active)",
                    "kwallet": {
                        "available": False,
                        "status": "skipped",
                        "locked": False,
                        "background": bool(args.background),
                        "message": "Skipped KWallet (manual cookies active)",
                        "missingDependency": None,
                        "safeStorageKeys": {},
                    },
                    "stores": [],
                    "availableStores": [],
                    "matchedCookies": 0,
                }
            if manual_accounts:
                manual_store_data = load_manual_cookies()
                for provider in COOKIE_SOURCE_PROVIDERS:
                    for acct_id in manual_accounts.get(provider, ()):
                        cookies.extend(
                            manual_cookies_for_provider(
                                provider,
                                store_data=manual_store_data,
                                account_id=acct_id,
                            )
                        )
            cookies_collected = True
            mark("cookies", cookie_start)

        async def _run_cookie_branch() -> None:
            nonlocal cookie_to_expired
            await _collect_cookies(args.timeout + 1.0)

            if not args.no_network:
                try:
                    async with asyncio.timeout(args.timeout + 1.0) as to:
                        async with asyncio.TaskGroup() as group:
                            if "gemini" in target_providers:
                                for acct in accounts_map["gemini"]:
                                    acct_pin = _account_cookie_pin("gemini", acct)
                                    gemini_arg: tuple[str, str] | str | None = (
                                        acct_pin if acct_pin is not None else preferred_profile
                                    )
                                    account_api_tasks[("gemini", acct["id"])] = group.create_task(
                                        run_threaded_provider(
                                            run_gemini_web,
                                            cookies,
                                            args.timeout,
                                            *(() if gemini_arg is None else (gemini_arg,)),
                                            timeout=args.timeout,
                                            fallback=copy.deepcopy(providers["gemini"]),
                                        )
                                    )
                            if "claude" in target_providers and claude_uses_cookies:
                                for acct in accounts_map["claude"]:
                                    acct_pin = _account_cookie_pin("claude", acct)
                                    prev_acct = _previous_account_reading(
                                        prev_claude,
                                        acct["id"],
                                        is_active=(acct["id"] == active_account_ids["claude"]),
                                    )
                                    if acct_pin is not None:
                                        claude_coro = run_claude_api(
                                            cookies, args.timeout, prev_acct, pinned_store=acct_pin
                                        )
                                    elif preferred_profile is not None:
                                        claude_coro = run_claude_api(
                                            cookies, args.timeout, prev_acct, preferred_profile=preferred_profile
                                        )
                                    else:
                                        claude_coro = run_claude_api(cookies, args.timeout, prev_acct)
                                    account_api_tasks[("claude", acct["id"])] = group.create_task(
                                        bounded_provider(claude_coro, args.timeout, copy.deepcopy(providers["claude"]))
                                    )
                            if "codex" in target_providers and (codex_source == "browser" or codex_multi_cookies):
                                for acct in accounts_map["codex"]:
                                    # In auto mode, let the active auto account use the local CLI RPC
                                    # (and lazy cookie fallback) so we don't fire an extra Cloudflare call.
                                    if (
                                        codex_source == "auto"
                                        and acct["id"] == active_account_ids["codex"]
                                        and acct.get("sourceMode") == "auto"
                                    ):
                                        continue
                                    acct_pin = _account_cookie_pin("codex", acct)
                                    if acct_pin is not None:
                                        codex_browser_coro = run_openai_cookie_api(
                                            cookies, args.timeout, pinned_store=acct_pin
                                        )
                                    elif preferred_profile is not None:
                                        codex_browser_coro = run_openai_cookie_api(
                                            cookies, args.timeout, preferred_profile=preferred_profile
                                        )
                                    else:
                                        codex_browser_coro = run_openai_cookie_api(cookies, args.timeout)
                                    account_api_tasks[("codex", acct["id"])] = group.create_task(
                                        bounded_provider(
                                            codex_browser_coro,
                                            args.timeout,
                                            {**default_provider("Codex", "browser-api"), "accentColor": providers["codex"]["accentColor"]},
                                        )
                                    )
                            # Skip the one.google.com credit RPC when the previous snapshot's balance
                            # is still fresh; it's carried forward at the apply site below.
                            if "antigravity" in target_providers and carried_g1 is None:
                                g1_arg: tuple[str, str] | str | None = (
                                    gemini_pin if gemini_pin is not None else preferred_profile
                                )
                                api_tasks["google_one"] = group.create_task(
                                    run_threaded_provider(
                                        run_google_one_credits,
                                        cookies,
                                        args.timeout,
                                        *(() if g1_arg is None else (g1_arg,)),
                                        timeout=args.timeout,
                                        fallback={"label": "Google One", "status": "error", "creditBalance": None},
                                    )
                                )
                except TimeoutError:
                    cookie_to_expired = True
                except BaseExceptionGroup as eg:
                    if "to" in locals():
                        cookie_to_expired = to.expired()
                    exc_part, base_part = eg.split(Exception)
                    if exc_part is not None:
                        _collect_exception_leaves(exc_part)
                    if base_part is not None:
                        raise base_part
                except Exception as exc:
                    orchestrator_errors.append(f"{exc.__class__.__name__}: {str(exc)}")

        # Run non-cookie providers in parallel with browser cookie collection so a KWallet or
        # SQLite decryption stall only delays cookie-dependent providers.
        # → tests/test_backend.py::test_non_cookie_providers_start_before_cookies_resolve
        provider_start = time.monotonic()
        async with asyncio.TaskGroup() as branches:
            branches.create_task(_run_non_cookie_branch())
            if needs_cookies:
                branches.create_task(_run_cookie_branch())
        if orchestrator_errors:
            diagnostics["orchestrator_error"] = scrub_credentials("; ".join(orchestrator_errors))[:300]
        mark("providers", provider_start)
        if pricing_task is not None and pricing_task.cancelled():
            diagnostics.setdefault("pricing_refresh_error", "price list download timed out" if non_cookie_to_expired
                                   else "price list update was cancelled")
        if "pricing_refresh_error" in diagnostics:
            print(f"tallybar: price list update failed: {diagnostics['pricing_refresh_error']}", file=sys.stderr)

        provider_incidents: dict[str, dict[str, str]] = {}
        if args.no_network:
            provider_incidents = load_cached_statuses()
        elif status_task is not None:
            if status_task.cancelled():
                diagnostics.setdefault(
                    "status_poll_error",
                    "status poll timed out" if non_cookie_to_expired else "status poll cancelled",
                )
            elif status_task.exception() is not None:
                _status_exc = status_task.exception()
                diagnostics["status_poll_error"] = scrub_credentials(
                    f"{_status_exc.__class__.__name__}: {str(_status_exc)}")[:160]
            else:
                provider_incidents = status_task.result() or {}

        # After the refresh task: a successful fetch has just reset the age. Offline runs report
        # an old catalog too; only a run that tried the network can claim a failed refresh.
        age = pricing_data.catalog_age_days()
        if age is None:
            diagnostics["pricing_catalog"] = "built-in"
        else:
            diagnostics["pricing_catalog_age_days"] = int(age)
            if age >= pricing_data.PRICING_STALE_AFTER_DAYS:
                diagnostics["pricing_catalog_old"] = True

        def get_task_result(task: asyncio.Task | None, fallback: dict[str, Any], label: str, expired: bool = False) -> dict[str, Any]:
            if task is None:
                return fallback
            if task.cancelled():
                status = "timeout" if expired else "api-error"
                msg = f"{label} request timed out" if expired else f"{label} refresh was interrupted"
                return set_provider_status(
                    dict(fallback),
                    status,
                    msg,
                    "timeout" if expired else None,
                )
            exc = task.exception()
            if exc is not None:
                return set_provider_status(
                    dict(fallback),
                    "api-error",
                    f"Couldn't load {label} usage",
                )
            return task.result()

        if "antigravity" in target_providers:
            providers["antigravity"] = get_task_result(
                local_tasks.get("antigravity"),
                providers["antigravity"],
                "Antigravity",
                expired=non_cookie_to_expired,
            )
        if "codex" in target_providers and codex_source in ("auto", "cli"):
            providers["codex"] = get_task_result(
                local_tasks.get("codex"),
                providers["codex"],
                "Codex",
                expired=non_cookie_to_expired,
            )
        if "grok" in target_providers and grok_source != "grok-bot":
            providers["grok"] = get_task_result(
                local_tasks.get("grok"),
                providers["grok"],
                "Grok",
                expired=non_cookie_to_expired,
            )

        if "antigravity" in target_providers:
            antigravity_remote = None
            if "antigravity_remote" in api_tasks:
                antigravity_remote = get_task_result(
                    api_tasks["antigravity_remote"],
                    {**providers["antigravity"], "source": "remote-oauth"},
                    "Antigravity",
                    expired=non_cookie_to_expired,
                )

            providers["antigravity"] = choose_antigravity_result(providers["antigravity"], antigravity_remote)
            providers["antigravity"] = carry_forward_partial_antigravity_lanes(
                providers["antigravity"], cached_snapshot)

        account_readings: dict[str, dict[str, dict[str, Any]]] = {
            p: {} for p in COOKIE_SOURCE_PROVIDERS
        }

        if not args.no_network:
            if "gemini" in target_providers:
                for acct in accounts_map["gemini"]:
                    account_readings["gemini"][acct["id"]] = get_task_result(
                        account_api_tasks.get(("gemini", acct["id"])),
                        copy.deepcopy(providers["gemini"]),
                        "Gemini",
                        expired=cookie_to_expired,
                    )
            if "claude" in target_providers:
                if claude_uses_cookies:
                    for acct in accounts_map["claude"]:
                        account_readings["claude"][acct["id"]] = get_task_result(
                            account_api_tasks.get(("claude", acct["id"])),
                            copy.deepcopy(providers["claude"]),
                            "Claude",
                            expired=cookie_to_expired,
                        )
                elif claude_source == "oauth":
                    oauth_res = get_task_result(
                        api_tasks.get("claude_oauth"),
                        {"label": "Claude", "source": "claude-oauth", "limits": []},
                        "Claude",
                        expired=non_cookie_to_expired,
                    )
                    claude_accent = providers["claude"]["accentColor"]
                    if not oauth_res or not oauth_res.get("status"):
                        providers["claude"] = {
                            "label": "Claude",
                            "status": "unauthorized",
                            "source": "claude-oauth",
                            "message": "No Claude Code sign-in found — open Claude Code and sign in.",
                            "signInHint": "terminal",
                            "limits": [],
                            "accentColor": claude_accent,
                        }
                    else:
                        providers["claude"] = {"accentColor": claude_accent, **oauth_res}
            if "codex" in target_providers and (codex_source == "browser" or codex_multi_cookies):
                codex_accent = providers["codex"]["accentColor"]
                for acct in accounts_map["codex"]:
                    task = account_api_tasks.get(("codex", acct["id"]))
                    if task is None:
                        continue
                    codex_res = get_task_result(
                        task,
                        {**default_provider("Codex", "browser-api"), "accentColor": codex_accent},
                        "Codex",
                        expired=cookie_to_expired,
                    )
                    account_readings["codex"][acct["id"]] = {"accentColor": codex_accent, **codex_res}
            if "grok" in target_providers and grok_source in ("auto", "grok-bot"):
                providers["grokbot"] = get_task_result(
                    api_tasks.get("grokbot"),
                    providers["grokbot"],
                    "Grok Bot",
                    expired=non_cookie_to_expired,
                )
            if "copilot" in target_providers:
                providers["copilot"] = get_task_result(
                    api_tasks.get("copilot"),
                    providers["copilot"],
                    "Copilot",
                    expired=non_cookie_to_expired,
                )
            if "cursor" in target_providers:
                providers["cursor"] = get_task_result(
                    api_tasks.get("cursor"),
                    providers["cursor"],
                    "Cursor",
                    expired=non_cookie_to_expired,
                )
            if "openrouter" in target_providers:
                providers["openrouter"] = get_task_result(
                    api_tasks.get("openrouter"),
                    providers["openrouter"],
                    "OpenRouter",
                    expired=non_cookie_to_expired,
                )

            # Lazy OpenAI cookie fallback: only fire the authenticated chatgpt.com GET in auto
            # mode when the local codex CLI RPC did NOT succeed (saves a Cloudflare-flaggable call).
            # bounded_provider applies its own timeout outside the TaskGroup's asyncio.timeout.
            if "codex" in target_providers and codex_source == "auto" and providers["codex"].get("status") != "ok":
                active_codex_id = active_account_ids["codex"]
                if active_codex_id in account_readings["codex"]:
                    codex_cookie = account_readings["codex"][active_codex_id]
                else:
                    # Capped to what's left of the refresh budget so refresh_worst_case_seconds is a
                    # guarantee the widget's watchdog can rely on, not just the usual case.
                    if not cookies_collected:
                        cookie_budget = min(args.timeout + 1.0, max(0.1, snapshot_deadline - time.monotonic()))
                        await _collect_cookies(cookie_budget)
                    fallback_budget = min(args.timeout, max(0.1, snapshot_deadline - time.monotonic()))
                    if codex_pin is not None:
                        codex_coro = run_openai_cookie_api(cookies, fallback_budget, pinned_store=codex_pin)
                    elif preferred_profile is not None:
                        codex_coro = run_openai_cookie_api(cookies, fallback_budget, preferred_profile=preferred_profile)
                    else:
                        codex_coro = run_openai_cookie_api(cookies, fallback_budget)
                    codex_cookie = await bounded_provider(
                        codex_coro,
                        fallback_budget,
                        default_provider("Codex", "browser-api"),
                    )
                if codex_cookie["status"] == "ok":
                    providers["codex"] = codex_cookie
                elif (providers["codex"].get("status") == "missing-cli"
                      and codex_cookie.get("status") in ("missing-cookies", "unauthorized")):
                    providers["codex"] = codex_cookie

            if "codex" in target_providers and codex_source in ("auto", "cli"):
                active_codex_id = active_account_ids["codex"]
                if active_codex_id not in account_readings["codex"] or codex_source == "auto":
                    if (
                        codex_source == "auto"
                        and active_codex_id in account_readings["codex"]
                        and providers["codex"].get("status") != "ok"
                    ):
                        pass
                    else:
                        account_readings["codex"][active_codex_id] = copy.deepcopy(providers["codex"])
                for acct in accounts_map["codex"]:
                    if acct["id"] not in account_readings["codex"]:
                        account_readings["codex"][acct["id"]] = copy.deepcopy(providers["codex"])

            if "antigravity" in target_providers:
                if carried_g1 is not None:
                    # Throttled: the RPC was skipped above. Re-apply the carried balance so the
                    # credit bar keeps rendering (fetchedAt is NOT re-stamped, so the carry is age-bounded).
                    apply_google_one_credits(providers["antigravity"], {"status": "ok", "creditBalance": carried_g1})
                else:
                    # Read the result only when the task finished cleanly: a done-with-exception task
                    # would re-raise here and abort the snapshot instead of just dropping the credit bar.
                    google_one_task = api_tasks.get("google_one")
                    google_one_result = None
                    if (google_one_task is not None and google_one_task.done()
                            and not google_one_task.cancelled() and google_one_task.exception() is None):
                        google_one_result = google_one_task.result()
                    apply_google_one_credits(providers["antigravity"], google_one_result)

        else:
            offline_cookie_specs: list[
                tuple[str, tuple[str, ...], tuple[str, ...] | None]
            ] = [
                ("gemini", GEMINI_DOMAINS, GEMINI_PRIMARY_DOMAINS),
            ]
            if claude_uses_cookies:
                offline_cookie_specs.append(("claude", ("claude.ai",), None))
            if codex_source == "browser" or codex_multi_cookies:
                offline_cookie_specs.append(("codex", OPENAI_COOKIE_DOMAINS, None))
            for provider, offline_domains, primary in offline_cookie_specs:
                if provider not in target_providers:
                    continue
                for acct in accounts_map[provider]:
                    if (
                        provider == "codex"
                        and codex_source == "auto"
                        and acct["id"] == active_account_ids["codex"]
                        and acct.get("sourceMode") == "auto"
                    ):
                        account_readings["codex"][acct["id"]] = copy.deepcopy(providers["codex"])
                        continue
                    pin = _account_cookie_pin(provider, acct)
                    is_manual = acct.get("sourceMode") == "manual"
                    count = len(
                        select_session_cookies(
                            cookies,
                            offline_domains,
                            pinned_store=pin,
                            preferred_profile=None if (pin is not None or is_manual) else preferred_profile,
                            primary_domains=primary,
                        )
                    )
                    reading = copy.deepcopy(providers[provider])
                    set_provider_status(
                        reading,
                        "cookies-ready" if count else "missing-cookies",
                        (
                            f"{count} manual cookies ready" if (is_manual and count)
                            else ("No manual cookie configured" if is_manual
                                  else (f"{count} matching cookies decrypted" if count else "No matching browser cookies"))
                        ),
                        None if (count or is_manual) else "missing-cookies",
                        source="manual-cookies" if is_manual else "browser-cookies",
                    )
                    account_readings[provider][acct["id"]] = reading
            if "claude" in target_providers and claude_source == "oauth":
                set_provider_status(
                    providers["claude"],
                    "idle",
                    "Network skipped (--no-network)",
                    "network-skipped",
                    source="claude-oauth",
                )
            # Google One credits need the network; drop the misleading plan-status
            # credit figures so they aren't shown with stale/wrong numbers offline.
            if "antigravity" in target_providers:
                apply_google_one_credits(providers["antigravity"], None)
            # Grok Bot, Copilot, and Cursor have no local quota data; they were never scheduled.
            if "grok" in target_providers:
                set_provider_status(providers["grokbot"], "idle", "Network skipped (--no-network)", "network-skipped")
            if "copilot" in target_providers:
                set_provider_status(providers["copilot"], "idle", "Network skipped (--no-network)", "network-skipped")
            if "cursor" in target_providers:
                set_provider_status(providers["cursor"], "idle", "Network skipped (--no-network)", "network-skipped")
            if "openrouter" in target_providers:
                set_provider_status(providers["openrouter"], "idle", "Network skipped (--no-network)", "network-skipped")

        if "claude" in target_providers and claude_source == "statusline":
            providers["claude"] = read_claude_statusline_provider(
                load_claude_statusline(),
                accent_color=providers["claude"]["accentColor"],
            )

        # Ensure every targeted cookie provider has a reading entry per configured account
        # (covers oauth/statusline Claude and cli/single-auto Codex).
        for _cp in COOKIE_SOURCE_PROVIDERS:
            if _cp not in target_providers:
                continue
            for _acct in accounts_map[_cp]:
                if _acct["id"] not in account_readings[_cp]:
                    account_readings[_cp][_acct["id"]] = copy.deepcopy(providers[_cp])

        browser_diag = diagnostics.get("browser") or {}
        if isinstance(browser_diag, dict):
            _scrub_browser_keyring_diagnostics(browser_diag)
        browser_status, relabel_message = _browser_keyring_lock_state(
            browser_diag if isinstance(browser_diag, dict) else {}
        )
        # wallet-locked (isOpen / Locked said closed) and wallet-state-unknown (lock state
        # couldn't be checked during a background refresh — crypto.py) both mean the browser
        # cookies were unreadable this run, NOT that the user is signed out. Relabel the
        # resulting missing-cookies when neither KWallet nor Secret Service is unlocked so the
        # UI offers the unlock remediation instead of a misleading "sign in again". Keep the
        # distinct status so the message stays honest about which case it is.
        cookie_provider_domains: list[tuple[str, tuple[str, ...]]] = [
            ("gemini", GEMINI_DOMAINS),
        ]
        if claude_uses_cookies:
            cookie_provider_domains.append(("claude", ("claude.ai",)))
        if codex_uses_cookies:
            cookie_provider_domains.append(("codex", OPENAI_COOKIE_DOMAINS))

        available_or_scanned = (
            browser_diag.get("availableStores")
            or browser_diag.get("stores")
            or []
        ) if isinstance(browser_diag, dict) else []
        gecko_keys = {
            (s.get("browser"), s.get("profile"))
            for s in available_or_scanned
            if isinstance(s, dict) and s.get("family") == "gecko"
        }
        decrypt_failed_message = _cookie_decrypt_failed_message(
            browser_diag if isinstance(browser_diag, dict) else {}
        )
        browser_timed_out_or_err = (
            isinstance(browser_diag, dict) and browser_diag.get("status") in ("timeout", "error")
        )
        is_cookie_timeout = (
            isinstance(browser_diag, dict) and browser_diag.get("status") == "timeout"
        )

        for provider, provider_domains in cookie_provider_domains:
            if provider not in target_providers:
                continue
            for acct in accounts_map[provider]:
                if acct.get("sourceMode") == "manual":
                    continue
                acct_reading = account_readings[provider].get(acct["id"])
                if not isinstance(acct_reading, dict) or acct_reading.get("status") != "missing-cookies":
                    continue
                pin = _account_cookie_pin(provider, acct)
                if browser_status in ("wallet-locked", "wallet-state-unknown"):
                    if pin is None or pin not in gecko_keys:
                        set_provider_status(
                            acct_reading,
                            browser_status,
                            relabel_message,
                            browser_status,
                        )
                        continue
                if pygobject_blocks_cookies(diagnostics.get("browser"), provider_domains, pinned_store=pin):
                    set_provider_status(
                        acct_reading,
                        "missing-dependency",
                        MISSING_PYGOBJECT_MESSAGE,
                        "missing-dependency",
                    )
                    continue
                if has_undecrypted_cookies(diagnostics.get("browser"), provider_domains, pinned_store=pin):
                    set_provider_status(
                        acct_reading,
                        "cookie-decrypt-failed",
                        decrypt_failed_message,
                        "cookie-decrypt-failed",
                    )
                    continue
                if browser_timed_out_or_err:
                    set_provider_status(
                        acct_reading,
                        "timeout",
                        ("Browser cookie collection timed out; keeping the last reading"
                         if is_cookie_timeout
                         else "Browser cookies could not be read this refresh"),
                        "cookie-collection-timeout" if is_cookie_timeout else "cookie-collection-error",
                    )

        # Bounded last-known-good carry-forward for the network providers. A transient blip
        # (Cloudflare challenge / one-off timeout) on Claude/Gemini/Codex/Antigravity/Grok Bot
        # would otherwise overwrite the cache with an error card. Freeze the last good reading for
        # a short grace window off the cached snapshot loaded up top; beyond it the real error
        # resurfaces.
        fresh_antigravity = providers["antigravity"]
        for _name in COOKIE_SOURCE_PROVIDERS:
            if _name not in target_providers:
                continue
            if _name == "claude" and claude_source == "statusline":
                continue
            for acct in accounts_map[_name]:
                acct_id = acct["id"]
                is_active = acct_id == active_account_ids[_name]
                acct_view = _cached_account_snapshot_view(
                    cached_snapshot, _name, acct_id, is_active=is_active
                )
                account_readings[_name][acct_id] = carry_forward_provider_last_good(
                    account_readings[_name][acct_id], acct_view, _name
                )
        for _name in ("antigravity", "copilot", "cursor", "openrouter"):
            if _name in target_providers:
                providers[_name] = carry_forward_provider_last_good(providers[_name], cached_snapshot, _name)
        # The Google One balance is fetched apart from the Antigravity cloud read, so one this
        # refresh got stays on a frozen Antigravity reading.
        # → tests/test_orchestrator_resilience.py::test_antigravity_freeze_keeps_this_refresh_credit_balance
        if "antigravity" in target_providers:
            fresh_balance = fresh_antigravity.get("creditBalance")
            if providers["antigravity"] is not fresh_antigravity and isinstance(fresh_balance, dict):
                providers["antigravity"]["creditBalance"] = fresh_balance

        # Grok Bot is carried the same way, off the reading the previous snapshot kept on the Grok
        # provider, then folded into it: all Grok usage shares one limit, so there is one Grok tab.
        raw_grok_bot = providers.pop("grokbot")
        if "grok" in target_providers:
            if grok_source == "auto":
                grok_bot = carry_forward_provider_last_good(
                    raw_grok_bot, _cached_grok_bot_view(cached_snapshot), "grokbot")
                providers["grok"] = {**fold_grok_bot(providers["grok"], grok_bot), "grokBotReading": grok_bot}
            elif grok_source == "grok-bot":
                grok_bot = carry_forward_provider_last_good(
                    raw_grok_bot, _cached_grok_bot_view(cached_snapshot), "grokbot")
                providers["grok"] = {
                    **grok_bot,
                    "label": "Grok",
                    "accentColor": providers["grok"]["accentColor"],
                    "grokBotReading": grok_bot,
                }

        # Claude Code sign-in (OAuth) fallback: when the cookie path produced no live limits (no
        # cookies, locked wallet, rejected session, rate limit), ask Anthropic's usage endpoint with
        # the token Claude Code keeps. It runs before the statusLine capture, which stays the last
        # resort, and never touches a live cookie reading. Off until the user turns it on:
        # Anthropic's terms restrict using plan sign-in outside its own apps.
        # → tests/test_claude_oauth.py::test_sign_in_fallback_is_off_until_enabled
        if "claude" in target_providers and claude_source == "auto":
            active_claude_id = active_account_ids["claude"]
            active_claude_reading = account_readings["claude"][active_claude_id]
            if (config.get("claudeSignInFallback") is True
                    and not args.no_network and claude_needs_oauth(active_claude_reading)):
                active_claude_reading = apply_claude_oauth_fallback(
                    active_claude_reading,
                    await bounded_provider(run_claude_oauth(args.timeout, prev_claude), args.timeout,
                                           {"label": "Claude", "source": "claude-oauth", "limits": []}),
                )
            # Claude Code statusLine fallback (integrations/claude_code/statusline_capture.py): when
            # the claude.ai cookie path produced no live limits — Cloudflare 403/429, signed out,
            # wallet locked, or --no-network — use the quota Claude Code itself handed the hook.
            # Runs AFTER the carry-forward so a carried reading is replaced only by a newer capture; a
            # live cookie reading is never touched. → tests/test_claude_statusline_fallback.py
            active_claude_reading = apply_claude_statusline_fallback(
                active_claude_reading, load_claude_statusline()
            )
            account_readings["claude"][active_claude_id] = active_claude_reading

        # Providers this run did not refresh keep their cached entry (before the incident
        # attach, so every tab still gets the current status-page incident).
        run_ts = now_iso()
        # Assemble per-account arrays and mirror active account onto top-level provider objects.
        for _cp in COOKIE_SOURCE_PROVIDERS:
            if _cp not in target_providers:
                continue
            assembled_accounts: list[dict[str, Any]] = []
            for acct in accounts_map[_cp]:
                maybe_reading = account_readings[_cp].get(acct["id"])
                reading = maybe_reading if isinstance(maybe_reading, dict) else copy.deepcopy(providers[_cp])
                if reading.get("stale") is not True and not reading.get("fetchedAt"):
                    reading["fetchedAt"] = run_ts
                acct_entry: dict[str, Any] = {
                    "id": acct["id"],
                    "label": acct["label"],
                    "sourceMode": acct["sourceMode"],
                }
                if acct.get("browser"):
                    acct_entry["browser"] = acct["browser"]
                if acct.get("profile"):
                    acct_entry["profile"] = acct["profile"]
                for field in _ACCOUNT_MIRROR_FIELDS:
                    if field in reading:
                        acct_entry[field] = reading[field]
                assembled_accounts.append(acct_entry)
            _mirror_active_account_onto_provider(
                providers[_cp], assembled_accounts, active_account_ids[_cp]
            )

        # Carried entries stay "ok", so the save gate judges only what this run fetched.
        diagnostics["refreshedProviders"] = sorted(target_providers)
        for _name in PROVIDER_ORDER:
            if _name in target_providers:
                entry = providers[_name]
                if isinstance(entry, dict) and entry.get("stale") is not True and not entry.get("fetchedAt"):
                    entry["fetchedAt"] = run_ts
            elif isinstance(prev_providers, dict) and isinstance(prev_providers.get(_name), dict):
                providers[_name] = copy.deepcopy(prev_providers[_name])

        # Attach active status-page incidents after carry-forward and fallbacks so a frozen
        # cached reading surfaces an active outage right away and a resolved outage clears it.
        # During online scoped refreshes, only touch targeted providers so untargeted providers
        # keep their carried-forward incidents from prev_providers.
        for _name in PROVIDER_ORDER:
            if not args.no_network and _name not in target_providers:
                continue
            _entry = providers.get(_name)
            if not isinstance(_entry, dict):
                continue
            _inc = provider_incidents.get(_name)
            if isinstance(_inc, dict):
                _entry["incident"] = _inc
            else:
                _entry.pop("incident", None)

    # Merge the cost summaries computed CONCURRENTLY since the top of build_snapshot
    # (the scan overlapped the network fetches above). It runs ONLY after this await,
    # so an in-process scan timeout (caught -> diagnostic) leaves the snapshot exactly as
    # the providers produced it, with no half-written cost summary. A worker scan still
    # running contributes the providers it has finished; the rest carry forward.
    if skip_cost_scan:
        assert selected_provider is not None
        apply_google_tier_to_gemini(providers)
        prev_target = prev_providers.get(selected_provider) if isinstance(prev_providers, dict) else None
        if (isinstance(prev_target, dict) and isinstance(prev_target.get("costSummary"), dict)
                and not isinstance(providers[selected_provider].get("costSummary"), dict)):
            providers[selected_provider]["costSummary"] = copy.deepcopy(prev_target["costSummary"])
        # The carried costSummaries keep the unpriced-models note that describes them.
        prev_diag = cached_snapshot.get("diagnostics") if isinstance(cached_snapshot, dict) else None
        prev_unpriced = prev_diag.get("unpriced_models") if isinstance(prev_diag, dict) else None
        if isinstance(prev_unpriced, dict) and prev_unpriced:
            diagnostics["unpriced_models"] = copy.deepcopy(prev_unpriced)
    else:
        try:
            pending: set[str] = set()
            if scan_handle is not None:
                outcome, fallback = await cost_scan
                outcome = cost_worker.settle_scan(scan_handle, outcome)
                if outcome.cannot_lock:
                    raw_summaries = fallback or {}
                else:
                    doc = outcome.result or {}
                    raw_summaries = dict(doc.get("summaries") or {})
                    if doc.get("errors"):
                        raw_summaries["_errors"] = doc["errors"]
                    if outcome.worker_error:
                        raw_summaries["_errors"] = {
                            "worker": outcome.worker_error, **(raw_summaries.get("_errors") or {})}
                    if outcome.finished:
                        pending = {str(n) for n in doc.get("pending") or []}
                    else:
                        pending = set(cost_worker.COST_SCAN_ORDER) - set(raw_summaries)
                    # A worker that crashed (recorded under "worker") will not resume: that is an
                    # error, not a scan still running.
                    if not outcome.complete and "worker" not in (raw_summaries.get("_errors") or {}):
                        diagnostics["cost_scan_running"] = True
                        diagnostics["cost_summary_timeout"] = True
            else:
                raw_summaries = await cost_scan or {}
            # Underscore keys are scan metadata (e.g. "_errors"), not providers.
            summaries = {k: v for k, v in raw_summaries.items() if not str(k).startswith("_")}
            apply_cost_summaries(providers, summaries)
            unpriced = {name: s["unpricedModels"] for name, s in summaries.items()
                        if isinstance(s, dict) and s.get("unpricedModels")}
            if unpriced:
                diagnostics["unpriced_models"] = unpriced
            scan_errors = raw_summaries.get("_errors")
            carry = set(pending)
            if isinstance(scan_errors, dict) and scan_errors:
                diagnostics["cost_summary_error"] = scrub_credentials(
                    "; ".join(f"{k}: {v}" for k, v in scan_errors.items()))[:160]
                carry |= {str(k) for k in scan_errors}
            if carry:
                if scan_handle is not None and not outcome.cannot_lock:
                    carry -= fill_cost_from_finished_run(
                        providers, scan_handle.baseline_doc, carry, cached_snapshot)
                carry_forward_cost_summaries(providers, cached_snapshot, carry)
        except TimeoutError:
            diagnostics["cost_summary_timeout"] = True
            carry_forward_cost_summaries(providers, cached_snapshot)
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            raise  # cooperative cancellation / process-stop must propagate, never be masked here
        except BaseException as exc:
            # Enrichment must never break the snapshot. A BaseException raised inside the cost-scan
            # daemon thread is re-raised by `await cost_scan`, and a bare `except Exception` would
            # let it crash build_snapshot with no JSON. Record it and ship the data unenriched.
            diagnostics["cost_summary_error"] = scrub_credentials(f"{exc.__class__.__name__}: {str(exc)}")[:160]
            carry_forward_cost_summaries(providers, cached_snapshot)
        mark("cost_scan", cost_scan_start)
    if not cost_only:
        enrich_ui_formatting(providers)
        try:
            diagnostics["integrations"] = await to_daemon_thread(probe_integrations_status)
        except Exception as exc:
            diagnostics["integrations_error"] = scrub_credentials(f"{exc.__class__.__name__}: {exc}")[:160]

    mark("total", phase_start)
    diagnostics["timings"] = timings
    diagnostics["claudeStatusLine"] = inspect_claude_statusline(
        state_path=_claude_provider.CLAUDE_STATUSLINE_PATH,
    )
    build = read_build_info()
    if build:
        diagnostics["build"] = build

    cached_ts = cached_snapshot.get("timestamp") if isinstance(cached_snapshot, dict) else None
    snapshot_ts = (
        cached_ts
        if selected_provider is not None and isinstance(cached_ts, str) and cached_ts
        else now_iso()
    )

    return {
        "ok": True,
        "timestamp": snapshot_ts,
        "providers": providers,
        "diagnostics": diagnostics,
        "config": public_config(config, providers),
    }


def _check_pygobject_available() -> bool:
    if "gi" in sys.modules:
        return sys.modules["gi"] is not None
    try:
        import importlib.util
        return importlib.util.find_spec("gi") is not None
    except (ImportError, ValueError):
        return False


def _doctor_check(
    name: str,
    label: str,
    status: str,
    detail: str,
    hint: str = "",
    **extra: Any,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": name,
        "label": label,
        "status": status,
        "detail": detail,
        "hint": hint,
    }
    item.update(extra)
    return item


def _doctor_provider_check(
    key: str,
    pdata: dict[str, Any],
    cli_paths: dict[str, str | None],
) -> dict[str, Any]:
    label = str(pdata.get("label") or key.title())
    pstatus = str(pdata.get("status") or "unknown")
    source = str(pdata.get("source") or "")
    raw_msg = str(pdata.get("message") or "")
    msg = scrub_credentials(raw_msg) if raw_msg else ""

    cli_binary: str | None = None
    if key == "codex":
        cli_binary = cli_paths.get("codex")
    elif key == "antigravity":
        cli_binary = cli_paths.get("antigravity") or cli_paths.get("agy")

    status = "warn"
    detail = pstatus
    hint = ""
    if pstatus == "ok":
        if pdata.get("stale"):
            status = "warn"
            detail = "ok (stale)"
            hint = "Cached/stale reading; check network or refresh."
        elif pdata.get("cached"):
            status = "warn"
            detail = "ok (cached)"
            hint = "Using cached reading; rerun refresh when online."
        else:
            status = "pass"
            tier = str(pdata.get("tier") or "").strip()
            detail = f"ok ({tier})" if tier else "ok"
    elif pstatus == "missing-dependency":
        status = "fail"
        detail = msg or "missing dependency"
        hint = "Install PyGObject (python3-gi / python-gobject) to decrypt browser cookies."
    elif pstatus == "cookie-decrypt-failed":
        status = "fail"
        detail = msg or "cookie decryption failed"
        hint = "Unlock KWallet/Secret Service and verify OpenSSL libcrypto is available."
    elif pstatus in ("wallet-locked", "wallet-state-unknown"):
        status = "warn"
        detail = msg or pstatus
        hint = "Unlock KWallet or Secret Service, or rerun with --interactive."
    elif pstatus == "missing-cli":
        status = "warn"
        detail = msg or "CLI not found"
        hint = (
            "Install the codex CLI, then run 'codex login'."
            if key == "codex"
            else "Install the provider CLI and sign in."
        )
    elif pstatus in ("missing-cookies", "missing-oauth", "unauthorized"):
        status = "warn"
        detail = msg or pstatus
        hint = "Sign in to this provider in your browser or CLI, then refresh."
    elif pstatus == "not-running":
        status = "warn"
        detail = msg or "not running"
        if key == "antigravity":
            hint = "Open Antigravity or run 'agy' to read live usage."
        elif key == "grok":
            hint = "Sign in to grok CLI or Grok Bot, then refresh."
        else:
            hint = "Start the provider app to read live usage."
    elif pstatus == "idle":
        status = "pass" if "--no-network" in msg else "warn"
        detail = msg or "idle"
        hint = "" if "--no-network" in msg else "Rerun without --no-network to probe remote API."
    elif pstatus == "partial":
        status = "warn"
        detail = msg or "partial"
        hint = "Partial data returned; rerun refresh if limits are missing."
    else:
        status = "warn"
        detail = f"{pstatus}: {msg}" if msg else pstatus
        hint = "Check network connectivity and provider status, then retry."

    return _doctor_check(
        key,
        label,
        status,
        detail,
        hint,
        providerStatus=pstatus,
        source=source,
        message=msg,
        cliBinary=cli_binary,
    )


def build_doctor_report(args: argparse.Namespace) -> dict[str, Any]:
    """Build a read-only diagnostic report for ``--doctor`` without mutating disk caches."""
    _ensure_runtime_imports()
    selected_provider_raw = getattr(args, "provider", None)
    selected_provider: str | None = (
        selected_provider_raw
        if isinstance(selected_provider_raw, str) and selected_provider_raw in PROVIDER_ORDER
        else None
    )
    no_network = bool(getattr(args, "no_network", False))
    background = bool(getattr(args, "background", False))

    snapshot: dict[str, Any] = {}
    fatal_msg = ""
    try:
        snapshot = asyncio.run(build_snapshot(args))
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        fatal_msg = scrub_credentials(_exc_detail(exc))

    diagnostics_raw = snapshot.get("diagnostics") if isinstance(snapshot, dict) else None
    diagnostics: dict[str, Any] = diagnostics_raw if isinstance(diagnostics_raw, dict) else {}

    if not fatal_msg and isinstance(diagnostics.get("fatal"), str) and diagnostics["fatal"].strip():
        fatal_msg = scrub_credentials(diagnostics["fatal"].strip())
    if not fatal_msg and isinstance(diagnostics.get("orchestrator_error"), str) and diagnostics["orchestrator_error"].strip():
        fatal_msg = scrub_credentials(diagnostics["orchestrator_error"].strip())

    raw_browser = diagnostics.get("browser")
    browser_diag: dict[str, Any] = raw_browser if isinstance(raw_browser, dict) else {}
    if browser_diag:
        _scrub_browser_keyring_diagnostics(browser_diag)

    cookie_domains = ("claude.ai", *GEMINI_DOMAINS, *OPENAI_COOKIE_DOMAINS)
    py_ok = sys.version_info >= (3, 11)
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    gi_ok = _check_pygobject_available()
    gi_blocks = bool(browser_diag and pygobject_blocks_cookies(browser_diag, cookie_domains))
    try:
        evp_ok = bool(OpenSslEvp().available)
    except Exception:
        evp_ok = False

    bin_checks: list[tuple[str, str, str]] = [
        ("notify-send", "notify-send", "Install libnotify (notify-send) for desktop alerts."),
        ("busctl", "busctl", "Install systemd (busctl) for screen-lock detection."),
        ("secret-tool", "secret-tool", "Install libsecret-tools (secret-tool) for Secret Service fallback."),
        ("lsof", "lsof", "Install lsof to help locate Antigravity's local API port."),
    ]
    cli_specs: list[tuple[str, str, str]] = [
        ("codex", "codex CLI", "Install codex CLI and run 'codex login' for Codex quota."),
        ("agy", "agy CLI", "Install agy CLI for Antigravity CLI readings."),
        ("antigravity", "antigravity CLI", "Install Antigravity for local language-server quota readings."),
    ]

    system_tools: list[dict[str, Any]] = [
        _doctor_check(
            "python",
            "Python",
            "pass" if py_ok else "fail",
            py_ver,
            "" if py_ok else "Install Python 3.11 or newer.",
        ),
        _doctor_check(
            "gi",
            "PyGObject (gi)",
            "pass" if gi_ok else ("fail" if gi_blocks else "warn"),
            "available" if gi_ok else "not installed",
            "" if gi_ok else "Install PyGObject (python3-gi / python-gobject) for KWallet D-Bus access.",
        ),
        _doctor_check(
            "libcrypto",
            "OpenSSL (libcrypto)",
            "pass" if evp_ok else "warn",
            "available" if evp_ok else "unavailable",
            "" if evp_ok else "Install OpenSSL (libcrypto) to decrypt Chromium-family cookies.",
        ),
    ]

    for binary, label, hint in bin_checks:
        found = shutil.which(binary)
        system_tools.append(
            _doctor_check(
                binary,
                label,
                "pass" if found else "warn",
                found or "not found",
                "" if found else hint,
                path=found,
            )
        )

    cli_paths: dict[str, str | None] = {}
    for binary, label, hint in cli_specs:
        found = shutil.which(binary)
        cli_paths[binary] = found
        system_tools.append(
            _doctor_check(
                binary,
                label,
                "pass" if found else "warn",
                found or "not found",
                "" if found else hint,
                path=found,
            )
        )

    keyring_and_browsers: list[dict[str, Any]] = []
    if not browser_diag:
        if fatal_msg:
            keyring_and_browsers.append(
                _doctor_check(
                    "keyring",
                    "Keyring",
                    "warn",
                    "skipped due to snapshot error",
                    "Fix the fatal snapshot error and rerun --doctor.",
                )
            )
        else:
            keyring_and_browsers.append(
                _doctor_check(
                    "keyring",
                    "Keyring",
                    "pass",
                    "skipped (not required for selected provider)",
                )
            )
    else:
        lock_status, lock_msg = _browser_keyring_lock_state(browser_diag)
        active_kr = str(browser_diag.get("activeKeyring") or "").strip()
        raw_kr_diag = browser_diag.get("keyring")
        kr_diag: dict[str, Any] = raw_kr_diag if isinstance(raw_kr_diag, dict) else {}
        kr_status = str(kr_diag.get("status") or "")
        kr_msg = scrub_credentials(str(kr_diag.get("message") or ""))
        if gi_blocks:
            keyring_and_browsers.append(
                _doctor_check(
                    "keyring",
                    "Keyring",
                    "fail",
                    kr_msg or "PyGObject and secret-tool are unavailable",
                    "Install PyGObject (python3-gi / python-gobject) or secret-tool to decrypt Chromium cookies.",
                    activeKeyring=active_kr,
                )
            )
        elif lock_status == "wallet-locked":
            keyring_and_browsers.append(
                _doctor_check(
                    "keyring",
                    "Keyring",
                    "warn",
                    scrub_credentials(lock_msg),
                    "Unlock KWallet or Secret Service, or rerun with --interactive.",
                    activeKeyring=active_kr,
                )
            )
        elif lock_status == "wallet-state-unknown":
            keyring_and_browsers.append(
                _doctor_check(
                    "keyring",
                    "Keyring",
                    "warn",
                    scrub_credentials(lock_msg),
                    "Check KWallet/Secret Service status, or rerun with --interactive.",
                    activeKeyring=active_kr,
                )
            )
        elif active_kr or kr_status in ("ok", "skipped"):
            detail = f"active: {active_kr}" if active_kr else (kr_msg or kr_status or "ok")
            keyring_and_browsers.append(
                _doctor_check(
                    "keyring",
                    "Keyring",
                    "pass",
                    detail,
                    activeKeyring=active_kr,
                )
            )
        else:
            keyring_and_browsers.append(
                _doctor_check(
                    "keyring",
                    "Keyring",
                    "warn",
                    kr_msg or kr_status or "keyring unavailable",
                    "Ensure KWallet or Secret Service is running and unlocked.",
                    activeKeyring=active_kr,
                )
            )

        raw_profiles = browser_diag.get("availableProfiles")
        profiles = [p for p in raw_profiles if isinstance(p, dict)] if isinstance(raw_profiles, list) else []
        selected_profile = str(browser_diag.get("selectedProfile") or "")
        matched_cookies = int(browser_diag.get("matchedCookies") or 0)
        undecrypted = bool(has_undecrypted_cookies(browser_diag, cookie_domains))

        if profiles:
            prof_summary = f"{len(profiles)} profile(s), {matched_cookies} matched cookie(s)"
            if selected_profile:
                prof_summary += f" (pinned: {selected_profile})"
            if undecrypted and not evp_ok:
                keyring_and_browsers.append(
                    _doctor_check(
                        "browsers",
                        "Browser profiles",
                        "fail",
                        f"{prof_summary}; cookies undecrypted",
                        "Install OpenSSL (libcrypto) to decrypt Chromium-family cookies.",
                        profileCount=len(profiles),
                        selectedProfile=selected_profile,
                        matchedCookies=matched_cookies,
                    )
                )
            elif undecrypted:
                keyring_and_browsers.append(
                    _doctor_check(
                        "browsers",
                        "Browser profiles",
                        "warn",
                        f"{prof_summary}; some cookies undecrypted",
                        "Unlock KWallet/Secret Service or use --interactive to decrypt Chromium cookies.",
                        profileCount=len(profiles),
                        selectedProfile=selected_profile,
                        matchedCookies=matched_cookies,
                    )
                )
            else:
                keyring_and_browsers.append(
                    _doctor_check(
                        "browsers",
                        "Browser profiles",
                        "pass",
                        prof_summary,
                        profileCount=len(profiles),
                        selectedProfile=selected_profile,
                        matchedCookies=matched_cookies,
                    )
                )
        else:
            keyring_and_browsers.append(
                _doctor_check(
                    "browsers",
                    "Browser profiles",
                    "warn",
                    "no supported browser profiles found",
                    "Sign in to claude.ai or gemini.google.com in a supported browser, or set a manual cookie.",
                    profileCount=0,
                    selectedProfile=selected_profile,
                    matchedCookies=matched_cookies,
                )
            )

    providers_section: list[dict[str, Any]] = []
    providers_map = snapshot.get("providers") if isinstance(snapshot, dict) else None
    if isinstance(providers_map, dict) and providers_map:
        if selected_provider is not None:
            ordered_keys = [selected_provider] if selected_provider in providers_map else []
        else:
            cfg = snapshot.get("config") if isinstance(snapshot.get("config"), dict) else {}
            cfg_providers = cfg.get("providers") if isinstance(cfg, dict) else None
            if isinstance(cfg_providers, list):
                ordered_keys = [str(k) for k in cfg_providers if str(k) in providers_map]
            else:
                ordered_keys = [k for k in PROVIDER_ORDER if k in providers_map]
        for key in ordered_keys:
            pdata = providers_map.get(key)
            if isinstance(pdata, dict):
                providers_section.append(_doctor_provider_check(key, pdata, cli_paths))

    integrations_section: list[dict[str, Any]] = []
    raw_integrations = diagnostics.get("integrations")
    if not isinstance(raw_integrations, dict):
        try:
            raw_integrations = probe_integrations_status()
        except Exception as exc:
            raw_integrations = {}
            diagnostics.setdefault(
                "integrations_error",
                scrub_credentials(f"{exc.__class__.__name__}: {exc}")[:160],
            )
    raw_claude_sl = diagnostics.get("claudeStatusLine")
    if not isinstance(raw_claude_sl, dict):
        try:
            raw_claude_sl = inspect_claude_statusline(state_path=_claude_provider.CLAUDE_STATUSLINE_PATH)
        except Exception:
            raw_claude_sl = {}

    claude_hook = raw_integrations.get("claudeStatusline") if isinstance(raw_integrations, dict) else None
    if isinstance(claude_hook, dict):
        st = str(claude_hook.get("status") or "not-configured")
        if st == "active":
            integrations_section.append(_doctor_check("claudeStatusline", "Claude Code statusLine", "pass", "active"))
        elif st == "configured-waiting":
            integrations_section.append(
                _doctor_check(
                    "claudeStatusline",
                    "Claude Code statusLine",
                    "warn",
                    "configured, waiting for capture",
                    "Run a Claude Code session so the hook writes quota data.",
                )
            )
        elif st == "stale":
            integrations_section.append(
                _doctor_check(
                    "claudeStatusline",
                    "Claude Code statusLine",
                    "warn",
                    "stale capture",
                    "Run a Claude Code session to refresh captured statusLine data.",
                )
            )
        else:
            integrations_section.append(
                _doctor_check(
                    "claudeStatusline",
                    "Claude Code statusLine",
                    "pass",
                    "not configured (optional)",
                    "Run 'backend.py --install-claude-statusline' to enable.",
                )
            )
    elif isinstance(raw_claude_sl, dict) and raw_claude_sl:
        configured = bool(raw_claude_sl.get("configured"))
        integrations_section.append(
            _doctor_check(
                "claudeStatusline",
                "Claude Code statusLine",
                "pass",
                "configured" if configured else "not configured (optional)",
            )
        )

    agy_hook = raw_integrations.get("antigravityCliStatusline") if isinstance(raw_integrations, dict) else None
    if isinstance(agy_hook, dict):
        st = str(agy_hook.get("status") or "not-configured")
        if st == "active":
            integrations_section.append(_doctor_check("antigravityCliStatusline", "Antigravity CLI statusLine", "pass", "active"))
        elif st == "configured-waiting":
            integrations_section.append(
                _doctor_check(
                    "antigravityCliStatusline",
                    "Antigravity CLI statusLine",
                    "warn",
                    "configured, waiting for capture",
                    "Run an agy CLI session so the hook writes usage data.",
                )
            )
        elif st == "stale":
            integrations_section.append(
                _doctor_check(
                    "antigravityCliStatusline",
                    "Antigravity CLI statusLine",
                    "warn",
                    "stale capture",
                    "Run an agy CLI session to refresh captured usage data.",
                )
            )
        else:
            integrations_section.append(
                _doctor_check(
                    "antigravityCliStatusline",
                    "Antigravity CLI statusLine",
                    "pass",
                    "not configured (optional)",
                )
            )

    if isinstance(diagnostics.get("integrations_error"), str) and diagnostics["integrations_error"].strip():
        integrations_section.append(
            _doctor_check(
                "integrations_error",
                "Integrations probe",
                "warn",
                scrub_credentials(diagnostics["integrations_error"].strip()),
            )
        )

    pricing_section: list[dict[str, Any]] = []
    pricing_catalog = diagnostics.get("pricing_catalog")
    pricing_age = diagnostics.get("pricing_catalog_age_days")
    pricing_old = bool(diagnostics.get("pricing_catalog_old"))
    pricing_err_raw = diagnostics.get("pricing_refresh_error")
    pricing_err = scrub_credentials(str(pricing_err_raw)) if isinstance(pricing_err_raw, str) and pricing_err_raw.strip() else ""
    if pricing_catalog is None and pricing_age is None:
        try:
            age_val = pricing_data.catalog_age_days()
            if age_val is None:
                pricing_catalog = "built-in"
            else:
                pricing_age = int(age_val)
                pricing_old = age_val >= pricing_data.PRICING_STALE_AFTER_DAYS
        except Exception:
            pricing_catalog = "built-in"

    if pricing_err:
        pricing_section.append(
            _doctor_check(
                "pricing_catalog",
                "Pricing catalog",
                "warn",
                f"refresh failed ({pricing_err})",
                "Check internet access to refresh LiteLLM pricing; cached/built-in rates are in use.",
            )
        )
    elif pricing_old:
        age_str = f"{int(pricing_age)}d old" if isinstance(pricing_age, (int, float)) else "stale"
        pricing_section.append(
            _doctor_check(
                "pricing_catalog",
                "Pricing catalog",
                "warn",
                f"cached ({age_str})",
                "Run an online refresh to update the LiteLLM pricing catalog.",
            )
        )
    elif pricing_catalog == "built-in":
        pricing_section.append(
            _doctor_check(
                "pricing_catalog",
                "Pricing catalog",
                "pass",
                "built-in fallback",
            )
        )
    else:
        age_str = f"cached ({int(pricing_age)}d old)" if isinstance(pricing_age, (int, float)) else "cached"
        pricing_section.append(
            _doctor_check(
                "pricing_catalog",
                "Pricing catalog",
                "pass",
                age_str,
            )
        )

    unpriced = diagnostics.get("unpriced_models")
    if isinstance(unpriced, dict) and unpriced:
        model_count = sum(len(v) for v in unpriced.values() if isinstance(v, list))
        pricing_section.append(
            _doctor_check(
                "unpriced_models",
                "Unpriced models",
                "warn",
                f"{model_count} unpriced model(s) across {', '.join(sorted(str(k) for k in unpriced))}",
                "Run an online refresh to pull updated LiteLLM model rates.",
                unpricedModels=unpriced,
            )
        )

    all_checks = (
        system_tools
        + keyring_and_browsers
        + providers_section
        + integrations_section
        + pricing_section
    )
    summary = {
        "pass": sum(1 for c in all_checks if c.get("status") == "pass"),
        "warn": sum(1 for c in all_checks if c.get("status") == "warn"),
        "fail": sum(1 for c in all_checks if c.get("status") == "fail"),
    }
    ok = summary["fail"] == 0 and not fatal_msg
    build = diagnostics.get("build") or read_build_info()

    report: dict[str, Any] = {
        "ok": ok,
        "timestamp": now_iso(),
        "version": version_line(),
        "options": {
            "provider": selected_provider,
            "noNetwork": no_network,
            "background": background,
        },
        "systemTools": system_tools,
        "keyringAndBrowsers": keyring_and_browsers,
        "providers": providers_section,
        "integrations": integrations_section,
        "pricing": pricing_section,
        "summary": summary,
    }
    if build:
        report["build"] = build
    if fatal_msg:
        report["fatal"] = fatal_msg
    return report


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def _screen_locked() -> bool:
    """True if the session screen is locked, via the freedesktop ScreenSaver D-Bus
    interface (owned by kscreenlocker on Plasma 6). FAIL-OPEN: any error — missing
    ``busctl``, no D-Bus, a non-KDE locker with different semantics, a timeout — returns
    False so a refresh is never wrongly suppressed. Used only to skip background refreshes
    while locked; a foreground/manual refresh always runs."""
    _load_lazy_symbol("subprocess")
    try:
        proc = subprocess.run(
            ["busctl", "--user", "--timeout=1", "call",
             "org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver",
             "org.freedesktop.ScreenSaver", "GetActive"],
            capture_output=True, timeout=2,
        )
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    # GetActive returns a single boolean; busctl prints it as "b true" / "b false".
    return proc.stdout.decode("utf-8", "replace").strip().split() == ["b", "true"]


def _cached_or_minimal_snapshot() -> dict[str, Any]:
    """The cached snapshot (or a minimal one) with ``diagnostics.build`` re-stamped: a replay
    after an upgrade must name the installed build, not the one that saved the cache.
    → tests/test_deploy_guard.py::test_replayed_snapshots_carry_current_build"""
    snap = load_snapshot()
    if not snap:
        now_fn = globals().get("now_iso")
        ts = now_fn() if callable(now_fn) else dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")
        snap = {"ok": False, "timestamp": ts, "providers": {}}
    diags = snap.get("diagnostics")
    if not isinstance(diags, dict):
        diags = snap["diagnostics"] = {}
    build = read_build_info()
    if build:
        diags["build"] = build
    else:
        diags.pop("build", None)
    return snap


def _degraded_snapshot(detail: str, *, notifications: bool = True) -> dict[str, Any]:
    """The last cached snapshot (or a minimal one) flagged ``diagnostics.fatal``; never saved to disk."""
    _load_lazy_symbol("scrub_credentials")
    snap = _cached_or_minimal_snapshot()
    if notifications:
        snap["notifications"] = []
    snap.setdefault("diagnostics", {})["fatal"] = scrub_credentials(detail)[:160]
    _refresh_config(snap)
    return snap


_ACCOUNT_MIRROR_FIELDS: tuple[str, ...] = (
    "status",
    "source",
    "message",
    "messageKey",
    "plan",
    "limits",
    "fetchedAt",
    "stale",
    "staleAsOf",
    "creditBalance",
    "extraUsageText",
    "formattedExtraUsageDetail",
    "signInHint",
)


def _previous_account_reading(
    prev_provider: Any,
    acct_id: str,
    *,
    is_active: bool = False,
) -> dict[str, Any] | None:
    """Return the prior cached reading for ``acct_id`` from ``prev_provider``."""
    if not isinstance(prev_provider, dict):
        return None
    prev_accounts = prev_provider.get("accounts")
    if isinstance(prev_accounts, list):
        for entry in prev_accounts:
            if isinstance(entry, dict) and entry.get("id") == acct_id:
                return entry
    if is_active or acct_id == DEFAULT_ACCOUNT_ID:
        return prev_provider
    return None


def _cached_account_snapshot_view(
    cached_snapshot: dict[str, Any] | None,
    provider: str,
    acct_id: str,
    *,
    is_active: bool = False,
) -> dict[str, Any] | None:
    """Wrap an account's prior cached reading in a snapshot-shaped dict for carry-forward."""
    if not isinstance(cached_snapshot, dict):
        return None
    prev_providers = cached_snapshot.get("providers")
    if not isinstance(prev_providers, dict):
        return None
    prev_acct = _previous_account_reading(prev_providers.get(provider), acct_id, is_active=is_active)
    if not isinstance(prev_acct, dict):
        return None
    return {**cached_snapshot, "providers": {provider: prev_acct}}


def _mirror_active_account_onto_provider(
    provider_dict: dict[str, Any],
    accounts_list: list[dict[str, Any]],
    active_id: str,
) -> None:
    """Attach ``accounts`` to ``provider_dict`` and mirror the active account's fields at top level."""
    provider_dict["accounts"] = accounts_list
    if not accounts_list:
        return
    active_entry = next(
        (entry for entry in accounts_list if entry.get("id") == active_id),
        accounts_list[0],
    )
    provider_dict["activeAccountId"] = active_entry.get("id", DEFAULT_ACCOUNT_ID)
    provider_dict["accountLabel"] = active_entry.get("label", DEFAULT_ACCOUNT_LABEL)
    for field in _ACCOUNT_MIRROR_FIELDS:
        if field in active_entry:
            provider_dict[field] = copy.deepcopy(active_entry[field])
        else:
            provider_dict.pop(field, None)


def _apply_active_accounts_to_snapshot(snap: dict[str, Any], config: dict[str, Any]) -> None:
    """Re-mirror each provider's active account from cached ``accounts`` onto top-level fields."""
    providers = snap.get("providers")
    if not isinstance(providers, dict):
        return
    accounts_map = _normalize_provider_accounts(config)
    active_ids = _normalize_active_account_ids(config, accounts_map)
    for provider in COOKIE_SOURCE_PROVIDERS:
        pdata = providers.get(provider)
        if not isinstance(pdata, dict):
            continue
        cached_accts = pdata.get("accounts")
        if not isinstance(cached_accts, list) or not cached_accts:
            continue
        label_by_id = {a["id"]: a["label"] for a in accounts_map[provider]}
        for entry in cached_accts:
            if isinstance(entry, dict) and entry.get("id") in label_by_id:
                entry["label"] = label_by_id[entry["id"]]
        _mirror_active_account_onto_provider(pdata, cached_accts, active_ids[provider])


def _refresh_config(snap: dict[str, Any]) -> None:
    """Re-stamp the live settings over a replayed snapshot, so the UI never re-adopts the
    ones the cache was saved under."""
    try:
        cfg = load_config()
        _apply_active_accounts_to_snapshot(snap, cfg)
        providers = snap.get("providers")
        snap["config"] = public_config(cfg, providers if isinstance(providers, dict) else None)
    except Exception:
        snap.pop("config", None)


def _exc_detail(exc: BaseException) -> str:
    return f"{exc.__class__.__name__}: {str(exc)}"


def _format_cli_error(exc: BaseException) -> str:
    """Collapse a CLI error (including OSError) into a single plain stderr line."""
    if isinstance(exc, OSError) and exc.strerror:
        detail = f"{exc.strerror}: {exc.filename}" if exc.filename else str(exc.strerror)
        return " ".join(detail.split())
    return " ".join(str(exc).split())


def _finite(obj: Any) -> Any:
    """``obj`` with every NaN/Infinity float replaced by None (JSON null)."""
    _load_lazy_symbol("math")
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


BUILD_INFO_PATH = Path(__file__).resolve().parent / "build_info.json"
METADATA_PATH = Path(__file__).resolve().parents[2] / "metadata.json"


def read_build_info(path: Path | None = None) -> dict[str, Any] | None:
    """The commit this install was built from; None when absent or malformed."""
    try:
        data = json.loads((path or BUILD_INFO_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("commit"), str):
        return None
    return {
        "commit": data["commit"][:40],
        "dirty": data.get("dirty") is True,
        "branch": str(data.get("branch", ""))[:80],
        "builtAt": str(data.get("builtAt", ""))[:40],
    }


def version_line(metadata_path: Path | None = None, build_path: Path | None = None) -> str:
    try:
        meta = json.loads((metadata_path or METADATA_PATH).read_text(encoding="utf-8"))
        version = str(meta["KPlugin"]["Version"])
    except (OSError, ValueError, KeyError, TypeError):
        version = "unknown"
    build = read_build_info(build_path)
    if not build:
        return f"TallyBar {version} (build unknown)"
    return f"TallyBar {version} (commit {build['commit']}{'+dirty' if build['dirty'] else ''})"


_CHART_HISTORY_KEYS = ("weeklyTokenUsage", "monthlyTokenUsage", "hourlyTokenUsage")


def _omit_chart_arrays(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of ``snapshot`` without per-provider chart arrays."""
    if not isinstance(snapshot, dict):
        return snapshot
    providers = snapshot.get("providers")
    if not isinstance(providers, dict):
        return snapshot
    slim_providers: dict[str, Any] = {}
    changed = False
    for name, pdata in providers.items():
        if isinstance(pdata, dict) and isinstance(pdata.get("costSummary"), dict):
            cost = pdata["costSummary"]
            if any(k in cost for k in _CHART_HISTORY_KEYS):
                slim_cost = {k: v for k, v in cost.items() if k not in _CHART_HISTORY_KEYS}
                slim_providers[name] = {**pdata, "costSummary": slim_cost}
                changed = True
                continue
        slim_providers[name] = pdata
    if not changed:
        return snapshot
    return {**snapshot, "providers": slim_providers}


def _extract_chart_history(snapshot: dict[str, Any], snapshot_state: str = "ok") -> dict[str, Any]:
    """Extract only per-provider chart arrays from a cached snapshot."""
    if snapshot_state == "corrupt":
        return {
            "ok": False,
            "timestamp": "",
            "charts": {},
            "snapshotState": "corrupt",
            "error": "Could not read cached chart snapshot. Retry to reload live chart data.",
        }
    charts: dict[str, dict[str, Any]] = {}
    providers = snapshot.get("providers") if isinstance(snapshot, dict) else None
    if isinstance(providers, dict):
        for name, pdata in providers.items():
            if not isinstance(pdata, dict):
                continue
            cost = pdata.get("costSummary")
            if not isinstance(cost, dict):
                continue
            entry: dict[str, Any] = {}
            for key in _CHART_HISTORY_KEYS:
                val = cost.get(key)
                if isinstance(val, list):
                    entry[key] = val
            if entry:
                charts[str(name)] = entry
    ts = snapshot.get("timestamp", "") if isinstance(snapshot, dict) else ""
    state = snapshot_state if snapshot_state in ("ok", "missing", "corrupt") else "ok"
    return {
        "ok": True,
        "timestamp": ts if isinstance(ts, str) else "",
        "charts": charts,
        "snapshotState": state,
    }


def _dump_json(obj: Any, pretty: bool) -> str:
    """Strict JSON: the widget's JSON.parse rejects the NaN/Infinity tokens Python emits."""
    indent = 2 if pretty else None
    separators = None if pretty else (",", ":")
    try:
        return json.dumps(obj, indent=indent, separators=separators, allow_nan=False)
    except ValueError:
        return json.dumps(_finite(obj), indent=indent, separators=separators, allow_nan=False)


def _cached_providers_for_config(config: dict[str, Any]) -> dict[str, Any] | None:
    """Read cached providers only when _enabled_providers() will actually inspect them."""
    if isinstance(config.get("providers"), list):
        return None
    cached_providers = load_snapshot().get("providers")
    return cached_providers if isinstance(cached_providers, dict) else None


def _run_set_config(raw_json: str, pretty: bool) -> int:
    try:
        updates = json.loads(raw_json)
        if not isinstance(updates, dict):
            raise ValueError("--set-config expects a JSON object")
        config = update_config_values(updates)
    except (ValueError, json.JSONDecodeError, TimeoutError, OSError) as exc:
        # TimeoutError (config-lock contention) and OSError (permissions, full disk)
        # map to the same single-line stderr message and exit code 2 instead of a traceback.
        print(_format_cli_error(exc), file=sys.stderr)
        return 2
    print(json.dumps(
        {"ok": True, "config": public_config(config, _cached_providers_for_config(config))},
        indent=2 if pretty else None,
    ))
    return 0


def _run_set_refresh_interval(minutes: float, pretty: bool) -> int:
    try:
        config = update_refresh_interval(minutes)
    except (ValueError, TimeoutError, OSError) as exc:
        # TimeoutError (config-lock contention) and OSError (permissions, full disk)
        # map to the same single-line stderr message and exit code 2 instead of a traceback.
        print(_format_cli_error(exc), file=sys.stderr)
        return 2
    print(json.dumps(
        {"ok": True, "config": public_config(config, _cached_providers_for_config(config))},
        indent=2 if pretty else None,
    ))
    return 0


def _run_last_snapshot(pretty: bool = False, omit_charts: bool = False) -> int:
    cached = load_snapshot()
    if cached:
        _refresh_config(cached)
        if omit_charts:
            cached = _omit_chart_arrays(cached)
    print(_dump_json(cached, pretty))
    return 0


def _run_screen_locked_skip(pretty: bool, omit_charts: bool = False) -> int:
    cached = _cached_or_minimal_snapshot()
    cached["notifications"] = []
    _refresh_config(cached)
    cached.setdefault("diagnostics", {})["refresh_skipped"] = "screen-locked"
    if omit_charts:
        cached = _omit_chart_arrays(cached)
    print(_dump_json(cached, pretty))
    return 0


def _is_fast_background_once(argv: list[str]) -> bool:
    """True when ``argv`` is a plain ``--once --background`` refresh (with optional
    ``--timeout``, ``--provider``, ``--no-network``, ``--omit-charts``) that can check
    ``_screen_locked()`` before importing argparse or the provider stack."""
    has_once = False
    has_bg = False
    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg == "--once":
            has_once = True
            i += 1
        elif arg == "--background":
            has_bg = True
            i += 1
        elif arg in ("--no-network", "--offline", "--omit-charts"):
            i += 1
        elif arg == "--timeout":
            if i + 1 >= n:
                return False
            try:
                float(argv[i + 1])
            except ValueError:
                return False
            i += 2
        elif arg.startswith("--timeout="):
            try:
                float(arg[len("--timeout="):])
            except ValueError:
                return False
            i += 1
        elif arg == "--provider":
            if i + 1 >= n or argv[i + 1] not in PROVIDER_ORDER:
                return False
            i += 2
        elif arg.startswith("--provider="):
            if arg[len("--provider="):] not in PROVIDER_ORDER:
                return False
            i += 1
        else:
            return False
    return has_once and has_bg


def _render_snapshot(snapshot: dict[str, Any], args: argparse.Namespace) -> str:
    fmt = getattr(args, "format", "json")
    if fmt == "json":
        stdout_snapshot = _omit_chart_arrays(snapshot) if args.omit_charts else snapshot
        try:
            return _dump_json(stdout_snapshot, args.pretty)
        except (TypeError, ValueError) as exc:
            # A non-serializable value must not leave stdout empty; the disk cache is JSON by construction.
            degraded = _degraded_snapshot(f"snapshot-serialize: {str(exc)}")
            if args.omit_charts:
                degraded = _omit_chart_arrays(degraded)
            return _dump_json(degraded, args.pretty)

    from cli_format import format_snapshot, should_use_color

    use_color = should_use_color(no_color=bool(getattr(args, "no_color", False)))
    return format_snapshot(snapshot, fmt, provider=args.provider, color=use_color)


def _render_blocks(
    snapshot: dict[str, Any],
    args: argparse.Namespace,
    *,
    export: dict[str, Any] | None = None,
) -> str:
    fmt = getattr(args, "format", "json") or "json"
    if fmt == "json":
        payload = export if export is not None else blocks_export(snapshot, provider=args.provider)
        return _dump_json(payload, bool(getattr(args, "pretty", False)))
    from cli_format import format_blocks, format_blocks_statusline, should_use_color

    use_color = should_use_color(no_color=bool(getattr(args, "no_color", False)))
    if fmt == "statusline":
        return format_blocks_statusline(snapshot, provider=args.provider, color=use_color)
    return format_blocks(snapshot, provider=args.provider, color=use_color)


def _collect_once_snapshot(args: argparse.Namespace) -> dict[str, Any]:
    # Background refreshes skip while the screen is locked (foreground ones, including the
    # KWallet unlock path, always run): re-paint the cache, no save_snapshot, no notifications.
    # → tests/test_backend.py::test_screenlock_skips_background_refresh,
    #   ::test_screenlock_ignored_for_foreground_refresh
    if args.background and _screen_locked():
        cached = _cached_or_minimal_snapshot()
        cached["notifications"] = []
        _refresh_config(cached)
        cached.setdefault("diagnostics", {})["refresh_skipped"] = "screen-locked"
        return cached

    # Best-effort sweep of orphaned atomic-write temps so ~/.tallybar can't slowly fill with
    # them. Never fatal — a sweep failure can't touch stdout.
    try:
        from io_helpers import sweep_stale_temp_files
        _tallybar = Path.home() / ".tallybar"
        # ~/.tallybar (and its subdirs) are exclusively ours — sweep generically.
        sweep_stale_temp_files((
            _tallybar,
            _tallybar / "cache",
            _tallybar / "antigravity",
        ))
        # Third-party dirs the widget only writes ONE named file into: narrow the sweep to
        # that file's atomic-write temps (prefix + .tmp) so we never touch another tool's
        # tmpXXXXXXXX / *.tmp leftovers there.
        _gemini = Path.home() / ".gemini"
        sweep_stale_temp_files(
            (_gemini / "antigravity-cli",), only_prefix="antigravity-oauth-token.")
        # save_antigravity_credentials realpath-resolves onto ~/.gemini/oauth_creds.json, so a
        # crashed write can strand oauth_creds.json.<rand>.tmp directly in ~/.gemini.
        sweep_stale_temp_files((_gemini,), only_prefix="oauth_creds.json.")
    except Exception:
        pass

    _load_lazy_symbol("asyncio")
    try:
        snapshot = asyncio.run(build_snapshot(args))
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        # Parseable JSON on stdout, last-known-good cache untouched.
        # → tests/test_backend.py::test_fatal_build_snapshot_still_prints_cached_json
        return _degraded_snapshot(_exc_detail(exc))

    # Always print the fresh snapshot, but only overwrite the cold-start cache when it has
    # live data OR the existing cache is itself degraded/absent. The cache write and
    # notification pass are enrichment: a failure in either must degrade to printing the
    # snapshot without them — never to empty stdout.
    try:
        prior_snapshot = load_snapshot()
        prior_providers = prior_snapshot.get("providers")
        refreshed = (snapshot.get("diagnostics") or {}).get("refreshedProviders")
        has_live = (
            _provider_has_live_data(snapshot, args.provider)
            if args.provider is not None
            else _snapshot_has_live_data(snapshot, refreshed if isinstance(refreshed, list) else None)
        )
        if has_live or not _snapshot_has_live_data(prior_snapshot):
            save_snapshot(snapshot)
        # After the cache write, or the cold-start cacheLoader re-fires stale alerts.
        # → tests/test_features.py::test_main_saves_snapshot_before_attaching_notifications
        diags_raw = snapshot.get("diagnostics")
        diags = diags_raw if isinstance(diags_raw, dict) else {}
        cost_ok = not (diags.get("cost_summary_timeout") or diags.get("cost_summary_error"))
        # Non-JSON CLI/Waybar runs and --blocks runs never deliver desktop notifications,
        # so they must not consume one-shot alerts in notify_state.json out from under
        # the Plasma widget.
        # → tests/test_cli_modes.py::test_non_json_formats_do_not_mutate_notify_state
        if getattr(args, "format", "json") == "json" and not getattr(args, "blocks", False):
            snapshot["notifications"] = compute_notifications(
                snapshot.get("providers") or {},
                snapshot.get("config") or {},
                cost_available=cost_ok,
                prior_providers=prior_providers,
            )
        else:
            snapshot["notifications"] = []
        diags["neverWorked"] = never_worked_providers(snapshot.get("providers") or {}, prior_providers)
        snapshot["diagnostics"] = diags
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        _load_lazy_symbol("scrub_credentials")
        snapshot["notifications"] = []
        snapshot.setdefault("diagnostics", {})["post_snapshot_error"] = scrub_credentials(f"{exc.__class__.__name__}: {str(exc)}")[:160]
    return snapshot


def _run_watch(args: argparse.Namespace, interval: float) -> int:
    _load_lazy_symbol("signal")
    stop = False
    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None

    def _handle_stop(signum: int, frame: Any) -> None:
        nonlocal stop
        stop = True
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    try:
        while not stop:
            snapshot = _collect_once_snapshot(args)
            rendered = (
                _render_blocks(snapshot, args)
                if getattr(args, "blocks", False)
                else _render_snapshot(snapshot, args)
            )
            if sys.stdout.isatty() and getattr(args, "format", "json") == "table":
                sys.stdout.write("\x1b[2J\x1b[H")
            print(rendered, flush=True)
            if stop:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        if hasattr(signal, "SIGTERM") and prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)
    return 0


def main() -> int:
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print(version_line())
        return 0
    if argv == ["--chart-history"]:
        snap, state = load_snapshot_with_status()
        print(_dump_json(_extract_chart_history(snap, state), False))
        return 0
    if argv in (["--last-snapshot"], ["--cached"]):
        return _run_last_snapshot()
    if argv in (
        ["--last-snapshot", "--omit-charts"],
        ["--omit-charts", "--last-snapshot"],
        ["--cached", "--omit-charts"],
        ["--omit-charts", "--cached"],
    ):
        return _run_last_snapshot(omit_charts=True)
    if len(argv) == 2 and argv[0] == "--set-config" and not argv[1].startswith("-"):
        return _run_set_config(argv[1], pretty=False)
    if len(argv) == 2 and argv[0] == "--set-refresh-interval":
        try:
            minutes = float(argv[1])
        except ValueError:
            minutes = None
        if minutes is not None:
            return _run_set_refresh_interval(minutes, pretty=False)
    if _is_fast_background_once(argv) and _screen_locked():
        return _run_screen_locked_skip(pretty=False, omit_charts="--omit-charts" in argv)

    _load_lazy_symbol("argparse")
    prog_name = os.environ.get("TALLYBAR_PROG") or None
    parser = argparse.ArgumentParser(
        prog=prog_name,
        description="TallyBar Plasma telemetry backend",
    )
    parser.add_argument("--version", action="store_true", help="print the widget version and build commit, then exit")
    parser.add_argument("--once", action="store_true", help="print one telemetry snapshot")
    parser.add_argument("--watch", nargs="?", const=60.0, default=None, type=float, metavar="SECONDS", help="refresh snapshots or --blocks summaries in a loop (default 60s, minimum 10s)")
    parser.add_argument("--provider", choices=PROVIDER_ORDER, default=None, help="refresh only one provider (skips other providers and the local cost scan)")
    parser.add_argument("--timeout", type=float, default=12.0, help="per-provider timeout in seconds")
    parser.add_argument("--no-network", action="store_true", help="skip remote dashboard API calls")
    parser.add_argument("--offline", action="store_true", help="disable remote price list updates (use local cache, custom overrides, and built-in rates)")
    parser.add_argument("--background", action="store_true", help="skip credential actions that can trigger GUI prompts")
    parser.add_argument(
        "--interactive",
        action="store_true",
        help=(
            "allow GUI credential prompts (disables default --background)"
            if prog_name == "tallybar"
            else argparse.SUPPRESS
        ),
    )
    parser.add_argument("--pretty", action="store_true", help="pretty-print JSON")
    parser.add_argument("--no-color", action="store_true", help="disable ANSI color styling in terminal output")
    parser.add_argument("--omit-charts", action="store_true", help="omit per-provider chart arrays from stdout JSON (disk snapshot keeps them)")
    parser.add_argument("--chart-history", action="store_true", help="print per-provider chart arrays from the cached snapshot (no network or log scan) and exit")
    parser.add_argument("--set-refresh-interval", type=float, help="write the refresh interval to the TallyBar config")
    parser.add_argument("--last-snapshot", "--cached", dest="last_snapshot", action="store_true", help="print the cached last snapshot (no network) and exit")
    parser.add_argument("--cost", action="store_true", help="print a clean per-provider cost/token summary (JSON, CSV, or table) and exit")
    parser.add_argument("--blocks", action="store_true", help="print active 5-hour billing-block summary (combinable with --cached or --watch)")
    parser.add_argument("--doctor", action="store_true", help="run read-only diagnostic health checks (tools, keyring, browsers, providers, hooks, pricing) and exit")
    parser.add_argument("--cost-history", action="store_true", help="query local historical cost/token buckets for a provider and period (no network) and exit")
    parser.add_argument("--mcp", action="store_true", help="run a read-only stdio JSON-RPC 2.0 MCP server for AI coding agents")
    parser.add_argument("--mode", choices=("day", "week", "month"), default="week", help="period mode for --cost-history (day, week, or month)")
    parser.add_argument("--date", type=str, default=None, help="anchor date (YYYY-MM-DD) for --cost-history")
    parser.add_argument("--format", choices=("json", "csv", "table", "statusline", "waybar"), default="json", help="output format (json, csv for --cost, table for snapshots/--blocks/--cost/--cost-history/--doctor, statusline for snapshots/--blocks, or waybar for snapshots)")
    parser.add_argument("--from", dest="date_from", type=str, default=None, help="start date (YYYY-MM-DD, inclusive) for --cost history filtering")
    parser.add_argument("--to", dest="date_to", type=str, default=None, help="end date (YYYY-MM-DD, inclusive) for --cost history filtering")
    parser.add_argument("--granularity", choices=("day", "month"), default="day", help="row granularity for --cost CSV/date-filtered export (day or month)")
    parser.add_argument("--group-by", dest="group_by", choices=("provider", "project", "session"), default="provider", help="group --cost output by provider (default), project, or session")
    parser.add_argument("--project", type=str, default=None, help="filter --cost output to a project name or path substring (case-insensitive)")
    parser.add_argument("--breakdown", action="store_true", help="show per-model breakdown and token-type columns in --cost and --cost-history output")
    parser.add_argument("--order", choices=("asc", "desc"), default=None, help="sort order for --cost and --cost-history rows (asc or desc)")
    parser.add_argument("--timezone", type=str, default=None, metavar="TZ", help="IANA timezone name (e.g. UTC, America/New_York) for --cost and --cost-history bucketing")
    parser.add_argument("--set-config", type=str, help="merge a JSON object of whitelisted config keys (notificationsEnabled, resetAlertsEnabled, warningPulseEnabled, panelDisplayMode, usageDisplayMode, notificationThresholds, providers, mutedProviders, monthlyBudget, defaultProvider, panelProvider, claudeSignInFallback, offlinePricing, browserProfile, providerSources, accounts, activeAccountId, refreshIntervalMinutes) and exit")
    parser.add_argument("--account", type=str, default=None, help="account id for --set-manual-cookie / --clear-manual-cookie (defaults to provider's active account)")
    parser.add_argument("--set-manual-cookie", action="store_true", help="save a manual Cookie header for --provider (reads from stdin, --from-file, or --from-clipboard) and exit")
    parser.add_argument("--from-clipboard", action="store_true", help="with --set-manual-cookie, read the Cookie header from the desktop clipboard instead of stdin")
    parser.add_argument("--from-file", type=str, default=None, help="with --set-manual-cookie, read and immediately unlink a 0600 transient handoff file inside $XDG_RUNTIME_DIR")
    parser.add_argument("--prepare-manual-cookie-handoff", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--manual-cookie-handoff-receiver", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--clear-manual-cookie", action="store_true", help="clear the saved manual Cookie header for --provider and exit")
    parser.add_argument("--set-openrouter-key", action="store_true", help="save an OpenRouter API key at 0600 (reads from stdin or --from-file) and exit")
    parser.add_argument("--clear-openrouter-key", action="store_true", help="clear the saved OpenRouter API key file and exit")
    parser.add_argument("--install-claude-statusline", action="store_true", help="explicitly configure ~/.claude/settings.json to run TallyBar's packaged Claude Code statusLine script (creates .bak backup) and exit")
    parser.add_argument("--remove-claude-statusline", action="store_true", help="explicitly remove TallyBar's Claude Code statusLine hook from ~/.claude/settings.json (restoring any chained command) and exit")
    args = parser.parse_args()
    if args.interactive:
        args.background = False

    selected_modes: list[str] = []
    if args.last_snapshot and (not args.blocks or args.watch is not None):
        selected_modes.append("--cached/--last-snapshot")
    if args.blocks:
        selected_modes.append("--blocks")
    if args.doctor:
        selected_modes.append("--doctor")
    if args.cost:
        selected_modes.append("--cost")
    if args.cost_history:
        selected_modes.append("--cost-history")
    if args.watch is not None and (not args.blocks or args.last_snapshot):
        selected_modes.append("--watch")
    if args.once:
        selected_modes.append("--once")
    if args.mcp:
        selected_modes.append("--mcp")
    if len(selected_modes) > 1:
        print(
            f"conflicting mode flags: {', '.join(selected_modes)} cannot be combined",
            file=sys.stderr,
        )
        return 2

    if args.version:
        print(version_line())
        return 0

    if args.install_claude_statusline:
        _load_lazy_symbol("install_claude_statusline")
        _load_lazy_symbol("_claude_provider")
        try:
            status = install_claude_statusline(state_path=_claude_provider.CLAUDE_STATUSLINE_PATH)
        except (ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps({"ok": True, "claudeStatusLine": status}, indent=2 if args.pretty else None))
        return 0

    if args.remove_claude_statusline:
        _load_lazy_symbol("remove_claude_statusline")
        _load_lazy_symbol("_claude_provider")
        try:
            status = remove_claude_statusline(state_path=_claude_provider.CLAUDE_STATUSLINE_PATH)
        except (ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps({"ok": True, "claudeStatusLine": status}, indent=2 if args.pretty else None))
        return 0

    if args.chart_history:
        snap, state = load_snapshot_with_status()
        print(_dump_json(_extract_chart_history(snap, state), args.pretty))
        return 0

    if args.manual_cookie_handoff_receiver:
        if not args.from_file:
            return 2
        return _run_manual_cookie_handoff_receiver(args.from_file)

    if args.prepare_manual_cookie_handoff:
        try:
            handoff = prepare_manual_cookie_handoff()
        except (ValueError, TimeoutError, OSError) as exc:
            _load_lazy_symbol("scrub_credentials")
            print(scrub_credentials(str(exc)), file=sys.stderr)
            return 2
        print(json.dumps(handoff, indent=2 if args.pretty else None))
        return 0

    if args.set_manual_cookie:
        if args.provider not in COOKIE_SOURCE_PROVIDERS:
            print("--set-manual-cookie requires --provider (claude, gemini, or codex)", file=sys.stderr)
            return 2
        if args.from_clipboard and args.from_file:
            print("--from-clipboard and --from-file cannot be combined", file=sys.stderr)
            return 2
        clipboard_cookie: str | None = None
        try:
            if args.from_file is not None:
                raw_cookie = read_and_unlink_manual_cookie_handoff(args.from_file)
            elif args.from_clipboard:
                raw_cookie = _read_clipboard_text()
                clipboard_cookie = raw_cookie
            else:
                raw_cookie = sys.stdin.read(MANUAL_COOKIE_MAX_BYTES + 64)
            if args.account is not None:
                config = set_manual_cookie(args.provider, raw_cookie.rstrip("\r\n"), account_id=args.account)
            else:
                config = set_manual_cookie(args.provider, raw_cookie.rstrip("\r\n"))
        except (ValueError, TimeoutError, OSError) as exc:
            _load_lazy_symbol("scrub_credentials")
            print(scrub_credentials(str(exc)), file=sys.stderr)
            return 2
        finally:
            if clipboard_cookie is not None:
                _clear_clipboard_if_matches(clipboard_cookie)
        cached_providers = load_snapshot().get("providers")
        print(json.dumps(
            {"ok": True, "config": public_config(config, cached_providers if isinstance(cached_providers, dict) else None)},
            indent=2 if args.pretty else None,
        ))
        return 0

    if args.clear_manual_cookie:
        if args.provider not in COOKIE_SOURCE_PROVIDERS:
            print("--clear-manual-cookie requires --provider (claude, gemini, or codex)", file=sys.stderr)
            return 2
        try:
            if args.account is not None:
                config = clear_manual_cookie(args.provider, account_id=args.account)
            else:
                config = clear_manual_cookie(args.provider)
        except (ValueError, TimeoutError, OSError) as exc:
            _load_lazy_symbol("scrub_credentials")
            print(scrub_credentials(str(exc)), file=sys.stderr)
            return 2
        cached_providers = load_snapshot().get("providers")
        print(json.dumps(
            {"ok": True, "config": public_config(config, cached_providers if isinstance(cached_providers, dict) else None)},
            indent=2 if args.pretty else None,
        ))
        return 0

    if args.set_openrouter_key:
        try:
            if args.from_file is not None:
                raw_key = read_and_unlink_manual_cookie_handoff(args.from_file)
            else:
                raw_key = sys.stdin.read(OPENROUTER_KEY_MAX_BYTES + 64)
            config = set_openrouter_key(raw_key.rstrip("\r\n"))
        except (ValueError, TimeoutError, OSError) as exc:
            _load_lazy_symbol("scrub_credentials")
            print(scrub_credentials(str(exc)), file=sys.stderr)
            return 2
        cached_providers = load_snapshot().get("providers")
        print(json.dumps(
            {"ok": True, "config": public_config(config, cached_providers if isinstance(cached_providers, dict) else None)},
            indent=2 if args.pretty else None,
        ))
        return 0

    if args.clear_openrouter_key:
        try:
            config = clear_openrouter_key()
        except (ValueError, TimeoutError, OSError) as exc:
            _load_lazy_symbol("scrub_credentials")
            print(scrub_credentials(str(exc)), file=sys.stderr)
            return 2
        cached_providers = load_snapshot().get("providers")
        print(json.dumps(
            {"ok": True, "config": public_config(config, cached_providers if isinstance(cached_providers, dict) else None)},
            indent=2 if args.pretty else None,
        ))
        return 0

    if args.set_config is not None:
        return _run_set_config(args.set_config, pretty=args.pretty)

    if args.doctor:
        if args.format not in ("json", "table"):
            print("--doctor supports only --format json or table", file=sys.stderr)
            return 2
        _load_lazy_symbol("signal")
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        report = build_doctor_report(args)
        if args.format == "table":
            from cli_format import format_doctor_table, should_use_color
            use_color = should_use_color(no_color=bool(getattr(args, "no_color", False)))
            print(format_doctor_table(report, color=use_color))
        else:
            print(_dump_json(report, args.pretty))
        return 0 if report.get("ok") else 3

    if args.mcp:
        import mcp_server
        return mcp_server.run_stdio_server(timeout=args.timeout, no_network=args.no_network)

    if args.blocks:
        if args.format not in ("json", "table", "statusline"):
            print("--blocks supports only --format json, table, or statusline", file=sys.stderr)
            return 2
        if args.watch is not None:
            _load_lazy_symbol("math")
            if not math.isfinite(args.watch) or args.watch < 10.0:
                parser.error("--watch interval must be at least 10 seconds")
            _load_lazy_symbol("signal")
            signal.signal(signal.SIGPIPE, signal.SIG_DFL)
            return _run_watch(args, float(args.watch))
        _load_lazy_symbol("signal")
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        fatal = False
        if args.last_snapshot:
            snapshot = load_snapshot()
        else:
            _load_lazy_symbol("asyncio")
            try:
                snapshot = asyncio.run(build_snapshot(args))
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                snapshot = _degraded_snapshot(_exc_detail(exc), notifications=False)
                fatal = True
        if args.format == "json":
            export = blocks_export(snapshot, provider=args.provider)
            print(_render_blocks(snapshot, args, export=export))
            return 3 if (fatal or export.get("degraded")) else 0
        print(_render_blocks(snapshot, args))
        return 3 if fatal else 0

    if args.last_snapshot:
        if args.format == "csv":
            print("--format csv is only supported with --cost", file=sys.stderr)
            return 2
        cached = load_snapshot()
        if cached:
            _refresh_config(cached)
        print(_render_snapshot(cached, args))
        return 0

    if args.cost_history:
        if args.format not in ("json", "table"):
            print("--cost-history supports only --format json or table", file=sys.stderr)
            return 2
        _load_lazy_symbol("signal")
        _load_lazy_symbol("query_cost_history")
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        if not args.provider:
            if args.format == "table":
                print("--cost-history requires --provider", file=sys.stderr)
            else:
                print(_dump_json({"ok": False, "error": "--cost-history requires --provider"}, args.pretty))
            return 2
        try:
            tz = _parse_timezone(args.timezone)
        except ValueError as exc:
            err_msg = str(exc)
            print(err_msg, file=sys.stderr)
            if args.format != "table":
                print(_dump_json({"ok": False, "error": err_msg}, args.pretty))
            return 2
        try:
            target_date = dt.date.fromisoformat(args.date) if args.date else dt.datetime.now(dt.UTC).astimezone(tz).date()
        except ValueError:
            err_msg = f"invalid --date {args.date!r} (expected YYYY-MM-DD)"
            if args.format == "table":
                print(err_msg, file=sys.stderr)
            else:
                print(_dump_json({"ok": False, "error": err_msg}, args.pretty))
            return 2
        try:
            q_kwargs: dict[str, Any] = {}
            if tz is not None:
                q_kwargs["tz"] = tz
            if args.order is not None:
                q_kwargs["order"] = args.order
            if args.breakdown:
                q_kwargs["include_breakdown"] = True
            result = query_cost_history(args.provider, args.mode, target_date, **q_kwargs)
        except Exception as exc:
            err_msg = _exc_detail(exc)
            if args.format == "table":
                print(err_msg, file=sys.stderr)
            else:
                print(_dump_json({"ok": False, "error": err_msg}, args.pretty))
            return 3
        if args.format == "table":
            from cli_format import format_cost_history_table, should_use_color
            use_color = should_use_color(no_color=bool(getattr(args, "no_color", False)))
            print(format_cost_history_table(
                result,
                color=use_color,
                breakdown=bool(args.breakdown),
                order=args.order,
            ))
        else:
            print(_dump_json(result, args.pretty))
        return 0

    if args.cost:
        if args.format not in ("json", "csv", "table"):
            print("--cost supports only --format json, csv, or table", file=sys.stderr)
            return 2
        _load_lazy_symbol("signal")
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        try:
            tz = _parse_timezone(args.timezone)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        try:
            date_from = dt.date.fromisoformat(args.date_from) if args.date_from else None
            date_to = dt.date.fromisoformat(args.date_to) if args.date_to else None
        except ValueError as exc:
            print(f"invalid date: {exc}", file=sys.stderr)
            return 2
        if date_from is not None and date_to is not None and date_from > date_to:
            print("--from must be on or before --to", file=sys.stderr)
            return 2

        if args.format == "csv":
            _load_lazy_symbol("collect_cost_history_rows")
            _load_lazy_symbol("format_cost_csv")
            target_providers = [args.provider] if args.provider else list(PROVIDER_ORDER)
            cached = load_snapshot()
            live_summaries: dict[str, Any] = {}
            for name, prov_data in (cached.get("providers") or {}).items():
                if isinstance(prov_data, dict) and isinstance(prov_data.get("costSummary"), dict):
                    live_summaries[name] = prov_data["costSummary"]
            csv_extra: dict[str, Any] = {}
            if tz is not None:
                csv_extra["tz"] = tz
            if args.order is not None:
                csv_extra["order"] = args.order
            if args.breakdown:
                csv_extra["include_breakdown"] = True
            rows = collect_cost_history_rows(
                target_providers,
                date_from=date_from,
                date_to=date_to,
                granularity=args.granularity,
                live_summaries=live_summaries,
                group_by=args.group_by,
                project=args.project,
                **csv_extra,
            )
            sys.stdout.write(format_cost_csv(rows, group_by=args.group_by))
            return 0

        _load_lazy_symbol("asyncio")

        fatal = False
        try:
            snapshot = asyncio.run(build_snapshot(args))
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:
            snapshot = _degraded_snapshot(_exc_detail(exc), notifications=False)
            fatal = True
        export = cost_export(
            snapshot,
            provider=args.provider,
            date_from=date_from,
            date_to=date_to,
            granularity=args.granularity,
            group_by=args.group_by,
            project=args.project,
            live_summaries_authoritative=not fatal,
            tz=tz,
            order=args.order,
            breakdown=bool(args.breakdown),
        )
        if args.format == "table":
            from cli_format import format_cost_table, should_use_color
            use_color = should_use_color(no_color=bool(getattr(args, "no_color", False)))
            print(format_cost_table(
                export,
                color=use_color,
                breakdown=bool(args.breakdown),
                order=args.order,
            ))
        else:
            print(_dump_json(export, args.pretty))
        # Non-zero when the scan was degraded or the fatal fallback fired.
        return 3 if (fatal or export.get("degraded")) else 0

    if args.set_refresh_interval is not None:
        return _run_set_refresh_interval(args.set_refresh_interval, pretty=args.pretty)

    if args.watch is not None:
        _load_lazy_symbol("math")
        if not math.isfinite(args.watch) or args.watch < 10.0:
            parser.error("--watch interval must be at least 10 seconds")
        if args.format == "csv":
            print("--format csv is only supported with --cost", file=sys.stderr)
            return 2
        _load_lazy_symbol("signal")
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        return _run_watch(args, float(args.watch))

    if not args.once:
        parser.error("specify --once, --last-snapshot/--cached, --watch, --cost, --blocks, --doctor, or --mcp")

    if args.format == "csv":
        print("--format csv is only supported with --cost", file=sys.stderr)
        return 2

    _load_lazy_symbol("signal")
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    snapshot = _collect_once_snapshot(args)
    print(_render_snapshot(snapshot, args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
