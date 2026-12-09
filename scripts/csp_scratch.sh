#!/bin/bash
# Run `csp` against an isolated scratch install, so you can test `csp init`
# and friends without touching your real ~/.csp or ~/.claude/settings.json.
# Also builds this checkout's own csp-cli and makes sure it's what actually
# runs, so a stale `uv tool install`ed csp elsewhere can't shadow it.
#
# Usage / demo walkthrough:
#   ./scripts/csp_scratch.sh --help
#     -- show all flags
#   ./scripts/csp_scratch.sh
#     -- drop into a scratch subshell
#   ./scripts/csp_scratch.sh init workspace --check
#     -- run one csp command in the scratch env
#   make scratch ARGS="init workspace --check"
#     -- same, via the Makefile wrapper
#   ./scripts/csp_scratch.sh init workspace --check 2>&1 | grep claude
#     -- see the auth/theme/onboarding carryover banner
#   ./scripts/csp_scratch.sh --plugin=dev
#     -- load the CSP plugin from this checkout, then drop into a shell
#   ./scripts/csp_scratch.sh --plugin=latest
#     -- load the pinned release instead, from craftsharingprotocol/craftsharingprotocol
#   ./scripts/csp_scratch.sh --plugin=canary
#     -- load canary (tracks main HEAD)
#   ./scripts/csp_scratch.sh --plugin=0.12.2
#     -- load a specific released version, e.g. to reproduce a bug report
#        against the exact version a user had installed
#   ./scripts/csp_scratch.sh --plugin=dev --init
#     -- load the plugin AND launch claude straight into /csp:setup
#   ./scripts/csp_scratch.sh --plugin=dev --init="alice csp-store"
#     -- same, pre-filling csp-init's arguments
#   ./scripts/csp_scratch.sh --plugin=dev --init --run="/csp:discover golang generics"
#     -- run /csp:setup, then also feed /csp:discover as a follow-up message
#   ./scripts/csp_scratch.sh --plugin=dev --run="/csp-status"
#     -- skip --init and just launch claude straight into /csp-status
#   CSP_SCRATCH_DIR=/tmp/csp-demo ./scripts/csp_scratch.sh --plugin=dev
#     -- reuse a fixed scratch dir across runs
#
# --plugin=<variant> additionally installs/loads the CSP Claude Code plugin
# into the scratch CLAUDE_CONFIG_DIR before starting the shell, so a
# `claude` running there has it enabled without touching your real ~/.claude:
#   latest  claude plugin install csp          -- pinned release, from craftsharingprotocol/craftsharingprotocol
#   canary  claude plugin install csp-canary   -- tracks craftsharingprotocol/craftsharingprotocol main HEAD
#   X.Y.Z   claude plugin install csp-pin      -- a specific released tag, e.g. 0.12.2
#   dev     claude --plugin-dir <this checkout's implementations/plugins/csp>
#           Same idea as the README's "Local checkout" section, but resolved
#           from this script's own location, so it follows whichever
#           worktree you ran it from instead of a fixed path.
#
# A version pin (--plugin=X.Y.Z) works by synthesizing a throwaway local
# marketplace next to the scratch dir, with one plugin entry whose
# git-subdir ref is the requested tag -- there's no CLI flag to pin a
# ref/version through the real craftsharingprotocol/craftsharingprotocol marketplace. Re-running with a
# different version against the same CSP_SCRATCH_DIR (to test an upgrade
# path) updates that plugin in place rather than needing a fresh scratch dir.
#
# --init and --run both require --plugin. Instead of dropping into a shell,
# they exec `claude` directly with one message queued up per flag, so a
# scripted setup or demo is one command away instead of typed by hand.
# --init=<extra text> appends to /csp:setup's message, e.g.
# --init="alice csp-store" runs `/csp:setup alice csp-store`.
# --run=<command> (repeatable) queues up an additional message, sent after
# --init's (if given) in the order given on the command line, e.g.
# --run="/csp:discover foo" --run="/csp-status". Each becomes its own
# paragraph in the single message claude is launched with -- there's no CLI
# way to feed a running interactive session more than one initial message,
# but Claude reads and acts on a "/<skill-name>" wherever it appears in a
# message, not just at the very start, so multiple queued commands in one
# message run in order within one continuous session. The text of each
# --run value is used verbatim -- nothing is prepended or reworded, so
# phrase each one exactly as you'd type it yourself.
#
# Each invocation gets its own unique scratch dir under $TMPDIR, so multiple
# instances can run concurrently without conflicting. Set CSP_SCRATCH_DIR to
# reuse a fixed location instead. Nothing is deleted automatically -- the
# banner below prints the path so you can inspect or `rm -rf` it when done.
#
# Also carries over this machine's existing Claude Code login, theme choice,
# and onboarding-complete flag (see the "claude auth=", "claude theme=", and
# "claude onboarding=" banner lines), so `claude` in the scratch env doesn't
# need a fresh sign-in or walk through the first-run wizard despite the
# isolated CLAUDE_CONFIG_DIR.
#
# The claude binary's own install is the one thing that is not isolated. It
# keeps its versions under XDG_DATA_HOME and points the real
# ~/.local/bin/claude at them, so every claude run here keeps the real
# XDG_DATA_HOME. Otherwise removing the scratch dir would leave that link
# dangling and `claude` would be missing from every terminal.

