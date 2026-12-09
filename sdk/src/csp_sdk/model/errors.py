"""Public exceptions for expected SDK failures."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Self

from csp_sdk.errors import Resource, ResourceKind


class CspError(Exception):
    """An expected failure with a stable code, a located display message, and the failed resource."""

    def __init__(self, path: str, detail: str, *, code: str, resource: Resource | None = None) -> None:
        self.path = path
        self.detail = detail
        self.code = code
        self.resource = resource
        super().__init__(f"{path}: {detail}" if path else detail)

    def __reduce__(self) -> tuple[Callable[[], Self], tuple[()], dict[str, object]]:
        """Reconstruct with the keyword-only code and retain attached diagnostic state."""
        return partial(type(self), self.path, self.detail, code=self.code), (), self.__dict__


class InvalidDataError(CspError):
    """Data violates the CSP format or its semantic constraints."""

    def __init__(self, path: str, detail: str, *, code: str = "invalid_data", resource: Resource | None = None) -> None:
        super().__init__(path, detail, code=code, resource=resource)


class UnsupportedSpecVersionError(InvalidDataError):
    """A resource declares a CSP data-model version this implementation cannot read."""


class IntegrityError(CspError):
    """A bundle does not match its expected revision or manifest."""


class PublicationPolicyError(CspError):
    """Verified content cannot be published to the selected destination."""


@contextmanager
def about(kind: ResourceKind, path: str | None = None) -> Iterator[None]:
    """Name the resource of model failures that the validator raising them did not name."""
    try:
        yield
    except CspError as exc:
        if exc.resource is None:
            exc.resource = Resource(kind=kind, path=path)
        raise
