"""Write workspace configuration files where the CLI reads them."""

from __future__ import annotations

from pathlib import Path

_BOOKKEEPING = frozenset({".workspace-version", "logs"})


def is_bookkeeping(root: Path, path: Path) -> bool:
    """Whether *path* is left by every workspace access, beside the state a command owns."""
    return path.relative_to(root).parts[0] in _BOOKKEEPING


def config_file(root: Path, name: str) -> Path:
    """``<root>/vault/config/<name>``, with its directory created."""
    path = root / "vault" / "config" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def write_config(root: Path, name: str, text: str, **options: str) -> Path:
    path = config_file(root, name)
    path.write_text(text, **options)
    return path
