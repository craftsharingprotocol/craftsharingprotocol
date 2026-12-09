"""Independent lexical boundaries shared by runtime validation and advertised schemas."""

from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import ID, STAMP, STORE, URI, BackendStub, build_revision, response, valid_metadata
from jsonschema import Draft202012Validator
from pydantic import BaseModel, TypeAdapter
from unit.test_tag_contract import tag_contract_cases

from csp_sdk.backend import BackendOperations, UriPrefixAddressing
from csp_sdk.model._catalog import CraftSummarySchema
from csp_sdk.model._metadata import (
    CraftUriText,
    DateTime,
    Description,
    Digest,
    ExtensionKey,
    Kind,
    Metadata,
    Name,
    PinnedCraftUriText,
    StoreUriText,
    UnpinnedCraftUriText,
)
from csp_sdk.model._records import FilePath, IndexSchema, ManifestSchema, RevisionPublicationSchema
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import UserUri
from csp_sdk.model.index import parse_index
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, check_path, check_paths, inspect_manifest
from csp_sdk.model.store import _Store
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line

SELECTED = "sha256:" + "a" * 64
LONG_EXTENSION_DOMAIN = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 61])
LONG_EXTENSION_KEY = LONG_EXTENSION_DOMAIN + "/" + "Z" * 63
OVERLONG_EXTENSION_KEY = LONG_EXTENSION_DOMAIN + "d/x"
OVERLONG_LABEL_KEY = "a" * 64 + ".com/x"
DIGEST_KEYS = [SELECTED, "bad", "sha256:abc", SELECTED + "\n"]
EXTENSION_KEYS = [
    ("acme.com/tool", True),
    ("bad", False),
    ("acme.com/" + "x" * 64, False),
    (LONG_EXTENSION_KEY, True),
    (OVERLONG_EXTENSION_KEY, False),
    (OVERLONG_LABEL_KEY, False),
]
METADATA_COLLECTIONS = ["kinds", "applicability_contexts", "exclusion_contexts"]
CATALOG_COLLECTIONS = ["authors", "kinds"]
PATHS = [
    ("tools/run.sh", True),
    (".git/hooks/post-checkout", False),
    ("content/a:b", False),
    ("content/CoN.txt", False),
    ("content/COM¹.log", False),
    ("content/LPT9", False),
    ("content/trailing.", False),
    ("content/trailing ", False),
    ("content/a\u0085b", False),
    ("content/a\u202eb", False),
    ("content/a\u200bb", False),
    ("content/" + "a" * 255, True),
    ("content/" + "a" * 256, False),
    ("example.yml", True),
    ("content/SKILL.md", True),
    ("content/é.txt", True),
    ("content/.hidden", False),
    ("content/.../file", False),
    ("content/.\u2028", False),
    ("content/..\u2028", False),
    ("", False),
    ("/example.yml", False),
    ("../example.yml", False),
    ("content/../file", False),
    ("content/./file", False),
    ("content//file", False),
    ("content/", False),
    ("content\\file", False),
    ("content/line\nfile", False),
    ("content/line\rfile", False),
    ("content/null\x00file", False),
    ("content/delete\x7ffile", False),
    ("a\u2028/../file", False),
    ("a\u2029/./file", False),
    ("a\u2028//file", False),
    ("a\u2028/", False),
    ("a\u2028/b\\file", False),
]


def accepts(adapter: TypeAdapter, value: object) -> bool:
    """Observe actual validation rather than deriving expectations from its schema."""
    try:
        adapter.validate_python(value, strict=True)
    except (ValueError, TypeError):
        return False
    return True


