"""Transcript file access for session attribution."""

from pathlib import Path


def read_transcript_text(path: Path) -> str | None:
    """Read a raw Claude Code transcript file whole, or None if unreadable."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
