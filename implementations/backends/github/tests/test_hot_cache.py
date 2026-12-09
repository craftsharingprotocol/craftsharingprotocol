"""Hot bytes avoid disk work without changing cold storage or request freshness."""

from pathlib import Path

import pytest
from csp_sdk.errors import OperationError
from helpers import STORE, make_backend

from csp_backend_github.filesystem_snapshots import FilesystemSnapshots


def test_hot_resolution_rechecks_access_without_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Warm bytes survive calls while current host access remains mandatory."""
    api, backend = make_backend(tmp_path)
    first = backend.operations.resolve(STORE)
    monkeypatch.setattr(FilesystemSnapshots, "get", lambda *_args: pytest.fail("hot read reached disk"))
    assert backend.operations.resolve(STORE) == first
    api.repos["alice/store"]["read"] = False
    with pytest.raises(OperationError) as failure:
        backend.operations.resolve(STORE)
    assert failure.value.code == "NotFound"
