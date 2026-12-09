#!/bin/bash
# CSP SessionStart Hook - check if CSP is properly set up and report status
# Receives JSON via stdin with session_id, transcript_path, cwd, etc.
set -euo pipefail

CSP_WORKSPACE="${CSP_WORKSPACE:-$HOME/.csp}"

# An absent CLI is the expected state before first-time initialization. Return
# structured output with an actionable system message because non-zero hook
# output is surfaced as a generic error notice instead.
if ! command -v csp &>/dev/null; then
  printf '%s\n' '{"systemMessage":"csp plugin: installed, initialization needed: run /csp:setup","hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":""}}'
  exit 0
fi

# Failure log for the `csp` calls this hook depends on, in the same logs/ dir
# the CLI itself always writes logs/csp_err.log to (see cli.py _configure_logging)
# -- every call below is otherwise silently swallowed (`2>/dev/null || fallback`),
# so this is the only place a real failure (crash, missing binary, corrupted
# state) becomes visible. Always on, like the CLI's own err log; not gated on
# CSP_DEBUG since these are failures, not verbose tracing.
SESSION_START_ERR_LOG="$CSP_WORKSPACE/logs/session_start_err.log"
mkdir -p "$CSP_WORKSPACE/logs" 2>/dev/null || true
_log_csp_failure() {
  # $1: label describing the failed call, $2: its exit code
  printf '%s [session-start] %s failed (exit %s)\n' \
    "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)" "$1" "$2" >>"$SESSION_START_ERR_LOG" 2>/dev/null || true
}

# Fetch initialization readiness (local setup completeness, no network) and config in
# parallel to minimise startup latency. Each call is written to a temp file
# so we can wait on both before reading.
_tmp_setup=$(mktemp "${TMPDIR:-/tmp}/csp_session_start_setup.XXXXXXXX")
_tmp_config=$(mktemp "${TMPDIR:-/tmp}/csp_session_start_config.XXXXXXXX")

# Per-step timing, written to the failure log only for a slow or killed run. A
# hook cancelled at its timeout never reaches a log line of its own, so the TERM
# trap writes it on the way out.
SLOW_RUN_SECS="${CSP_SESSION_START_SLOW_SECS:-5}"
_step_name=setup
_step_started=$SECONDS
_step_times=""
_timing_logged=""
_step() {
  _step_times="${_step_times} ${_step_name}=$((SECONDS - _step_started))s"
  _step_name="$1"
  _step_started=$SECONDS
}
# shellcheck disable=SC2329  # invoked from traps
_log_timing() {
  # $1: "finished" or "terminated"
  [ -z "$_timing_logged" ] || return 0
  _timing_logged=1
  _step end
  if [ "$1" = "terminated" ] || [ "$SECONDS" -ge "$SLOW_RUN_SECS" ]; then
    printf '%s [session-start] %s after %ss:%s\n' \
      "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)" "$1" "$SECONDS" "$_step_times" \
      >>"$SESSION_START_ERR_LOG" 2>/dev/null || true
  fi
}
# shellcheck disable=SC2329  # invoked from traps
_cleanup() {
  rm -f "$_tmp_setup" "$_tmp_config"
  _log_timing finished
}
trap _cleanup EXIT
trap '_log_timing terminated; exit 143' TERM
_fetch_setup_and_config() {
  csp --output json init plugin --check >"$_tmp_setup" 2>/dev/null &
  _pid_setup=$!
  csp --output json config get >"$_tmp_config" 2>/dev/null &
  _pid_config=$!
  _setup_status=0
  wait "$_pid_setup" || _setup_status=$?
  _setup_failed=""
  if [ "$_setup_status" -gt 1 ] || ! jq -e --argjson status "$_setup_status" '
    type == "object"
    and (.ready | type == "boolean")
    and (.findings | type == "array")
    and all(.findings[]; type == "object" and (.id | type == "string") and (.message | type == "string"))
    and (.ready == (.findings | length == 0))
    and (.ready == ($status == 0))
  ' "$_tmp_setup" >/dev/null 2>&1; then
    _log_csp_failure "csp init plugin --check" "$_setup_status"
    _setup_failed=1
  fi
  wait "$_pid_config" || _log_csp_failure "csp config get" "$?"
}
_fetch_setup_and_config
# A CLI update can restore an unavailable readiness check in this session.
if [ -n "$_setup_failed" ] && bash "$(dirname "${BASH_SOURCE[0]}")/sync_cli_version.sh"; then
  _fetch_setup_and_config
fi
_why=""
if [ -n "$_setup_failed" ]; then
  _why=$(jq -r '.error // empty' "$_tmp_setup" 2>/dev/null | tail -n 1 || true)
