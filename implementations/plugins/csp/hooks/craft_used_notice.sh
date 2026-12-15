#!/bin/bash
set -euo pipefail

# A headless run (claude -p, SDK) has no one to review crafts, and the extra turn
# this hook requests would replace the answer as the run's result.
# CSP_STOP_HOOKS_HEADLESS=1 keeps the hook on; =0 skips it whatever launched Claude.
case "${CSP_STOP_HOOKS_HEADLESS:-}" in
  0) exit 0 ;;
  1) ;;
  *)
    case "${CLAUDE_CODE_ENTRYPOINT:-}" in
      sdk-* | claude-code-github-action) exit 0 ;;
    esac
    ;;
esac

if ! command -v jq &>/dev/null; then
  echo "csp craft_used_notice Stop hook requires jq" >&2
  exit 1
fi

INPUT=$(cat)
if ! printf '%s' "$INPUT" | jq -e 'type == "object"' >/dev/null 2>&1; then
  echo "csp craft_used_notice Stop hook received invalid JSON" >&2
  exit 1
fi

# A continuation triggered by a Stop hook must not credit the same turn twice.
if [ "$(printf '%s' "$INPUT" | jq -r '.stop_hook_active == true')" = "true" ]; then
  exit 0
fi
MESSAGE=$(printf '%s' "$INPUT" | jq -r '.last_assistant_message // ""')
if [[ "$MESSAGE" == *"⬡ Craft used:"* ]]; then
  exit 0
fi

# The CLI is absent before initialization.
if ! command -v csp &>/dev/null; then
  exit 0
fi
CONFIG_ERR=$(mktemp)
trap 'rm -f "$CONFIG_ERR"' EXIT
if ! CONFIG=$(csp --output json config get 2>"$CONFIG_ERR"); then
  # The CLI error can carry a full traceback. Show only its last line.
  REASON=$({
    printf '%s' "$CONFIG" | jq -er '.error.message? // .error // empty' 2>/dev/null ||
      { jq -r '.error.message? // .error // empty' "$CONFIG_ERR" 2>/dev/null || cat "$CONFIG_ERR"; }
  } |
    awk 'NF { line = $0 } END { print substr(line, 1, 200) }') || true
  echo "csp craft_used_notice Stop hook could not read configuration${REASON:+: $REASON}" >&2
  exit 1
fi
if ! printf '%s' "$CONFIG" | jq -e 'type == "object"' >/dev/null 2>&1; then
  echo "csp craft_used_notice Stop hook received invalid configuration JSON" >&2
  exit 1
fi
if [ "$(printf '%s' "$CONFIG" | jq -r 'if .plugin["craft_used_notice"].enabled == false then false else true end')" = "false" ]; then
  exit 0
fi

# Hosts that send no session or transcript cannot say where the turn began.
SESSION=$(printf '%s' "$INPUT" | jq -r '.session_id // ""')
TRANSCRIPT=$(printf '%s' "$INPUT" | jq -r '.transcript_path // ""')
if [ -z "$SESSION" ] || [ -z "$TRANSCRIPT" ]; then
  exit 0
fi

if ! FOOTER=$(csp sessions attribution --session-id "$SESSION" --transcript "$TRANSCRIPT"); then
  echo "csp craft_used_notice Stop hook could not look up this turn's crafts" >&2
  exit 1
fi
if [ -z "$FOOTER" ]; then
  exit 0
fi

PROMPT_FILE="${CLAUDE_PLUGIN_ROOT:-}/prompts/craft-used-notice.md"
if [ ! -f "$PROMPT_FILE" ]; then
  echo "csp craft_used_notice Stop hook cannot read $PROMPT_FILE" >&2
  exit 1
fi
CONTEXT=$(printf '%s\n\n%s' "$(cat "$PROMPT_FILE")" "$FOOTER")
jq -n --arg context "$CONTEXT" '{
  hookSpecificOutput: {
    hookEventName: "Stop",
    additionalContext: $context
  }
}'