set -e

usage() {
    cat <<'USAGE'
Usage:
  ./scripts/csp_scratch.sh                     drop into a scratch subshell
  ./scripts/csp_scratch.sh init workspace --check       run one csp command in the scratch env
  ./scripts/csp_scratch.sh --plugin=dev         also load the CSP plugin, then drop into a shell
  ./scripts/csp_scratch.sh --plugin=dev --init  also launch claude and run /csp:setup

  --plugin=<latest|canary|dev|X.Y.Z>
                                 install/load the CSP Claude Code plugin into
                                 the scratch env before starting the shell:
                                   latest  claude plugin install csp          (craftsharingprotocol/craftsharingprotocol)
                                   canary  claude plugin install csp-canary   (tracks main)
                                   X.Y.Z   claude plugin install csp-pin      (that released tag)
                                   dev     claude --plugin-dir <this checkout's implementations/plugins/csp>
  --init[=<extra text>]         requires --plugin. Skip the shell and exec
                                 claude directly with "/csp:setup" (plus
                                 <extra text> if given) as the first message.
  --run=<command>               requires --plugin. Repeatable. Queues an
                                 additional message, sent after --init's (if
                                 given) in the given order, all in one claude
                                 launch. Used verbatim, nothing is prepended.
  -h, --help                    show this help and exit

Set CSP_SCRATCH_DIR to reuse a fixed scratch dir instead of a fresh one per
invocation. See the comment header in this file for more detail.
USAGE
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
CSP_CLI_DIR="$ROOT/implementations/clients/cli"

PLUGIN_VARIANT=""
RUN_INIT=false
INIT_ARGS=""
RUN_COMMANDS=()
ARGS=()
for arg in "$@"; do
    case "$arg" in
        -h|--help)
            usage
            exit 0
            ;;
        --plugin=*)
            PLUGIN_VARIANT="${arg#--plugin=}"
            ;;
        --init)
            RUN_INIT=true
            ;;
        --init=*)
            RUN_INIT=true
            INIT_ARGS="${arg#--init=}"
            ;;
        --run)
            echo "Error: --run requires a value, e.g. --run='/csp-status'." >&2
            exit 1
            ;;
        --run=*)
            RUN_COMMANDS+=("${arg#--run=}")
            ;;
        *)
            ARGS+=("$arg")
            ;;
    esac
done
set -- "${ARGS[@]}"

