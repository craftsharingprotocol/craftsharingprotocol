#!/bin/bash
# Install the CLI paired with this plugin: release tag, canary commit, or
# editable local checkout. Remote installs use this plugin's repository and
# the host-specific protocol selected by gh auth login.
#
# Usage:
#   install_csp_cli.sh           # fresh install
#   install_csp_cli.sh --force   # upgrade an existing install
set -euo pipefail

if ! command -v uv >/dev/null 2>&1; then
    echo "Error: uv not found." >&2
    echo "Install it from https://docs.astral.sh/uv/getting-started/installation/  (or 'brew install uv' on macOS)." >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=cli_source.sh
source "$SCRIPT_DIR/cli_source.sh"
csp_cli_source "$SCRIPT_DIR/.."

# --- Local-checkout (dev/canary) mode ---
if [ -n "$CSP_CLI_SOURCE_PATH" ]; then
    echo "Local CSP checkout detected. Installing csp editable from $CSP_CLI_SOURCE_PATH"
    exec uv tool install "$@" --editable "$CSP_CLI_SOURCE_PATH"
fi

# --- Canonical GitHub install ---

if ! command -v gh >/dev/null 2>&1; then
    echo "Error: gh CLI not found." >&2
    echo "Install it from https://cli.github.com/  (or 'brew install gh' on macOS)." >&2
    exit 1
fi

REPOSITORY=$(jq -er '.repository | strings | select(startswith("https://"))' "$SCRIPT_DIR/../.claude-plugin/plugin.json")
REPOSITORY_PATH="${REPOSITORY#https://}"
REPOSITORY_PATH="${REPOSITORY_PATH%.git}"
HOST="${REPOSITORY_PATH%%/*}"

if ! gh auth status --hostname "$HOST" >/dev/null 2>&1; then
    echo "Error: gh is not authenticated for $HOST. Run: gh auth login --hostname $HOST" >&2
    exit 1
fi

# Check host-specific config first (set by gh auth login), then global default.
# Default to https if neither is set or gh fails.
GIT_PROTOCOL=$(gh config get git_protocol --host "$HOST" 2>/dev/null \
    || gh config get git_protocol 2>/dev/null \
    || true)

if [ "$GIT_PROTOCOL" = "ssh" ]; then
    URL="git+ssh://git@${REPOSITORY_PATH}.git@${CSP_CLI_REVISION}#subdirectory=implementations/clients/cli"
else
    URL="git+https://${REPOSITORY_PATH}.git@${CSP_CLI_REVISION}#subdirectory=implementations/clients/cli"
fi

exec uv tool install "$@" "csp @ $URL"
