#!/bin/bash

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

require_tool() {
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "bootstrap: $1 is required. Install it and rerun make bootstrap." >&2
        exit 1
    fi
}

install_node() {
    if [[ ! -r "$PROJECT_ROOT/.nvmrc" ]]; then
        echo "bootstrap: Cannot read $PROJECT_ROOT/.nvmrc." >&2
        exit 1
    fi
    if ! declare -F nvm >/dev/null; then
        local nvm_dir="$HOME/.nvm"
        if [[ -n "${XDG_CONFIG_HOME:-}" ]]; then
            nvm_dir="$XDG_CONFIG_HOME/nvm"
        fi
        export NVM_DIR="${NVM_DIR:-$nvm_dir}"
        if [[ ! -r "$NVM_DIR/nvm.sh" ]]; then
            echo "bootstrap: Install nvm for automatic setup, or put the Node version from $PROJECT_ROOT/.nvmrc on PATH." >&2
            exit 1
        fi
        # shellcheck source=/dev/null
        source "$NVM_DIR/nvm.sh" --no-use
    fi
    pushd "$PROJECT_ROOT" >/dev/null
    nvm install --skip-default-packages
    popd >/dev/null
}

for tool in uv gitleaks shellcheck jq; do
    require_tool "$tool"
done
if node_error=$("$PROJECT_ROOT/scripts/require_node.sh" "$PROJECT_ROOT" 2>&1); then
    :
else
    node_status=$?
    if [[ "$node_status" != 1 || "${1:-}" != --install-node ]]; then
        printf '%s\n' "$node_error" >&2
        exit "$node_status"
    fi
    install_node
    "$PROJECT_ROOT/scripts/require_node.sh" "$PROJECT_ROOT"
fi
require_tool npm

uv sync --locked --project "$PROJECT_ROOT/implementations/clients/cli" --group dev
uv sync --locked --project "$PROJECT_ROOT/implementations/plugins/tests"
npm_version="$(npm --version)"
for package in specification website; do
    package_dir="$PROJECT_ROOT/$package"
    installed_lock="$package_dir/node_modules/.csp-bootstrap-lock"
    wanted_lock="$(node -e '
const fs = require("node:fs");
const hash = require("node:crypto").createHash("sha256");
for (const path of process.argv.slice(1, 3)) hash.update(fs.readFileSync(path));
hash.update(process.version).update(process.argv[3]);
process.stdout.write(hash.digest("hex"));
' "$package_dir/package.json" "$package_dir/package-lock.json" "$npm_version")"
    if [ ! -f "$installed_lock" ] \
        || [ "$(cat "$installed_lock")" != "$wanted_lock" ] \
        || ! npm ls --prefix "$package_dir" --depth=0 --silent >/dev/null 2>&1; then
        npm ci --no-audit --prefix "$package_dir"
        printf '%s\n' "$wanted_lock" > "$installed_lock"
    fi
done