case "$PLUGIN_VARIANT" in
    ""|latest|canary|dev) ;;
    *)
        if ! [[ "$PLUGIN_VARIANT" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
            echo "Error: --plugin must be latest, canary, dev, or a released version like 0.12.2 (got '$PLUGIN_VARIANT')." >&2
            exit 1
        fi
        ;;
esac

HAS_QUEUED_MESSAGE=false
if [ "$RUN_INIT" = true ] || [ "${#RUN_COMMANDS[@]}" -gt 0 ]; then
    HAS_QUEUED_MESSAGE=true
fi

if [ "$HAS_QUEUED_MESSAGE" = true ] && [ -z "$PLUGIN_VARIANT" ]; then
    echo "Error: --init/--run require --plugin=<latest|canary|dev>." >&2
    exit 1
fi

if [ "$HAS_QUEUED_MESSAGE" = true ] && [ "$#" -gt 0 ]; then
    echo "Error: --init/--run don't take extra csp command args (got: $*)." >&2
    exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
    echo "Error: uv not found." >&2
    echo "Install it from https://docs.astral.sh/uv/getting-started/installation/  (or 'brew install uv' on macOS)." >&2
    exit 1
fi

if [ -n "$PLUGIN_VARIANT" ] && ! command -v claude >/dev/null 2>&1; then
    echo "Error: --plugin=$PLUGIN_VARIANT requires the 'claude' CLI on PATH." >&2
    exit 1
fi

# Check the pin against this checkout's origin before opening the marketplace.
if [[ "$PLUGIN_VARIANT" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    TIMEOUT_BIN="$(command -v timeout 2>/dev/null || command -v gtimeout 2>/dev/null || true)"
    if [ -n "$TIMEOUT_BIN" ]; then
        TAG_CHECK="$("$TIMEOUT_BIN" 10 git -C "$ROOT" ls-remote --tags origin "refs/tags/v$PLUGIN_VARIANT" 2>/dev/null || true)"
    else
        TAG_CHECK="$(git -C "$ROOT" ls-remote --tags origin "refs/tags/v$PLUGIN_VARIANT" 2>/dev/null || true)"
    fi
    if [ -z "$TAG_CHECK" ]; then
        echo "Error: no tag v$PLUGIN_VARIANT found on origin. Check the repo's releases for available versions." >&2
        exit 1
    fi
    PIN_REVISION="${TAG_CHECK%%$'\t'*}"
    if ! git -C "$ROOT" cat-file -e "$PIN_REVISION^{tree}" 2>/dev/null; then
        git -C "$ROOT" fetch --no-tags --no-write-fetch-head origin "refs/tags/v$PLUGIN_VARIANT"
    fi
    PIN_PLUGIN_PATH=$(git -C "$ROOT" ls-tree --name-only "$PIN_REVISION" -- \
        implementations/plugins/csp csp-plugin/csp claude-plugins/csp)
    if [ -z "$PIN_PLUGIN_PATH" ]; then
        echo "Error: no CSP plugin found in tag v$PLUGIN_VARIANT." >&2
        exit 1
    fi
fi

# Captured before we override CLAUDE_CONFIG_DIR below -- on Linux, this is
# where the caller's real credentials.json (if any) lives. claude's
# top-level state file (.claude.json) is a sibling of ~/.claude by default,
# but nests inside CLAUDE_CONFIG_DIR when that's already set (confirmed by
# inspection: `CLAUDE_CONFIG_DIR=x claude ...` creates x/.claude.json, not a
# sibling of x) -- so its real location depends on whether the caller had
# already overridden CLAUDE_CONFIG_DIR before running this script.
REAL_CLAUDE_CONFIG_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
if [ -n "${CLAUDE_CONFIG_DIR:-}" ]; then
    REAL_CLAUDE_JSON="$REAL_CLAUDE_CONFIG_DIR/.claude.json"
else
    REAL_CLAUDE_JSON="$HOME/.claude.json"
fi

SCRATCH_DIR="${CSP_SCRATCH_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/csp-scratch.XXXXXX")}"
export CSP_WORKSPACE="$SCRATCH_DIR/csp"
export CLAUDE_CONFIG_DIR="$SCRATCH_DIR/claude"
mkdir -p "$CSP_WORKSPACE" "$CLAUDE_CONFIG_DIR"

# Keep the uv package cache and managed Pythons at their real locations, so
# redirecting XDG_CACHE_HOME/XDG_DATA_HOME below doesn't make every fresh
# scratch dir re-download them. Must be resolved before those are overridden.
export UV_CACHE_DIR="${UV_CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/uv}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/uv/python}"

# claude registers its own install under XDG_DATA_HOME and repoints the real
# ~/.local/bin/claude at it. Keep that location real for every claude run.
REAL_XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
run_claude() {
    XDG_DATA_HOME="$REAL_XDG_DATA_HOME" claude "$@"
}

# gh keeps its login in GH_CONFIG_DIR, which is redirected below. Read the
# token first and pass it as an env var, same as the Claude credential
# carryover further down. Never written to disk. Skipped if the caller
# already set one, or if gh is missing or not logged in.
GH_STATUS="already set by caller"
if [ -z "${GH_TOKEN:-}" ] && [ -z "${GITHUB_TOKEN:-}" ]; then
    GH_STATUS="none found"
    if command -v gh >/dev/null 2>&1; then
        gh_token="$(gh auth token 2>/dev/null || true)"
        if [ -n "$gh_token" ]; then
            export GH_TOKEN="$gh_token"
            GH_STATUS="token from gh auth"
        fi
    fi
fi

# Send every other per-user write into the scratch dir: uv tool installs
# (what install_csp_cli.sh writes to), XDG cache/data/config (the GitHub
# backend cache lives under XDG_CACHE_HOME), and gh's config.
export UV_TOOL_DIR="$SCRATCH_DIR/uv/tools"
export UV_TOOL_BIN_DIR="$SCRATCH_DIR/uv/bin"
export XDG_CACHE_HOME="$SCRATCH_DIR/xdg/cache"
export XDG_DATA_HOME="$SCRATCH_DIR/xdg/data"
export XDG_CONFIG_HOME="$SCRATCH_DIR/xdg/config"
export GH_CONFIG_DIR="$SCRATCH_DIR/xdg/config/gh"
export ZDOTDIR="$SCRATCH_DIR/zdotdir"
mkdir -p "$UV_TOOL_DIR" "$UV_TOOL_BIN_DIR" "$XDG_CACHE_HOME" "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" "$GH_CONFIG_DIR" "$ZDOTDIR"

# Carry over the caller's theme choice and onboarding-complete flag, so
# `claude` in the scratch env skips the whole first-run wizard -- theme
# included -- on top of everything else this script already has set up. The
# theme alone isn't enough: the wizard is gated on hasCompletedOnboarding,
# not on whether a theme happens to already be set. Best-effort: skipped if
# jq is missing or a value isn't set on the caller's machine. claude plugin
# marketplace add/install (below) merge into settings.json rather than
# replace it, so seeding it first is safe; claude's own first run of
# .claude.json behaves the same way (that's how the real one persists
# hasCompletedOnboarding across every later launch).
THEME_STATUS="none found"
ONBOARDING_STATUS="not carried over"
if command -v jq >/dev/null 2>&1; then
    theme="$(jq -r '.theme // empty' "$REAL_CLAUDE_CONFIG_DIR/settings.json" 2>/dev/null || true)"
    if [ -n "$theme" ]; then
        jq -n --arg theme "$theme" '{theme: $theme}' > "$CLAUDE_CONFIG_DIR/settings.json"
        THEME_STATUS="$theme"
    fi

    onboarded="$(jq -r '.hasCompletedOnboarding // empty' "$REAL_CLAUDE_JSON" 2>/dev/null || true)"
    if [ "$onboarded" = "true" ]; then
        jq -n '{hasCompletedOnboarding: true}' > "$CLAUDE_CONFIG_DIR/.claude.json"
        ONBOARDING_STATUS="carried over"
    fi
fi

# Rebuild this checkout's own csp-cli (fast no-op if already fresh), then
# symlink just the scripts csp itself launches -- `csp`, and the backend
# executables it starts by name (`servers add` registers them as bare commands) --
# not the whole venv/bin, so csp-cli's dev-only tools (pytest, ruff, ...) don't
# also leak onto PATH.
uv sync --directory "$CSP_CLI_DIR" --quiet
mkdir -p "$SCRATCH_DIR/bin"
for tool in csp csp-backend-file csp-backend-github; do
    if [ -e "$CSP_CLI_DIR/.venv/bin/$tool" ]; then
        ln -sf "$CSP_CLI_DIR/.venv/bin/$tool" "$SCRATCH_DIR/bin/$tool"
    fi
done

# Prepending (not stripping PATH) is enough here: this exported PATH is
# used as-is for the single-command exec path below (no shell re-derives it
# in between), and the interactive-subshell path doesn't rely on PATH order
# at all -- see the shell-function override further down. Stripping the
# uv-tool shim dir outright was tried and reverted: `claude` itself often
# lives in that same directory, so removing it wholesale also hid `claude`.
SCRATCH_PATH_PREFIX="$SCRATCH_DIR/bin:$UV_TOOL_BIN_DIR"
export PATH="$SCRATCH_PATH_PREFIX:$PATH"

SCRATCH_CSP="$SCRATCH_DIR/bin/csp"

# Carry over this machine's existing Claude Code login, so `claude` in the
# scratch env doesn't force a fresh sign-in -- same technique as
# implementations/clients/cli/src/csp/providers/isolated_agent/runner.py's _read_raw_token: read
# the OAuth/API credential from the Keychain (macOS) or credentials.json
# (Linux) and pass it in as an env var. Never written to disk anywhere in
# the scratch dir; skipped if the caller already set one of these two, or if
# no credential can be found.
AUTH_STATUS="already set by caller"
if [ -z "${ANTHROPIC_AUTH_TOKEN:-}" ] && [ -z "${ANTHROPIC_API_KEY:-}" ]; then
    AUTH_STATUS="none found"
    if command -v jq >/dev/null 2>&1; then
        if [ "$(uname -s)" = "Darwin" ]; then
            creds_source="keychain"
            creds_json="$(/usr/bin/security find-generic-password -s "Claude Code-credentials" -w 2>/dev/null || true)"
        else
            creds_source=".credentials.json"
            creds_json="$(cat "$REAL_CLAUDE_CONFIG_DIR/.credentials.json" 2>/dev/null || true)"
        fi
        if [ -n "$creds_json" ]; then
            token="$(printf '%s' "$creds_json" | jq -r \
                'if type == "string" then fromjson else . end | (.claudeAiOauth.accessToken // .claudeAiApiKey.apiKey // empty)' \
                2>/dev/null || true)"
            case "$token" in
                sk-ant-oat*)
                    export ANTHROPIC_AUTH_TOKEN="$token"
                    AUTH_STATUS="oauth token from $creds_source"
                    ;;
                sk-ant-*)
                    export ANTHROPIC_API_KEY="$token"
                    AUTH_STATUS="api key from $creds_source"
                    ;;
            esac
        fi
    fi
