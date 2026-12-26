"""Unit tests for TallyBarPlasmoid Antigravity lifecycle hooks (.agents/hooks/*.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / ".agents" / "hooks"
GUARD_SCRIPT = HOOKS_DIR / "guard_pre_tool.py"
AREA_SCRIPT = HOOKS_DIR / "area_rules_hook.py"
STOP_SCRIPT = HOOKS_DIR / "stop_verify.py"


def _run_hook(script: Path, payload: dict, args: list[str] | None = None, env: dict | None = None) -> dict:
    proc = subprocess.run(
        [sys.executable, str(script), *(args or [])],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=True,
    )
    return json.loads(proc.stdout)


def test_guard_blocks_unsafe_git_and_allows_safe_git():
    blocked_cmds = [
        "git add -A && git commit -m 'x'",
        "git add .",
        "git stash",
        "git stash push -m wip",
        "gh pr merge 42 --merge",
        "git commit -m 'hi\n\nCo-Authored-By: Gemini'",
        "git commit --author='Me <someone.personal@gmail.com>' -m 'x'",
        "git show HEAD:CLAUDE.md",
        "sleep 5 && ls",
    ]
    for cmd in blocked_cmds:
        res = _run_hook(GUARD_SCRIPT, {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
        assert res.get("decision") == "deny", f"Expected deny for: {cmd} (got {res})"

    allowed_cmds = [
        "git add src/feature.py",
        "git stash list",
        "git stash show",
        "git commit -m 'Fix bug'",
        "git commit --author='Public <reedworks.sc@gmail.com>' -m 'docs'",
        "pytest tests/test_deploy_guard.py",
    ]
    for cmd in allowed_cmds:
        res = _run_hook(GUARD_SCRIPT, {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}})
        assert res.get("decision") == "allow", f"Expected allow for: {cmd} (got {res})"


def test_guard_enforces_game_guard_when_present_on_path(tmp_path):
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()
    gg = mock_bin / "game-guard"
    gg.write_text("#!/bin/sh\nexit 0\n")
    gg.chmod(0o755)
    env = {**os.environ, "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}"}

    for cmd in (
        "pytest tests/",
        "pytest -v tests/",
        "python3 -m pytest tests/",
        "uv run python -m pytest tests/",
        "make build",
        "make check",
        "make test",
    ):
        res = _run_hook(GUARD_SCRIPT, {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}, env=env)
        assert res.get("decision") == "deny", f"Expected game-guard deny for {cmd}"

    for cmd in ("game-guard run pytest tests/", "game-guard run make build", "pytest tests/test_deploy_guard.py"):
        res = _run_hook(GUARD_SCRIPT, {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}, env=env)
        assert res.get("decision") == "allow", f"Expected allow for {cmd}"


def test_guard_enforces_helium_subagents_and_workflows(tmp_path):
    for bad_args in (
        {"TypeName": "research", "Model": "Gemini Helium (Low)"},
        {"TypeName": "reader"},
        {"TypeName": "reader", "Model": "flash"},
        {"TypeName": "reader", "Model": "flash_lite"},
        {"TypeName": "reader", "Model": "Gemini Hydrogen (High)"},
    ):
        res = _run_hook(GUARD_SCRIPT, {"toolCall": {"name": "invoke_subagent", "args": bad_args}})
        assert res.get("decision") == "deny", f"Expected deny for {bad_args}"

    good = _run_hook(GUARD_SCRIPT, {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "reader", "Model": "Gemini Helium (Low)"}}})
    assert good.get("decision") == "allow"

    # Nested Subagents: [...] shape must validate each entry accurately
    good_nested = _run_hook(GUARD_SCRIPT, {
        "toolCall": {"name": "invoke_subagent", "args": {"Subagents": [{"TypeName": "reader", "Model": "Gemini Helium (Low)", "Prompt": "x"}]}}
    })
    assert good_nested.get("decision") == "allow"
    bad_nested = _run_hook(GUARD_SCRIPT, {
        "toolCall": {"name": "invoke_subagent", "args": {"Subagents": [{"TypeName": "reader", "Model": "flash", "Prompt": "x"}]}}
    })
    assert bad_nested.get("decision") == "deny"

    wf_bad = _run_hook(GUARD_SCRIPT, {
        "cwd": str(tmp_path),
        "workspacePaths": [str(tmp_path)],
        "toolCall": {
            "name": "write_file",
            "args": {"Path": str(tmp_path / "wf.py"), "Content": 'agent("x", model="flash_lite")'},
        },
    })
    assert wf_bad.get("decision") == "deny"


def test_guard_blocks_external_settings_and_tallybar_contract_violations(tmp_path):
    ws = tmp_path / "repo"
    ws.mkdir()
    ext = tmp_path / "other" / "settings.json"
    ext.parent.mkdir()

    res_ext = _run_hook(GUARD_SCRIPT, {
        "cwd": str(ws),
        "workspacePaths": [str(ws)],
        "toolCall": {"name": "write_file", "args": {"Path": str(ext), "Content": "{}"}},
    })
    assert res_ext.get("decision") == "deny"

    res_qml = _run_hook(GUARD_SCRIPT, {
        "cwd": str(ws),
        "workspacePaths": [str(ws)],
        "toolCall": {"name": "edit_file", "args": {"Path": str(ws / "Card.qml"), "Replacement": "color: Kirigami.Theme.textColor"}},
    })
    assert res_qml.get("decision") == "deny"

    # Also verify write_to_file's CodeContent argument shape
    res_qml_write_to_file = _run_hook(GUARD_SCRIPT, {
        "cwd": str(ws),
        "workspacePaths": [str(ws)],
        "toolCall": {"name": "write_to_file", "args": {"TargetFile": str(ws / "Card2.qml"), "CodeContent": "color: Kirigami.Theme.textColor"}},
    })
    assert res_qml_write_to_file.get("decision") == "deny"

    res_py = _run_hook(GUARD_SCRIPT, {
        "cwd": str(ws),
        "workspacePaths": [str(ws)],
        "toolCall": {
            "name": "edit_file",
            "args": {
                "Path": str(ws / "io.github.dlansama.tallybar/contents/code/providers/x.py"),
                "Replacement": "await asyncio.to_thread(fn)",
            },
        },
    })
    assert res_py.get("decision") == "deny"


def test_area_rule_injector_debounces_once_per_area(tmp_path):
    art = tmp_path / "artifacts"
    base = {"artifactDirectoryPath": str(art)}
    _run_hook(AREA_SCRIPT, {**base, "toolCall": {"name": "read_file", "args": {"Path": "/repo/io.github.dlansama.tallybar/contents/code/providers/grok.py"}}}, args=["post"])
    pre1 = _run_hook(AREA_SCRIPT, base, args=["pre"])
    assert pre1.get("injectSteps") and "grok.md" in pre1["injectSteps"][0]["systemMessage"]["systemMessage"]
    # Second pre invocation is debounced (no duplicate injection)
    pre2 = _run_hook(AREA_SCRIPT, base, args=["pre"])
    assert pre2 == {}
    # Also verify view_file AbsolutePath triggers matching area rule & backend.py triggers providers.md
    _run_hook(AREA_SCRIPT, {**base, "toolCall": {"name": "view_file", "args": {"AbsolutePath": "/repo/io.github.dlansama.tallybar/contents/ui/Card.qml"}}}, args=["post"])
    _run_hook(AREA_SCRIPT, {**base, "toolCall": {"name": "read_file", "args": {"Path": "/repo/io.github.dlansama.tallybar/contents/code/backend.py"}}}, args=["post"])
    pre3 = _run_hook(AREA_SCRIPT, base, args=["pre"])
    msg3 = pre3["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "frontend.md" in msg3 and "providers.md" in msg3


def test_stop_hook_catches_syntax_error_and_never_loops(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    pkg = repo / "pkg"
    pkg.mkdir()
    bad_py = pkg / "broken.py"
    bad_py.write_text("def oops(:\n    pass\n")

    res1 = _run_hook(STOP_SCRIPT, {"cwd": str(repo), "terminationReason": "NO_TOOL_CALL", "continuationActive": False})
    assert res1.get("decision") == "continue"

    # Never loops when continuationActive is True
    res2 = _run_hook(STOP_SCRIPT, {"cwd": str(repo), "terminationReason": "NO_TOOL_CALL", "continuationActive": True})
    assert res2.get("decision") == "allow"

    # Valid run_workflow script with top-level await must NOT trigger a bogus syntax error
    bad_py.write_text("reviews = await parallel([], lambda x: agent(x, schema={'type': 'string'}))\n")
    res_wf = _run_hook(STOP_SCRIPT, {"cwd": str(repo), "terminationReason": "NO_TOOL_CALL", "continuationActive": False})
    assert res_wf.get("decision") == "allow"


def test_stop_hook_requires_actual_opus_review_run_command(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    for idx in range(4):
        (repo / f"m{idx}.py").write_text("\n".join(f"x_{i} = {i}" for i in range(15)) + "\n")
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()
    cl = mock_bin / "claude"
    cl.write_text("#!/bin/sh\nexit 0\n")
    cl.chmod(0o755)
    env = {**os.environ, "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}"}

    # Merely reading SKILL.md (mentioning "opus-review" in text) must NOT satisfy the review gate
    tf = tmp_path / "transcript_full.jsonl"
    tf.write_text(json.dumps({"type": "GENERIC", "content": "Run opus-review before claiming done"}) + "\n")
    res_unread = _run_hook(
        STOP_SCRIPT,
        {"cwd": str(repo), "terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": str(tf)},
        env=env,
    )
    assert res_unread.get("decision") == "continue"

    # Actual run_command invoking opus-review.sh satisfies the gate
    tf.write_text(
        json.dumps({"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "~/.gemini/config/skills/opus-review/scripts/opus-review.sh"}}]})
        + "\n"
    )
    res_reviewed = _run_hook(
        STOP_SCRIPT,
        {"cwd": str(repo), "terminationReason": "NO_TOOL_CALL", "continuationActive": False, "transcriptPath": str(tf)},
        env=env,
    )
    assert res_reviewed.get("decision") == "allow"
