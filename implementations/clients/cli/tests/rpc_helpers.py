"""Fresh authored revisions and scripted stdio peers for CLI integration tests."""

import json
import sys
from functools import cache
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml
from click.testing import Result
from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub
from csp_sdk.backend import StaticBackend
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import VerifiedRevision
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.sharing import SharingConditions
from csp.testing.auditors import record_audit
from csp.workspace import Workspace
from csp.workspace.providers.craft_scratch_fs import Preparation
from csp.workspace.providers.craft_submission_fs import read_revision
from tests.config_helpers import write_config
from tests.fixtures.craft_rpc_peer import ID as ID
from tests.fixtures.craft_rpc_peer import STORE, revision, seed
from tests.fixtures.craft_rpc_peer import URI as CRAFT_URI

URI = str(CRAFT_URI)
REVISION = revision()
PEER = Path(__file__).parent / "fixtures" / "craft_rpc_peer.py"
runner = CliRunner()


class MutationWorkspace(NamedTuple):
    root: Path
    authoring: Path


def write_revision(authoring: Path, candidate: VerifiedRevision) -> None:
    for file in candidate.files.files:
        path = authoring / file.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(file.content)
        path.chmod(0o755 if file.executable else 0o644)


@pytest.fixture
def mutation_workspace(tmp_path: Path) -> MutationWorkspace:
    """A working copy prepared for the peer's store, holding its seeded revision.

    An update replaces it with the revised successor.
    """
    preparation = Preparation(destinations={STORE: store_conditions()}, revision=REVISION.digest)
    copy = Workspace(root=tmp_path).craft_scratch_fs_provider().prepare(ID, REVISION.files.files, preparation)
    return MutationWorkspace(tmp_path, copy.path)


def configure(root: Path, operation: str, mode: str = "normal") -> Path:
    capture = root / "rpc.jsonl"
    write_config(
        root,
        "servers.yml",
        yaml.safe_dump(
            {
                "servers": {
                    "github": {
                        "uri_prefixes": ["csp+https://"],
                        "command": [sys.executable, str(PEER), str(capture), operation, mode],
                    }
                }
            }
        ),
    )
    return capture


def invoke(
    workspace: MutationWorkspace,
    operation: str,
    *extra: str,
    mode: str = "normal",
    digest: str | None = None,
    audited: bool = True,
    approved: str | None = None,
) -> tuple[Result, Path]:
    root, authoring = workspace
    if operation == "update" and current_digest(authoring) == REVISION.digest:
        write_revision(authoring, revision(revised=True))
    if operation in ("publish", "update") and audited:
        audit(workspace)
    approval = ["--approved-revision", approved or current_digest(authoring)]
    capture = configure(root, operation, mode)
    prefix = ["--workspace", str(root), "--user-uri", "github.com/alice", "--output", "json", "craft"]
    if operation == "publish":
        args = ["publish", str(authoring), "--store", STORE, *approval]
    elif operation == "update":
        args = ["update", URI, "--path", str(authoring), "--expected-index-digest", digest or index_digest(), *approval]
    elif operation == "deprecate":
        args = ["deprecate", URI, "--reason", "Use replacement", "--expected-index-digest", digest or index_digest()]
    elif operation == "revoke":
        args = [
            "revisions",
            "revoke",
            URI + "@" + REVISION.digest,
            "--reason",
            "Unsafe",
            "--expected-index-digest",
            digest or index_digest(),
        ]
    elif operation == "delete":
        args = ["delete", URI, "--reason", "Wrong store", "--expected-index-digest", digest or index_digest(), "--yes"]
    elif operation == "delete_revision":
        args = [
            "revisions",
            "delete",
            URI + "@" + REVISION.digest,
            "--reason",
            "Leaked a token",
            "--expected-index-digest",
            digest or index_digest(operation),
            "--yes",
        ]
    else:
        raise ValueError(f"Unknown mutation: {operation}")
    return runner.invoke(app, [*prefix, *args, *extra]), capture


def current_digest(authoring: Path) -> str:
    """The digest a reviewer would approve, or a placeholder when the folder is not a valid revision."""
    try:
        return read_revision(authoring).digest
    except Exception:  # noqa: BLE001 - invalid content must still reach the command under test
        return "sha256:" + "0" * 64


def audit(workspace: MutationWorkspace, *, cleared: bool = True) -> VerifiedRevision:
    """Record a verdict for the candidate's current content, prepared and audited for the peer's store."""
    root, authoring = workspace
    candidate = read_revision(authoring)
    staging = Workspace(root=root).craft_scratch_fs_provider()
    copy, preparation = staging.copy_at(authoring), staging.preparation_for(authoring)
    destinations = {}
    if copy is not None and preparation is not None:
        staging.record(copy, preparation.model_copy(update={"revision": candidate.digest}))
        destinations = dict(preparation.destinations)
    record_audit(
        root,
        candidate,
        cleared=cleared,
        message="" if cleared else "Leaks a hostname",
        destinations=destinations,
        context="publication",
    )
    return candidate


def records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def method(operation: str) -> str:
    return {"revoke": "crafts/revisions/revoke", "delete_revision": "crafts/revisions/delete"}.get(
        operation, f"crafts/{operation}"
    )


def _peer_backend() -> StaticBackend:
    api = FakeGitHub()
    metadata = {
        "csp_spec": "0.19.0",
        "uri": STORE,
        "name": "store",
        "description": "Testing",
        "guidelines": "Reviewed content",
        "tags": [],
        "curator": {"uri": "github.com/alice"},
    }
    api.seed("alice/store", {".csp_store/csp_store.json": json.dumps(metadata).encode()})
    return BackendFactory().github(apis={"github.com": api}, cache_enabled=False)


@cache
def index_digest(operation: str = "update") -> str:
    """Immutable digest of the peer's deterministically seeded publication for *operation*."""
    return seed(_peer_backend(), operation).digest


@cache
def store_conditions() -> SharingConditions:
    """The sharing conditions the peer's store reports to ``stores/resolve``."""
    resolved = Client(_peer_backend(), MemoryIndexState()).store_resolver.resolve(StoreUri(STORE))
    return SharingConditions(
        store_metadata_digest=resolved.store_metadata_digest, store_audience=resolved.store_audience
    )