fi

# Use the marketplace entry in this checkout when it can be read.
MARKETPLACE_SOURCE="craftsharingprotocol/craftsharingprotocol"
if command -v jq >/dev/null 2>&1; then
    detected_source="$(jq -r '.plugins[] | select(.name == "csp") | .source.url' "$ROOT/.claude-plugin/marketplace.json" 2>/dev/null || true)"
    [ -n "$detected_source" ] && MARKETPLACE_SOURCE="$detected_source"
fi

# Install/select the CSP Claude Code plugin variant, into the isolated
# CLAUDE_CONFIG_DIR set up above -- never touches the real ~/.claude.
CLAUDE_PLUGIN_DIR=""
PLUGIN_STATUS="none (pass --plugin=latest|canary|dev|X.Y.Z to load one)"
# A caller's own plugin dir must not reach the scratch env. `--plugin-dir`
# leaves no enabledPlugins entry for csp's health check to find, so dev
# names its directory here, in the environment claude and its shells inherit.
unset CSP_PLUGIN_DIR
case "$PLUGIN_VARIANT" in
    latest)
        run_claude plugin marketplace add "$MARKETPLACE_SOURCE" --sparse .claude-plugin
        run_claude plugin install csp
        PLUGIN_STATUS="latest (csp@craft-sharing-protocol)"
        ;;
    canary)
        run_claude plugin marketplace add "$MARKETPLACE_SOURCE" --sparse .claude-plugin
        run_claude plugin install csp-canary
        PLUGIN_STATUS="canary (csp-canary@craft-sharing-protocol, tracks main)"
        ;;
    dev)
        CLAUDE_PLUGIN_DIR="$ROOT/implementations/plugins/csp"
        export CSP_PLUGIN_DIR="$CLAUDE_PLUGIN_DIR"
        PLUGIN_STATUS="dev ($CLAUDE_PLUGIN_DIR)"
        ;;
    "") ;;
    *)
        # Already validated as X.Y.Z (and confirmed to exist as a tag)
        # above. There's no CLI flag to pin a ref through the real
        # marketplace, so synthesize a throwaway local one instead. Fixed
        # names (not versioned) so re-running with a different version
        # against a reused CSP_SCRATCH_DIR updates this plugin in place --
        # plain `marketplace add` + `install` are idempotent no-ops on a
        # name/path that's already on disk, so `marketplace update` +
        # `plugin update` are also needed to actually pick up a changed ref.
        # All four are safe to run unconditionally: each exits 0 whether
        # this is the first run or a later one, since `install` running
        # right before `update` rules out `update`'s only failure case
        # (the plugin was never installed).
        PIN_MARKETPLACE_DIR="$SCRATCH_DIR/pin-marketplace"
        mkdir -p "$PIN_MARKETPLACE_DIR/.claude-plugin"
        cat > "$PIN_MARKETPLACE_DIR/.claude-plugin/marketplace.json" <<EOF
{
  "name": "csp-pin",
  "owner": {"name": "csp-scratch"},
  "plugins": [
    {
      "name": "csp-pin",
      "source": {"source": "git-subdir", "url": "$MARKETPLACE_SOURCE", "path": "$PIN_PLUGIN_PATH", "ref": "v$PLUGIN_VARIANT"},
      "description": "CSP pinned to v$PLUGIN_VARIANT for csp_scratch.sh testing"
    }
  ]
}
EOF
        run_claude plugin marketplace add "$PIN_MARKETPLACE_DIR"
        run_claude plugin marketplace update csp-pin
        run_claude plugin install csp-pin@csp-pin
        run_claude plugin update csp-pin@csp-pin
        PLUGIN_STATUS="v$PLUGIN_VARIANT (csp-pin@csp-pin)"
        ;;
