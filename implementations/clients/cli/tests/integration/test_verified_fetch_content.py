"""CLI partial fetches use real SDK integrity and document validation."""

from pathlib import Path

import pytest
from csp_sdk.client.stdio import RpcAssetRetrieval
from csp_sdk.model.revision import CraftContent, File, VerifiedRevision

from csp.workspace.providers.fetched_fs import FetchedFileSystemProvider
from tests.fetch_helpers import ID as ID
from tests.fetch_helpers import NOTES as NOTES
from tests.fetch_helpers import SCRIPT as SCRIPT
from tests.fetch_helpers import STAMP as STAMP
from tests.fetch_helpers import URI as URI
from tests.fetch_helpers import connection as connection
from tests.fetch_helpers import fetch as fetch
from tests.fetch_helpers import scratch_beside


def test_rpc_fetch_reconstructs_exact_controls_without_extra_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rpc_calls = []
    originals, digest, file_reads = connection(monkeypatch, rpc_calls=rpc_calls)
    report = fetch(tmp_path)
    assert report.craft is not None
    working = report.craft.for_use().materialize()
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    directory = provider.materialize(ID, digest, working.files)
    assert (directory / "CRAFT.md").read_bytes() == originals["CRAFT.md"].content
    assert (directory / "craft_manifest.json").read_bytes() == originals["craft_manifest.json"].content
    assert report.craft.revision.digest == digest
    assert [method for method, _ in rpc_calls] == ["stores/resolve", "crafts/fetch"]
    assert file_reads == []


def test_rpc_requested_files_share_one_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rpc_calls = []
    _, _, file_reads = connection(monkeypatch, rpc_calls=rpc_calls)
    batches = []
    client_batch = RpcAssetRetrieval._fetch_batch

    def record(retrieval, uri, params):
        batches.append([item["path"] for item in params])
        return client_batch(retrieval, uri, params)

    monkeypatch.setattr(RpcAssetRetrieval, "_fetch_batch", record)
    report = fetch(tmp_path, requested=[SCRIPT, NOTES])
    assert report.errors == []
    assert batches == [sorted([SCRIPT, NOTES])]
    assert sorted(file_reads) == sorted([SCRIPT, NOTES])
    pins = [params["craft_uri"] for method, params in rpc_calls if method == "crafts/assets/fetch"]
    assert report.craft is not None
    assert pins == [f"{URI}@{report.craft.revision.digest}"] * 2


@pytest.mark.parametrize("requested", [None, [SCRIPT], [SCRIPT, NOTES]])
def test_requested_files_are_pinned_and_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested) -> None:
    files, digest, calls = connection(monkeypatch)
    report = fetch(tmp_path, requested=requested)
    assert report.errors == []
    assert report.craft is not None
    revision = report.craft.for_use()
    assert isinstance(revision, CraftContent)
    assert not isinstance(revision, VerifiedRevision)
    assert revision.digest == digest
    working = revision.materialize()
    assert set(report.inventory) == {"CRAFT.md", SCRIPT, NOTES}
    if requested:
        assert {file.path: file for file in working.files} == files
        assert set(calls) == {SCRIPT, NOTES}
    else:
        assert not revision.files.files and not calls
        assert {file.path for file in working.files} == {"CRAFT.md", "craft_manifest.json"}
        assert working.get("CRAFT.md") == files["CRAFT.md"]


@pytest.mark.parametrize("corrupt", [False, True])
def test_cached_requested_file_is_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, corrupt: bool) -> None:
    files, digest, calls = connection(monkeypatch)
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    provider.materialize(ID, digest, [File(SCRIPT, b"tampered" if corrupt else files[SCRIPT].content)])
    report = fetch(tmp_path, requested=[SCRIPT])
    assert SCRIPT not in calls
    if corrupt:
        assert report.craft is None
        assert report.errors
    else:
        assert report.craft is not None
        assert report.craft.revision.files.get(SCRIPT).executable


def test_mixed_cached_and_remote_requests_download_only_missing_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rpc_calls = []
    originals, digest, calls = connection(monkeypatch, rpc_calls=rpc_calls)
    provider = FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched"))
    provider.materialize(ID, digest, [originals[path] for path in (SCRIPT, "CRAFT.md", "craft_manifest.json")])
    report = fetch(tmp_path, requested=[SCRIPT, NOTES, SCRIPT, "CRAFT.md", "craft_manifest.json"])

    assert report.errors == []
    assert report.craft is not None
    assert calls == [NOTES]
    assert [params["path"] for method, params in rpc_calls if method == "crafts/assets/fetch"] == [NOTES]
    assert {file.path for file in report.craft.revision.files.files} == set(originals)
    assert report.craft.revision.files.get(SCRIPT).executable
    assert report.craft.revision.files.get(NOTES) == originals[NOTES]


def test_cache_read_errors_are_reported_without_downloading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, calls = connection(monkeypatch)

    def denied(_provider, _id, _digest, path, *, maximum):
        if path == SCRIPT:
            raise PermissionError("cannot read cached revision")
        return None

    monkeypatch.setattr(FetchedFileSystemProvider, "read_file", denied)
    report = fetch(tmp_path, requested=[SCRIPT])
    assert report.craft is None
    error = report.errors[0].error
    assert error.code == "InvalidStoredData"
    assert error.message == "cannot read cached revision file"
    assert error.resource is not None and error.resource.kind == "file" and error.resource.path == SCRIPT
    assert isinstance(error.__cause__, PermissionError)
    assert calls == []


def test_partial_fetch_checks_document_body(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    connection(monkeypatch, body="Use {{csp_pref.undeclared_preference}}.\n")
    report = fetch(tmp_path)
    assert report.craft is None
    error = report.errors[0].error
    assert error.code == "InvalidStoredData"
    assert error.reason == "undeclared_preference"
    assert "undeclared preference token" in str(error.__cause__)


def test_missing_inline_document_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    connection(monkeypatch, missing_document=True)
    report = fetch(tmp_path)
    assert report.craft is None
    assert report.errors
