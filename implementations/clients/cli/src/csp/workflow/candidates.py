"""Temporary folders in which candidate crafts are authored before they reach the draft store."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from csp.workspace import Workspace
from csp.workspace.providers.scratch_fs import ScratchKind


@dataclass(frozen=True)
class CandidateRun:
    run: str
    path: Path


def start_candidates(ws: Workspace) -> CandidateRun:
    """Allocate a private folder to author candidate crafts in, one subfolder per craft."""
    run = ws.scratch_fs_provider().allocate(ScratchKind.CANDIDATES)
    return CandidateRun(run.id, run.path)


def finish_candidates(ws: Workspace, run: str) -> None:
    """Remove a candidates folder and anything left in it.

    The run lives until this is called, however often it empties between batches; finishing one
    that is already gone still succeeds.
    """
    ws.scratch_fs_provider().release(ScratchKind.CANDIDATES, run, missing_ok=True)


def discard_candidate(ws: Workspace, path: Path) -> bool:
    """Remove *path* after its craft was created, when it is a candidate folder.

    The run itself stays until it is finished, so later batches can still use it. Any other folder
    is left unchanged.
    """
    return ws.scratch_fs_provider().discard_entry(path)


def discard_created_candidate(ws: Workspace, path: Path, warn: Callable[[str], None]) -> None:
    """Remove the candidate of a craft that was created. A failure to remove it is a warning, not a failed creation."""
    try:
        discard_candidate(ws, path)
    except OSError as exc:
        warn(f"the craft was created, but its candidate folder {path} could not be removed: {exc}")
