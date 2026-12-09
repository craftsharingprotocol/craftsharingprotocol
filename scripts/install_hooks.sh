#!/bin/bash
# Point git at this checkout's .githooks/. The relative path resolves inside each
# worktree, so every worktree runs the hooks committed on its own branch.
#
# `make install-hooks` (and so every agent SessionStart) runs this whenever the
# effective setting is anything else.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

git -C "$PROJECT_ROOT" config --local core.hooksPath .githooks

# A worktree-scoped value overrides the repository one. An absolute path there,
# such as the main checkout's .githooks/, runs another branch's hooks.
scope=$(git -C "$PROJECT_ROOT" config --show-scope --get core.hooksPath | cut -f1)
if [ "$scope" = worktree ]; then
    git -C "$PROJECT_ROOT" config --worktree core.hooksPath .githooks
fi

chmod +x "$PROJECT_ROOT"/.githooks/*

effective=$(git -C "$PROJECT_ROOT" config --get core.hooksPath)
if [ "$effective" != .githooks ]; then
    origin=$(git -C "$PROJECT_ROOT" config --show-origin --get core.hooksPath | cut -f1)
    echo "install-hooks: core.hooksPath is still $effective, set in $origin. Remove that setting and rerun." >&2
    exit 1
fi

echo "✅ Hooks installed: this worktree's .githooks/ is active (pre-commit, pre-push)"