SCALAR_CASES = [
    pytest.param(
        DateTime,
        [
            (STAMP, True),
            ("2024-02-29T00:00:00.123Z", True),
            ("2016-12-31T23:59:59.000Z", True),
            ("2016-12-31T23:59:60.000Z", False),
            ("yesterday", False),
            ("\uff12\uff10\uff12\uff16-09-21T13:07:00.000Z", False),
            (STAMP + "\n", False),
            ("2026-09-21T13:07:00Z", False),
            ("2026-09-21T13:07:00.1234Z", False),
            ("2026-09-21T13:07:00.000+00:00", False),
        ],
        id="datetime",
    ),
    pytest.param(
        UserUri,
        [
            ("github.com/alice", True),
            ("example.com/user.name", True),
            ("example.com/a\ufeff", True),
            ("alice", False),
            ("example.com/a/b", False),
            ("example.com/ a", False),
            ("example.com/a\x00", False),
            ("example.com/a\n", False),
            ("example.com/a\x85", False),
            ("example.com/a\u2028", False),
        ],
        id="user",
    ),
    pytest.param(
        Description,
        [
            ("Bound retries", True),
            ("tab\tseparated", True),
            ("", False),
            *((f"first{char}second", False) for char in "\n\v\f\r\x1c\x1d\x1e\x85\u2028\u2029"),
        ],
        id="description",
    ),
    pytest.param(
        Digest,
        [
            (SELECTED, True),
            ("sha256:abc", False),
            ("sha256:" + "A" * 64, False),
            (SELECTED + "0", False),
            (SELECTED + "\n", False),
        ],
        id="digest",
    ),
    pytest.param(
        Name,
        [
            ("retry-helper", True),
            ("tools__retry-helper", True),
            ("Bad_Name", False),
            ("retry_helper", False),
            ("retry--helper", False),
            ("retry-helper\n", False),
        ],
        id="name",
    ),
    pytest.param(
        ExtensionKey,
        [
            ("acme.com/Tool.v1", True),
            (LONG_EXTENSION_KEY, True),
            (OVERLONG_EXTENSION_KEY, False),
            (OVERLONG_LABEL_KEY, False),
            ("acme.com/" + "x" * 64, False),
            ("invalid", False),
            ("Acme.com/tool", False),
            ("acme.com/-tool", False),
            ("acme.com/tool\n", False),
        ],
        id="extension-key",
    ),
    pytest.param(
        Kind,
        [(value, True) for value in ("insight", "failure", "procedure", "intention", "note", "acme.com/custom")]
        + [
            (LONG_EXTENSION_KEY, True),
            (OVERLONG_EXTENSION_KEY, False),
            (OVERLONG_LABEL_KEY, False),
            ("unknown", False),
            ("procedure\n", False),
        ],
        id="kind",
    ),
    pytest.param(
        CraftUriText,
        [(str(URI), True), (str(URI) + "@" + SELECTED, True), (str(STORE), False), (str(URI) + "\n", False)],
        id="craft-address",
    ),
    pytest.param(
        PinnedCraftUriText,
        [(str(URI) + "@" + SELECTED, True), (str(URI), False), ("invalid-uri", False)],
        id="pinned-craft-address",
    ),
    pytest.param(
        UnpinnedCraftUriText,
        [(str(URI), True), (str(URI) + "@" + SELECTED, False), ("invalid-uri", False)],
        id="unpinned-craft-address",
    ),
    pytest.param(
        StoreUriText,
        [
            (str(STORE), True),
            ("csp+demo://one/two", True),
            ("csp+demo://one", False),
            ("csp+demo://one/two?query=x", False),
            (str(STORE) + "\n", False),
        ],
        id="store-address",
    ),
]


@pytest.mark.parametrize(("annotation", "values"), SCALAR_CASES)
def test_scalar_lexical_schema_parity(annotation: object, values: list[tuple[str, bool]]) -> None:
    """String grammars reject malformed values before resource-specific semantic checks."""
    adapter = TypeAdapter(annotation)
    validator = Draft202012Validator(adapter.json_schema())
    for value, expected in values:
        assert accepts(adapter, value) is expected, value
        assert validator.is_valid(value) is expected, value


def assert_model_parity(model: type[BaseModel], value: dict, *, valid: bool) -> None:
    """Compare an independently constructed document against both validation surfaces."""
    assert accepts(TypeAdapter(model), value) is valid
    assert Draft202012Validator(model.model_json_schema(by_alias=True)).is_valid(value) is valid


@pytest.mark.parametrize("field", METADATA_COLLECTIONS)
def test_metadata_string_collections_reject_duplicates(field: str) -> None:
    """Native schema uniqueness describes existing list validators."""
    document = valid_metadata()
    document[field] = ["procedure", "procedure"]
    assert_model_parity(Metadata, document, valid=False)


@pytest.mark.parametrize("key", DIGEST_KEYS)
def test_index_revision_key_schema(key: str) -> None:
    """An extra malformed revision key cannot hide behind a valid current selection."""
    document = response().index.document()
    document["revisions"][key] = {"published_at": STAMP, "by": "github.com/alice"}
    assert_model_parity(IndexSchema, document, valid=key == SELECTED)


