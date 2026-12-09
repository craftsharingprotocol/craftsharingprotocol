"""Isolated audit and clean runs whose agent workspaces live under the CSP workspace.

Run as ``python -m csp.workflow.isolated_agent`` for the manifest interface.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

from csp.clock import SystemClock
from csp.providers.isolated_agent import runner
from csp.workspace.providers.scratch_fs import ScratchFileSystemProvider, ScratchKind
from csp.workspace.root import default_root


@contextmanager
def agent_workspace(workspace: Path | None = None) -> Iterator[Path]:
    """A private working directory for one isolated run, under the CSP workspace and never system temp.

    *workspace* defaults to $CSP_WORKSPACE, then ~/.csp.
    """
    root = workspace if workspace is not None else Path(os.environ.get("CSP_WORKSPACE") or default_root())
    scratch = ScratchFileSystemProvider(root / ".scratch", SystemClock())
    run = scratch.allocate(ScratchKind.AGENTS)
    try:
        with scratch.use(ScratchKind.AGENTS, run.id):
            directory = run.path / "workspace"
            directory.mkdir(mode=0o700)
            yield directory
    finally:
        scratch.release(ScratchKind.AGENTS, run.id)


def run_isolated(
    operation: str,
    *,
    add_dirs: list[str],
    prompt: str,
    allowed_tools: str | None = None,
    workspace: Path | None = None,
    timeout: int = runner.DEFAULT_TIMEOUT,
) -> Any:
    """Run one isolated operation (``audit`` or ``clean``) and return the agent's result.

    Raises ``IsolatedAgentError`` with the failure detail when no result comes back.
    """
    return runner.run_operation(
        operation,
        add_dirs=add_dirs,
        prompt=prompt,
        agent_workspace=partial(agent_workspace, workspace),
        allowed_tools=allowed_tools,
        timeout=timeout,
    )


def main(argv: list[str] | None = None) -> None:
    runner.main(argv, agent_workspace=agent_workspace)


if __name__ == "__main__":
    main()
