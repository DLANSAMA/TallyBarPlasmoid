"""Suite-wide isolation from the developer's real home directory.

Every test runs against an empty per-test home: ``Path.home()`` is redirected in-process
(unless the test sets ``HOME`` itself),
and every ``Path`` constant a backend or integration module bound under the real home at
import time (``Path.home() / ".tallybar" / …``) is rewritten to the same place under it.
Without this, any test that reached ``compute_local_cost_summaries`` scanned the real
~/.claude, ~/.codex and ~/.gemini logs and wrote the real parse caches, cost archive and
locks, rewriting the live widget's current-month archive with test data. Tests that need a
specific file still patch the path they exercise. Subprocesses keep the real ``HOME`` (the
offscreen render tests rely on the user's fonts), so a test that runs a script against
state must pass its own ``HOME``.

``TALLYBAR_TEST_SHIFT_DAYS=<n>`` runs the whole session ``n`` days in the future (the clock
keeps ticking), so a test that quietly depends on today's date fails now instead of on the
day it expires. Tests the shift cannot reach carry ``@pytest.mark.real_clock``.
→ tests/test_clock_shift.py::test_session_clock_follows_the_shift_setting

Between tests the constants rest on a throwaway session home, never the real one: a worker
thread a test left running (a cost scan cut by its timeout is orphaned by design) outlives
the test's monkeypatch, and whatever it then saves goes wherever the constant points.
→ tests/test_test_isolation.py

The cost scan runs in-process under test (see ``_cost_scan_in_process``), so the many tests
that patch ``backend.compute_local_cost_summaries`` need no worker process.

The Claude Code statusLine capture is read by EVERY build_snapshot call as a fallback, so
an unpatched run would pick up whatever the developer's live hook last wrote — and a test
asserting a failing Claude status would pass or fail depending on whether Claude Code ran
recently on that machine. It keeps its own explicit fixture below.
"""
import atexit
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent
_CODE = _REPO / "io.github.dlansama.tallybar" / "contents" / "code"
_INTEGRATIONS = _REPO / "integrations"
_REAL_HOME = Path.home()
_SESSION_HOME = Path(tempfile.mkdtemp(prefix="tallybar-tests-home-"))
atexit.register(shutil.rmtree, _SESSION_HOME, ignore_errors=True)
# Homes a module constant may point into: the session home it rests on between tests, the
# real one (a constant built from $HOME rather than Path.home()), and the previous test's
# home (a module first imported DURING a test binds its constants under that test's home,
# and each later test moves them on, so nothing ever points further back).
_HOMES = [_SESSION_HOME, _REAL_HOME, _SESSION_HOME]

_TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(_CODE))
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))


def _session_home(cls):
    env = os.environ.get("HOME")
    return Path(env) if env and Path(env) != _REAL_HOME else _SESSION_HOME


# Installed before any backend module is imported, and never undone, so the import-time
# constants bind under the session home and a test's teardown restores them to it.
Path.home = classmethod(_session_home)  # type: ignore[method-assign]


def code_modules():
    """The backend and integration modules loaded so far."""
    roots = (str(_CODE), str(_INTEGRATIONS))
    return [m for m in list(sys.modules.values())
            if str(getattr(m, "__file__", None) or "").startswith(roots)]


def _rest_on_session_home() -> None:
    """Move every module constant still under the real home onto the session home, for good."""
    for module in code_modules():
        for name, value in list(vars(module).items()):
            moved = _rehome(value, _SESSION_HOME, (_REAL_HOME,))
            if moved is not value:
                setattr(module, name, moved)


def _rehome(value, home: Path, homes=None):
    """``value`` moved to ``home`` if it is a Path (or a tuple of Paths) under one of
    ``homes`` (default: every home a constant may point into); the same object otherwise."""
    homes = _HOMES if homes is None else homes
    if isinstance(value, Path):
        if value.is_relative_to(_REPO):  # the checkout may itself live under the home
            return value
        for old in homes:
            if value.is_relative_to(old):
                return home / value.relative_to(old)
        return value
    if isinstance(value, tuple) and value and all(isinstance(v, Path) for v in value):
        moved = tuple(_rehome(v, home, homes) for v in value)
        return moved if moved != value else value
    return value


_SHIFT_DAYS_ENV = "TALLYBAR_TEST_SHIFT_DAYS"
_clock_shift = None


_AUTO_XDIST_LARGE_FILES = frozenset({
    "test_qml_render.py",
    "test_frontend_display_state.py",
    "test_backend.py",
    "test_cost_worker.py",
})


