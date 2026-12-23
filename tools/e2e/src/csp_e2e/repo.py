"""Locate the CSP checkout the harness runs from."""

from __future__ import annotations

from pathlib import Path

# This file is tools/e2e/src/csp_e2e/repo.py, four directories below the root of the checkout.
_ROOT = Path(__file__).resolve().parents[4]

# Paths the harness uses from the checkout. If one is missing, the package isn't running from a checkout,
# for example after a non-editable install.
REPO_MARKERS = ("specification/spec", "implementations/plugins/csp", "implementations/clients/cli")


def repo_root() -> Path:
    """The checkout that contains this package."""
    missing = [marker for marker in REPO_MARKERS if not (_ROOT / marker).exists()]
    if missing:
        raise RuntimeError(f"csp_e2e is not running from a CSP checkout: {_ROOT} has no {', '.join(missing)}")
    return _ROOT