esac

# Compare the CLI and plugin versions, so an older plugin driving a newer CLI
# (or the reverse) is visible instead of surfacing as odd agent or ranker
# behavior. Best-effort: needs jq, and skipped when no plugin is loaded.
# Dev reads this checkout's plugin.json. Other variants read what claude
# actually installed into the scratch CLAUDE_CONFIG_DIR.
CLI_VERSION="$(csp --output plain --version 2>/dev/null)"
PLUGIN_VERSION=""
if command -v jq >/dev/null 2>&1; then
    if [ -n "$CLAUDE_PLUGIN_DIR" ]; then
        PLUGIN_VERSION="$(jq -r '.version // empty' "$CLAUDE_PLUGIN_DIR/.claude-plugin/plugin.json" 2>/dev/null || true)"
    elif [ -n "$PLUGIN_VARIANT" ]; then
        PLUGIN_VERSION="$(run_claude plugin list --json 2>/dev/null | jq -r '[.[] | select(.id | startswith("csp"))][0].version // empty' 2>/dev/null || true)"
    fi
fi
VERSION_WARNING=""
if [ -n "$CLI_VERSION" ] && [ -n "$PLUGIN_VERSION" ] && [ "$CLI_VERSION" != "$PLUGIN_VERSION" ]; then
    VERSION_WARNING="plugin $PLUGIN_VERSION does not match csp-cli $CLI_VERSION (expected if you pinned a version on purpose)"
