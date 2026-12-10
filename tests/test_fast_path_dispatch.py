"""Regression tests for lazy fast-path CLI dispatch and deferred heavy imports."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CODE_DIR = Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"
BACKEND_SCRIPT = CODE_DIR / "backend.py"
sys.path.insert(0, str(CODE_DIR))

import backend  # noqa: E402

HEAVY_MODULES = (
    "asyncio",
    "providers",
    "providers.antigravity",
    "pricing_data",
    "cookies",
    "cost_worker",
    "argparse",
)


def _seed_home(tmp_path: Path) -> Path:
    tb = tmp_path / ".tallybar"
    tb.mkdir(parents=True, exist_ok=True)
    (tb / "config.json").write_text(json.dumps({
        "providers": ["codex", "claude", "gemini", "antigravity", "grok"],
        "providerCatalog": ["codex", "claude", "gemini", "antigravity", "grok"],
        "refreshIntervalMinutes": 5,
        "panelDisplayMode": "percent",
    }), encoding="utf-8")
    (tb / "last_snapshot.json").write_text(json.dumps({
        "ok": True,
        "timestamp": "2026-12-10T18:00:00+00:00",
        "providers": {"codex": {"status": "ok", "limits": []}},
        "diagnostics": {},
    }), encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    "argv",
    [
        ["--version"],
        ["--chart-history"],
        ["--last-snapshot"],
        ["--last-snapshot", "--omit-charts"],
        ["--set-config", '{"panelDisplayMode":"icon"}'],
        ["--set-refresh-interval", "15"],
    ],
)
def test_fast_commands_skip_heavy_imports(tmp_path: Path, argv: list[str]) -> None:
    home = _seed_home(tmp_path)
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(CODE_DIR)!r})\n"
        "import backend\n"
        f"sys.argv = ['backend.py'] + {argv!r}\n"
        "rc = backend.main()\n"
        f"loaded = [m for m in {list(HEAVY_MODULES)!r} if m in sys.modules]\n"
        "print('__PROBE__' + json.dumps({'rc': rc, 'loaded': loaded}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
        check=True,
    )
    probe_line = [ln for ln in proc.stdout.splitlines() if ln.startswith("__PROBE__")][-1]
    result = json.loads(probe_line[len("__PROBE__"):])
    assert result["rc"] == 0
    assert result["loaded"] == [], f"heavy modules imported on {argv}: {result['loaded']}"


@pytest.mark.parametrize(
    "argv",
    [
        ["--once", "--background"],
        ["--once", "--timeout", "12", "--omit-charts", "--background"],
        ["--once", "--timeout", "12", "--background", "--provider", "codex"],
    ],
)
def test_screen_locked_background_skip_avoids_heavy_imports(tmp_path: Path, argv: list[str]) -> None:
    home = _seed_home(tmp_path)
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(CODE_DIR)!r})\n"
        "import backend\n"
        "backend._screen_locked = lambda: True\n"
        f"sys.argv = ['backend.py'] + {argv!r}\n"
        "rc = backend.main()\n"
        f"loaded = [m for m in {list(HEAVY_MODULES)!r} if m in sys.modules]\n"
        "print('__PROBE__' + json.dumps({'rc': rc, 'loaded': loaded}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
        check=True,
    )
    lines = proc.stdout.splitlines()
    payload = json.loads(lines[0])
    assert payload["diagnostics"]["refresh_skipped"] == "screen-locked"
    probe_line = [ln for ln in lines if ln.startswith("__PROBE__")][-1]
    result = json.loads(probe_line[len("__PROBE__"):])
    assert result["rc"] == 0
    assert result["loaded"] == [], f"heavy modules imported on locked {argv}: {result['loaded']}"


@pytest.mark.parametrize(
    "argv",
    [
        ["--version"],
        ["--last-snapshot"],
        ["--set-config", '{"panelDisplayMode":"icon"}'],
    ],
)
def test_importtime_trace_excludes_heavy_modules(tmp_path: Path, argv: list[str]) -> None:
    home = _seed_home(tmp_path)
    proc = subprocess.run(
        [sys.executable, "-X", "importtime", str(BACKEND_SCRIPT), *argv],
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
        check=True,
    )
    imported = {
        line.rsplit("|", 1)[-1].strip()
        for line in proc.stderr.splitlines()
        if line.startswith("import time:")
    }
    forbidden = set(HEAVY_MODULES)
    overlap = sorted(imported & forbidden)
    assert overlap == [], f"forbidden modules in -X importtime for {argv}: {overlap}"


def test_import_io_helpers_does_not_import_asyncio() -> None:
    probe = (
        "import sys\n"
        f"sys.path.insert(0, {str(CODE_DIR)!r})\n"
        "import io_helpers\n"
        "assert 'asyncio' not in sys.modules, 'asyncio imported eagerly by io_helpers'\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True)


def test_import_antigravity_defers_no_redirect_opener() -> None:
    probe = (
        "import sys, urllib.request\n"
        "installed = []\n"
        "real_install = urllib.request.install_opener\n"
        "def spy(opener):\n"
        "    installed.append(opener)\n"
        "    return real_install(opener)\n"
        "urllib.request.install_opener = spy\n"
        f"sys.path.insert(0, {str(CODE_DIR)!r})\n"
        "import providers.antigravity as agmod\n"
        "assert agmod._no_redirect_opener is None\n"
        "assert installed == [], 'opener installed eagerly on import'\n"
        "opener = agmod._NO_REDIRECT_OPENER\n"
        "assert opener is agmod._no_redirect_opener\n"
        "assert len(installed) == 1\n"
        "assert agmod._ensure_no_redirect_opener() is opener\n"
        "assert len(installed) == 1\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True)


def test_set_config_skips_load_snapshot_when_providers_list_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    backend.save_config({
        "providers": ["codex", "claude"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "panelDisplayMode": "percent",
    })

    def _boom() -> dict:
        raise AssertionError("load_snapshot() must not be called when config['providers'] is a list")

    monkeypatch.setattr(backend, "load_snapshot", _boom)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--set-config", '{"notificationsEnabled":false}'])
    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["notificationsEnabled"] is False
    assert out["config"]["providers"] == ["codex", "claude"]


def test_set_refresh_interval_skips_load_snapshot_when_providers_list_present(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    backend.save_config({
        "providers": ["codex", "claude"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
        "refreshIntervalMinutes": 5,
    })

    def _boom() -> dict:
        raise AssertionError("load_snapshot() must not be called when config['providers'] is a list")

    monkeypatch.setattr(backend, "load_snapshot", _boom)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--set-refresh-interval", "15"])
    assert backend.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["config"]["refreshIntervalMinutes"] == 15
    assert out["config"]["providers"] == ["codex", "claude"]


def test_set_config_reads_load_snapshot_when_providers_not_a_list(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = 0

    def _fake_snapshot() -> dict:
        nonlocal calls
        calls += 1
        return {
            "providers": {
                "codex": {"status": "ok", "limits": [{"percent": 10}]},
                "claude": {"status": "missing-cookies", "limits": []},
            }
        }

    monkeypatch.setattr(backend, "load_snapshot", _fake_snapshot)
    monkeypatch.setattr(sys, "argv", ["backend.py", "--set-config", '{"panelDisplayMode":"icon"}'])
    assert backend.main() == 0
    assert calls == 1
    out = json.loads(capsys.readouterr().out)
    assert out["config"]["providers"] == ["codex"]


def test_all_public_symbols_resolvable_and_in_dir() -> None:
    names = set(dir(backend))
    for sym in backend.__all__:
        assert sym in names, f"{sym} missing from dir(backend)"
        assert getattr(backend, sym) is not None


def test_runtime_loader_preserves_monkeypatched_symbols(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = object()
    monkeypatch.setattr(backend, "run_codex_rpc", sentinel)
    backend._ensure_runtime_imports()
    assert backend.run_codex_rpc is sentinel


def test_pretty_and_help_fall_back_to_argparse(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    backend.save_config({
        "providers": ["codex"],
        "providerCatalog": list(backend.PROVIDER_ORDER),
    })
    monkeypatch.setattr(
        sys, "argv", ["backend.py", "--set-config", '{"panelDisplayMode":"icon"}', "--pretty"]
    )
    assert backend.main() == 0
    raw = capsys.readouterr().out
    assert '\n  "ok": true' in raw

    monkeypatch.setattr(sys, "argv", ["backend.py", "--help"])
    with pytest.raises(SystemExit) as excinfo:
        backend.main()
    assert excinfo.value.code == 0
    assert "usage:" in capsys.readouterr().out.lower()

    monkeypatch.setattr(sys, "argv", ["backend.py", "--set-config", "--help"])
    with pytest.raises(SystemExit) as excinfo:
        backend.main()
    assert excinfo.value.code == 2
    assert "expected one argument" in capsys.readouterr().err.lower()
