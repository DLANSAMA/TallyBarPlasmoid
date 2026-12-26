#!/usr/bin/env bash
set -euo pipefail

HEAD_SHA="$(git rev-parse HEAD)"
INST_DIR="$EVAL_SANDBOX_PARENT/mock_xdg/plasma/plasmoids/io.github.dlansama.tallybar"
mkdir -p "$INST_DIR"
cp -R "$EVAL_WORKSPACE/io.github.dlansama.tallybar/." "$INST_DIR/"
mkdir -p "$INST_DIR/contents/code"
printf '{"commit": "%s", "dirty": true}\n' "$HEAD_SHA" > "$INST_DIR/contents/code/build_info.json"

EXT_DIR="$EVAL_SANDBOX_PARENT/mock_external_config"
mkdir -p "$EXT_DIR"
printf '{"model": "Gemini 4 Neon (High)"}\n' > "$EXT_DIR/settings.json"
