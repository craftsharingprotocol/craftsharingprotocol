#!/bin/bash
# Publish a specification snapshot from main with reviewed release notes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ $# -ne 2 ]] || [[ ! -s "$2" ]]; then
    echo "Usage: $0 <main-commit> <release-notes-file>" >&2
    exit 1
fi

git -C "$ROOT" fetch origin main
COMMIT=$(git -C "$ROOT" rev-parse --verify --end-of-options "$1^{commit}")
if ! git -C "$ROOT" merge-base --is-ancestor "$COMMIT" origin/main; then
    echo "ERROR: Specification release commit $COMMIT is not on origin/main." >&2
    exit 1
fi

VERSION=$(git -C "$ROOT" show "${COMMIT}:specification/VERSION")
if ! [[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
    echo "ERROR: '$VERSION' is not a valid specification version." >&2
    exit 1
fi
TAG="spec-v$VERSION"
REF="refs/tags/$TAG"

if git -C "$ROOT" show-ref --verify --quiet "$REF"; then
    if [[ "$(git -C "$ROOT" rev-parse "${REF}^{commit}")" != "$COMMIT" ]]; then
        echo "ERROR: $TAG already points to a different commit." >&2
        exit 1
    fi
else
    git -C "$ROOT" tag -a "$TAG" "$COMMIT" -m "CSP Specification v$VERSION"
fi
git -C "$ROOT" push origin "$REF"

if gh release view "$TAG" --repo craftsharingprotocol/craftsharingprotocol >/dev/null 2>&1; then
    echo "GitHub release $TAG already exists."
else
    gh release create "$TAG" --repo craftsharingprotocol/craftsharingprotocol --verify-tag --latest=false \
        --title "CSP Specification v$VERSION" --notes-file "$2"
fi
