"""Persistent pseudonymous analytics identity."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from csp.analytics_identity import ANALYTICS_ID_RE, AnalyticsId, new_analytics_id
from csp.workspace.providers._io import resolve_dir
from csp.workspace.providers.stable_id_fs import StableIdFileSystemProvider

_FILENAME = "id"


class AnalyticsIdFileSystemProvider:
    """Resolve the stable ID stored in the workspace analytics directory."""

    def __init__(self, directory: Path) -> None:
        self._ids = StableIdFileSystemProvider(resolve_dir(directory) / _FILENAME, ANALYTICS_ID_RE, new_analytics_id)

    def resolve(self) -> AnalyticsId:
        return cast(AnalyticsId, self._ids.resolve(require_persistence=True))