def _should_auto_xdist(config: pytest.Config) -> bool:
    """Engage pytest-xdist automatically for suite/multi-file/large-file runs while
    keeping single-test and single-small-file invocations zero-overhead in-process."""
    if os.environ.get("PYTEST_XDIST_WORKER") or os.environ.get("TALLYBAR_TEST_NO_XDIST"):
        return False
    if not config.pluginmanager.hasplugin("xdist"):
        return False
    if config.getoption("numprocesses", None) is not None or config.getoption("tx", None):
        return False
    if (
        config.getoption("collectonly", False)
        or config.getoption("usepdb", False)
        or config.getoption("capture", None) == "no"
        or config.getoption("keyword", "")
    ):
        return False
    args = [a for a in (config.args or []) if not a.startswith("-")]
    if not args:
        return True
    if any("::" in a for a in args):
        return False
    if len(args) > 1:
        return True
    target = Path(args[0])
    return target.is_dir() or target.name in _AUTO_XDIST_LARGE_FILES


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_clock(reason): needs the real clock (a child process or file mtimes); skipped "
        f"when {_SHIFT_DAYS_ENV} shifts the session clock")
    if _should_auto_xdist(config):
        workers = min(16, max(2, os.cpu_count() or 2))
        config.option.numprocesses = workers
        config.option.dist = "worksteal"
        config.option.tx = ["popen"] * workers
    raw = os.environ.get(_SHIFT_DAYS_ENV, "").strip()
    if raw:
        global _clock_shift
        import time
        import time_machine
        _clock_shift = time_machine.travel(time.time() + float(raw) * 86400, tick=True)
        _clock_shift.start()


def pytest_unconfigure(config):
    if _clock_shift is not None:
        _clock_shift.stop()


def pytest_collection_modifyitems(config, items):
    if _clock_shift is None:
        return
    for item in items:
        marker = item.get_closest_marker("real_clock")
        if marker:
            reason = marker.args[0] if marker.args else "needs the real clock"
            item.add_marker(pytest.mark.skip(reason=f"{_SHIFT_DAYS_ENV} set: {reason}"))


def pytest_collection_finish(session):
    _rest_on_session_home()


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path, monkeypatch):
    home = tmp_path / "_isolated_home"
    home.mkdir()

    def _home(cls):
        # A test that points HOME somewhere itself (to sandbox a script it imports) wins.
        env = os.environ.get("HOME")
        return Path(env) if env and Path(env) != _REAL_HOME else home

    _rest_on_session_home()
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(_home))
    for module in code_modules():
        for name, value in list(vars(module).items()):
            moved = _rehome(value, home)
            if moved is not value:
                monkeypatch.setattr(module, name, moved)
    # The resolved price catalog is a process-wide memo; drop it so no test bills from a
    # catalog another test (or the real pricing cache) bootstrapped.
    import pricing_data
    pricing_data.invalidate_cache()
    _HOMES[2] = home


@pytest.fixture(autouse=True)
def _isolate_copilot_gh(monkeypatch):
    """Prevent unit tests from invoking the developer's live ``gh`` CLI installation."""
    import providers.copilot as copilot_mod
    monkeypatch.setattr(copilot_mod, "GH_CLI_BINARY", None)


@pytest.fixture(autouse=True)
def _isolate_claude_statusline(tmp_path, monkeypatch):
    import providers.claude as claude_mod
    monkeypatch.setattr(claude_mod, "CLAUDE_STATUSLINE_PATH", tmp_path / "claude_statusline.json")


@pytest.fixture(autouse=True)
def _cost_scan_in_process(monkeypatch):
    """Tests that patch ``backend.compute_local_cost_summaries`` need the scan in this
    process; tests/test_cost_worker.py switches the worker back on."""
    import backend
    monkeypatch.setattr(backend, "COST_SCAN_IN_PROCESS", True)


@pytest.fixture(autouse=True)
def _restore_sigpipe():
    """``backend.main()`` sets ``SIGPIPE`` to ``SIG_DFL`` for CLI piping; restore the
    prior handler after each test so in-process ``main()`` tests never poison ``SIGPIPE``
    for later tests (where a daemon thread writing to a closing asyncio event-loop
    self-pipe kills pytest with exit code 141)."""
    if not hasattr(signal, "SIGPIPE"):
        yield
        return
    prev = signal.getsignal(signal.SIGPIPE)
    try:
        yield
    finally:
        signal.signal(signal.SIGPIPE, prev)


@pytest.fixture(autouse=True)
def _isolate_provider_status(monkeypatch):
    """Keep existing build_snapshot tests offline from public status feeds; status-poller
    tests invoke ``provider_status.poll_provider_statuses`` directly or restore it."""
    import backend

    async def _noop_poll(timeout: float = 3.0, *, no_network: bool = False, providers=None):
        return {}, None

    monkeypatch.setattr(backend, "poll_provider_statuses", _noop_poll)
