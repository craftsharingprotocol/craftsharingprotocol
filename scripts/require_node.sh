#!/bin/bash
# Exit 1 with the fix when node is missing or older than website/package.json's
# engines.node range, so hooks and checks stop before a cryptic crash. Exit 2 when
# the range is a form this script cannot compare, rather than passing unchecked.
# Usage: scripts/require_node.sh [project-root]

set -euo pipefail

PROJECT_ROOT="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
FIX="Run \`nvm install\` in $PROJECT_ROOT (reads .nvmrc), or put a newer node first on PATH."

if ! command -v node >/dev/null 2>&1; then
    echo "Node.js not found. $FIX" >&2
    exit 1
fi

# shellcheck disable=SC2016  # ${...} below are JavaScript template literals
node -e '
const [file, fix] = process.argv.slice(1);
const range = (require(file).engines || {}).node || "";
const match = /^>=(\d+)\.(\d+)\.(\d+)$/.exec(range);
if (!match) {
  console.error(`require-node: cannot compare engines.node ${JSON.stringify(range)} in ${file}; expected >=X.Y.Z`);
  process.exit(2);
}
const want = match.slice(1).map(Number);
const have = process.versions.node.split(".").map(Number);
for (let i = 0; i < 3; i++) {
  if (have[i] > want[i]) process.exit(0);
  if (have[i] < want[i]) {
    console.error(`Node v${process.versions.node} is older than ${range} (website/package.json). ${fix}`);
    process.exit(1);
  }
}
' "$PROJECT_ROOT/website/package.json" "$FIX"
