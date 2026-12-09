"""Resolve the pseudonymous analytics identity used as a PostHog ``distinct_id``.

The identifier's type and pattern live in ``csp.analytics_identity``.
This module only resolves which one to use for an event: an env override when it
is well-formed, otherwise the persistent per-workspace value.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from csp.analytics_identity import ANALYTICS_ID_RE
from csp.workspace.providers.analytics_id_fs import AnalyticsIdFileSystemProvider


def resolve_analytics_id(analytics_dir: Path, environ: Mapping[str, str]) -> str:
    """Return the pseudonymous ``analytics_<32 hex>`` id stored in *analytics_dir*.

    A malformed ``CSP_ANALYTICS_ID`` is ignored rather than trusted, so a
    non-anonymous value cannot reach an event by way of the environment.
    """
    override = environ.get("CSP_ANALYTICS_ID", "")
    if ANALYTICS_ID_RE.fullmatch(override):
        return override
    return AnalyticsIdFileSystemProvider(analytics_dir).resolve()
