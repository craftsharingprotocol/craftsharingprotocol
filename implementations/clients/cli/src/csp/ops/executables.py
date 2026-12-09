"""Resolve a backend command's executable to a full path."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def resolve_executable(command: tuple[str, ...]) -> tuple[str, ...]:
    """Return *command* with a bare executable name replaced by its full path.

    The executable is looked up next to the interpreter running ``csp``, where installs put the
    scripts of its own packages, then on ``PATH``. A command that already names a path, or whose
    executable is not found, is returned unchanged.
    """
    name, *arguments = command
    if os.sep in name or (os.altsep is not None and os.altsep in name):
        return command
    sibling = Path(sys.executable).parent / name
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return (str(sibling), *arguments)
    found = shutil.which(name)
    return (str(Path(found).absolute()), *arguments) if found else command


def search_places() -> str:
    """Describe where ``resolve_executable`` looks."""
    return f"next to {Path(sys.executable).parent} or on PATH"
