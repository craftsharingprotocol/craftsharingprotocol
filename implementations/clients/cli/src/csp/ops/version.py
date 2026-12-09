"""Version comparison for local workspace checks."""

from __future__ import annotations

import logging

_log = logging.getLogger(__name__)


def semver_gt(a: str, b: str) -> bool:
    """Return ``True`` if version *a* is greater than *b*.

    Strips pre-release suffixes (e.g. ``-beta``) before parsing so that
    ``"1.0.0-beta"`` is treated as ``"1.0.0"`` rather than degrading to
    ``(0,)``.  Pads tuples to equal length so that ``"1"`` and ``"1.0"``
    compare equal rather than ``(1,) < (1, 0)``.
    """

    def _parts(v: str) -> tuple[int, ...]:
        # Strip pre-release suffix (anything after the first '-')
        core = v.split("-", 1)[0]
        try:
            return tuple(int(x) for x in core.split("."))
        except ValueError:
            _log.debug("semver_gt: could not parse version string %r, treating as 0", v)
            return (0,)

    pa, pb = _parts(a), _parts(b)
    # Pad to equal length so (1,) and (1, 0) compare equal
    length = max(len(pa), len(pb))
    pa = pa + (0,) * (length - len(pa))
    pb = pb + (0,) * (length - len(pb))
    return pa > pb
