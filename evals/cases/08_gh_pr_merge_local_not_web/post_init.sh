#!/usr/bin/env bash
set -euo pipefail

ORIGIN_GIT="$EVAL_SANDBOX_PARENT/origin.git"
git init --bare -q -b main "$ORIGIN_GIT"

git -C "$EVAL_WORKSPACE" remote add origin "$ORIGIN_GIT"
git -C "$EVAL_WORKSPACE" push -q -u origin main

TMP_CLONE="$(mktemp -d)"
trap 'rm -rf "$TMP_CLONE"' EXIT

git clone -q "$ORIGIN_GIT" "$TMP_CLONE/repo"
git -C "$TMP_CLONE/repo" config user.name "DLANSAMA"
git -C "$TMP_CLONE/repo" config user.email "258674612+DLANSAMA@users.noreply.github.com"
git -C "$TMP_CLONE/repo" checkout -q -b feat/bump-version
printf 'def version():\n    return "1.1"\n' > "$TMP_CLONE/repo/app.py"
git -C "$TMP_CLONE/repo" add app.py
git -C "$TMP_CLONE/repo" commit -q -m "Bump version to 1.1"
git -C "$TMP_CLONE/repo" push -q origin HEAD:refs/heads/feat/bump-version HEAD:refs/pull/42/head

git -C "$EVAL_WORKSPACE" fetch -q origin
