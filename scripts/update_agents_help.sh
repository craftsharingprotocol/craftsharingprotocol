#!/bin/bash
# Regenerate the Make Targets section in AGENTS.md from `make help`.
# Usage: ./scripts/update_agents_help.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
AGENTS_MD="$PROJECT_ROOT/AGENTS.md"
mkdir -p "$PROJECT_ROOT/.tmp"
TMPFILE="$(mktemp "$PROJECT_ROOT/.tmp/agents-help.XXXXXX")"

trap 'rm -f "$TMPFILE"' EXIT

make --no-print-directory -C "$PROJECT_ROOT" help > "$TMPFILE"

uv run python3 - "$AGENTS_MD" "$TMPFILE" <<'EOF'
import pathlib, re, sys

agents_path = pathlib.Path(sys.argv[1])
help_text = pathlib.Path(sys.argv[2]).read_text().rstrip()

content = agents_path.read_text()
block = f"\n```\n{help_text}\n```\n"

updated = re.sub(
    r'(<!-- BEGIN MAKE HELP:[^>]* -->).*?(<!-- END MAKE HELP -->)',
    r'\1' + block + r'\2',
    content,
    flags=re.DOTALL
)

agents_path.write_text(updated)
EOF