fi

echo "csp scratch: $SCRATCH_DIR" >&2
echo "  CSP_WORKSPACE=$CSP_WORKSPACE" >&2
echo "  CLAUDE_CONFIG_DIR=$CLAUDE_CONFIG_DIR" >&2
echo "  csp=$(command -v csp)" >&2
echo "  UV_TOOL_DIR=$UV_TOOL_DIR" >&2
echo "  XDG_CACHE_HOME=$XDG_CACHE_HOME" >&2
echo "  GH_CONFIG_DIR=$GH_CONFIG_DIR" >&2
echo "  gh auth=$GH_STATUS" >&2
echo "  claude data=$REAL_XDG_DATA_HOME (its own install is not isolated)" >&2
echo "  claude auth=$AUTH_STATUS" >&2
echo "  claude theme=$THEME_STATUS" >&2
echo "  claude onboarding=$ONBOARDING_STATUS" >&2
echo "  claude plugin=$PLUGIN_STATUS" >&2
echo "  versions: csp-cli=${CLI_VERSION:-unknown} plugin=${PLUGIN_VERSION:-none}" >&2
[ -n "$VERSION_WARNING" ] && echo "  WARNING: $VERSION_WARNING" >&2

# ZDOTDIR is exported for every path, so a zsh started by anything below
# (including claude's own shells) reads this rc, not a missing one. The home
# rc usually puts ~/.local/bin back in front of PATH, so the last line puts
# the scratch dirs first again.
{
    [ -f "$HOME/.zshrc" ] && printf 'source "%s"\n' "$HOME/.zshrc"
    # shellcheck disable=SC2016
    printf 'export PATH="%s:$PATH"\n' "$SCRATCH_PATH_PREFIX"
} > "$ZDOTDIR/.zshrc"

if [ "$HAS_QUEUED_MESSAGE" = true ]; then
    FULL_MESSAGE=""
    if [ "$RUN_INIT" = true ]; then
        FULL_MESSAGE="/csp:setup"
        [ -n "$INIT_ARGS" ] && FULL_MESSAGE="/csp:setup $INIT_ARGS"
    fi
    for run_command in "${RUN_COMMANDS[@]}"; do
        if [ -z "$FULL_MESSAGE" ]; then
            FULL_MESSAGE="$run_command"
        else
            FULL_MESSAGE="$FULL_MESSAGE

