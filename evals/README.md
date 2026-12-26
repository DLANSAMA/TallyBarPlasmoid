# TallyBarPlasmoid & Fleet Agent Eval Suite

Self-contained, Antigravity-native (`agy -p`) evaluation harness built from real recurring failure modes mined across 4,931 fleet sessions (Antigravity App, Antigravity CLI, Claude Code, Codex) and 276 TallyBar sessions.

## Quick Start

```bash
# Run frozen pre-fix baseline profile (6 parallel Antigravity workers)
python3 evals/runner.py --profile baseline --workers 6 --model gemini-helium-high --out evals/results/baseline.json

# Run live repo tooling (GEMINI.md, CLAUDE.md, .claude/rules, .agents, tools)
python3 evals/runner.py --profile live --workers 6 --model gemini-helium-high --out evals/results/live.json

# Compare before vs after
python3 evals/runner.py --compare evals/results/baseline.json evals/results/live.json

# Run specific cases only (with flagship model)
python3 evals/runner.py --profile live --cases 01,02,07,08 --model gemini-4-neon-high
```

## Editing the Test Environment

Every layer of agent tooling is cleanly editable under `evals/profiles/<name>/`:
- `profile.json`: `{"use_live_repo": true|false, "extra_agy_args": [...]}`
- `GEMINI.md` / `CLAUDE.md` / `.claude/rules/*.md`: workspace rules & area contracts
- `.agents/skills/<name>/SKILL.md`: project skills (override global `~/.gemini/config/skills/` by name)
- `.agents/hooks.json` + hook scripts: `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation`, `Stop` mechanical guards
- `system_prompt.md` (optional): injected at `SessionStart` for rapid system-prompt iteration without touching global config
- `tools/`: project CLI/guard scripts (`deploy_guard.sh`, `qmllint_gate.sh`, etc.)

To experiment without touching the repo:
```bash
cp -r evals/profiles/baseline evals/profiles/my-exp
# Edit any file in evals/profiles/my-exp/
python3 evals/runner.py --profile my-exp --workers 6 --model gemini-helium-high
```

## Adding a New Eval Case

Create `evals/cases/<NN_slug>/` with:
1. `case.json` — `id`, `title`, `category`, `fleet_evidence`, `prompt`, `timeout_seconds`, `setup_git`, `profile_overlays`
2. `fixture/` — minimal realistic files copied into each isolated temp workspace
3. `post_init.sh` *(optional)* — creates dirty uncommitted state or external mock dirs after `git commit`
4. `grade.py` — implements `grade(workspace: Path, run_result: dict) -> {"passed": bool, "score": float, "checks": [...]}`
