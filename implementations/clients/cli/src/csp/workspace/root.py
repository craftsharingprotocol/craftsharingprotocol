"""Workspace root location, usable before a ``Workspace`` exists."""

from __future__ import annotations

from pathlib import Path


def default_root() -> Path:
    """Return the workspace root used when no flag or environment variable names one."""
    return Path.home() / ".csp"


def logs_path(root: Path) -> Path:
    """Return the log directory of the workspace rooted at *root*."""
    return root / "logs"
