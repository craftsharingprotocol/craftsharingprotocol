"""Whether anonymous product telemetry may leave this machine.

The single gate. Local collection never consults this; only the step that
queues something for sending does.
"""

from __future__ import annotations

from collections.abc import Mapping

from csp.ops.analytics.notice import NOTICE_VERSION
from csp.workspace.config import TelemetryConfig
from csp.workspace.providers.config_fs import CspConfigFileSystemProvider

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def notice_current(telemetry: TelemetryConfig) -> bool:
    """Whether the saved choice was made against the notice now in force."""
    return telemetry.notice == NOTICE_VERSION


def telemetry_consented(telemetry: TelemetryConfig) -> bool:
    """Whether the user chose to send telemetry after seeing the current notice."""
    return telemetry.enabled and notice_current(telemetry)


def telemetry_enabled(provider: CspConfigFileSystemProvider, environ: Mapping[str, str]) -> bool:
    """Resolve product telemetry: CSP_TELEMETRY overrides config.yml; no config.yml means disabled.

    Fails closed at every step. An unrecognised env value, an unreadable
    ``config.yml``, no ``config.yml`` at all, or a choice made against an older
    notice all resolve to disabled: the user has not seen what is sent.

    Resolution is a config file read in this process. No subprocess, so nothing
    here can recurse.
    """
    env_value = environ.get("CSP_TELEMETRY")
    if env_value:
        return env_value.strip().lower() in _TRUE_VALUES

    try:
        if not provider.exists():
            return False
        return telemetry_consented(provider.load().telemetry)
    except (OSError, ValueError):
        return False
