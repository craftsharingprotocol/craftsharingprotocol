"""Workspace schemas follow current file models and stay separate from the protocol."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from csp_sdk.model.identity import StoreUri
from jsonschema import Draft202012Validator, ValidationError
from pydantic import ValidationError as ModelValidationError

from csp.formats.store import StoreRegistration
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from csp_cli_tools.field_tables import DOCS_ROOT, PAGES
from csp_cli_tools.schemas import WORKSPACE_MODELS, generate_schemas, workspace_schema

CHECKED_IN_SCHEMAS = DOCS_ROOT / "schemas" / "workspace"

EXAMPLES = {
    "config": {
        "plugin": {"craft_hint": {"enabled": False}},
        "telemetry": {"enabled": False},
        "user_ids": {"github.com": "github.com/alice"},
    },
    "stores": {
        "schema_version": 4,
        "stores": {
            "csp+https://github.com/alice/work": {
                "source": True,
                "trusted": True,
            }
        },
    },
    "servers": {"servers": {"github": {"uri_prefixes": ["csp+https://"], "command": ["csp-backend-github", "serve"]}}},
    "audit_agent_reply": {
        "cleared": True,
        "findings": [
            {"file": "SKILL.md", "severity": "warning", "category": "pii", "description": "Check", "detail": "allowed"}
        ],
    },
    "auditors": {
        "schema_version": 1,
        "auditors": {"security": {"command": ["csp-auditor-security"], "version": "1", "timeout": 500}},
    },
    "auditor_request": {
        "schema_version": 1,
        "craft_path": "/example/csp/.scratch/audit/run-example/revision",
        "revision": "sha256:" + "a" * 64,
        "files": {
            "CRAFT.md": {"sha256": "b" * 64, "executable": False},
            "craft_manifest.json": {"sha256": "a" * 64, "executable": False},
        },
        "destinations": {
            "csp+https://github.com/alice/store": {
                "store_metadata_digest": "sha256:" + "c" * 64,
                "store_audience": {"scope": "public"},
            }
        },
    },
    "auditor_response": {
        "schema_version": 1,
        "cleared": False,
        "findings": [
            {
                "file": "CRAFT.md",
                "severity": "critical",
                "category": "company-policy",
                "description": "Deployment targets an unapproved destination.",
            }
        ],
        "message": "Company policy check blocked this craft.",
    },
    "audit_record": {
        "schema_version": 1,
        "audited_files": {"CRAFT.md": {"sha256": "b" * 64, "executable": False}},
        "auditors": [
            {
                "auditor": "security",
                "version": "1",
                "cleared": False,
                "findings": [
                    {"file": "CRAFT.md", "severity": "critical", "category": "secret", "description": "Token"}
                ],
                "message": "Blocked",
            }
        ],
        "destinations": {
            "csp+https://github.com/alice/store": {
                "store_metadata_digest": "sha256:" + "c" * 64,
                "store_audience": {"scope": "organization"},
            }
        },
    },
    "decline": {"at": "2026-11-05T01:00:00.000Z", "reason": "Keep private."},
    "craft_loaded": {
        "schema_version": 4,
        "event_id": "evt_003e4ed4c7c2413bafdf25d3bbc7442f",
        "timestamp": "2026-01-10T10:00:00.000Z",
        "event_name": "csp.craft.loaded",
        "attributes": {
            "csp.craft.uri": "csp+file:///crafts#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "csp.craft.id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
        },
    },
}


@pytest.mark.parametrize("name", EXAMPLES)
def test_current_workspace_documents_match_generated_schemas(name: str) -> None:
    model, _ = WORKSPACE_MODELS[name]
    record = model.model_validate(EXAMPLES[name])
    schema = workspace_schema(name)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    validator.validate(EXAMPLES[name])
    validator.validate(record.model_dump(mode="json", by_alias=True, exclude_none=True))
    assert schema == {
        "$schema": Draft202012Validator.META_SCHEMA["$id"],
        **model.model_json_schema(by_alias=True, mode="serialization"),
    }


def test_workspace_registry_covers_only_documented_workspace_files() -> None:
    assert set(WORKSPACE_MODELS) == set(EXAMPLES)
    for name, (_, page) in WORKSPACE_MODELS.items():
        assert (f"workspace/{page}", name) in PAGES
        source = DOCS_ROOT / "workspace" / page
        assert source.is_file()


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("csp.operation.name", "status"),
        ("csp.operation.success", False),
        ("gen_ai.skill.name", "csp-craft"),
        ("gen_ai.skill.resource.name", "SKILL.md"),
    ],
)
def test_craft_load_schema_and_runtime_reject_other_event_subjects(attribute: str, value: object) -> None:
    document = deepcopy(EXAMPLES["craft_loaded"])
    document["attributes"][attribute] = value
    with pytest.raises(ModelValidationError):
        WORKSPACE_MODELS["craft_loaded"][0].model_validate(document)
    with pytest.raises(ValidationError):
        Draft202012Validator(workspace_schema("craft_loaded")).validate(document)


def test_craft_load_schema_and_runtime_accept_optional_attribution() -> None:
    document = deepcopy(EXAMPLES["craft_loaded"])
    document["attributes"].update(
        {
            "csp.client.name": "mcp",
            "csp.agent_host.name": "claude-code",
            "gen_ai.conversation.id": "conversation",
            "enduser.pseudo.id": "analytics_0123456789abcdef0123456789abcdef",
        }
    )
    WORKSPACE_MODELS["craft_loaded"][0].model_validate(document)
    Draft202012Validator(workspace_schema("craft_loaded")).validate(document)


def test_stores_schema_uses_the_map_key_for_store_uris() -> None:
    schema = workspace_schema("stores")
    assert "schema_version" in schema["properties"]
    assert "schema-version" not in schema["properties"]
    assert "uri" not in schema["$defs"]["StoreEntry"]["properties"]


def test_store_configuration_writes_a_document_matching_the_published_schema(tmp_path: Path) -> None:
    provider = StoresFileSystemProvider(tmp_path)
    provider.configure(
        StoreRegistration(
            StoreUri("csp+https://github.com/acme/crafts"),
            alias="team",
            source=True,
            trusted=True,
            destination=True,
            default_destination=True,
        )
    )
    persisted = yaml.safe_load((tmp_path / "stores.yml").read_text())
    schema = json.loads((CHECKED_IN_SCHEMAS / "stores.schema.json").read_text())
    Draft202012Validator(schema).validate(persisted)
    assert persisted["schema_version"] == 4
    assert persisted["stores"]["csp+https://github.com/acme/crafts"]["default_destination"] is True


def test_schemas_preserve_runtime_extra_field_policies() -> None:
    config = {"plugin": {"future-feature": {"enabled": True}}}
    WORKSPACE_MODELS["config"][0].model_validate(config)
    Draft202012Validator(workspace_schema("config")).validate(config)
    audit = {"cleared": True, "future-field": "ignored"}
    WORKSPACE_MODELS["audit_agent_reply"][0].model_validate(audit)
    Draft202012Validator(workspace_schema("audit_agent_reply")).validate(audit)
    with pytest.raises(ValidationError):
        Draft202012Validator(workspace_schema("decline")).validate({"future-field": True})


@pytest.mark.parametrize(
    "server",
    [
        {"uri_prefixes": ["csp+https://"], "command": []},
        {"uri_prefixes": ["csp+https://"], "command": ["backend"], "timeout": 0},
    ],
)
def test_server_schema_rejects_invalid_command_and_timeout(server: dict) -> None:
    with pytest.raises(ValidationError):
        Draft202012Validator(workspace_schema("servers")).validate({"servers": {"example": server}})


def _auditor(**fields: object) -> dict:
    return {"schema_version": 1, "auditors": {"policy": {"command": ["bash", "policy.sh"], "version": "1", **fields}}}


def _finding(**fields: object) -> dict:
    finding = {"file": "CRAFT.md", "severity": "warning", "category": "policy", "description": "Check", **fields}
    return {"schema_version": 1, "cleared": True, "findings": [finding], "message": ""}


@pytest.mark.parametrize(
    "name,document",
    [
        ("auditors", {"schema_version": 1, "auditors": {}}),
        ("auditors", {"schema_version": 2, "auditors": _auditor()["auditors"]}),
        ("auditors", {"auditors": _auditor()["auditors"]}),
        ("auditors", {"schema_version": 1, "auditors": {"Policy": _auditor()["auditors"]["policy"]}}),
        ("auditors", _auditor(timeout=0)),
        ("auditors", _auditor(timeout="5")),
        ("auditors", _auditor(env=[])),
        ("auditors", _auditor(command=[])),
        ("auditors", _auditor(command=[""])),
        ("auditors", _auditor(version="")),
        ("auditor_request", {**EXAMPLES["auditor_request"], "revision": "a" * 64}),
        (
            "auditor_request",
            {**EXAMPLES["auditor_request"], "files": {"../x": {"sha256": "a" * 64, "executable": False}}},
        ),
        ("auditor_request", {**EXAMPLES["auditor_request"], "files": {}}),
        ("auditor_response", {**EXAMPLES["auditor_response"], "auditor": "security"}),
        ("auditor_response", {k: v for k, v in EXAMPLES["auditor_response"].items() if k != "message"}),
        ("auditor_response", _finding(severity="info")),
        ("auditor_response", _finding(file="/abs/CRAFT.md")),
        ("auditor_response", _finding(file="a\\b")),
        ("auditor_response", _finding(category="")),
    ],
)
def test_auditor_schemas_and_runtime_reject_the_same_documents(name: str, document: dict) -> None:
    with pytest.raises(ModelValidationError):
        WORKSPACE_MODELS[name][0].model_validate(document)
    with pytest.raises(ValidationError):
        Draft202012Validator(workspace_schema(name)).validate(document)


@pytest.mark.parametrize(
    "name,document",
    [
        ("auditors", _auditor()),
        ("auditors", _auditor(timeout=0.5)),
        ("auditor_response", _finding(severity="critical", file="scripts/run.sh")),
    ],
)
def test_auditor_schemas_and_runtime_accept_the_same_documents(name: str, document: dict) -> None:
    WORKSPACE_MODELS[name][0].model_validate(document)
    Draft202012Validator(workspace_schema(name)).validate(document)


def test_generation_is_stable_and_check_mode_does_not_write(tmp_path: Path) -> None:
    assert len(generate_schemas(tmp_path, check=True)) == len(WORKSPACE_MODELS)
    assert not list(tmp_path.iterdir())
    written = generate_schemas(tmp_path)
    first = {path.name: path.read_bytes() for path in written}
    assert {path.name: path.read_bytes() for path in generate_schemas(tmp_path)} == first
    assert generate_schemas(tmp_path, check=True) == []
    stale = tmp_path / "config.schema.json"
    stale.write_text("{}\n")
    assert generate_schemas(tmp_path, check=True) == [stale]
    assert json.loads(stale.read_text()) == {}


def test_checked_in_workspace_schemas_match_runtime_models() -> None:
    assert generate_schemas(CHECKED_IN_SCHEMAS, check=True) == []
    assert {path.stem for path in CHECKED_IN_SCHEMAS.glob("*.schema.json")} == {
        f"{name}.schema" for name in WORKSPACE_MODELS
    }
