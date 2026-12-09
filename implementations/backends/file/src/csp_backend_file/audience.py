"""Audience summaries of the locked store's POSIX access boundary."""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from typing import TYPE_CHECKING

from csp_sdk.backend import StoreAudience

from csp_backend_file.filesystem import directory

if TYPE_CHECKING:
    from csp_sdk.model.identity import StoreUri

    from csp_backend_file.filesystem import FileStores, StoreFiles


def observe_audience(stores: FileStores, store: StoreUri, files: StoreFiles) -> StoreAudience | None:
    """Account for owner-only traversal at the store and trusted directory boundaries."""
    info = os.fstat(files.fd)
    acl = has_acl(files.fd)
    scope = "shared" if info.st_mode & 0o050 else "personal"
    path = stores.path(store)
    boundaries = [path, *(root for root in stores.addressing.roots if root == path or root in path.parents)]
    for boundary in boundaries:
        with directory(None, str(boundary).lstrip("/")) as fd:
            ancestor = os.fstat(fd)
            ancestor_acl = has_acl(fd)
            if ancestor.st_uid == info.st_uid and not ancestor.st_mode & 0o011 and ancestor_acl is False:
                return StoreAudience(scope="personal")
            if ancestor_acl is not False:
                acl = True
    return StoreAudience(scope=scope) if acl is False else None


def has_acl(fd: int) -> bool | None:
    """Leave scope unavailable when mode bits may be expanded by uninspected grants."""
    if sys.platform == "linux":
        try:
            return "system.posix_acl_access" in os.listxattr(fd)
        except OSError:
            return None
    if sys.platform != "darwin":
        return None
    library = ctypes.CDLL(None, use_errno=True)
    library.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
    library.acl_get_fd_np.restype = ctypes.c_void_p
    library.acl_free.argtypes = [ctypes.c_void_p]
    acl_type_extended = 0x100
    acl = library.acl_get_fd_np(fd, acl_type_extended)
    if acl:
        library.acl_free(acl)
        return True
    return False if ctypes.get_errno() in {errno.ENOENT, errno.ENOTSUP} else None
