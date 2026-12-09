"""Backend-independent size policy and failure handling for file links."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import RPC_URI

from csp_sdk.backend import FileLink, FileLinkPolicy
from csp_sdk.errors import (
    InvalidParameterError,
    InvalidStoredDataError,
    NotFoundError,
    PermissionDeniedError,
    UnavailableError,
)
from csp_sdk.model.revision import File

URI = replace(RPC_URI, digest="sha256:" + "0" * 64)
MIB = 1024 * 1024


@pytest.mark.parametrize("minimum", [0, -1, True, "1", None, 1.5])
def test_invalid_minimum_fails_before_provider_use(minimum: object) -> None:
    """All adapters share a positive integer MiB configuration contract."""
    with pytest.raises(ValueError, match="positive integer in MiB"):
        FileLinkPolicy(min_size=minimum)


@pytest.mark.parametrize(
    ("minimum", "size", "linked"),
    [
        (None, MIB - 1, False),
        (None, MIB, True),
        (1, MIB + 1, True),
        (2, 2 * MIB - 1, False),
        (2, 2 * MIB, True),
        (1, 0, False),
    ],
)
def test_minimum_uses_original_bytes_and_includes_boundary(minimum: int | None, size: int, *, linked: bool) -> None:
    """The storage provider is called only when original bytes meet the backend minimum."""
    file = File("content/payload.bin", b"\xff" * size)
    link = FileLink(file.path, "https://storage.example/payload", URI, size)
    provider = Mock(return_value=link)
    policy = FileLinkPolicy() if minimum is None else FileLinkPolicy(min_size=minimum)

    result = policy.wrap(provider)(URI, file)

    if linked:
        assert result == link
        provider.assert_called_once_with(URI, file)
    else:
        assert result is None
        provider.assert_not_called()


@pytest.mark.parametrize("unavailable", [False, True])
def test_absent_or_unavailable_location_falls_back_inline(*, unavailable: bool) -> None:
    """Storage providers can decline a link or report a transient lookup failure."""
    file = File("content/payload.bin", b"\xff" * MIB)
    provider = Mock(side_effect=UnavailableError("location unavailable")) if unavailable else Mock(return_value=None)

    assert FileLinkPolicy().wrap(provider)(URI, file) is None
    provider.assert_called_once_with(URI, file)


@pytest.mark.parametrize(
    "failure",
    [
        PermissionDeniedError("access denied"),
        NotFoundError("object missing"),
        InvalidStoredDataError("object changed"),
        InvalidParameterError("invalid request"),
        RuntimeError("unexpected provider failure"),
    ],
)
def test_other_provider_failures_retain_their_meaning(failure: Exception) -> None:
    """Only classified unavailability permits fallback to verified bytes."""
    file = File("content/payload.bin", b"\xff" * MIB)
    provider = Mock(side_effect=failure)

    with pytest.raises(type(failure)) as error:
        FileLinkPolicy().wrap(provider)(URI, file)

    assert error.value is failure
    provider.assert_called_once_with(URI, file)