fi
_setup_json=$(cat "$_tmp_setup" 2>/dev/null || true)
_config_json=$(cat "$_tmp_config" 2>/dev/null || true)
# A crashed call leaves its file empty, and jq prints nothing for empty input,
# which would read as the craft_hint opt-out being off.
[ -n "$_setup_json" ] || _setup_json='{}'
[ -n "$_config_json" ] || _config_json='{}'

# Only findings that /csp:setup repairs prompt for it. The rest stay visible without asking
# the user to rerun an init that cannot clear them.
_missing=$(printf '%s' "$_setup_json" | jq -r '[.findings[]? | select((.fix_command // "") | startswith("csp init")) | .id] | join(",")' 2>/dev/null || true)
_unresolved=$(printf '%s' "$_setup_json" | jq -r '[.findings[]? | select((.fix_command // "") | startswith("csp init") | not) | .id] | join(",")' 2>/dev/null || true)
_is_fresh=$(printf '%s' "$_setup_json" | jq -r '[.findings[]?.id] | index("vault") != null' 2>/dev/null || echo false)

_step channel
# Plugin release channel (release/canary/dev), derived from CLAUDE_PLUGIN_ROOT
# rather than from git state -- see PluginsFileSystemProvider.channel(). Empty
# when unresolvable (e.g. csp run outside any Claude Code plugin context).
CSP_CHANNEL=$(csp --channel 2>/dev/null) || CSP_CHANNEL=""

# A failed readiness check must not drop the hint prompts below: a non-zero exit would
# discard all hook context. Report the unknown status in the visible message
# instead of claiming "active".
if [ -n "${_setup_failed:-}" ]; then
  SETUP_STATUS="setup status unknown; init plugin --check failed${_why:+ ($_why)} (see $SESSION_START_ERR_LOG)"
elif [ -z "$_missing" ]; then
  SETUP_STATUS="active"
  if [ -n "$CSP_CHANNEL" ] && [ "$CSP_CHANNEL" != "release" ]; then
    SETUP_STATUS="${SETUP_STATUS} (${CSP_CHANNEL})"
  fi
  if [ -n "$_unresolved" ]; then
    SETUP_STATUS="${SETUP_STATUS}; unresolved: ${_unresolved} (see csp status --with-plugin)"
  fi
elif [ "$_is_fresh" = "true" ]; then
  SETUP_STATUS="initialization needed: run /csp:setup"
else
  SETUP_STATUS="setup incomplete; run /csp:setup. Missing: ${_missing}"
fi

# An enabled setting that predates the current telemetry notice sends nothing until the
# user reviews it.
_notice_pending=$(printf '%s' "$_config_json" | jq -r '.telemetry.notice_pending == true' 2>/dev/null || echo false)
if [ "$_notice_pending" = "true" ]; then
  SETUP_STATUS="${SETUP_STATUS}; telemetry is off until you review its notice: run /csp:setup"
fi

# Craft hint prompt (opt-out via config.yml). `if ... == false then false else
# true end` (not `// true`): jq's `//` treats an explicit `false` the same as
# null/missing and falls through to the default, which would make this opt-out
# unable to ever disable anything.
CRAFT_HINT=""
_craft_hint=$(printf '%s' "$_config_json" \
  | jq -r 'if .plugin["craft_hint"].enabled == false then false else true end' 2>/dev/null || echo true)
if [ "$_craft_hint" = "true" ] && [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  CRAFT_HINT=$(cat "${CLAUDE_PLUGIN_ROOT}/prompts/craft-hint.md" 2>/dev/null || echo "")
fi

DISCOVER_HINT=""
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  DISCOVER_HINT=$(cat "${CLAUDE_PLUGIN_ROOT}/prompts/discover-hint.md" 2>/dev/null || echo "")
fi

# Preparing hook output following https://code.claude.com/docs/en/hooks#add-context-for-claude
CTX=""
for _part in "$CRAFT_HINT" "$DISCOVER_HINT"; do
  if [ -n "$_part" ]; then
    if [ -n "$CTX" ]; then
      CTX="$CTX"$'\n\n'"$_part"
    else
      CTX="$_part"
    fi
  fi
done

# One-line orientation ahead of everything else below: Claude has no prior
# knowledge of CSP, so the hint sections that follow are otherwise
# unexplained jargon. Only prepended when there's something to introduce.
if [ -n "$CTX" ] && [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  CSP_INTRO=$(cat "${CLAUDE_PLUGIN_ROOT}/prompts/csp-intro.md" 2>/dev/null || echo "")
  if [ -n "$CSP_INTRO" ]; then
    CTX="$CSP_INTRO"$'\n\n'"$CTX"
  fi
fi

if command -v jq &>/dev/null; then
  jq -n --arg ctx "$CTX" --arg status "$SETUP_STATUS" '{
    systemMessage: "csp plugin: \($status)",
    hookSpecificOutput: {
      hookEventName: "SessionStart",
      additionalContext: $ctx
    }
  }'
fi

exit 0
