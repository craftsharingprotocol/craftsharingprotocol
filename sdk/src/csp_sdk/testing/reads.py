"""Read contracts for an isolated, quiescent store."""

from collections.abc import Callable

from csp_sdk.backend import Backend, ResolveResult
from csp_sdk.backend.audience import validate_audience
from csp_sdk.errors import OperationError, ResourceKind
from csp_sdk.model import CraftUri, VerifiedRevision
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.store import validate_store
from csp_sdk.testing.checks import check_retrieval


def require(condition: bool, detail: str) -> None:  # noqa: FBT001
    """Fail a contract check even when Python assertions are disabled."""
    if not condition:
        raise InvalidDataError("backend contract", detail)


def check_error(call: Callable[[], object], code: str, *, resource_kind: str | None = None) -> OperationError:
    """Return the operation error after verifying its code and any expected kind."""
    try:
        call()
    except OperationError as error:
        require(error.code == code, f"expected {code}, received {error.code}")
        if resource_kind is not None:
            kind = error.resource.kind if error.resource is not None else None
            require(kind == resource_kind, f"expected resource kind {resource_kind}")
        return error
    else:
        raise InvalidDataError("backend contract", f"expected {code}, operation succeeded")


def check_reads(backend: Backend, uri: CraftUri, missing: CraftUri) -> VerifiedRevision:
    """Check default and pinned revision reads, resolution, and a caller-supplied absent Craft."""
    require(uri.digest is None, "supply an unpinned published Craft")
    require(missing.store == uri.store and missing.id != uri.id and missing.digest is None, "invalid missing fixture")
    revision = check_retrieval(backend, uri)
    pinned = CraftUri(uri.store, uri.id, revision.digest)
    require(
        check_retrieval(backend, pinned).digest == revision.digest,
        "pinned retrieval differs from default revision",
    )
    check_error(lambda: backend.operations.fetch(missing), "NotFound", resource_kind=ResourceKind.CRAFT)
    fetched = backend.operations.fetch(uri)
    absent_digest = "sha256:" + "0" * 64
    require(absent_digest not in fetched.index.revisions, "fixture must not contain the all-zero digest")
    check_error(
        lambda: backend.operations.fetch(CraftUri(uri.store, uri.id, absent_digest)),
        "NotFound",
        resource_kind=ResourceKind.REVISION,
    )
    resolution = backend.operations.resolve
    if resolution is None:
        raise ValueError("check_reads requires resolve")
    resolved = resolution(uri.store)
    if not isinstance(resolved, ResolveResult):
        raise InvalidDataError("resolve", "read must return store metadata and audience scope")
    if resolved.store_audience is not None:
        validate_audience(resolved.store_audience)
    validate_store(resolved.store_metadata, uri.store, store_identity=backend.addressing.store_identity)
    return revision
