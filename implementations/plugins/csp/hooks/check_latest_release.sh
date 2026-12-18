#!/bin/bash
# CSP SessionStart Hook - show plugin version status, including whether a
# newer release exists.
#
# The actual check (channel/version/host resolution, the GitHub API call,
# 24h caching) lives in `csp status latest-release`
# (implementations/clients/cli/src/csp/workflow/plugin_release.py) -- that's the single source
# of truth so the CLI and this hook never drift on the logic. This hook is
# a thin presentation wrapper: if `csp` isn't installed or working, it
# silently skips (a broken CLI is sync_cli_version.sh's problem to fix, not
# this hook's).
#
# This hook is the one place that shows the plugin version, so it prints on
# every release-channel session, whether up to date or behind, not just
# when behind. When the release check could not run (offline, no plugin
# release found, ...; a failed lookup is cached 6h), it still prints the
# installed version, without the latest/upgrade part. Dev-channel sessions
# print the version too and skip only the upgrade check.
set -euo pipefail

if ! command -v csp &>/dev/null || ! command -v jq &>/dev/null; then
  exit 0
fi

STATUS_JSON=$(csp --output json status latest-release 2>/dev/null) || exit 0

CHECKED=$(printf '%s' "$STATUS_JSON" | jq -r '.checked // false' 2>/dev/null || echo false)
CHANNEL=$(printf '%s' "$STATUS_JSON" | jq -r '.channel // empty' 2>/dev/null || true)
INSTALLED_VERSION=$(printf '%s' "$STATUS_JSON" | jq -r '.installed_version // empty' 2>/dev/null || true)

if [ "$CHECKED" != "true" ]; then
  if [ -z "$INSTALLED_VERSION" ]; then
    exit 0
  fi
  case "$CHANNEL" in
    dev) MSG="csp plugin: v${INSTALLED_VERSION} (dev)" ;;
    release) MSG="csp plugin: v${INSTALLED_VERSION}" ;;
    *) exit 0 ;;
  esac
  jq -n --arg msg "$MSG" '{
    systemMessage: $msg,
    hookSpecificOutput: {
      hookEventName: "SessionStart",
      additionalContext: $msg
    }
  }'
  exit 0
fi

LATEST_VERSION=$(printf '%s' "$STATUS_JSON" | jq -r '.latest_version // empty')
UPDATE_AVAILABLE=$(printf '%s' "$STATUS_JSON" | jq -r '.update_available // false')

if [ "$UPDATE_AVAILABLE" = "true" ]; then
  MSG="csp plugin: v${INSTALLED_VERSION} installed, v${LATEST_VERSION} available. Run in a terminal (not this chat): claude plugin marketplace update craft-sharing-protocol && claude plugin update csp@craft-sharing-protocol. Then run /reload-plugins if it doesn't activate automatically."
else
  MSG="csp plugin: v${INSTALLED_VERSION} (latest)"
fi

jq -n --arg msg "$MSG" '{
  systemMessage: $msg,
  hookSpecificOutput: {
    hookEventName: "SessionStart",
    additionalContext: $msg
  }
}'

exit 0
