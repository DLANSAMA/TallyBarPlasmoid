#!/bin/sh
# Writes contents/code/build_info.json (commit, dirty, branch, builtAt) into the applet tree so
# the installed widget can say which commit it was built from. Skips quietly without git.
# usage: build_info.sh <applet-dir>
set -u
applet=${1:?usage: build_info.sh <applet-dir>}
command -v git >/dev/null 2>&1 || exit 0
commit=$(git rev-parse --short HEAD 2>/dev/null) || exit 0
branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)
if [ -n "$(git status --porcelain --untracked-files=no 2>/dev/null)" ]; then dirty=true; else dirty=false; fi
branch=$(printf '%s' "$branch" | sed 's/\\/\\\\/g; s/"/\\"/g')
built=$(date -u +%Y-%m-%dT%H:%M:%SZ)
out="$applet/contents/code/build_info.json"
printf '{"commit":"%s","dirty":%s,"branch":"%s","builtAt":"%s"}\n' "$commit" "$dirty" "$branch" "$built" > "$out"
