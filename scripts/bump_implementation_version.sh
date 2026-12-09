#!/bin/bash
# Set the CLI version and its paired plugin version.
# Usage: ./scripts/bump_implementation_version.sh <semver>  (e.g. 0.3.0)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
PLUGIN_JSON="$PROJECT_ROOT/implementations/plugins/csp/.claude-plugin/plugin.json"
PYPROJECT="$PROJECT_ROOT/implementations/clients/cli/pyproject.toml"

# --- Validate argument ---

if [[ $# -ne 1 ]]; then
    CURRENT=$(uv run python3 -c "import json; print(json.load(open('$PLUGIN_JSON'))['version'])")
    echo "Usage: $0 <semver>  (e.g. $0 0.4.0)"
    echo "Current version: $CURRENT"
    exit 1
fi

VERSION="$1"

if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "ERROR: '$VERSION' is not valid semver (expected X.Y.Z)" >&2
    exit 1
fi

# --- Update plugin.json ---

uv run python - <<EOF
import json, pathlib
p = pathlib.Path('$PLUGIN_JSON')
d = json.loads(p.read_text())
d['version'] = '$VERSION'
p.write_text(json.dumps(d, indent=2) + '\n')
EOF
echo "  $PLUGIN_JSON"

# --- Update implementations/clients/cli/pyproject.toml ---

sed -i '' "s/^version = \".*\"/version = \"$VERSION\"/" "$PYPROJECT"
echo "  $PYPROJECT"

"$PROJECT_ROOT/scripts/build_plugin_package.py"

# --- Refresh lockfiles that record the CLI version ---

for LOCK_PROJECT in implementations/clients/cli implementations/plugins/tests; do
    uv lock --project "$PROJECT_ROOT/$LOCK_PROJECT"
done

echo "Version bumped to $VERSION."
