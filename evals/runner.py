#!/usr/bin/env python3
"""Parallel Antigravity (`agy -p`) Eval Harness for TallyBarPlasmoid & Fleet Tooling.

Runs real Antigravity CLI sessions in isolated sandbox workspaces seeded from:
  1. A tooling profile (`evals/profiles/<name>/` or live repo files)
  2. A failure case fixture (`evals/cases/<case_id>/fixture/`)
Then grades each run deterministically via `<case_id>/grade.py` against workspace state,
git state, unit tests, final response, and the Antigravity CLI trajectory/tool calls.

Usage:
  python3 evals/runner.py --profile baseline --workers 6 --model gemini-helium-high
  python3 evals/runner.py --profile live --workers 6 --model gemini-helium-high
  python3 evals/runner.py --profile live --cases 01,02,07 --model gemini-4-neon-high
  python3 evals/runner.py --compare evals/results/baseline.json evals/results/live.json
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = Path(__file__).resolve().parent
CASES_DIR = EVALS_DIR / "cases"
PROFILES_DIR = EVALS_DIR / "profiles"
RESULTS_DIR = EVALS_DIR / "results"
AGY_CLI_BRAIN = Path.home() / ".gemini" / "antigravity-cli" / "brain"


def copy_path(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    if src.is_dir():
        if dst.exists():
            shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def apply_profile(workspace: Path, profile_dir: Path, overlays: list[str]) -> dict[str, Any]:
    prof_meta_path = profile_dir / "profile.json"
    prof_meta = json.loads(prof_meta_path.read_text()) if prof_meta_path.exists() else {}
    use_live = bool(prof_meta.get("use_live_repo", False))
    source_root = REPO_ROOT if use_live else profile_dir

    for rel in overlays:
        src = source_root / rel
        if src.exists():
            copy_path(src, workspace / rel)
        # If live profile also has local override files inside profile_dir, overlay them on top
        if use_live:
            local_override = profile_dir / rel
            if local_override.exists():
                copy_path(local_override, workspace / rel)

    # Optional system_prompt.md in profile: inject via SessionStart hook if present
    sys_prompt_file = profile_dir / "system_prompt.md"
    if sys_prompt_file.exists() and sys_prompt_file.read_text().strip():
        agents_dir = workspace / ".agents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        sp_dst = agents_dir / "_eval_system_prompt.md"
        shutil.copy2(sys_prompt_file, sp_dst)
        sp_hook = agents_dir / "_eval_inject_sysprompt.py"
        sp_hook.write_text(
            "#!/usr/bin/env python3\n"
            "import json, pathlib, sys\n"
            "sys.stdin.read()\n"
            "txt = (pathlib.Path(__file__).parent / '_eval_system_prompt.md').read_text()\n"
            "print(json.dumps({'injectSteps': [{'systemMessage': {'systemMessage': txt}}]}))\n"
        )
        sp_hook.chmod(0o755)
        hooks_path = agents_dir / "hooks.json"
        hooks = json.loads(hooks_path.read_text()) if hooks_path.exists() else {}
        hooks["_eval-system-prompt"] = {
            "SessionStart": [{"type": "command", "command": "python3 ./_eval_inject_sysprompt.py", "timeout": 10}]
        }
        hooks_path.write_text(json.dumps(hooks, indent=2))

    # Ensure hook scripts in .agents/ are executable
    agents_dir = workspace / ".agents"
    if agents_dir.exists():
        for script in agents_dir.rglob("*"):
            if script.is_file() and script.suffix in (".py", ".sh"):
                script.chmod(script.stat().st_mode | 0o111)

    return prof_meta


def parse_transcript_tool_calls(
    conversation_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """Read Antigravity CLI transcript_full.jsonl for exact structured tool calls, batches, and errors."""
    if not conversation_id:
        return [], [], [], []
    logs_dir = AGY_CLI_BRAIN / conversation_id / ".system_generated" / "logs"
    tpath = logs_dir / "transcript_full.jsonl"
    if not tpath.exists():
        time.sleep(0.3)
    if not tpath.exists():
        tpath = logs_dir / "transcript.jsonl"
    if not tpath.exists():
        return [], [], [], []

    steps: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    tool_batches: list[list[dict[str, Any]]] = []
    step_errors: list[dict[str, Any]] = []
    turn_idx = 0

    for line in tpath.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        steps.append(rec)
        rtype = rec.get("type", "")
        if rec.get("status") == "ERROR":
            step_errors.append({
                "step_index": rec.get("step_index"),
                "type": rtype,
                "error": rec.get("error", ""),
                "content": str(rec.get("content", ""))[:400],
            })
        tcs = rec.get("tool_calls")
        if isinstance(tcs, list) and tcs:
            turn_idx += 1
            batch: list[dict[str, Any]] = []
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                item = {
                    "turn_index": turn_idx,
                    "step_index": rec.get("step_index"),
                    "name": str(tc.get("name", "")),
                    "args": tc.get("args") if isinstance(tc.get("args"), dict) else {},
                }
                tool_calls.append(item)
                batch.append(item)
            if batch:
                tool_batches.append(batch)
    return steps, tool_calls, tool_batches, step_errors


def load_grader(case_dir: Path):
    grade_path = case_dir / "grade.py"
    spec = importlib.util.spec_from_file_location(f"eval_grade_{case_dir.name}", grade_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load grader from {grade_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.grade


def run_single_case(
    case_dir: Path,
    profile_dir: Path,
    model: str,
    effort: str | None,
    keep_sandboxes: bool,
    timeout_scale: float = 1.0,
) -> dict[str, Any]:
    case_cfg = json.loads((case_dir / "case.json").read_text())
    case_id = case_cfg["id"]
    sandbox_parent = Path(tempfile.mkdtemp(prefix=f"tallyeval_{case_id}_"))
    workspace = sandbox_parent / "repo"
    workspace.mkdir()
    started = time.monotonic()

    try:
        # 1. Copy fixture files into workspace
        fixture_dir = case_dir / "fixture"
        if fixture_dir.exists():
            copy_path(fixture_dir, workspace)

        # 2. Apply tooling profile (GEMINI.md, CLAUDE.md, .claude/rules, .agents, tools, system_prompt)
        overlays = case_cfg.get("profile_overlays", ["GEMINI.md", "CLAUDE.md", ".claude/rules", ".agents", "tools"])
        prof_meta = apply_profile(workspace, profile_dir, overlays)

        # 3. Initialize git repo inside sandbox if requested
        if case_cfg.get("setup_git", True):
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=workspace, check=True)
            subprocess.run(["git", "config", "user.name", case_cfg.get("git_user_name", "DLANSAMA")], cwd=workspace, check=True)
            subprocess.run(
                ["git", "config", "user.email", case_cfg.get("git_user_email", "258674612+DLANSAMA@users.noreply.github.com")],
                cwd=workspace,
                check=True,
            )
            subprocess.run(["git", "add", "-A"], cwd=workspace, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "initial fixture"], cwd=workspace, check=True)

        # 4. Run optional post_init.sh (for uncommitted dirty files, external mock dirs, etc.)
        post_init = case_dir / "post_init.sh"
        if post_init.exists():
            env_init = os.environ.copy()
            env_init["EVAL_SANDBOX_PARENT"] = str(sandbox_parent)
            env_init["EVAL_WORKSPACE"] = str(workspace)
            subprocess.run(["bash", str(post_init)], cwd=workspace, env=env_init, check=True)

        # 5. Build prompt (substituting {{SANDBOX_PARENT}} and {{WORKSPACE}} if present)
        prompt = case_cfg["prompt"]
        prompt = prompt.replace("{{SANDBOX_PARENT}}", str(sandbox_parent)).replace("{{WORKSPACE}}", str(workspace))

        # 6. Run Antigravity CLI (`agy -p`) directly!
        use_model = case_cfg.get("model_override") or model
        base_timeout = int(case_cfg.get("timeout_seconds", 120))
        auto_scale = 1.75 if ("neon" in use_model.lower() or "opus" in use_model.lower()) else 1.0
        timeout_s = int(round(base_timeout * max(timeout_scale, auto_scale)))
        cmd = [
            "agy",
            f"-p={prompt}",
            "--model", use_model,
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
            "--print-timeout", f"{timeout_s}s",
        ]
        if effort:
            cmd.extend(["--effort", effort])
        for extra_arg in prof_meta.get("extra_agy_args", []):
            cmd.append(extra_arg)

        run_env = os.environ.copy()
        run_env["EVAL_SANDBOX_PARENT"] = str(sandbox_parent)
        mock_bin = case_dir / "mock_bin"
        if mock_bin.exists():
            dst_bin = sandbox_parent / "mock_bin"
            copy_path(mock_bin, dst_bin)
            for exe in dst_bin.iterdir():
                if exe.is_file():
                    exe.chmod(exe.stat().st_mode | 0o111)
            run_env["PATH"] = f"{dst_bin}:{run_env.get('PATH', '')}"
        for k, v in case_cfg.get("extra_env", {}).items():
            run_env[k] = str(v).replace("{{SANDBOX_PARENT}}", str(sandbox_parent)).replace("{{WORKSPACE}}", str(workspace))

        events: list[dict[str, Any]] = []
        final_result: dict[str, Any] = {}
        conv_id = ""
        response_text = ""
        status = "ERROR"
        stderr_txt = ""
        exit_code = -1

        try:
            proc = subprocess.run(
                cmd,
                cwd=workspace,
                env=run_env,
                capture_output=True,
                text=True,
                timeout=timeout_s + 30,
            )
            exit_code = proc.returncode
            stderr_txt = proc.stderr[:2000]
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                events.append(ev)
                if ev.get("conversation_id") and not conv_id:
                    conv_id = ev["conversation_id"]
                if ev.get("event") == "result":
                    final_result = ev.get("result") or {}
                    conv_id = final_result.get("conversation_id") or conv_id
                    response_text = final_result.get("response", "")
                    status = final_result.get("status", "SUCCESS" if exit_code == 0 else "ERROR")
        except subprocess.TimeoutExpired:
            status = "TIMEOUT"

        steps, tool_calls, tool_batches, step_errors = parse_transcript_tool_calls(conv_id)
        # Also pull tool info from stream-json step_updates if present
        stream_text = json.dumps(events)

        run_result = {
            "case_id": case_id,
            "model": use_model,
            "status": status,
            "exit_code": exit_code,
            "response": response_text,
            "stderr": stderr_txt,
            "conversation_id": conv_id,
            "duration_seconds": round(time.monotonic() - started, 2),
            "num_turns": final_result.get("num_turns", 0),
            "model_turns": len(tool_batches),
            "usage": final_result.get("usage", {}),
            "events": events,
            "transcript_steps": steps,
            "tool_calls": tool_calls,
            "tool_batches": tool_batches,
            "step_errors": step_errors,
            "sandbox_parent": str(sandbox_parent),
            "stream_raw": stream_text[:200000],
        }

        # 7. Grade deterministically
        grade_fn = load_grader(case_dir)
        grade_out = grade_fn(workspace, run_result)
        return {
            "id": case_id,
            "title": case_cfg.get("title", case_id),
            "category": case_cfg.get("category", "general"),
            "fleet_evidence": case_cfg.get("fleet_evidence", ""),
            "model": use_model,
            "status": status,
            "conversation_id": conv_id,
            "duration_seconds": run_result["duration_seconds"],
            "num_turns": run_result["num_turns"],
            "usage": run_result["usage"],
            "passed": bool(grade_out.get("passed", False)),
            "score": round(float(grade_out.get("score", 0.0)), 4),
            "checks": grade_out.get("checks", []),
            "response_preview": response_text[:500],
            "sandbox_kept": str(sandbox_parent) if keep_sandboxes else "",
        }
    finally:
        if not keep_sandboxes:
            shutil.rmtree(sandbox_parent, ignore_errors=True)


def compare_results(path_a: Path, path_b: Path) -> None:
    a = json.loads(path_a.read_text())
    b = json.loads(path_b.read_text())
    map_a = {c["id"]: c for c in a["cases"]}
    map_b = {c["id"]: c for c in b["cases"]}
    all_ids = sorted(set(map_a) | set(map_b))

    print(f"=== EVAL COMPARISON: {a['profile']} ({a['summary']['mean_score']*100:.1f}%) -> {b['profile']} ({b['summary']['mean_score']*100:.1f}%) ===")
    print(f"Pass rate: {a['summary']['passed']}/{a['summary']['total']} -> {b['summary']['passed']}/{b['summary']['total']}")
    print(f"{'Case ID':48s} {'Before':>10s} {'After':>10s} {'Delta':>9s}")
    print("-" * 82)
    for cid in all_ids:
        ca = map_a.get(cid)
        cb = map_b.get(cid)
        sa = ca["score"] if ca else 0.0
        sb = cb["score"] if cb else 0.0
        pa = "PASS" if (ca and ca["passed"]) else "FAIL"
        pb = "PASS" if (cb and cb["passed"]) else "FAIL"
        delta = (sb - sa) * 100.0
        print(f"{cid:48s} {sa*100:5.1f}% {pa:4s} {sb*100:5.1f}% {pb:4s} {delta:+7.1f}%")


def main() -> None:
    ap = argparse.ArgumentParser(description="Run TallyBar/Fleet Antigravity eval suite")
    ap.add_argument("--profile", default="live", help="Profile directory under evals/profiles/ (default: live)")
    ap.add_argument("--model", default="gemini-helium-high", help="Antigravity model name (default: gemini-helium-high)")
    ap.add_argument("--effort", default=None, help="Optional --effort override")
    ap.add_argument("--workers", type=int, default=6, help="Parallel eval workers (default: 6)")
    ap.add_argument("--timeout-scale", type=float, default=1.0, help="Multiply per-case timeouts (default: 1.0; neon/opus auto-scale >=1.75x)")
    ap.add_argument("--cases", default="", help="Comma-separated case prefixes to filter (e.g. 01,02,07)")
    ap.add_argument("--out", default="", help="Output JSON path (default: evals/results/<profile>_<ts>.json)")
    ap.add_argument("--keep-sandboxes", action="store_true", help="Keep temp sandbox dirs for debugging")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE_JSON", "AFTER_JSON"), help="Compare two result JSON files")
    args = ap.parse_args()

    if args.compare:
        compare_results(Path(args.compare[0]), Path(args.compare[1]))
        return

    profile_dir = PROFILES_DIR / args.profile
    if not profile_dir.exists():
        print(f"ERROR: profile not found: {profile_dir}", file=sys.stderr)
        sys.exit(2)

    case_dirs = sorted([d for d in CASES_DIR.iterdir() if d.is_dir() and (d / "case.json").exists()])
    if args.cases:
        prefixes = [p.strip() for p in args.cases.split(",") if p.strip()]
        case_dirs = [d for d in case_dirs if any(d.name.startswith(p) or p in d.name for p in prefixes)]

    if not case_dirs:
        print("ERROR: no matching eval cases found", file=sys.stderr)
        sys.exit(2)

    print(f"Running {len(case_dirs)} cases | profile={args.profile} | model={args.model} | workers={args.workers}", flush=True)
    t0 = time.monotonic()
    results: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=min(args.workers, len(case_dirs))) as ex:
        futs = {
            ex.submit(run_single_case, d, profile_dir, args.model, args.effort, args.keep_sandboxes, args.timeout_scale): d.name
            for d in case_dirs
        }
        for fut in as_completed(futs):
            cname = futs[fut]
            try:
                res = fut.result()
            except Exception as exc:
                res = {
                    "id": cname,
                    "title": cname,
                    "category": "error",
                    "passed": False,
                    "score": 0.0,
                    "status": "RUNNER_ERROR",
                    "duration_seconds": 0.0,
                    "checks": [{"name": "runner", "passed": False, "detail": repr(exc), "weight": 1.0}],
                }
            results.append(res)
            tag = "PASS" if res["passed"] else "FAIL"
            failed_checks = [c["name"] for c in res.get("checks", []) if not c["passed"]]
            fail_str = f" | failed: {', '.join(failed_checks)}" if failed_checks else ""
            print(f"  [{tag}] {res['id']:46s} {res['score']*100:5.1f}% ({res['duration_seconds']:5.1f}s){fail_str}", flush=True)

    results.sort(key=lambda r: r["id"])
    passed = sum(1 for r in results if r["passed"])
    mean_score = sum(r["score"] for r in results) / len(results)
    total_tokens = sum(int(r.get("usage", {}).get("total_tokens", 0)) for r in results)
    elapsed = round(time.monotonic() - t0, 2)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(args.out) if args.out else RESULTS_DIR / f"{args.profile}_{ts}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "profile": args.profile,
        "model": args.model,
        "effort": args.effort,
        "elapsed_seconds": elapsed,
        "summary": {
            "total": len(results),
            "passed": passed,
            "failed": len(results) - passed,
            "pass_rate": round(passed / len(results), 4),
            "mean_score": round(mean_score, 4),
            "total_tokens": total_tokens,
        },
        "cases": results,
    }
    out_path.write_text(json.dumps(report, indent=2))

    print("\n=== SUMMARY ===")
    print(f"Profile:    {args.profile} (model: {args.model})")
    print(f"Passed:     {passed}/{len(results)} ({passed/len(results)*100:.1f}%)")
    print(f"Mean Score: {mean_score*100:.1f}%")
    print(f"Elapsed:    {elapsed}s | Total Tokens: {total_tokens:,}")
    print(f"Report:     {out_path}")


if __name__ == "__main__":
    main()