@pytest.mark.parametrize(("key", "valid"), EXTENSION_KEYS)
def test_metadata_extension_key_schema(key: str, *, valid: bool) -> None:
    """Map key constraints are the shared extension key grammar and length limits."""
    document = valid_metadata()
    document["extensions"] = {key: {"allowed_audience": {"scope": "public"}, "value": "x"}}
    assert_model_parity(Metadata, document, valid=valid)


def summary_document() -> dict:
    """Describe one catalog entry without constructing it through production projections."""
    return {
        "default_revision_name": "retry-helper",
        "default_revision_digest": SELECTED,
        "updated_at": STAMP,
        "description": "Retry carefully",
        "authors": ["github.com/alice"],
        "kinds": ["procedure"],
        "applicability_contexts": ["Transient faults"],
        "default_revision_revoked": False,
    }


@pytest.mark.parametrize("field", CATALOG_COLLECTIONS)
def test_catalog_string_collections_reject_duplicates(field: str) -> None:
    """Catalog uniqueness matches its existing runtime validators."""
    document = summary_document()
    document[field] *= 2
    assert_model_parity(CraftSummarySchema, document, valid=False)


@pytest.mark.parametrize("value", [False, True, "false", 0, None])
def test_catalog_default_revocation_is_boolean(value: object) -> None:
    """Catalog revocation status rejects non-boolean values."""
    document = {**summary_document(), "default_revision_revoked": value}
    assert_model_parity(CraftSummarySchema, document, valid=isinstance(value, bool))


def test_canonical_index_rejects_legacy_name() -> None:
    """Canonical indexes reject the legacy name field."""
    document = response().index.document()
    document["name"] = "Bad_Name"
    assert_model_parity(IndexSchema, document, valid=False)


def test_index_revision_map_must_not_be_empty() -> None:
    """The selected revision requires a publication record."""
    document = response().index.document()
    document["revisions"] = {}
    assert not Draft202012Validator(IndexSchema.model_json_schema(by_alias=True)).is_valid(document)
    with pytest.raises(InvalidDataError):
        parse_index(dump(document), STORE, ID)


def test_manifest_omits_empty_assets() -> None:
    """An asset-free revision omits the asset inventory."""
    files, selected = build_revision(manifest_patch=lambda data: data.update(assets={}))
    document = {"csp_spec": "0.19.0", "craft_document": {"sha256": "a" * 64, "size": 0}, "assets": {}}
    assert not Draft202012Validator(ManifestSchema.model_json_schema(by_alias=True)).is_valid(document)
    with pytest.raises(InvalidDataError):
        inspect_manifest(files.get(CRAFT_MANIFEST_FILENAME), selected)


def test_publication_source_schema_requires_a_pinned_address() -> None:
    """The existing publication validator and its advertised source shape agree."""
    record = {"published_at": STAMP, "by": "github.com/alice", "source": str(URI)}
    assert_model_parity(RevisionPublicationSchema, record, valid=False)
    record["source"] += "@" + SELECTED
    assert_model_parity(RevisionPublicationSchema, record, valid=True)


def test_pinned_source_fault_keeps_its_index_diagnostic() -> None:
    """Scalar pinning validation preserves the enclosing index and RPC failure categories."""
    fetched = response()
    document = fetched.index.document()
    document["revisions"][fetched.index.default_revision_digest]["source"] = f"csp+https://github.com/other/store#{ID}"
    with pytest.raises(InvalidDataError) as error:
        parse_index(dump(document), STORE, ID)
    assert error.value.path == "craft_index.json"
    assert error.value.code == "invalid_data"
    invalid = replace(fetched, index=replace(fetched.index, raw=dump(document)))
    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=Mock(return_value=invalid), resolve=Mock()),
            addressing=UriPrefixAddressing("csp+https://"),
        )
    )
    result = dispatch_line(
        dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "crafts/fetch", "params": {"craft_uri": str(URI)}})
    )
    assert isinstance(result, dict)
    assert result["error"]["data"] == {"reason": "invalid_data", "resource": {"kind": "craft_index"}}


@pytest.mark.parametrize("pinned", [False, True])
def test_addressed_summary_is_unpinned(*, pinned: bool) -> None:
    """A summary carries its Craft's unpinned address."""
    document = {**summary_document(), "id": ID, "uri": str(URI) + ("@" + SELECTED if pinned else "")}
    if pinned:
        with pytest.raises(InvalidDataError):
            parse_summary(dump(document))
    else:
        assert parse_summary(dump(document)).uri == URI


