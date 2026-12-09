"""Browser and visual fixtures obey the same contracts as real backend responses."""

import json
import subprocess
from pathlib import Path

import pytest
from csp_sdk.backend import StoreSearchRequest, UriPrefixAddressing
from csp_sdk.backend.search import MetadataMatch
from csp_sdk.backend.validation import validate_search_result
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import MAX_BUNDLE_BYTES
from csp_sdk.rpc._requests import Publish, Search, Update
from csp_sdk.rpc.methods import READ_METHODS
from csp_sdk.rpc.wire import (
    decode_deletion,
    decode_fetch,
    decode_mutation,
    decode_resolve,
    decode_search,
    decode_store_search,
)
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

INSPECTOR = Path(__file__).resolve().parents[1]
ROOT = INSPECTOR.parents[1]
CONTRACT_PATH = ROOT / "specification/spec/openrpc-src.json"
CONTRACT = json.loads(CONTRACT_PATH.read_text())
FIXTURES = json.loads(
    subprocess.check_output(
        [
            "node",
            "--input-type=module",
            "-e",
            (
                'import assert from "node:assert/strict"; '
                'import {discovery, examples, result} from "./tests/support/fixtures.mjs"; '
                'import {responses} from "./src/csp_inspector/frontend/response-examples.js"; '
                'import {responseExamples} from "./tests/visual/fixtures.mjs"; '
                'assert.deepEqual(result("crafts/assets/fetch", examples["crafts/assets/fetch"]), '
                'responses["crafts/assets/fetch"]); '
                "console.log(JSON.stringify({discovery, examples, responses, responseExamples}));"
            ),
        ],
        cwd=INSPECTOR,
        text=True,
    )
)
RESPONSES = FIXTURES["responses"]
EXAMPLES = FIXTURES["examples"]
METHODS = {method["name"]: method for method in CONTRACT["methods"] if method["name"] != "rpc.discover"}
REGISTRY = Registry().with_resources(
    (path.as_uri(), Resource.from_contents(json.loads(path.read_text())))
    for path in (ROOT / "specification/spec/schemas").glob("*.schema.json")
)


def test_every_advertised_method_has_a_response_fixture() -> None:
    assert set(RESPONSES) == METHODS.keys()
    assert FIXTURES["discovery"]["max_file_bytes"] == MAX_BUNDLE_BYTES
    assert RESPONSES["stores/create"]["store"]["uri"] == EXAMPLES["stores/create"]["store_uri"]
    assert set(FIXTURES["discovery"]["read_methods"]) == READ_METHODS & set(FIXTURES["discovery"]["methods"])


@pytest.mark.parametrize(
    ("method", "result"),
    [pytest.param(method, result, id=method) for method, result in RESPONSES.items()]
    + [
        pytest.param(example["method"], example["result"], id=f"visual-{name}")
        for name, example in FIXTURES["responseExamples"].items()
    ],
)
def test_response_fixture_matches_openrpc(method: str, result: dict) -> None:
    result_schema = METHODS[method]["result"]["schema"]
    schema = {"$id": CONTRACT_PATH.as_uri(), "components": CONTRACT["components"], **result_schema}
    Draft202012Validator(schema, registry=REGISTRY, format_checker=FormatChecker()).validate(result)


def test_fetch_and_mutations_use_verified_example_files() -> None:
    uri = CraftUri.parse(EXAMPLES["crafts/fetch"]["craft_uri"])
    Publish.model_validate(EXAMPLES["crafts/publish"])
    files = Update.model_validate(EXAMPLES["crafts/update"]).revision.build().files
    decode_resolve(RESPONSES["stores/resolve"])
    fetched = decode_fetch(RESPONSES["crafts/fetch"], uri, lambda _uri, path: files.get(path))
    default_digest = fetched.index.default_revision_digest
    assert EXAMPLES["crafts/assets/fetch"]["craft_uri"] == str(CraftUri(uri.store, uri.id, default_digest))
    for method in (
        "crafts/publish",
        "crafts/update",
        "crafts/deprecate",
        "crafts/undeprecate",
        "crafts/revisions/revoke",
    ):
        result = decode_mutation(RESPONSES[method], uri)
        assert result.index.revisions[default_digest] == fetched.index.revisions[default_digest]
    deletion = decode_deletion(RESPONSES["crafts/delete"], uri)
    assert deletion.index.id == uri.id
    assert deletion.index.document() == RESPONSES["crafts/delete"]["craft"]["tombstone"]
    search = decode_search(RESPONSES["crafts/search"])
    validate_search_result(
        Search.model_validate(EXAMPLES["crafts/search"]).request(),
        search,
        addressing=UriPrefixAddressing(f"{uri.store.scheme}://"),
    )
    assert search.hits[0].craft.uri == uri
    for hit in search.hits:
        for match in hit.matches:
            assert isinstance(match, MetadataMatch)
            assert match.field == "name"
            assert match.text == hit.craft.name
    assert uri.store in tuple(
        hit.store_uri
        for hit in decode_store_search(
            RESPONSES["stores/search"],
            StoreSearchRequest(limit=100),
            addressing=UriPrefixAddressing(f"{uri.store.scheme}://"),
        )
    )
