"""Wire models for cache envelopes that travel as JSON on disk.

Only the envelopes needed below the workspace layer live here. Workspace-only
caches (sync status, identity) remain in :mod:`csp.workspace.cache`.
"""

from __future__ import annotations

from pydantic import BaseModel


class TimedCachePayload(BaseModel):
    """Base for cache envelopes that include a timestamp used for TTL checks.

    ``ts`` is the write timestamp in seconds since the Unix epoch.
    """

    ts: float