def test_store_schema_advertises_its_lexical_address() -> None:
    """Canonical identity binding remains separate from the address grammar."""
    document = {
        "csp_spec": "0.19.0",
        "uri": str(STORE),
        "name": "store",
        "description": "Testing",
        "guidelines": "Reviewed",
        "tags": [],
        "curator": {"uri": "github.com/alice"},
    }
    assert_model_parity(_Store, document, valid=True)
    document["uri"] = "invalid-uri"
    assert_model_parity(_Store, document, valid=False)


@pytest.mark.parametrize(("path", "valid"), PATHS)
def test_bundle_path_and_manifest_key_schemas(path: str, *, valid: bool) -> None:
    """Manifest property names enforce the same lexical path boundaries as bundle inputs."""
    adapter = TypeAdapter(FilePath)
    assert accepts(adapter, path) is valid
    assert Draft202012Validator(adapter.json_schema()).is_valid(path) is valid
    document = {
        "csp_spec": "0.19.0",
        "craft_document": {"sha256": "a" * 64, "size": 0},
        "assets": {path: {"sha256": "a" * 64, "size": 0, "media_type": "text/plain", "executable": False}},
    }
    assert Draft202012Validator(ManifestSchema.model_json_schema(by_alias=True)).is_valid(document) is (
        valid and "/" in path
    )
    if valid:
        check_path(path)
    else:
        with pytest.raises(InvalidDataError):
            check_path(path)


def test_manifest_path_fault_keeps_its_file_diagnostic() -> None:
    """Manifest validation reports the offending path through inspection and RPC retrieval."""
    path = "content/../bad"
    files, selected = build_revision(extra=(File(path, b"bad"),))
    with pytest.raises(InvalidDataError) as error:
        inspect_manifest(files.get(CRAFT_MANIFEST_FILENAME), selected)
    assert error.value.path == path
    assert error.value.code == "invalid_data"
    fetched = replace(response(), files=files)
    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=Mock(return_value=fetched), resolve=Mock()),
            addressing=UriPrefixAddressing("csp+https://"),
        )
    )
    result = dispatch_line(
        dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "crafts/fetch", "params": {"craft_uri": str(URI)}})
    )
    assert isinstance(result, dict)
    assert result["error"]["data"] == {
        "reason": "invalid_data",
        "resource": {"kind": "craft_manifest", "path": "craft_manifest.json"},
    }


def test_semantic_checks_remain_runtime_responsibilities() -> None:
    """Lexical schemas do not claim calendar, Unicode normalization, or collection collision enforcement."""
    invalid_date = "2026-02-30T00:00:00.000Z"
    assert Draft202012Validator(TypeAdapter(DateTime).json_schema()).is_valid(invalid_date)
    assert not accepts(TypeAdapter(DateTime), invalid_date)
    decomposed = "content/cafe\u0301.txt"
    assert Draft202012Validator(TypeAdapter(FilePath).json_schema()).is_valid(decomposed)
    assert not accepts(TypeAdapter(FilePath), decomposed)
    with pytest.raises(InvalidDataError):
        check_path(decomposed)
    with pytest.raises(InvalidDataError):
        check_paths(["content/Name", "content/name"])


def test_schema_annotations_preserve_existing_metadata_constraints() -> None:
    """Adding namespace schemas must retain bounds on the surrounding metadata fields."""
    document = valid_metadata()
    invalid = deepcopy(document)
    invalid["applicability_contexts"] = ["x" * 513]
    assert_model_parity(Metadata, invalid, valid=False)
    invalid = deepcopy(document)
    invalid["kinds"] = []
    assert_model_parity(Metadata, invalid, valid=False)


