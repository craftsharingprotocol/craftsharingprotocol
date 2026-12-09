"""Run portable CSP cases without manufacturing expected results in Python."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from csp_sdk.client import MemoryIndexState
from csp_sdk.model import check_history, parse_index, parse_metadata
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.documents import canonical_json, dump, load
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import (
    File,
    RevisionFiles,
    digest,
    inspect_manifest,
    verify_content,
    verify_revision,
)

ROOT = Path(os.environ["CSP_SPEC_ROOT"]).resolve() / "conformance"


def _bytes(value: dict[str, str]) -> bytes:
    if set(value) == {"source"}:
        path = (ROOT / value["source"]).resolve()
        assert path.is_relative_to(ROOT / "fixtures")
        return path.read_bytes()
    assert set(value) == {"hex"}
    return bytes.fromhex(value["hex"])


def _parse(data: dict[str, Any]) -> None:
    load(_bytes(data["bytes"]), "input", yaml_document=data["encoding"] == "yaml", limit=data["limit"])


def _metadata(data: dict[str, Any]) -> None:
    parse_metadata(_bytes(data["bytes"]))


def _metadata_history(data: dict[str, Any]) -> None:
    check_history(parse_metadata(dump(data["parent"])), parse_metadata(dump(data["child"])), data["parent_digest"])


def _revision(data: dict[str, Any]) -> None:
    files = RevisionFiles(
        tuple(File(item["path"], _bytes(item["bytes"]), item["executable"]) for item in data["files"])
    )
    verified = verify_revision(files, data["expected_digest"])
    assert verified.digest == data["expected_digest"]
    assert verified.files == files


def _content(data: dict[str, Any]) -> None:
    files = RevisionFiles(
        tuple(File(item["path"], _bytes(item["bytes"]), item["executable"]) for item in data["files"])
    )
    verify_content(files, data["expected_digest"])


def _history(data: dict[str, Any]) -> None:
    state = MemoryIndexState()
    store = StoreUri(data["store"])
    for document in data["entries"][:-1]:
        try:
            state.accept(store, parse_index(dump(document), store, data["id"]))
        except InvalidDataError as error:
            pytest.fail(f"invalid history setup: {error}")
    previous = state.get(store, data["id"])
    try:
        final = parse_index(dump(data["entries"][-1]), store, data["id"])
        state.accept(store, final)
    except InvalidDataError:
        assert state.get(store, data["id"]) == previous
        raise
    assert state.get(store, data["id"]) == final


def _index_digest(data: dict[str, Any]) -> None:
    index = parse_index(dump(data["index"]), StoreUri(data["store"]), data["id"])
    assert canonical_json(index.document()) == _bytes(data["expected_serialization"])
    if index.digest != data["expected_digest"]:
        raise InvalidDataError("index_digest", "digest differs from the conformance vector")


def _canonical_json(data: dict[str, Any]) -> None:
    assert canonical_json(data["value"]) == _bytes(data["expected_serialization"])


def _canonical_craft_document(data: dict[str, Any]) -> None:
    raw = encode_craft_document(data["metadata"], data["body"])
    assert raw == _bytes(data["expected_serialization"])
    header, body, _ = split_craft_document(raw)
    fields = load(header, "CRAFT.md", yaml_document=True)
    assert encode_craft_document(fields, body) == raw


def _manifest_diff(data: dict[str, Any]) -> None:
    previous, current = (
        inspect_manifest(File("craft_manifest.json", dump(data[key])), digest(dump(data[key])))
        for key in ("previous", "current")
    )
    assert current.changed_paths(previous) == tuple(data["expected_paths"])


OPERATIONS = {
    "canonical_json": _canonical_json,
    "canonical_craft_document": _canonical_craft_document,
    "manifest_diff": _manifest_diff,
    "index_digest": _index_digest,
    "parse_object": _parse,
    "metadata": _metadata,
    "metadata_history": _metadata_history,
    "revision": _revision,
    "content": _content,
    "index_history": _history,
}


def _cases() -> list[tuple[str, dict[str, Any]]]:
    cases = []
    for path in sorted((ROOT / "cases").rglob("*.json")):
        suite = json.loads(path.read_text(encoding="utf-8"))
        assert suite["format_version"] == 1
        assert suite["spec_version"] == "0.19.0"
        operation = suite["operation"]
        if operation == "schema":
            continue  # Structural cases run in the specification checks.
        if operation in {"deprecate_with_stale_digest", "publish_pinned_asset", "retry_update", "fetch_unpinned_asset"}:
            continue  # Requires a writable backend and runs in the backend conformance suite.
        assert operation in OPERATIONS, f"unsupported conformance operation: {operation}"
        cases.extend((operation, case) for case in suite["tests"])
    assert cases, "conformance cases are missing"
    return cases


CASES = _cases()


@pytest.mark.parametrize(("operation", "case"), CASES, ids=[f"{op}/{case['id']}" for op, case in CASES])
def test_portable_conformance(operation: str, case: dict[str, Any]) -> None:
    """Apply the operation's independent expected validity to the original input."""
    if case["valid"]:
        OPERATIONS[operation](case["input"])
    else:
        with pytest.raises((InvalidDataError, IntegrityError)):
            OPERATIONS[operation](case["input"])
