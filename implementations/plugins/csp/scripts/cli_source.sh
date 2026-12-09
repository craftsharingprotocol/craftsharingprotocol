#!/bin/bash
# Shared source identity for CLI installation and synchronization.
# shellcheck disable=SC2034 # Sourced callers consume the resolved identity.

csp_cli_source() {
    local root given candidate registry identity version
    root="$(cd "$1" && pwd -P)" || return 1
    given="$(cd "$1" && pwd)"
    CSP_CLI_SOURCE_PATH=""
    CSP_CLI_REVISION=""
    CSP_CLI_CHANNEL=dev
    case "$(basename "$(dirname "$root")")" in
        csp) CSP_CLI_CHANNEL=release ;;
        csp-canary) CSP_CLI_CHANNEL=canary ;;
    esac
    identity=""
    registry="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/installed_plugins.json"
    if [ -f "$registry" ]; then
        if ! command -v jq >/dev/null 2>&1; then
            echo "Error: jq is required to read the installed plugin's source identity." >&2
            return 1
        fi
        identity=$(jq -er --arg root "$root" --arg given "$given" '
            [.plugins // {} | to_entries[] | .key as $key
             | select($key | split("@")[0] | . == "csp" or . == "csp-canary")
             | .value[] | select(.installPath as $path | [$root, $given] | any(. == $path or . == ($path + "/implementations/plugins/csp")))
             | if ($key | split("@")[0]) == "csp" then ["release", ""]
               else ["canary", (.gitCommitSha // "" | ascii_downcase)] end] | unique
            | if length == 0 then "" elif length == 1 then .[0] | @tsv
              else error("ambiguous CSP plugin source records") end
        ' "$registry") || return 1
        if [ -n "$identity" ]; then
            IFS=$'\t' read -r CSP_CLI_CHANNEL CSP_CLI_REVISION <<< "$identity"
        fi
    fi
    candidate="$root/../../clients/cli"
    if [ -z "$identity" ] && [ -f "$candidate/pyproject.toml" ]; then
        CSP_CLI_SOURCE_PATH="$(cd "$candidate" && pwd -P)"
        return 0
    fi
    if ! command -v jq >/dev/null 2>&1; then
        echo "Error: jq not found. Install jq before installing the CSP CLI." >&2
        return 1
    fi
    if [ "$CSP_CLI_CHANNEL" = release ]; then
        version=$(jq -er '.version | strings | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))' "$root/.claude-plugin/plugin.json") || return 1
        CSP_CLI_REVISION="csp--v$version"
    elif [ "$CSP_CLI_CHANNEL" != canary ] || ! [[ "$CSP_CLI_REVISION" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
        echo "Error: cannot determine the installed CSP plugin's source commit. Reinstall the plugin before syncing the CLI." >&2
        return 1
    fi
}
