"""Build metadata (diagnostics.build, --version) and the make upgrade guard script."""

import json
import os
import subprocess
import sys
from pathlib import Path

import backend

REPO_ROOT = Path(__file__).parent.parent
APPLET_DIR = REPO_ROOT / "io.github.dlansama.tallybar"
BACKEND_PY = APPLET_DIR / "contents" / "code" / "backend.py"
GUARD = REPO_ROOT / "tools" / "deploy_guard.sh"
BUILD_INFO = REPO_ROOT / "tools" / "build_info.sh"

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=GIT_ENV).stdout.strip()


def test_read_build_info_present_absent_malformed(tmp_path):
    good = tmp_path / "b.json"
    good.write_text(json.dumps({"commit": "abc1234", "dirty": True, "branch": "main", "builtAt": "2026-01-01T00:00:00Z"}))
    assert backend.read_build_info(good) == {"commit": "abc1234", "dirty": True, "branch": "main", "builtAt": "2026-01-01T00:00:00Z"}
    assert backend.read_build_info(tmp_path / "missing.json") is None
    for bad in ("{not json", "[]", '{"commit": 5}'):
        good.write_text(bad)
        assert backend.read_build_info(good) is None


def test_version_line_reports_version_and_commit(tmp_path):
    build = tmp_path / "b.json"
    build.write_text('{"commit":"abc1234","dirty":true}')
    line = backend.version_line(build_path=build)
    assert "abc1234+dirty" in line and line.startswith("TallyBar ")
    assert "build unknown" in backend.version_line(build_path=tmp_path / "none.json")


def test_version_flag_prints_one_line(tmp_path):
    out = subprocess.run([sys.executable, str(BACKEND_PY), "--version"], capture_output=True, text=True,
                         env={**os.environ, "HOME": str(tmp_path)})
    meta = json.loads((APPLET_DIR / "metadata.json").read_text())
    lines = out.stdout.splitlines()
    assert out.returncode == 0 and len(lines) == 1
    assert lines[0].startswith(f"TallyBar {meta['KPlugin']['Version']} (") and lines[0].endswith(")")
    assert "build unknown" in lines[0] or "commit " in lines[0]


def _run_main(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["backend.py", *argv])
    assert backend.main() == 0
    return json.loads(capsys.readouterr().out)


def test_snapshot_diagnostics_build_present_absent_malformed(monkeypatch, capsys, tmp_path):
    info = tmp_path / "build_info.json"
    monkeypatch.setattr(backend, "BUILD_INFO_PATH", info)
    monkeypatch.setattr(backend, "_screen_locked", lambda: False)
    monkeypatch.setattr(backend, "load_snapshot", lambda: None)
    monkeypatch.setattr(backend, "save_snapshot", lambda s: None)

    # The real build_snapshot runs; only the provider layer is stubbed, so no real CLI starts.
    async def provider(func, *a, **k):
        return dict(k.get("fallback", {"label": "x"}), status="ok", limits=[])

    async def absent(*a, **k):
        return {"label": "x", "status": "not-running", "limits": []}

    async def no_cookies(*a, **k):
        return [], {}
    monkeypatch.setattr(backend, "load_config", lambda: {})
    monkeypatch.setattr(backend, "collect_browser_sessions", no_cookies)
    monkeypatch.setattr(backend, "run_threaded_provider", provider)
    monkeypatch.setattr(backend, "run_claude_api", absent)
    monkeypatch.setattr(backend, "run_codex_rpc", absent)
    info.write_text('{"commit":"abc1234","dirty":false,"branch":"main","builtAt":"t"}')
    out = _run_main(monkeypatch, capsys, "--once", "--no-network")
    assert out["diagnostics"]["build"]["commit"] == "abc1234"
    info.write_text("{broken")
    assert "build" not in _run_main(monkeypatch, capsys, "--once", "--no-network")["diagnostics"]
    info.unlink()
    assert "build" not in _run_main(monkeypatch, capsys, "--once", "--no-network")["diagnostics"]


