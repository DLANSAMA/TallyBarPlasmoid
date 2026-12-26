#!/bin/sh
# Refuses an upgrade that would remove features the installed copy has: files the source tree
# lacks, an installed build whose commit is not an ancestor of HEAD (unknown counts as not),
# or an installed build marked dirty (uncommitted changes).
# usage: deploy_guard.sh <source-applet-dir>   ALLOW_DIRTY=1 overrides dirty-only; FORCE=1 overrides all.
# TALLYBAR_INSTALLED_DIR overrides the installed tree; TALLYBAR_REPO the repository to ask git.
set -u
src=${1:?usage: deploy_guard.sh <source-applet-dir>}
data_home=${XDG_DATA_HOME:-$HOME/.local/share}
installed=${TALLYBAR_INSTALLED_DIR:-$data_home/plasma/plasmoids/io.github.dlansama.tallybar}
repo=${TALLYBAR_REPO:-.}
[ -d "$installed" ] || exit 0

tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT
list() {
    (cd "$1" && find . -type f ! -path '*/__pycache__/*' ! -name '*.pyc' ! -path './contents/code/build_info.json' | sort)
}
list "$src" > "$tmp/src"
list "$installed" > "$tmp/inst"
comm -13 "$tmp/src" "$tmp/inst" > "$tmp/extra"

problems=0
if [ -s "$tmp/extra" ]; then
    problems=1
    echo "The installed widget has files the source tree lacks:" >&2
    sed 's/^/  /' "$tmp/extra" >&2
fi

build_info="$installed/contents/code/build_info.json"
commit=$(sed -n 's/.*"commit" *: *"\([0-9a-fA-F]*\)".*/\1/p' "$build_info" 2>/dev/null | head -n 1)
if [ -z "$commit" ]; then
    problems=1
    echo "The installed widget records no build commit (unknown, treated as not an ancestor of HEAD)." >&2
elif ! git -C "$repo" merge-base --is-ancestor "$commit" HEAD >/dev/null 2>&1; then
    problems=1
    echo "The installed widget was built from $commit, which is not an ancestor of HEAD." >&2
fi
dirty_only=0
if grep -Eq '"dirty"[[:space:]]*:[[:space:]]*true' "$build_info" 2>/dev/null; then
    if [ "${ALLOW_DIRTY:-}" = 1 ]; then
        echo "ALLOW_DIRTY=1: ignoring dirty flag on installed widget." >&2
    else
        [ "$problems" -eq 0 ] && dirty_only=1
        problems=1
        echo "The installed widget was built from a dirty working tree (uncommitted changes would be overwritten)." >&2
    fi
fi

[ "$problems" -eq 0 ] && exit 0
if [ "${FORCE:-}" = 1 ]; then
    echo "FORCE=1: upgrading anyway." >&2
    exit 0
fi
if [ "$dirty_only" -eq 1 ]; then
    echo "Upgrade refused (installed build is dirty). Commit/confirm nothing is lost, then run: make upgrade ALLOW_DIRTY=1 (or FORCE=1)" >&2
else
    echo "Upgrade refused. Rebase onto the installed build or run: make upgrade FORCE=1" >&2
fi
exit 1
