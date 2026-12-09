#!/bin/bash
# Prepare an exact checkout for push or daily validation.

set -euo pipefail

PROJECT_ROOT="$1"
checked_node="${2:-}"

UV_PYTHON=3.11 "$PROJECT_ROOT/scripts/regenerate_derived_files.sh" "$PROJECT_ROOT" "$checked_node" || exit 1
if [ ! -d "$PROJECT_ROOT/specification/node_modules" ] \
    && ! npm ci --no-audit --prefix "$PROJECT_ROOT/specification"; then
    echo "snapshot: could not install locked specification dependencies" >&2
    exit 1
fi

# SVG export: regenerate and fail if uncommitted changes result
if ! NODE_PATH="$PROJECT_ROOT/website/node_modules" node "$PROJECT_ROOT/website/scripts/export-diagram.mjs" >/dev/null 2>&1; then
  echo "snapshot: SVG export failed. Check website/scripts/export-diagram.mjs" >&2
  exit 1
fi
stale_svgs=$(git -C "$PROJECT_ROOT" diff --name-only -- 'docs/assets/*.svg')
if [ -n "$stale_svgs" ]; then
  echo "snapshot: the SVG export script regenerated these files. Stage and commit them, then push again:" >&2
  printf '%s\n' "$stale_svgs" | sed 's/^/  /' >&2
  echo "" >&2
  echo "  git add docs/assets/ && git commit -m 'chore: regenerate diagram assets'" >&2
  exit 1
fi
