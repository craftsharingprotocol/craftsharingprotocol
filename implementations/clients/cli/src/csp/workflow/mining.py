"""Which host sessions still need mining."""

from __future__ import annotations

import logging

from csp.workspace.providers.host_sessions_fs import (
    HostSessionsFileSystemProvider,
    SessionChangedError,
    SessionSource,
    SessionUnavailableError,
)
from csp.workspace.providers.mining_fs import MiningCheckpointFileSystemProvider

_log = logging.getLogger(__name__)


def pending_sessions(
    sessions: HostSessionsFileSystemProvider,
    checkpoints: MiningCheckpointFileSystemProvider,
    *,
    modified_after: float | None = None,
) -> list[SessionSource]:
    """Completed sessions whose current content has not been mined, newest first.

    A transcript not modified since its checkpoint was last verified is skipped without reading it.
    A newer one is read and compared by content, so a file that was only touched is not mined again,
    and the checkpoint records the comparison. A session that cannot be read stably stays out of this
    run and is looked at again next time. With *modified_after*, older sessions are not considered.
    """
    pending: list[SessionSource] = []
    for source in sessions.completed():
        if modified_after is not None and source.modified < modified_after:
            continue
        ref = source.ref
        checkpoint = checkpoints.get(ref.host, ref.session_id)
        if checkpoint is None:
            pending.append(source)
            continue
        if source.modified <= checkpoint.verified_at.timestamp():
            continue
        try:
            snapshot = sessions.snapshot(ref)
        except (SessionChangedError, SessionUnavailableError) as exc:
            _log.debug("not mining %s/%s yet: %s", ref.host, ref.session_id, exc)
            continue
        if snapshot.revision == checkpoint.revision:
            checkpoints.verify(ref.host, ref.session_id, verified_at=snapshot.read_at)
        else:
            pending.append(source)
    return pending
