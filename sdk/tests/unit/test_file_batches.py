"""Verified manifests determine bounded file batches and preserve integrity failures."""

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from helpers import ID, build_revision, fetch_projection, file_responses, registration, response, store_metadata

from csp_sdk.backend import UriPrefixAddressing
from csp_sdk.client import MemoryIndexState, connect_stdio
from csp_sdk.client.stdio import RpcAssetRetrieval, RpcRetrieval
from csp_sdk.client.transport import RpcSession, StdioSession
from csp_sdk.errors import OperationError, PermissionDeniedError
from csp_sdk.model import encode_index
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File, inspect_manifest
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc.discovery import LOCAL_LIMITS
from csp_sdk.rpc.wire import MAX_BATCH_ITEMS

STORE = StoreUri("csp+demo://team/knowledge")
URI = CraftUri(STORE, ID)


def fixture(
    tmp_path: Path,
    *,
    extras: int = 0,
    fault: str | None = None,
    payload: bytes = b"\x01\xff",
    limits: dict[str, int] | None = None,
) -> str:
    """Serve independently hashed revisions with optional corrupted wire bytes and advertised limits."""
    result = response(STORE)
    files, selected = build_revision(extra=[File(f"content/{number}.md", payload) for number in range(extras)])
    index = result.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    result = replace(result, index=encode_index(index, STORE), files=files)
    responses = file_responses(files)
    projection = fetch_projection(result)
    if fault == "craft_manifest.json":
        projection["craft"]["revision"]["manifest"]["craft_document"]["size"] += 1
    elif fault == "CRAFT.md":
        projection["craft"]["revision"]["content"]["text"] = "Corrupt"
    elif fault is not None:
        responses[fault] = {"asset": {"size": len("corrupt"), "text": "corrupt"}}
    path = tmp_path / "responses.json"
    path.write_text(
        json.dumps(
            {
                "stores/resolve": {
                    "store": {
                        "metadata": {
                            key: value for key, value in json.loads(store_metadata(STORE)).items() if key != "csp_spec"
                        },
                        "audience": {"scope": "personal"},
                        "metadata_digest": store_metadata_digest(store_metadata(result.uri.store)),
                    },
                },
                "crafts/fetch": projection,
                "crafts/assets/fetch": responses,
                **({"x-csp-limits": limits} if limits is not None else {}),
            }
        )
    )
    return f"fixture:{path}"