def model_schema_cases() -> list[dict]:
    """Export independent vectors and their committed protocol schema counterparts."""
    cases = tag_contract_cases()
    catalog_item = "schemas/crafts_catalog.schema.json#/$defs/CraftSummary"
    scalar_refs = {
        "datetime": "openrpc-src.json#/components/schemas/IndexUpdatedAt",
        "user": "openrpc-src.json#/components/schemas/UserUri",
        "digest": "schemas/integrity_manifest.schema.json#/$defs/Digest",
        "description": "schemas/craft_metadata.schema.json#/properties/description",
        "name": catalog_item + "/properties/default_revision_name",
        "kind": "schemas/craft_metadata.schema.json#/properties/kinds/items",
        "craft-address": "openrpc-src.json#/components/schemas/CraftUri",
        "pinned-craft-address": "openrpc-src.json#/components/schemas/PinnedCraftUri",
        "unpinned-craft-address": "schemas/common.schema.json#/$defs/UnpinnedCraftUri",
        "store-address": "openrpc-src.json#/components/schemas/StoreUri",
    }
    for case in SCALAR_CASES:
        annotation, values = case.values
        schema = TypeAdapter(annotation).json_schema()
        counterpart = {"specRef": scalar_refs[case.id]} if case.id in scalar_refs else {}
        cases.extend({"schema": schema, "value": value, "valid": valid, **counterpart} for value, valid in values)
    schema = TypeAdapter(FilePath).json_schema()
    cases.extend(
        {
            "schema": schema,
            "value": value,
            "valid": valid,
            "specRef": "schemas/integrity_manifest.schema.json#/$defs/FilePath",
        }
        for value, valid in PATHS
    )
    for field in METADATA_COLLECTIONS:
        document = valid_metadata()
        document[field] = ["procedure", "procedure"]
        cases.append(
            {
                "schema": Metadata.model_json_schema(by_alias=True),
                "value": document,
                "valid": False,
                "specRef": catalog_item + "/properties/" + field,
                "specValue": document[field],
            }
        )
    for field in CATALOG_COLLECTIONS:
        document = summary_document()
        document[field] *= 2
        cases.append(
            {
                "schema": CraftSummarySchema.model_json_schema(by_alias=True),
                "value": document,
                "valid": False,
                "specRef": catalog_item,
            }
        )
    for key in DIGEST_KEYS:
        document = response().index.document()
        document["revisions"][key] = {"published_at": STAMP, "by": "github.com/alice"}
        cases.append(
            {
                "schema": IndexSchema.model_json_schema(by_alias=True),
                "value": document,
                "valid": key == SELECTED,
                "specRef": "schemas/craft_index.schema.json",
            }
        )
    for value in (False, True, "false", 0, None):
        cases.append(
            {
                "schema": CraftSummarySchema.model_json_schema(by_alias=True),
                "value": {**summary_document(), "default_revision_revoked": value},
                "valid": isinstance(value, bool),
                "specRef": catalog_item,
            }
        )
    document = summary_document()
    del document["default_revision_revoked"]
    cases.append(
        {
            "schema": CraftSummarySchema.model_json_schema(by_alias=True),
            "value": document,
            "valid": False,
            "specRef": catalog_item,
        }
    )
    for key, valid in EXTENSION_KEYS:
        document = valid_metadata()
        document["extensions"] = {key: {"allowed_audience": {"scope": "public"}, "value": "x"}}
        cases.append({"schema": Metadata.model_json_schema(by_alias=True), "value": document, "valid": valid})
    document = response().index.document()
    document["revisions"] = {}
    cases.append(
        {
            "schema": IndexSchema.model_json_schema(by_alias=True),
            "value": document,
            "valid": False,
            "specRef": "schemas/craft_index.schema.json",
        }
    )
    document = response().index.document()
    document["name"] = "Bad_Name"
    cases.append(
        {
            "schema": IndexSchema.model_json_schema(by_alias=True),
            "value": document,
            "valid": False,
            "specRef": "schemas/craft_index.schema.json",
        }
    )
    cases.append(
        {
            "schema": ManifestSchema.model_json_schema(by_alias=True),
            "value": {"csp_spec": "0.19.0", "craft_document": {"sha256": "a" * 64, "size": 0}, "assets": {}},
            "valid": False,
            "specRef": "schemas/craft_manifest.schema.json",
        }
    )
    for path, valid in PATHS:
        document = {
            "csp_spec": "0.19.0",
            "craft_document": {"sha256": "a" * 64, "size": 0},
            "assets": {path: {"sha256": "a" * 64, "size": 0, "media_type": "text/plain", "executable": False}},
        }
        cases.append(
            {
                "schema": ManifestSchema.model_json_schema(by_alias=True),
                "value": document,
                "valid": valid and "/" in path,
                "specRef": "schemas/craft_manifest.schema.json",
            }
        )
    return cases


@pytest.mark.parametrize(("path", "valid"), [("refs/" + "é" * 127, True), ("refs/" + "é" * 128, False)])
def test_portable_path_limits_measure_utf8_bytes(path: str, *, valid: bool) -> None:
    """A multibyte filename must fit the same byte budget as an ASCII filename."""
    assert accepts(TypeAdapter(FilePath), path) is valid
