#!/bin/bash
# Regenerate derived files in a checkout and report which ones differ from HEAD.
# Usage: scripts/regenerate_derived_files.sh [PROJECT_ROOT]
#
# Exit codes:
#   0  every derived file already matches HEAD
#   1  a prerequisite is missing or a generator failed
#   3  generators ran and changed files; commit them before pushing
#
# Used by .githooks/pre-push twice: first in the real checkout so the fix lands
# in the working tree within seconds, then in the validation snapshot as the
# authority for the exact pushed commit.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="${1:-$(dirname "$SCRIPT_DIR")}"

phase1_missing=()
[ ! -f "$PROJECT_ROOT/website/plugins/llms-txt.js" ]    && phase1_missing+=("website/plugins/llms-txt.js")
[ ! -f "$PROJECT_ROOT/implementations/clients/cli/csp_cli_tools/command_reference.py" ] && phase1_missing+=("implementations/clients/cli/csp_cli_tools/command_reference.py")
[ ! -f "$PROJECT_ROOT/scripts/update_agents_help.sh" ] && phase1_missing+=("scripts/update_agents_help.sh")
[ ! -f "$PROJECT_ROOT/scripts/measure_fresh_install_tokens.py" ] && phase1_missing+=("scripts/measure_fresh_install_tokens.py")
[ ! -f "$PROJECT_ROOT/scripts/require_node.sh" ] && phase1_missing+=("scripts/require_node.sh")
if [ ${#phase1_missing[@]} -gt 0 ]; then
    echo "regenerate: required script(s) no longer exist: update or remove them from the hook:" >&2
    for f in "${phase1_missing[@]}"; do echo "  $f" >&2; done
    exit 1
fi

# llms-txt.js needs a supported node and website/node_modules. Check both first
# so a missing prerequisite names its fix instead of surfacing as a generator
# failure.
if [ "${2:-}" != --checked-node ]; then
    "$PROJECT_ROOT/scripts/require_node.sh" "$PROJECT_ROOT" || exit 1
fi
# npm ci, not npm i: this only needs node_modules on disk, and npm i re-resolves
# the tree and rewrites package-lock.json, which on an npm newer than the pinned
# one means the same serialization churn #605 is about. npm ci installs the
# locked tree and never writes the lockfile.
[ -d "$PROJECT_ROOT/website/node_modules" ] || { (cd "$PROJECT_ROOT/website" && npm ci --no-audit) >/dev/null 2>&1 || { echo "regenerate: npm install failed. Run: cd website && npm ci --no-audit" >&2; exit 1; }; }

(cd "$PROJECT_ROOT/implementations/clients/cli" && uv run --locked python -m csp_cli_tools.command_reference) >/dev/null 2>&1 &
pid_cli_reference=$!
"$PROJECT_ROOT/scripts/measure_fresh_install_tokens.py" --plugin-root "$PROJECT_ROOT/implementations/plugins/csp" \
    --write "$PROJECT_ROOT/implementations/plugins/docs/plugin-settings/token-usage.md" \
    --write-context "$PROJECT_ROOT/implementations/plugins/docs/plugin-settings/token_usage_context.txt" >/dev/null 2>&1 &
pid_fresh_install=$!
"$PROJECT_ROOT/scripts/update_agents_help.sh" >/dev/null 2>&1 &
pid_agents=$!
(cd "$PROJECT_ROOT/implementations/clients/cli" && uv run python -m csp_cli_tools.schemas \
    && uv run python -m csp_cli_tools.field_tables) >/dev/null 2>&1 &
pid_schemas=$!

gen_failed=false
wait $pid_cli_reference || { echo "regenerate: CLI reference build failed. Run: make cli-reference" >&2; gen_failed=true; }
wait $pid_fresh_install || { echo "regenerate: fresh-install token measurement failed. Check scripts/measure_fresh_install_tokens.py" >&2; gen_failed=true; }
# The index lists CLI commands and plugin settings, including the generated Token Usage page.
if [ "$gen_failed" = false ]; then
    node "$PROJECT_ROOT/website/plugins/llms-txt.js" >/dev/null 2>&1 \
        || { echo "regenerate: docs index build failed. Run: make docs-index" >&2; gen_failed=true; }
fi
wait $pid_agents   || { echo "regenerate: CLAUDE.md update failed. Check scripts/update_agents_help.sh" >&2; gen_failed=true; }
wait $pid_schemas  || { echo "regenerate: schema generation failed. Run: make schemas" >&2; gen_failed=true; }
[ "$gen_failed" = true ] && exit 1

stale=()
git -C "$PROJECT_ROOT" diff --quiet HEAD -- .agents/docs-index.txt || stale+=(".agents/docs-index.txt")
git -C "$PROJECT_ROOT" diff --quiet HEAD -- implementations/clients/cli/docs/commands/ || stale+=("implementations/clients/cli/docs/commands/")
git -C "$PROJECT_ROOT" diff --quiet HEAD -- implementations/plugins/docs/plugin-settings/token-usage.md implementations/plugins/docs/plugin-settings/token_usage_context.txt || stale+=("implementations/plugins/docs/plugin-settings/token-usage.md")
git -C "$PROJECT_ROOT" diff --quiet HEAD -- CLAUDE.md || stale+=("CLAUDE.md")
git -C "$PROJECT_ROOT" diff --quiet HEAD -- implementations/clients/cli/docs/workspace/ || stale+=("implementations/clients/cli/docs/workspace/")
[ -n "$(git -C "$PROJECT_ROOT" status --porcelain -- implementations/clients/cli/docs/schemas/workspace/)" ] && stale+=("implementations/clients/cli/docs/schemas/workspace/")

if [ ${#stale[@]} -gt 0 ]; then
    echo "pre-push: generated files were updated and must be staged and committed before pushing:"
    for f in "${stale[@]}"; do echo "  $f"; done
    # shellcheck disable=SC2145
    echo "  git add ${stale[@]} && git commit -m 'chore: regenerate static files' && git push"
    exit 3
fi
exit 0
