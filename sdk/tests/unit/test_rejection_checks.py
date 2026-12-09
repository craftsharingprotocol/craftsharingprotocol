"""Rejection checks accept canonical failures and detect a backend that returns anything else."""

from collections.abc import Callable

import pytest
from test_backend_checks import fixture_backend

from csp_sdk.backend import Backend, BackendOperations, StaticBackend
from csp_sdk.errors import InvalidSubmissionError, OperationError
from csp_sdk.model import CraftUri, RevisionFiles
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.testing import check_mutation_rejections, check_rpc_rejections, rpc

ACTOR = "demo/alice"


def _fixture(**operations: Callable[..., object]) -> tuple[Backend, CraftUri, RevisionFiles, CraftUri]:
    fixture, uri, missing = fixture_backend()
    published = fixture.retrieval.revision

    backend = StaticBackend(
        BackendOperations(
            fetch=fixture.retrieval.fetch,
            resolve=fixture.resolution.resolve,
            **operations,  # type: ignore[arg-type]
        ),
        fixture.addressing,
    )
    return backend, uri, published.files, missing


def _canonical_publish(uri: CraftUri, *_: object) -> object:
    raise OperationError.from_code("InvalidParameter" if uri.digest else "AlreadyExists", "rejected")


def test_wire_rejections_accept_canonical_failures() -> None:
    """The read-only fixture reports every file-retrieval failure with its lookup stage."""
    backend, uri, files, missing = _fixture()
    check_rpc_rejections(backend, uri, files, ACTOR, (missing, files))


@pytest.mark.parametrize("fault", ["success", "code", "missing-details", "redundant-reason", "outcome"])
def test_wire_rejections_detect_faulty_responses(fault: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing failure, wrong code, absent detail, redundant reason or any outcome fails the check."""
    backend, uri, files, missing = _fixture()
    request = rpc._request  # noqa: SLF001

    def broken(backend: Backend, method: str, params: dict) -> dict:
        response = request(backend, method, params)
        error = response.get("error")
        if method != "crafts/assets/fetch" or error is None:
            return response
        if fault == "success":
            return {"jsonrpc": "2.0", "id": 1, "result": {}}
        if fault == "code":
            error["code"] = -32603
        elif fault == "missing-details":
            error.pop("data", None)
        elif fault == "redundant-reason":
            error["data"] = {**error.get("data", {}), "reason": "not_found"}
        else:
            error["data"] = {**error.get("data", {}), "outcome": "unknown"}
        return response

    monkeypatch.setattr(rpc, "_request", broken)
    with pytest.raises(InvalidDataError):
        check_rpc_rejections(backend, uri, files, ACTOR, (missing, files))


def test_mutation_rejections_accept_canonical_failures() -> None:
    """Duplicate and pinned publication are rejected without changing the index."""
    backend, uri, files, missing = _fixture(publish=_canonical_publish)
    check_mutation_rejections(backend, backend, uri, files, ACTOR, absent=(missing, files))


@pytest.mark.parametrize("fault", ["accepts", "wrong-code"])
def test_mutation_rejections_detect_faulty_backends(fault: str) -> None:
    """A backend that accepts a duplicate or reports another code fails the check."""

    def publish(*_: object) -> object:
        if fault == "accepts":
            return None
        raise InvalidSubmissionError("rejected")

    backend, uri, files, missing = _fixture(publish=publish)
    with pytest.raises(InvalidDataError):
        check_mutation_rejections(backend, backend, uri, files, ACTOR, absent=(missing, files))


def test_mutation_rejections_require_a_mutation() -> None:
    """A read-only backend cannot satisfy a rejection check by supporting nothing."""
    backend, uri, files, missing = _fixture()
    with pytest.raises(InvalidDataError):
        check_mutation_rejections(backend, backend, uri, files, ACTOR, absent=(missing, files))
