"""Shared CLI integration inputs and fixtures."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from csp_sdk.backend.search import ResultLimit, SearchFailure, SearchHit, SearchResult
from csp_sdk.errors import CspErrorCode
from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.identity import CraftUri, StoreUri
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.workspace import Workspace
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import write_config

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"


URI = f"csp+demo://team/crafts#{ID}"


DIGEST = "sha256:" + "a" * 64


NEXT = "sha256:" + "b" * 64


PINNED = f"{URI}@{DIGEST}"


runner = CliRunner()


def invoke(root: Path, *args: str):
    return runner.invoke(app, ["--workspace", str(root), "--output", "json", *args])


def entries(root: Path) -> dict:
    return {record.target: record for record in Workspace(root=root).vault.declines_fs_provider().list("search")}


def decline_path(root: Path, target: str = ID, action: str = "search") -> Path:
    return root / "vault" / "data" / "declines" / action / (target.replace("sha256:", "sha256-", 1) + ".yml")


@pytest.fixture
def search(tmp_path: Path, monkeypatch):
    write_config(
        tmp_path, "servers.yml", "servers:\n  demo:\n    uri_prefixes: [csp+demo://]\n    command: [never-run]\n"
    )
    for source in ("csp+demo://team/crafts", "csp+demo://other/crafts"):
        StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
            StoreRegistration(StoreUri(source), source=True)
        )
    selected = {"uri": URI, "digest": DIGEST, "name": "retry"}

    @contextmanager
    def connect(*args, **kwargs):
        def query(request):
            hit = SearchHit(
                SearchEntry(CraftUri.parse(selected["uri"]), selected["digest"], selected["name"], "", b"{}")
            )
            return SearchResult(
                hits=(hit,),
                skipped=(ResultLimit(),),
                errors=(SearchFailure(CspErrorCode.UNAVAILABLE),),
            )

        yield SimpleNamespace(search=SimpleNamespace(search=query))

    monkeypatch.setattr("csp.ops.federated_search.connect_backends", connect)
    return selected
