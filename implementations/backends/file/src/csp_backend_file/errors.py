"""File backend reasons reported in error.data.backend. Clients display them and never branch on them."""

import errno
from enum import StrEnum

from csp_sdk.errors import BackendDetail

NAMESPACE = "file"


class FileReason(StrEnum):
    """Why the local filesystem could not complete a request."""

    OS_ERROR = "os_error"
    STORE_MODE_TOO_OPEN = "store_mode_too_open"
    CREATION_REQUIRES_PERSONAL_SCOPE = "creation_requires_personal_scope"
    PERSONAL_REQUIRES_NO_EXTRA_ACL_GRANTS = "personal_requires_no_extra_acl_grants"


def os_error(exc: OSError) -> BackendDetail:
    """Name the POSIX error without the path or message the operating system attached."""
    name = errno.errorcode.get(exc.errno) if exc.errno is not None else None
    return BackendDetail(namespace=NAMESPACE, reason=FileReason.OS_ERROR, metadata={"errno": name} if name else None)


def store_mode_too_open(mode: int) -> BackendDetail:
    """Report the store directory's permission bits, which grant access beyond owner and group."""
    return BackendDetail(
        namespace=NAMESPACE, reason=FileReason.STORE_MODE_TOO_OPEN, metadata={"mode": f"{mode & 0o7777:04o}"}
    )
