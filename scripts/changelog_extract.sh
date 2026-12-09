#!/bin/bash
# Extract the body of a specific version section from CHANGELOG.md.
# Usage: ./scripts/changelog_extract.sh <version>
#
# Prints lines between "## [VERSION]" and the next "## [" header (exclusive).
# Exits non-zero if the section is not found.

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <version>  (e.g. $0 0.5.1)" >&2
    exit 1
fi

VERSION="$1"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHANGELOG="$(dirname "$SCRIPT_DIR")/implementations/docs/CHANGELOG.md"

if [[ ! -f "$CHANGELOG" ]]; then
    echo "ERROR: CHANGELOG.md not found at $CHANGELOG" >&2
    exit 1
fi

# Use awk to extract lines between ## [VERSION] header and next ## [ header
BODY=$(awk -v ver="$VERSION" '
    /^## \[/ {
        if (found) exit
        if ($0 ~ "^## \\[" ver "\\]") found=1
        next
    }
    found { print }
' "$CHANGELOG")

if [[ -z "$BODY" ]]; then
    echo "ERROR: Section [$VERSION] not found in CHANGELOG.md" >&2
    exit 1
fi

echo "$BODY"
