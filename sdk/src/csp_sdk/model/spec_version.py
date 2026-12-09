"""Data-model version checks shared by versioned resource parsers."""

from csp_sdk.model.errors import UnsupportedSpecVersionError
from csp_sdk.version import CSP_SPEC_VERSION


def require_spec_version(data: dict, path: str) -> None:
    """Leave missing or malformed version fields to the resource's structural validator."""
    version = data.get("csp_spec")
    if isinstance(version, str) and version and version != CSP_SPEC_VERSION:
        raise UnsupportedSpecVersionError(
            path,
            f"unsupported CSP data-model version {version}; this SDK implements {CSP_SPEC_VERSION}",
            code="unsupported_spec_version",
        )
