#!/bin/bash
# open_issue.sh - Submit a pre-written issue to the CSP tracker.
#
# Usage:
#   bash open_issue.sh --label <label> <title> <body>
#   bash open_issue.sh --label <label> --body-file <path|-> <title>
#
# --label: bug | enhancement  (default: bug)
# --body-file: read the body from a file, or from stdin when <path> is `-`.
#   Prefer this with a quoted heredoc (<<'EOF') so the shell never expands
#   backticks, `$` or `<...>` in a Markdown body.
#
# CSP_TRACKER_LABEL_BUG and CSP_TRACKER_LABEL_ENHANCEMENT override the default label text.
#
# Claude provides the title and body (assembled from context).
# This script appends environment diagnostics and handles submission.

set -euo pipefail

LABEL="bug"
BODY_FILE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --label) LABEL="$2"; shift 2 ;;
    --body-file) BODY_FILE="${2:?--body-file requires a path or -}"; shift 2 ;;
    *) break ;;
  esac
done

TITLE="${1:?title required}"
if [ -n "$BODY_FILE" ]; then
  if [ "$BODY_FILE" = "-" ]; then
    USER_BODY=$(cat)
  else
    USER_BODY=$(cat "$BODY_FILE")
  fi
  : "${USER_BODY:?body required}"
else
  USER_BODY="${2:?body required}"
fi

TRACKER_HOST="github.com"
TRACKER_TARGET="$TRACKER_HOST/craftsharingprotocol/craftsharingprotocol"

# --- Resolve label text ---

LABEL_ENV_VAR="CSP_TRACKER_LABEL_$(printf '%s' "$LABEL" | tr '[:lower:]' '[:upper:]')"
TRACKER_LABEL="${!LABEL_ENV_VAR:-$LABEL}"

# --- Collect environment context ---

CSP_VERSION=""
VERSION_FILE="${CSP_WORKSPACE:-$HOME/.csp}/.version"
if [ -f "$VERSION_FILE" ]; then
  CSP_VERSION=$(cat "$VERSION_FILE")
fi
if [ -z "$CSP_VERSION" ] && command -v jq &>/dev/null; then
  PLUGIN_JSON="$(dirname "$0")/../.claude-plugin/plugin.json"
  if [ -f "$PLUGIN_JSON" ]; then
    CSP_VERSION=$(jq -r '.version' "$PLUGIN_JSON" 2>/dev/null || true)
  fi
fi
CSP_VERSION="${CSP_VERSION:-unknown}"

OS_INFO="$(uname -srm 2>/dev/null || echo unknown)"

# The author GitHub records is the account `gh` is logged in as for this host.
GH_USER=$(gh api user --hostname "$TRACKER_HOST" --jq .login 2>/dev/null || true)
GH_USER="${GH_USER:-unknown}"

# --- Build body ---

BODY="$(cat <<EOF
${USER_BODY}

---

## Environment

| Key | Value |
|-----|-------|
| CSP version | \`${CSP_VERSION}\` |
| OS | \`${OS_INFO}\` |
| GitHub user | \`${GH_USER}\` |

*Filed automatically by the CSP plugin.*
EOF
)"

ISSUE_URL=$(gh issue create \
  --repo "$TRACKER_TARGET" \
  --title "$TITLE" \
  --body "$BODY" \
  --label "$TRACKER_LABEL")

echo "$ISSUE_URL"
