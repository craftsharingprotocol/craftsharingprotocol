"""VersionFileSystemProvider: file-system access layer for the ``.version`` file.

The ``.version`` file is a one-line marker written at install time by
``csp init`` and read for diagnostic display (``csp status``, debug output).
It is not protocol-critical.
"""

from __future__ import annotations

from pathlib import Path

from csp.workspace.providers._io import resolve_dir, write_text_atomic

_VERSION_FILE = ".version"


class VersionFileSystemProvider:
    """File-system access layer for ``<root>/.version``."""

    def __init__(self, root_dir: Path) -> None:
        self._path = resolve_dir(root_dir) / _VERSION_FILE

    def read(self) -> str:
        """Return the recorded version string, or ``"unknown"`` on missing/error."""
        try:
            return self._path.read_text().strip()
        except OSError:
            return "unknown"

    def write(self, version: str) -> None:
        """Write *version* atomically replacing any prior content."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self._path, version)
