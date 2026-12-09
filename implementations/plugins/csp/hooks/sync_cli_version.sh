#!/bin/bash
# CSP SessionStart Hook - keep the installed `csp` CLI in lockstep with the plugin.
#
# `claude plugin update` only refreshes the plugin's markdown/hooks cache; it
# has no idea a separately-installed `csp` binary exists (`uv tool install`,
# installed from the plugin's source revision). The two can silently drift. This
# compares installed provenance with the plugin's source and repairs drift
# through the plugin's canonical installer.
#
# A separate hook entry from session_start.sh (which has its own, unrelated
# jobs) so this stays a single, simple responsibility.
set -euo pipefail

CSP_WORKSPACE="${CSP_WORKSPACE:-$HOME/.csp}"

# Failure log shared with session_start.sh's own -- same logs/ dir the CLI
# itself always writes to, so hook failures stay in one discoverable place.
SESSION_START_ERR_LOG="$CSP_WORKSPACE/logs/session_start_err.log"
mkdir -p "$CSP_WORKSPACE/logs" 2>/dev/null || true
_log_failure() {
  # $1: label describing the failed call, $2: its exit code
  printf '%s [sync-cli-version] %s failed (exit %s)\n' \
    "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)" "$1" "$2" >>"$SESSION_START_ERR_LOG" 2>/dev/null || true
}

# Nothing to compare against if the CLI isn't installed at all -- bootstrapping
# a missing CLI is a different job (see /csp:setup's CLI check), not this
# script's.
if ! command -v csp &>/dev/null; then
  exit 0
fi

if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  exit 0
fi

PLUGIN_JSON="${CLAUDE_PLUGIN_ROOT}/.claude-plugin/plugin.json"
INSTALLER="${CLAUDE_PLUGIN_ROOT}/scripts/install_csp_cli.sh"
if [ ! -f "$PLUGIN_JSON" ] || [ ! -f "$INSTALLER" ]; then
  exit 0
fi

if ! PLUGIN_VERSION=$(jq -er '.version | strings | select(length > 0)' "$PLUGIN_JSON" 2>/dev/null); then
  echo "Cannot read the CSP plugin version. Ensure jq is installed and $PLUGIN_JSON contains a version." >&2
  exit 1
fi

if DETAILS=$(csp --output json --version --verbose 2>/dev/null) && \
    INSTALLED_VERSION=$(printf '%s' "$DETAILS" | jq -er '.version | strings | select(length > 0)' 2>/dev/null); then
  # Editable environments belong to the developer, including dependency refreshes.
  [ -n "$(printf '%s' "$DETAILS" | jq -r '.source_path // empty')" ] && exit 0
else
  echo "CSP CLI installation details are unavailable. Run bash \"$INSTALLER\" --force to select the plugin's CLI." >&2
  exit 1
fi

# shellcheck source-path=SCRIPTDIR source=../scripts/cli_source.sh
source "${CLAUDE_PLUGIN_ROOT}/scripts/cli_source.sh"
if ! csp_cli_source "$CLAUDE_PLUGIN_ROOT"; then
  _log_failure "resolve plugin source" 1
  exit 1
fi
if [ -n "$CSP_CLI_SOURCE_PATH" ]; then
  exit 0
elif [ "$CSP_CLI_CHANNEL" = release ]; then
  [ "$INSTALLED_VERSION" = "$PLUGIN_VERSION" ] && exit 0
else
  [ "$(printf '%s' "$DETAILS" | jq -r '.commit // empty')" = "$CSP_CLI_REVISION" ] && exit 0
fi

# Hooks in one SessionStart group run in parallel, and session_start.sh can
# call this script too, so two updates can overlap.
# mkdir is the atomic test-and-set; a lock older than the installer timeout
# belongs to a killed run.
LOCK_DIR="$CSP_WORKSPACE/.cache/cli-sync.lock"
mkdir -p "$CSP_WORKSPACE/.cache" 2>/dev/null || true
find "$LOCK_DIR" -maxdepth 0 -mmin +1 -exec rmdir {} + 2>/dev/null || true
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  for _ in $(seq 1 25); do
    [ -d "$LOCK_DIR" ] || break
    sleep 1
  done
  exit 0
fi
trap 'rmdir "$LOCK_DIR" 2>/dev/null || true' EXIT

# Bounded by a timeout since this is a real network call (git fetch + build).
# A failed or timed-out install leaves the existing CLI in place and is retried
# next session.
_timeout_bin=$(command -v timeout 2>/dev/null || command -v gtimeout 2>/dev/null || true)
if [ -n "$_timeout_bin" ]; then
  "$_timeout_bin" 20 bash "$INSTALLER" --force >>"$SESSION_START_ERR_LOG" 2>&1 \
    || _log_failure "install_csp_cli.sh --force (${INSTALLED_VERSION} -> ${PLUGIN_VERSION})" "$?"
else
  bash "$INSTALLER" --force >>"$SESSION_START_ERR_LOG" 2>&1 \
    || _log_failure "install_csp_cli.sh --force (${INSTALLED_VERSION} -> ${PLUGIN_VERSION})" "$?"
fi

exit 0
