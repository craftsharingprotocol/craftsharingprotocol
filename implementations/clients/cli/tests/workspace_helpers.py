"""Fresh workspace stores created through the file backend."""

from pathlib import Path

import pytest
from csp_backend_file.factory import BackendFactory
from csp_sdk.client import Client, MemoryIndexState

from csp.ops.draft_store import create_draft_store, draft_metadata
from csp.workspace import Workspace


@pytest.fixture
def draft_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".csp"
    ws = Workspace(root=root)
    provider = ws.draft_store_fs_provider()
    provider.prepare()
    creator = str(ws.identity.choose_draft())
    backend = BackendFactory().file(roots=(provider.path().parent,), user_uri=creator)
    client = Client(backend, MemoryIndexState())
    create_draft_store(client, provider.uri(), draft_metadata(provider.uri(), creator))
    return root
