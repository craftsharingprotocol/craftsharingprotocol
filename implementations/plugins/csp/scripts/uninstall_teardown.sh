#!/bin/bash
# CSP uninstall teardown
#
# Moves the CSP workspace to ~/.csp.bak.<date>. Remote stores are never touched.
# Called by the setup skill after the user confirms.
#
# Usage: uninstall_teardown.sh

set -euo pipefail

# Resolve CSP home from csp CLI, fall back to default.
CSP_DIR=$(csp --output json config get 2>/dev/null | jq -r '.csp.workspace // ""' 2>/dev/null || true)
CSP_DIR="${CSP_DIR:-$HOME/.csp}"
BACKUP_DIR="$HOME/.csp.bak.$(date +%Y%m%d)"

if [ -d "$CSP_DIR" ]; then
  if [ -d "$BACKUP_DIR" ]; then
    rm -rf "$BACKUP_DIR"
  fi
  mv "$CSP_DIR" "$BACKUP_DIR"
  echo "Backed up: ~/.csp -> $BACKUP_DIR"
fi

echo ""
echo "CSP uninstalled."
echo "Your data is preserved at $BACKUP_DIR"
echo ""
