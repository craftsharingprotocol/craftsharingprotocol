"""Provider-internal path read/write primitives.

Shared by workspace/providers and csp/providers (remote) modules only.
No code outside a provider layer should import from here.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

import yaml


def resolve_dir(path: Path) -> Path:
    """Expand ``~`` and resolve *path* to an absolute path.

    Every ``*FileSystemProvider`` stores its base directory/path through this so
    callers (CLI args, library callers, tests) may pass a relative path without
    breaking downstream code that assumes absolute (e.g. ``Path.as_uri()``).
    """
    return Path(path).expanduser().resolve()


def is_within(path: Path, root: Path) -> bool:
    """True if *path* is *root* itself or a descendant of it, resolving both first."""
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def read_yaml(path: Path) -> Any:
    """Parse *path* as YAML and return the result.

    Raises ``ValueError`` (not ``yaml.YAMLError``) on malformed YAML, so
    callers that already catch ``ValueError`` to degrade gracefully on a
    broken workspace file also catch YAML syntax errors.

    Deliberately distinct from ``csp.io.parse_yaml``: this returns whatever
    ``yaml.safe_load`` produced, including ``None`` or a non-dict, so
    provider callers (e.g. ``stores_fs.py``) can
    degrade to an empty in-memory config on a broken file instead of raising.
    ``csp.io.parse_yaml`` instead enforces a mapping result and raises, for
    format-layer callers that need to fail loudly. Same underlying
    ``yaml.safe_load`` engine either way; this is a tolerance difference, not
    a parser-divergence one.
    """
    try:
        return yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in {path}: {exc}") from exc


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, str(path))
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def create_text_exclusive(path: Path, text: str) -> bool:
    """Create *path* with complete UTF-8 *text* unless it already exists.

    Returns ``False`` without writing when another writer got there first.
    """
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
        os.link(tmp, path)
    except FileExistsError:
        return False
    finally:
        os.unlink(tmp)
    return True


def write_text_atomic(path: Path, text: str) -> None:
    """Write UTF-8 *text* to *path* atomically (temp-file + rename)."""
    _write_atomic(path, text.encode("utf-8"))


# Fits bounded caller attribution, including its UTF-8 representation.
MAX_RECORD_BYTES = 8192


class RecordTooLargeError(ValueError):
    """Raised when a record exceeds the bounded JSONL record size."""


def append_jsonl_atomic(path: Path, line_bytes: bytes) -> None:
    """Append one bounded JSONL line. The caller must hold its exclusive write lock."""
    if len(line_bytes) > MAX_RECORD_BYTES:
        raise RecordTooLargeError(f"record is {len(line_bytes)} bytes, over the {MAX_RECORD_BYTES} byte limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line_bytes)
    finally:
        os.close(fd)
