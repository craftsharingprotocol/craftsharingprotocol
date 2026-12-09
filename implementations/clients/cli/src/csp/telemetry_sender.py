"""Detached worker that owns telemetry delivery and acknowledgement."""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path


def start_telemetry_sender(workspace: Path, environ: Mapping[str, str] | None = None) -> None:
    """Start at most one worker per hour against durable workspace state."""
    directory = workspace / ".cache" / "telemetry"
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".sender-start").open("a+") as state:
        fcntl.flock(state, fcntl.LOCK_EX)
        state.seek(0)
        try:
            previous = float(state.read())
        except ValueError:
            previous = 0
        now = time.time()
        if 0 <= now - previous < 3600:
            return
        subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "csp.telemetry_sender", str(workspace)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=None if environ is None else {**os.environ, **environ},
            close_fds=True,
            start_new_session=True,
        )
        state.seek(0)
        state.truncate()
        state.write(str(now))


def _sender_main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: csp.telemetry_sender WORKSPACE")

    from csp.workflow.telemetry import send_telemetry
    from csp.workspace import Workspace

    workspace = Workspace(root=Path(sys.argv[1]))
    with workspace.access():
        report = send_telemetry(workspace)
    if report.error:
        raise SystemExit(1)


if __name__ == "__main__":
    _sender_main()