def test_replayed_snapshots_carry_current_build(monkeypatch, capsys, tmp_path):
    info = tmp_path / "build_info.json"
    monkeypatch.setattr(backend, "BUILD_INFO_PATH", info)
    stale = {"ok": True, "providers": {}, "diagnostics": {"build": {"commit": "old0000"}}}
    monkeypatch.setattr(backend, "load_snapshot", lambda: json.loads(json.dumps(stale)))
    monkeypatch.setattr(backend, "save_snapshot", lambda s: None)

    async def _boom(args):
        raise RuntimeError("died")
    monkeypatch.setattr(backend, "build_snapshot", _boom)
    for locked, argv in ((True, ("--once", "--background")), (False, ("--once",))):
        monkeypatch.setattr(backend, "_screen_locked", lambda locked=locked: locked)
        info.write_text('{"commit":"new1111"}')
        assert _run_main(monkeypatch, capsys, *argv)["diagnostics"]["build"]["commit"] == "new1111"
        info.unlink()
        assert "build" not in _run_main(monkeypatch, capsys, *argv)["diagnostics"]


def test_build_info_script_writes_metadata(tmp_path):
    repo = tmp_path / "repo"
    (repo / "app" / "contents" / "code").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "f").write_text("x")
    git(repo, "add", "f")
    git(repo, "commit", "-q", "-m", "c")
    subprocess.run(["sh", str(BUILD_INFO), "app"], cwd=repo, check=True)
    info = json.loads((repo / "app/contents/code/build_info.json").read_text())
    assert info["commit"] == git(repo, "rev-parse", "--short", "HEAD")
    assert info["dirty"] is False and info["branch"] == "main" and info["builtAt"].endswith("Z")


def _tree(root, files, commit=None):
    for rel in files:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    if commit:
        (root / "contents/code").mkdir(parents=True, exist_ok=True)
        (root / "contents/code/build_info.json").write_text(json.dumps({"commit": commit}))
    return root


def _guard(repo, src, installed, force=False):
    env = {**os.environ, "TALLYBAR_INSTALLED_DIR": str(installed), "TALLYBAR_REPO": str(repo)}
    env.pop("FORCE", None)
    if force:
        env["FORCE"] = "1"
    return subprocess.run(["sh", str(GUARD), str(src)], capture_output=True, text=True, env=env)


def test_deploy_guard(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "f").write_text("1")
    git(repo, "add", "f")
    git(repo, "commit", "-q", "-m", "one")
    old = git(repo, "rev-parse", "HEAD")
    (repo / "f").write_text("2")
    git(repo, "commit", "-q", "-am", "two")
    git(repo, "switch", "-q", "-c", "side", old)
    (repo / "g").write_text("3")
    git(repo, "add", "g")
    git(repo, "commit", "-q", "-m", "side")
    side = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")

    src = _tree(tmp_path / "src", ["metadata.json", "contents/code/a.py"])

    # Not installed: nothing to lose.
    assert _guard(repo, src, tmp_path / "absent").returncode == 0

    # Ancestor commit, same files; pycache and build_info are ignored.
    inst = _tree(tmp_path / "i1", ["metadata.json", "contents/code/a.py", "contents/code/__pycache__/a.pyc"], old)
    assert _guard(repo, src, inst).returncode == 0

    # Installed copy has an extra file.
    inst = _tree(tmp_path / "i2", ["metadata.json", "contents/code/a.py", "contents/code/extra.py"], old)
    res = _guard(repo, src, inst)
    assert res.returncode != 0 and "./contents/code/extra.py" in res.stderr
    assert _guard(repo, src, inst, force=True).returncode == 0

    # Commit on another branch: not an ancestor of HEAD.
    inst = _tree(tmp_path / "i3", ["metadata.json", "contents/code/a.py"], side)
    res = _guard(repo, src, inst)
    assert res.returncode != 0 and "not an ancestor" in res.stderr

    # Unknown commit (no build_info) counts as not an ancestor.
    inst = _tree(tmp_path / "i4", ["metadata.json", "contents/code/a.py"])
    res = _guard(repo, src, inst)
    assert res.returncode != 0 and "unknown" in res.stderr
    assert _guard(repo, src, inst, force=True).returncode == 0

    # Dirty installed build from an ancestor commit is refused unless ALLOW_DIRTY=1 or FORCE=1.
    inst_dirty = _tree(tmp_path / "i5", ["metadata.json", "contents/code/a.py"])
    (inst_dirty / "contents/code/build_info.json").write_text(json.dumps({"commit": old, "dirty": True}))
    res = _guard(repo, src, inst_dirty)
    assert res.returncode != 0 and "dirty" in res.stderr and "ALLOW_DIRTY=1" in res.stderr
    allow_dirty_env = {**os.environ, "TALLYBAR_INSTALLED_DIR": str(inst_dirty), "TALLYBAR_REPO": str(repo), "ALLOW_DIRTY": "1"}
    allow_dirty_env.pop("FORCE", None)
    assert subprocess.run(["sh", str(GUARD), str(src)], capture_output=True, text=True, env=allow_dirty_env).returncode == 0
    assert _guard(repo, src, inst_dirty, force=True).returncode == 0

    # Respects XDG_DATA_HOME when TALLYBAR_INSTALLED_DIR is unset.
    xdg_root = tmp_path / "xdg"
    xdg_inst = _tree(xdg_root / "plasma/plasmoids/io.github.dlansama.tallybar", ["metadata.json", "contents/code/a.py"])
    (xdg_inst / "contents/code/build_info.json").write_text(json.dumps({"commit": old, "dirty": True}))
    xdg_env = {**os.environ, "HOME": str(tmp_path / "empty_home"), "XDG_DATA_HOME": str(xdg_root), "TALLYBAR_REPO": str(repo)}
    xdg_env.pop("TALLYBAR_INSTALLED_DIR", None)
    xdg_env.pop("FORCE", None)
    xdg_res = subprocess.run(["sh", str(GUARD), str(src)], capture_output=True, text=True, env=xdg_env)
    assert xdg_res.returncode != 0 and "dirty" in xdg_res.stderr


