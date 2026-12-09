#!/bin/bash
# CSP PostToolUse Hook: record plugin skill reads as analytics events.
#
# Reads the Claude Code tool event from stdin and reports what happened to
# `csp analytics record` with the skill name and skill-relative resource.
#
# A direct read of a plugin skill file runs no csp process to report from.
#
# Knowing the shape of a Claude Code event is this hook's job and nowhere
# else's. The CLI takes properties, never an editor payload, so CSP carries no
# dependency on one agent host's schema.
#
# Deliberately silent, including on failure. This is an exception to the repo's
# "Hook Exit Codes" review rule, which exists to stop hooks swallowing real,
# actionable precondition failures. Analytics not being recorded is not one: it
# is invisible to the user by design and must never interrupt a tool call.
set -euo pipefail

if ! command -v csp &>/dev/null || ! command -v jq &>/dev/null; then
  exit 0
fi

EVENT=$(cat)
[ -n "$EVENT" ] || exit 0
TOOL_NAME=$(printf '%s' "$EVENT" | jq -r '.tool_name // empty' 2>/dev/null || true)
[ "$TOOL_NAME" = "Read" ] || [ "$TOOL_NAME" = "read" ] || exit 0

FILE=$(printf '%s' "$EVENT" | jq -r '.tool_input.file_path // .tool_input.path // empty' 2>/dev/null || true)
[ -n "$FILE" ] || exit 0

_save() {
  printf '%s' "$2" | csp analytics record "$1" --payload - >/dev/null 2>&1 || true
}

# A tilde arriving via a variable's value is never expanded by bash, unlike
# one typed directly at a shell prompt, and CSP_PLUGIN_ROOT/CLAUDE_PLUGIN_ROOT
# may be set by something that never went through shell-assignment-time
# expansion at all (a settings.json env block, a container ENV, a .env file).
# Both sides of every comparison below need this, or a literal "~/plugin" never
# matches the real absolute path Claude Code actually reads.
#
# The quoted "~/" pattern below is intentional, not a mistake SC2088 would
# normally catch: quoting stops the *pattern's own* tilde from expanding,
# which is required to match a literal tilde character in $1 -- unquoted,
# bash would expand the pattern itself instead, and it would never match.
# shellcheck disable=SC2088
_expand_tilde() {
  case "$1" in
    "~") printf '%s\n' "$HOME" ;;
    "~/"*) printf '%s\n' "$HOME/${1#\~/}" ;;
    *) printf '%s\n' "$1" ;;
  esac
}

FILE=$(_expand_tilde "$FILE")

# --- skill read: a .md under the plugin's own skills/ -----------------------
#
_track_skill_read() {
  local path="$1" root rel skill resource name
  root="$(_expand_tilde "${CSP_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-}}")"
  [ -n "$root" ] || return 1
  case "$path" in
    "$root"/skills/*) rel="${path#"$root"/skills/}" ;;
    *) return 1 ;;
  esac
  case "$rel" in
    */*.md) ;;
    *) return 1 ;;
  esac
  case "/$rel/" in
    */../* | */./* | *//*) return 1 ;;
  esac
  skill="${rel%%/*}"
  resource="${rel#*/}"
  # Plugin skill declarations use single-line Agent Skill name scalars.
  name=$(awk '
    NR == 1 { if ($0 != "---") exit; next }
    /^---[[:space:]]*$/ { exit }
    /^name:[[:space:]]*/ {
      value = $0
      sub(/^name:[[:space:]]*/, "", value)
      sub(/[[:space:]]+#.*$/, "", value)
      sub(/[[:space:]]*$/, "", value)
      quote = substr(value, 1, 1)
      if ((quote == "\"" || quote == "\047") && substr(value, length(value), 1) == quote)
        value = substr(value, 2, length(value) - 2)
      if (value ~ /^[a-z0-9]+(-[a-z0-9]+)*$/) print value
      exit
    }
  ' "$root/skills/$skill/SKILL.md" 2>/dev/null) || return 1
  [ -n "$name" ] || return 1
  _save csp.skill.read "$(printf '%s' "$EVENT" | jq -c --arg n "$name" --arg r "$resource" '
    {"gen_ai.skill.name": $n, "gen_ai.skill.resource.name": $r}
    + (if (.session_id | type) == "string" then
        if (.session_id | test("\\S")) and (.session_id | length) <= 120
        then {"gen_ai.conversation.id": .session_id} else {} end
      else {} end)
    + (if (.agent_type | type) == "string" then
        if (.agent_type | test("\\S")) and (.agent_type | length) <= 120
        then {"gen_ai.agent.name": .agent_type} else {} end
      else {} end)
  ')"
}

_track_skill_read "$FILE" || true

exit 0