$run_command"
        fi
    done

    QUEUED_COUNT=${#RUN_COMMANDS[@]}
    [ "$RUN_INIT" = true ] && QUEUED_COUNT=$((QUEUED_COUNT + 1))
    echo "Launching claude with $QUEUED_COUNT queued message(s):" >&2
    printf '  %s\n' "${FULL_MESSAGE//$'\n'/$'\n  '}" >&2

    if [ -n "$CLAUDE_PLUGIN_DIR" ]; then
        exec env XDG_DATA_HOME="$REAL_XDG_DATA_HOME" claude --plugin-dir "$CLAUDE_PLUGIN_DIR" "$FULL_MESSAGE"
    else
        exec env XDG_DATA_HOME="$REAL_XDG_DATA_HOME" claude "$FULL_MESSAGE"
    fi
fi

if [ "$#" -eq 0 ]; then
    echo "Dropping into a scratch shell (exit to leave)." >&2
    # A PATH edit alone isn't enough here: fish (and some zsh setups, e.g. via
    # uv's own shell integration) re-derive PATH from their own persistent
    # config on every start, which can silently re-add the uv-tool shim dir
    # ahead of anything we exported. A shell function named `csp` always wins
    # over PATH-based lookup, so define one in whichever shell we're about to
    # start, on top of the user's own rc file.
    # Every `claude` launch in the scratch shell keeps the real XDG_DATA_HOME,
    # so override it the same way `csp` is overridden below. dev mode has no
    # marketplace entry, so that override also adds --plugin-dir. latest and
    # canary need no --plugin-dir: the plugin is really installed into the
    # scratch CLAUDE_CONFIG_DIR.
    REAL_CLAUDE="$(command -v claude || true)"
    POSIX_CLAUDE_FUNC=""
    POSIX_PLUGIN_ARGS=""
    FISH_PLUGIN_ARGS=""
    if [ -n "$CLAUDE_PLUGIN_DIR" ]; then
        POSIX_PLUGIN_ARGS="--plugin-dir \"$CLAUDE_PLUGIN_DIR\" "
        FISH_PLUGIN_ARGS="--plugin-dir '$CLAUDE_PLUGIN_DIR' "
    fi
    if [ -n "$REAL_CLAUDE" ]; then
        POSIX_CLAUDE_FUNC=$(printf 'claude() { XDG_DATA_HOME="%s" "%s" %s"$@"; }\n' "$REAL_XDG_DATA_HOME" "$REAL_CLAUDE" "$POSIX_PLUGIN_ARGS")
    fi

    case "$(basename "${SHELL:-bash}")" in
        fish)
            fish_args=(--init-command "function csp; '$SCRATCH_CSP' \$argv; end")
            if [ -n "$REAL_CLAUDE" ]; then
                fish_args+=(--init-command "function claude; env XDG_DATA_HOME='$REAL_XDG_DATA_HOME' '$REAL_CLAUDE' ${FISH_PLUGIN_ARGS}\$argv; end")
            fi
            exec fish "${fish_args[@]}"
            ;;
        zsh)
            {
                printf 'csp() { "%s" "$@"; }\n' "$SCRATCH_CSP"
                [ -n "$POSIX_CLAUDE_FUNC" ] && printf '%s' "$POSIX_CLAUDE_FUNC"
            } >> "$ZDOTDIR/.zshrc"
            exec zsh -i
            ;;
        *)
            # Also the fallback for any shell we don't special-case above.
            {
                [ -f "$HOME/.bashrc" ] && printf 'source "%s"\n' "$HOME/.bashrc"
                # shellcheck disable=SC2016
                printf 'export PATH="%s:$PATH"\n' "$SCRATCH_PATH_PREFIX"
                printf 'csp() { "%s" "$@"; }\n' "$SCRATCH_CSP"
                [ -n "$POSIX_CLAUDE_FUNC" ] && printf '%s' "$POSIX_CLAUDE_FUNC"
            } > "$SCRATCH_DIR/bashrc"
            exec bash --rcfile "$SCRATCH_DIR/bashrc" -i
            ;;
    esac
else
    exec csp "$@"
fi