def frames(tmp_path: Path) -> list[dict | list[dict]]:
    """Return actual subprocess wire frames rather than flattened individual calls."""
    return [json.loads(line) for line in (tmp_path / "requests.frames.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("extra_backend", [False, True])
def test_manifest_precedes_bounded_reordered_batches(tmp_path: Path, *, extra_backend: bool) -> None:
    """A new backend scheme verifies all files despite reversed batch responses."""
    extra_files = 70
    registrations = {"demo": registration(tmp_path, fixture(tmp_path, extras=extra_files))}
    if extra_backend:
        other = tmp_path / "other"
        other.mkdir()
        registrations["other"] = replace(registration(other, "normal"), addressing=UriPrefixAddressing("csp+other://"))
    with connect_stdio(registrations, MemoryIndexState()) as client:
        revision = client.fetch(URI).for_use()
        assert len(revision.files.files) == extra_files + 2
        assert revision.files.get("content/69.md").content == b"\x01\xff"
    sent = frames(tmp_path)
    assert [item["method"] for item in sent[:3]] == [
        "rpc.discover",
        "stores/resolve",
        "crafts/fetch",
    ]
    assert [len(batch) for batch in sent[3:]] == [MAX_BATCH_ITEMS, extra_files - MAX_BATCH_ITEMS]
    assert all(item["params"]["craft_uri"] == f"{URI}@{revision.digest}" for batch in sent[3:] for item in batch)


@pytest.mark.parametrize(("fault", "batches"), [("craft_manifest.json", 0), ("CRAFT.md", 0), ("content/0.md", 2)])
def test_corrupt_bytes_fail_complete_fetch(tmp_path: Path, fault: str, batches: int) -> None:
    """Unverified control files cannot select files, and a corrupt member fails the revision."""
    with (
        connect_stdio(
            {"demo": registration(tmp_path, fixture(tmp_path, extras=70, fault=fault))}, MemoryIndexState()
        ) as client,
        pytest.raises(IntegrityError),
    ):
        client.fetch(URI)
    sent_batches = [frame for frame in frames(tmp_path) if isinstance(frame, list)]
    assert len(sent_batches) == batches


def test_requested_files_share_one_batch(tmp_path: Path) -> None:
    """Explicitly requested supporting files use one frame after the content Fetch."""
    with connect_stdio({"demo": registration(tmp_path, fixture(tmp_path, extras=3))}, MemoryIndexState()) as client:
        requested = ("content/0.md", "content/2.md")
        content = client.fetch_content(URI, files=requested).for_use()
        assert [file.path for file in content.files.files] == list(requested)
    sent = frames(tmp_path)
    assert [frame["method"] for frame in sent if isinstance(frame, dict)] == [
        "rpc.discover",
        "stores/resolve",
        "crafts/fetch",
    ]
    assert [[item["params"]["path"] for item in frame] for frame in sent if isinstance(frame, list)] == [
        list(requested)
    ]


def test_batch_item_error_preserves_original_failure() -> None:
    """A missing member fails the complete fetch without losing its error details."""
    files, selected = build_revision()
    manifest = inspect_manifest(files.get("craft_manifest.json"), selected)
    session = Mock(spec=RpcSession, limits=LOCAL_LIMITS)
    session.registration.addressing.validate_store.return_value = None
    failure = PermissionDeniedError("access revoked")
    session.request_batch.return_value = [failure, {}]
    with pytest.raises(OperationError) as caught:
        list(RpcAssetRetrieval(session).fetch_assets(CraftUri(STORE, ID, selected), manifest, list(manifest.files)))
    assert caught.value is failure


def test_advertised_limits_split_batches_below_local_limits(tmp_path: Path) -> None:
    """A backend that accepts fewer items or bytes than the SDK receives smaller batches."""
    advertised = {"max_message_bytes": 4096, "max_batch_items": 3}
    extra_files = 7
    mode = fixture(tmp_path, extras=extra_files, limits=advertised)
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        revision = client.fetch(URI).for_use()
        assert len(revision.files.files) == extra_files + 2
    batches = frames(tmp_path)[3:]
    assert all(isinstance(batch, list) for batch in batches)
    assert sum(len(batch) for batch in batches) == extra_files
    assert max(len(batch) for batch in batches) == advertised["max_batch_items"]
    raw = (tmp_path / "requests.frames.jsonl").read_bytes().splitlines(keepends=True)[3:]
    assert all(len(line) <= advertised["max_message_bytes"] for line in raw)


def test_advertised_message_bytes_split_batches(tmp_path: Path) -> None:
    """The advertised byte limit splits a batch the item limit would allow."""
    advertised = {"max_message_bytes": 1024, "max_batch_items": 64}
    mode = fixture(tmp_path, extras=4, limits=advertised)
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        client.fetch(URI).for_use()
    raw = (tmp_path / "requests.frames.jsonl").read_bytes().splitlines(keepends=True)[3:]
    assert len(raw) > 1
    assert all(len(line) <= advertised["max_message_bytes"] for line in raw)


def test_escaped_response_budget_splits_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Text expansion can require multiple frames even below the item count limit."""
    budget = 14000
    payload = b"\t\n" * 500
    monkeypatch.setattr("csp_sdk.client.stdio.MAX_MESSAGE_BYTES", budget)
    mode = fixture(tmp_path, extras=2, payload=payload)
    path = Path(mode.removeprefix("fixture:"))
    responses = json.loads(path.read_text())
    for name in ("content/0.md", "content/1.md"):
        responses["crafts/assets/fetch"][name] = {"asset": {"size": len(payload), "text": payload.decode()}}
    path.write_text(json.dumps(responses))
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        fetched = client.fetch(URI).for_use()
    assert fetched.files.get("content/0.md").content == payload
    raw_frames = (tmp_path / "requests.responses.jsonl").read_bytes().splitlines(keepends=True)
    expected_batches = 2
    assert len(raw_frames) == expected_batches
    assert all(len(raw) < budget for raw in raw_frames)
    assert b"\\t\\n" in b"".join(raw_frames)
    assert [item["result"] for raw in raw_frames for item in json.loads(raw)] == [
        {"asset": {"size": len(payload), "text": payload.decode()}}
    ] * expected_batches


def test_link_size_is_checked_before_download(tmp_path: Path) -> None:
    """An advertised size must match the verified manifest before fetching a URL."""
    mode = fixture(tmp_path, extras=1)
    path = Path(mode.removeprefix("fixture:"))
    responses = json.loads(path.read_text())
    responses["crafts/assets/fetch"]["content/0.md"] = {
        "asset": {"size": 3, "url": "https://storage.example/file"},
    }
    path.write_text(json.dumps(responses))
    download = Mock()

    with (
        connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState(), download=download) as client,
        pytest.raises(InvalidDataError, match="download size differs from the verified manifest"),
    ):
        client.fetch(URI)

    download.assert_not_called()


def test_full_rpc_retrieval_reuses_the_original_manifest_for_downloads(tmp_path: Path) -> None:
    """Inspector's full-revision adapter verifies linked attachments with one manifest request."""
    mode = fixture(tmp_path, extras=2)
    path = Path(mode.removeprefix("fixture:"))
    responses = json.loads(path.read_text())
    payload_paths = ("content/0.md", "content/1.md")
    for payload_path in payload_paths:
        responses["crafts/assets/fetch"][payload_path] = {
            "asset": {"size": 2, "url": "https://storage.example/file"},
        }
    path.write_text(json.dumps(responses))
    download = Mock(return_value=b"\x01\xff")

    with closing(StdioSession(registration(tmp_path, mode))) as session:
        result = RpcRetrieval(session, download=download).fetch(URI)

    assert result.files.get("content/0.md").content == b"\x01\xff"
    assert result.files.get("content/1.md").content == b"\x01\xff"
    assert download.call_count == len(payload_paths)
    assert [frame["params"]["path"] for frame in frames(tmp_path) if frame["method"] == "crafts/assets/fetch"] == [
        "content/0.md",
        "content/1.md",
    ]


def test_downloader_keeps_long_file_links_in_individual_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Valid download URLs remain usable when their aggregate replies would exceed a frame."""
    expected_downloads = 4
    mode = fixture(tmp_path, extras=expected_downloads)
    path = Path(mode.removeprefix("fixture:"))
    responses = json.loads(path.read_text())
    pinned = CraftUri(STORE, ID, responses["crafts/fetch"]["craft"]["revision"]["digest"])
    for number in range(expected_downloads):
        selected_path = f"content/{number}.md"
        responses["crafts/assets/fetch"][selected_path] = {
            "asset": {"size": 2, "url": f"https://storage.example/{number}?capability=" + "x" * 6000},
        }
    path.write_text(json.dumps(responses))
    monkeypatch.setattr("csp_sdk.client.transport.MAX_MESSAGE_BYTES", 16384)
    download = Mock(return_value=b"\x01\xff")
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState(), download=download) as client:
        revision = client.fetch(URI).for_use()
    assert revision.digest == pinned.digest
    assert download.call_count == expected_downloads
    sent = frames(tmp_path)
    assert all(isinstance(frame, dict) for frame in sent)
    assert all(
        frame["params"]["accept"] == ["text", "base64", "url"]
        for frame in sent
        if frame["method"] == "crafts/assets/fetch"
    )