def test_build_info_script_marks_dirty_tree(tmp_path):
    repo = tmp_path / "repo"
    (repo / "app" / "contents" / "code").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "f").write_text("x")
    git(repo, "add", "f")
    git(repo, "commit", "-q", "-m", "c")
    (repo / "f").write_text("changed")
    subprocess.run(["sh", str(BUILD_INFO), "app"], cwd=repo, check=True)
    assert json.loads((repo / "app/contents/code/build_info.json").read_text())["dirty"] is True


def test_build_info_script_skips_quietly_without_git(tmp_path):
    (tmp_path / "app" / "contents" / "code").mkdir(parents=True)
    empty = tmp_path / "bin"
    empty.mkdir()
    sh = subprocess.run(["sh", "-c", "command -v sh"], capture_output=True, text=True).stdout.strip()
    (empty / "sh").symlink_to(sh)
    res = subprocess.run([str(empty / "sh"), str(BUILD_INFO), "app"], cwd=tmp_path, capture_output=True,
                         text=True, env={"PATH": str(empty)})
    assert res.returncode == 0 and res.stdout == "" and res.stderr == ""
    assert not (tmp_path / "app/contents/code/build_info.json").exists()


def _make_copy(tmp_path):
    import shutil
    proj = tmp_path / "proj"
    proj.mkdir()
    shutil.copytree(APPLET_DIR, proj / APPLET_DIR.name, ignore=shutil.ignore_patterns("__pycache__", "build_info.json"))
    shutil.copytree(REPO_ROOT / "tools", proj / "tools", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO_ROOT / "Makefile", proj / "Makefile")
    git(proj, "init", "-q", "-b", "main")
    git(proj, "add", "-A")
    git(proj, "commit", "-q", "-m", "c")
    return proj


def test_make_build_ships_build_info(tmp_path):
    proj = _make_copy(tmp_path)
    subprocess.run(["make", "build"], cwd=proj, check=True, capture_output=True)
    listing = subprocess.run(["unzip", "-l", str(proj / f"{APPLET_DIR.name}.plasmoid")], capture_output=True,
                             text=True, check=True).stdout
    assert "contents/code/build_info.json" in listing


def test_make_install_already_installed_runs_upgrade(tmp_path):
    proj = _make_copy(tmp_path)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls"
    fake = bindir / "kpackagetool6"
    fake.write_text(f'#!/bin/sh\necho "$@" >> {log}\n[ "$2" = "-i" ] && exit 4\n[ "$3" = "-i" ] && exit 4\nexit 0\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "TALLYBAR_INSTALLED_DIR": str(tmp_path / "none")}
    subprocess.run(["make", "install"], cwd=proj, check=True, capture_output=True, env=env)
    calls = log.read_text().splitlines()
    assert len(calls) == 2 and " -i " in f" {calls[0]} " and " -u " in f" {calls[1]} "
