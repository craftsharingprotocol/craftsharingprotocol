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

# Validate the hook event before reading fields from it.
if ! command -v jq &>/dev/null; then
  echo "csp craft_hint Stop hook requires jq" >&2
  exit 1
fi

INPUT=$(cat)
if ! printf '%s' "$INPUT" | jq -e 'type == "object"' >/dev/null 2>&1; then
  echo "csp craft_hint Stop hook received invalid JSON" >&2
  exit 1
fi

# A continuation triggered by this hook must not start another review.
if [ "$(printf '%s' "$INPUT" | jq -r '.stop_hook_active == true')" = "true" ]; then
  exit 0
fi

# A response with any craft hint has already had its craft review.
MESSAGE=$(printf '%s' "$INPUT" | jq -r '.last_assistant_message // ""')
if [[ "$MESSAGE" == *"⬣ Craft hint"* ]]; then
  exit 0
fi

# Honor the user's craft hint setting after CSP initialization.
# The CLI is absent before initialization, so SessionStart has not enabled hints.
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
  echo "csp craft_hint Stop hook could not read configuration${REASON:+: $REASON}" >&2
  exit 1
fi
if ! printf '%s' "$CONFIG" | jq -e 'type == "object"' >/dev/null 2>&1; then
  echo "csp craft_hint Stop hook received invalid configuration JSON" >&2
  exit 1
fi
if [ "$(printf '%s' "$CONFIG" | jq -r 'if .plugin["craft_hint"].enabled == false then false else true end')" = "false" ]; then
  exit 0
fi
# The reminder costs an extra model call per turn, so it is opt-in: anything but an explicit true is off.
if [ "$(printf '%s' "$CONFIG" | jq -r 'if .plugin["craft_hint_reminder"].enabled == true then true else false end')" = "false" ]; then
  exit 0
fi

# SessionStart already injected the full criteria and format. Only remind.
PROMPT_FILE="${CLAUDE_PLUGIN_ROOT:-}/prompts/craft-hint-reminder.md"
if [ ! -f "$PROMPT_FILE" ]; then
  echo "csp craft_hint Stop hook cannot read $PROMPT_FILE" >&2
  exit 1
fi
CONTEXT=$(cat "$PROMPT_FILE")
# Stop additionalContext asks Claude for one final pass.
jq -n --arg context "$CONTEXT" '{
  hookSpecificOutput: {
    hookEventName: "Stop",
    additionalContext: $context
  }
}'
