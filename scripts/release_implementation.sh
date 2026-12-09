#!/bin/bash
# Publish a CSP implementation release for the plugin and CLI.
#
# Usage: ./scripts/release_implementation.sh <OLD_VERSION> <NEW_VERSION>
#
# Idempotent: safe to rerun after a partial failure; each step is skipped if
# already complete.
#
# Pre-flight checks (fail fast, no mutations):
#   - Current branch is a release branch (release-* or main)
#   - CHANGELOG.md contains a [NEW_VERSION] entry (not just [Unreleased])
#   - Working tree changes are only the expected files (or tree is clean)
#
# Execution:
#   1. bump_implementation_version.sh NEW_VERSION        (skip if already at NEW_VERSION)
#   2. make check-full
#   3. git add -A && git commit           (skip if release commit already HEAD)
#   4. pin marketplace.json refs, amend   (skip if already pinned)
#   5. claude plugin tag                  (skip if the tag exists at HEAD)
#   6. push branch + tags, open PR into main (skip if PR already open)
#   7. gh release create                  (skip if release already exists)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

if [[ $# -ne 2 ]]; then
    echo "Usage: $0 <OLD_VERSION> <NEW_VERSION>  (e.g. $0 0.5.1 0.6.0)" >&2
    exit 1
fi

OLD_VERSION="$1"
NEW_VERSION="$2"
RELEASE_TAG="csp--v${NEW_VERSION}"

for v in "$OLD_VERSION" "$NEW_VERSION"; do
    if ! [[ "$v" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
        echo "ERROR: '$v' is not valid semver (expected X.Y.Z)" >&2
        exit 1
    fi
done

if [[ "$OLD_VERSION" == "$NEW_VERSION" ]] || [[ "$(printf '%s\n%s\n' "$OLD_VERSION" "$NEW_VERSION" | sort -V | head -1)" != "$OLD_VERSION" ]]; then
    echo "ERROR: NEW_VERSION must be greater than OLD_VERSION" >&2
    exit 1
fi

CHANGELOG="$PROJECT_ROOT/implementations/docs/CHANGELOG.md"

# --- Pre-flight checks ---

echo "Pre-flight checks..."

# Check: current branch is main or a release branch
CURRENT_BRANCH=$(git -C "$PROJECT_ROOT" rev-parse --abbrev-ref HEAD)
if [[ "$CURRENT_BRANCH" != "main" && "$CURRENT_BRANCH" != release-* && "$CURRENT_BRANCH" != release/* ]]; then
    echo "ERROR: Must be on main or a release-* branch to release. Currently on: $CURRENT_BRANCH" >&2
    exit 1
fi
echo "  branch: $CURRENT_BRANCH"

# Check: CHANGELOG contains [NEW_VERSION] entry
if ! grep -qE "^## \[${NEW_VERSION}\]" "$CHANGELOG"; then
    echo "ERROR: CHANGELOG.md does not contain a [${NEW_VERSION}] entry." >&2
    echo "       Make sure the [Unreleased] section has been finalized." >&2
    exit 1
fi
echo "  changelog entry: [$NEW_VERSION] found"

# Check: working tree has only expected files changed
EXPECTED_FILES=(
    "implementations/docs/CHANGELOG.md"
)

DIRTY=$(git -C "$PROJECT_ROOT" status --porcelain | awk '{print $2}')
for f in $DIRTY; do
    matched=false
    for expected in "${EXPECTED_FILES[@]}"; do
        if [[ "$f" == "$expected" ]]; then
            matched=true
            break
        fi
    done
    if ! $matched; then
        echo "ERROR: Unexpected uncommitted file: $f" >&2
        echo "       Only implementations/docs/CHANGELOG.md should be modified." >&2
        exit 1
    fi
done
echo "  working tree: only expected files changed"

echo "Pre-flight checks passed."
echo ""

# --- Execution ---

MARKETPLACE="$PROJECT_ROOT/.claude-plugin/marketplace.json"

echo "Step 1/7: Bumping version to $NEW_VERSION..."
CURRENT_VERSION=$(uv run --project "$PROJECT_ROOT/implementations/clients/cli" python -c \
    'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["project"]["version"])' \
    "$PROJECT_ROOT/implementations/clients/cli/pyproject.toml")
if [[ "$CURRENT_VERSION" == "$NEW_VERSION" ]]; then
    echo "  already at $NEW_VERSION, skipping."
else
    "$SCRIPT_DIR/bump_implementation_version.sh" "$NEW_VERSION"
fi

echo ""
echo "Step 2/7: Running checks..."
make -C "$PROJECT_ROOT" check-full
echo ""

echo "Step 3/7: Committing release..."
LAST_MSG=$(git -C "$PROJECT_ROOT" log --format=%s -1)
if [[ "$LAST_MSG" == "chore: release v${NEW_VERSION}" ]] && \
   [[ -z "$(git -C "$PROJECT_ROOT" status --porcelain)" ]]; then
    echo "  release commit already HEAD, skipping."
else
    git -C "$PROJECT_ROOT" add -A
    git -C "$PROJECT_ROOT" commit -m "chore: release v${NEW_VERSION}"
fi

echo ""
echo "Step 4/7: Pinning marketplace.json to $RELEASE_TAG..."
CURRENT_REF=$(jq -er '.plugins[] | select(.name == "csp") | .source.ref' "$MARKETPLACE")
if [[ "$CURRENT_REF" == "$RELEASE_TAG" ]]; then
    echo "  already pinned to $RELEASE_TAG, skipping."
else
    uv run python - "$MARKETPLACE" "$RELEASE_TAG" <<'PY'
import json, sys
from pathlib import Path

path, tag = Path(sys.argv[1]), sys.argv[2]
data = json.loads(path.read_text())
plugin = next(entry for entry in data["plugins"] if entry["name"] == "csp")
plugin["source"]["ref"] = tag
plugin["source"].pop("sha", None)
path.write_text(json.dumps(data, indent=4) + "\n")
PY
    git -C "$PROJECT_ROOT" add .claude-plugin/marketplace.json
    git -C "$PROJECT_ROOT" commit --amend --no-edit
fi

echo ""
echo "Step 5/7: Tagging $RELEASE_TAG..."
# Claude Code validates the manifest and creates the dependency resolver tag.
if git -C "$PROJECT_ROOT" show-ref --verify --quiet "refs/tags/$RELEASE_TAG"; then
    TAG_COMMIT=$(git -C "$PROJECT_ROOT" rev-parse "refs/tags/$RELEASE_TAG^{commit}")
    if [[ "$TAG_COMMIT" != "$(git -C "$PROJECT_ROOT" rev-parse HEAD)" ]]; then
        echo "ERROR: $RELEASE_TAG points to $TAG_COMMIT, not HEAD." >&2
        exit 1
    fi
else
    (cd "$PROJECT_ROOT/implementations/plugins/csp" && claude plugin tag)
fi

echo ""
echo "Step 6/7: Pushing branch and opening PR into main..."
git -C "$PROJECT_ROOT" push --atomic origin "$CURRENT_BRANCH" "refs/tags/$RELEASE_TAG"
if [[ "$CURRENT_BRANCH" == "main" ]]; then
    echo "  on main branch, no PR needed."
else
    # Open PR if one doesn't already exist for this branch.
    EXISTING_PR=$(gh pr list --repo craftsharingprotocol/craftsharingprotocol --head "$CURRENT_BRANCH" --base main --json number --jq '.[0].number' 2>/dev/null || true)
    if [[ -n "$EXISTING_PR" ]]; then
        echo "  PR #$EXISTING_PR already open, skipping."
    else
        gh pr create \
            --repo craftsharingprotocol/craftsharingprotocol \
            --base main \
            --head "$CURRENT_BRANCH" \
            --title "chore: release v${NEW_VERSION}" \
            --body "Release v${NEW_VERSION}. See CHANGELOG.md for details."
    fi
fi

echo ""
echo "Step 7/7: Creating GitHub release..."
if gh release view "$RELEASE_TAG" &>/dev/null; then
    echo "  GitHub release $RELEASE_TAG already exists, skipping."
else
    RELEASE_NOTES=$("$SCRIPT_DIR/changelog_extract.sh" "$NEW_VERSION")
    gh release create "$RELEASE_TAG" \
        --verify-tag --latest \
        --title "CSP plugin and CLI v${NEW_VERSION}" \
        --notes "$RELEASE_NOTES"
fi

echo ""
echo "Release v${NEW_VERSION} complete."
