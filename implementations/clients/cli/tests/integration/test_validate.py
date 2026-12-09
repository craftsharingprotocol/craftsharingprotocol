"""Offline validation through the SDK with streaming, located reports."""

import json
import sys

import pytest
import yaml
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.index import encode_index

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.workflow.document_validation import validate_file_store
from csp.workspace import Workspace
from csp.workspace.providers.craft_state_fs import CraftStateFileSystemProvider
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import write_config
from tests.validation_helpers import ID as ID
from tests.validation_helpers import REFERENCE as REFERENCE
from tests.validation_helpers import STAMP as STAMP
from tests.validation_helpers import draft as draft
from tests.validation_helpers import invoke as invoke
from tests.validation_helpers import records as records
from tests.validation_helpers import runner as runner
from tests.validation_helpers import scoped_preferences_path as scoped_preferences_path
from tests.validation_helpers import store_files as store_files
from tests.validation_helpers import stored as stored
from tests.validation_helpers import write_document as write_document


@pytest.mark.parametrize("file_target", [False, True])
def test_draft_is_valid_without_manifest_or_initialized_workspace(draft, file_target, monkeypatch):
    workspace = draft.parent / "empty-workspace"
    monkeypatch.setenv("CSP_WORKSPACE", str(workspace))
    target = draft / "CRAFT.md" if file_target else draft
    result = invoke(target)
    assert result.exit_code == 0, result.output
    assert records(result) == [
        {"event_type": "result", "input": str(target), "type": "craft", "status": "valid", "issues": []},
        {"event_type": "summary", "input": str(target), "status": "valid", "passed": 1, "failed": 0},
    ]
    assert not (draft / "craft_manifest.json").exists()
    assert not workspace.exists()


@pytest.mark.parametrize("file_target", [False, True])
@pytest.mark.parametrize(
    "raw,status,code",
    [
        ("gateway: 0", "valid", None),
        ("gateway: false", "valid", None),
        ("gateway: null", "invalid", "unresolved_preference"),
        ("other: secret-value", "invalid", "undeclared_preference"),
        ("gateway: [secret-value", "invalid", None),
        ("gateway: first\ngateway: secret-value", "invalid", None),
    ],
)
def test_local_craft_checks_companion_preferences(draft, file_target, raw, status, code):
    saved_preferences = draft / "preferences.yml"
    write_document(
        draft / "CRAFT.md",
        name="renamed-helper",
        preferences=[{"key": "gateway", "acquire": "Ask for the gateway"}],
    )
    saved_preferences.write_text(raw)
    result = invoke(draft / "CRAFT.md" if file_target else draft)
    assert result.exit_code == (0 if status == "valid" else 1), result.output
    craft, preferences, summary = records(result)
    assert craft["status"] == "valid"
    assert preferences["input"] == str(saved_preferences)
    assert preferences["type"] == "preferences"
    assert preferences["status"] == status
    assert summary["passed"] == (2 if status == "valid" else 1)
    assert summary["failed"] == (0 if status == "valid" else 1)
    if code:
        assert preferences["issues"][0]["code"] == code
    assert "secret-value" not in result.output
    assert saved_preferences.read_text() == raw


def test_craft_uses_explicit_workspace_before_environment(stored, scoped_preferences_path, tmp_path):
    _, store, _ = stored
    uri = CraftUri(store, ID)
    scoped_preferences_path(store).write_text("unknown: secret-value")
    explicit = tmp_path / "explicit-workspace"
    state = Workspace(root=explicit).vault.craft_state_fs_provider()
    state.write_preferences(uri, {})
    result = runner.invoke(app, ["--workspace", str(explicit), "--output", "json", "validate", str(uri)])
    assert result.exit_code == 0, result.output
    assert records(result)[1]["input"] == str(state.preferences_path(uri))


def test_unreadable_saved_preferences_are_incomplete(stored, scoped_preferences_path, monkeypatch):
    _, store, _ = stored
    uri = CraftUri(store, ID)
    saved_preferences = scoped_preferences_path(store)

    def denied(*_):
        raise PermissionError("preferences cannot be read")

    monkeypatch.setattr(CraftStateFileSystemProvider, "read_preferences_bytes", denied)
    result = invoke(str(uri))
    assert result.exit_code == 1
    craft, preferences, summary = records(result)
    assert craft["status"] == "valid"
    assert preferences["input"] == str(saved_preferences)
    assert preferences["status"] == summary["status"] == "incomplete"
    assert summary["passed"] == 1
    assert summary["failed"] == 0


def test_supporting_file_failure_still_checks_companion_preferences(draft):
    saved_preferences = draft / "preferences.yml"
    write_document(
        draft / "CRAFT.md",
        evidence=[{"summary": "Observed", "references": [{"type": "file", "value": "references/missing.txt"}]}],
    )
    saved_preferences.write_text("unknown: secret-value")
    result = invoke(draft)
    assert result.exit_code == 1
    craft, preferences, summary = records(result)
    assert craft["status"] == preferences["status"] == "invalid"
    assert preferences["issues"][0]["code"] == "undeclared_preference"
    assert summary["failed"] == 2


@pytest.mark.parametrize("entry", ["symlink", "fifo"])
def test_saved_preferences_reject_nonregular_files(stored, scoped_preferences_path, entry):
    import os

    root, store, _ = stored
    saved_preferences = scoped_preferences_path(store)
    if entry == "symlink":
        saved_preferences.symlink_to(root / "missing.yml")
    else:
        os.mkfifo(saved_preferences)
    result = invoke(str(CraftUri(store, ID)))
    assert result.exit_code == 1
    assert records(result)[1]["status"] == "incomplete"


def test_sdk_reports_multiple_fields_without_raw_values(draft):
    write_document(draft / "CRAFT.md", name="INVALID", description="")
    result = invoke(draft / "CRAFT.md")
    assert result.exit_code == 1
    findings = records(result)[0]["issues"]
    assert {issue["field"] for issue in findings} == {"name", "description"}
    assert all("input_value" not in issue["message"] for issue in findings)


def test_directory_checks_supporting_evidence_and_tokens(draft):
    write_document(
        draft / "CRAFT.md",
        evidence=[{"summary": "Observed output", "references": [{"type": "file", "value": "references/output.txt"}]}],
    )
    assert invoke(draft).exit_code == 1
    (draft / "references").mkdir()
    (draft / "references/output.txt").write_text("Observed output")
    assert invoke(draft).exit_code == 0
    write_document(draft / "CRAFT.md", body="Use {{csp_pref.gateway}}")
    assert records(invoke(draft))[0]["issues"][0]["code"] == "undeclared_preference"


@pytest.mark.parametrize("value", ["0", "false", "value"])
def test_directory_checks_local_preferences_outside_revision(draft, value):
    write_document(draft / "CRAFT.md", preferences=[{"key": "gateway", "acquire": "Ask the user for the gateway"}])
    (draft / "preferences.yml").write_text(f"gateway: {value}\n")
    result = invoke(draft)
    assert result.exit_code == 0, result.output
    assert [event.get("type") for event in records(result)[:-1]] == ["craft", "preferences"]
    assert records(result)[-1]["passed"] == 2


@pytest.mark.parametrize(
    "content,code", [("gateway: null", "unresolved_preference"), ("other: secret-value", "undeclared_preference")]
)
def test_preferences_reject_invalid_values_without_printing_them(draft, content, code):
    write_document(draft / "CRAFT.md", preferences=[{"key": "gateway", "acquire": "Ask the user for the gateway"}])
    preferences = draft / "preferences.yml"
    preferences.write_text(content)
    result = invoke(preferences)
    assert result.exit_code == 1
    assert records(result)[0]["issues"][0]["code"] == code
    assert "secret-value" not in result.output


def test_standalone_preferences_check_shape_without_a_companion(tmp_path):
    path = tmp_path / "preferences.yml"
    path.write_text("region: us-east-1\n")
    assert invoke(path).exit_code == 0
    path.write_text("region: [secret-value\n")
    result = invoke(path)
    assert result.exit_code == 1
    assert "secret-value" not in result.output


@pytest.mark.parametrize("mode", ["plain", "rich"])
def test_human_output_is_readable_and_escapes_markup(draft, mode, monkeypatch):
    # A narrower console can wrap the temporary path inside the asserted name.
    monkeypatch.setenv("COLUMNS", "1000")
    directory = draft.with_name("[bold]literal[/bold]".replace("/", "_"))
    draft.rename(directory)
    result = invoke(directory, mode)
    assert result.exit_code == 0, result.output
    assert "PASS" in result.output
    assert directory.name in result.output
    assert "1 passed, 0 failed" in result.output


def test_file_store_alias_validates_like_uri(stored, tmp_path):
    _, store, _ = stored
    ws = tmp_path / "workspace"
    StoresFileSystemProvider(ws / "vault" / "config").configure(StoreRegistration(store, alias="drafts"))
    prefix = ["--workspace", str(ws), "--output", "json", "validate"]

    by_uri = runner.invoke(app, [*prefix, str(store)])
    by_alias = runner.invoke(app, [*prefix, "drafts"])

    assert by_uri.exit_code == by_alias.exit_code == 0, by_alias.output
    assert records(by_uri)[:-1] == records(by_alias)[:-1]
    assert records(by_alias)[-1] == {**records(by_uri)[-1], "input": "drafts"}
    assert not (ws / "vault" / "config" / "servers.yml").exists()


def test_existing_path_takes_precedence_over_store_alias(draft, tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    monkeypatch.setenv("CSP_WORKSPACE", str(ws))
    monkeypatch.chdir(tmp_path)
    StoresFileSystemProvider(ws / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+https://github.com/alice/store"), alias=draft.name)
    )

    result = invoke(draft.name)

    assert result.exit_code == 0, result.output
    assert records(result)[0]["type"] == "craft"


def test_non_file_store_alias_has_same_validation_error_as_uri(tmp_path, monkeypatch):
    monkeypatch.setenv("CSP_WORKSPACE", str(tmp_path))
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+https://github.com/alice/store"), alias="team")
    )
    for target in ("team", "csp+https://github.com/alice/store"):
        result = invoke(target)
        assert result.exit_code == 2
        assert "only local file URIs are supported" in result.output


def test_file_store_alias_search_and_resolve_use_real_backend(stored, tmp_path):
    root, store, _ = stored
    (root / ".csp_store").chmod(0o700)
    index_path = root / ".csp_store/crafts" / ID / "craft_index.json"
    index = json.loads(index_path.read_bytes())
    for revision in index["revisions"].values():
        revision.pop("revoked")
    index_path.write_bytes(encode_index(index, store).raw)
    ws = tmp_path / "workspace"
    StoresFileSystemProvider(ws / "vault" / "config").configure(StoreRegistration(store, alias="drafts"))
    write_config(
        ws,
        "servers.yml",
        yaml.safe_dump(
            {
                "servers": {
                    "local": {
                        "uri_prefixes": ["csp+file://"],
                        "command": [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(root)],
                    }
                }
            }
        ),
    )
    prefix = ["--workspace", str(ws), "--output", "json"]
    for command in (
        ["store", "--server", "local", "resolve"],
        ["craft", "search", "--store"],
    ):
        suffix = ["retry"] if command[0] == "craft" else []
        by_uri = runner.invoke(app, [*prefix, *command, str(store), *suffix])
        by_alias = runner.invoke(app, [*prefix, *command, "drafts", *suffix])
        assert by_uri.exit_code == by_alias.exit_code == 0, f"{by_uri.output}\n{by_alias.output}"
        assert json.loads(by_uri.stdout) == json.loads(by_alias.stdout)


def test_store_checks_metadata_and_revoked_default_without_backend(stored, monkeypatch):
    root, store, _ = stored
    monkeypatch.setattr("csp.ops.backend_connection.connect_backends", lambda *_: pytest.fail("backend access"))
    result = invoke(str(store))
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    assert [event.get("type") for event in records(result)[:-1]] == ["store_metadata", "craft"]
    assert records(result)[-1]["passed"] == 2
    assert not (root / "vault" / "config" / "servers.yml").exists()


@pytest.mark.parametrize("target_type", ["store", "craft", "pinned"])
def test_file_uri_crafts_check_workspace_preferences(stored, scoped_preferences_path, target_type):
    _, store, revisions = stored
    saved_preferences = scoped_preferences_path(store)
    saved_preferences.write_text("unknown: secret-value")
    target = {
        "store": store,
        "craft": CraftUri(store, ID),
        "pinned": CraftUri(store, ID, revisions[0].digest),
    }[target_type]
    result = invoke(str(target))
    assert result.exit_code == 1, result.output
    events = records(result)
    preferences = events[-2]
    assert preferences["input"] == str(saved_preferences)
    assert preferences["type"] == "preferences"
    assert preferences["issues"][0]["code"] == "undeclared_preference"
    assert events[-1]["failed"] == 1
    assert "secret-value" not in result.output


@pytest.mark.parametrize("confirmed", [False, True])
def test_saved_preferences_use_pinned_revision_declarations(tmp_path, scoped_preferences_path, confirmed):
    store, revisions = store_files(tmp_path / "store", preference_keys=("gateway", None))
    saved_preferences = scoped_preferences_path(store)
    saved = {"value": False}
    if confirmed:
        saved["acquire"] = "Ask the user for the gateway"
    saved_preferences.write_text(yaml.safe_dump({"gateway": saved}))
    pinned = invoke(str(CraftUri(store, ID, revisions[0].digest)))
    assert pinned.exit_code == 0, pinned.output
    assert records(pinned)[-1]["passed"] == 2
    default = invoke(str(CraftUri(store, ID)))
    assert default.exit_code == int(not confirmed), default.output
    if confirmed:
        assert records(default)[-1]["passed"] == 2
    else:
        assert records(default)[1]["issues"][0]["code"] == "undeclared_preference"
    assert yaml.safe_load(saved_preferences.read_text()) == {"gateway": saved}


def test_pinned_revision_does_not_validate_another_revision(stored):
    root, store, revisions = stored
    default = root / ".csp_store/crafts" / ID / "revisions" / revisions[1].digest.removeprefix("sha256:")
    (default / "references/check.txt").write_text("Corrupt")
    assert invoke(str(CraftUri(store, ID, revisions[0].digest))).exit_code == 0
    result = invoke(str(CraftUri(store, ID)))
    assert result.exit_code == 1
    assert records(result)[0]["status"] == "invalid"


def test_store_streams_before_checking_crafts_and_detects_concurrent_edits(stored):
    root, store, _ = stored
    stream = validate_file_store(store)
    first = next(stream)
    assert first.type == "store_metadata"
    metadata = root / ".csp_store/csp_store.json"
    metadata.write_bytes(metadata.read_bytes() + b"\n")
    remaining = list(stream)
    assert remaining[-1].status == "incomplete"
    assert "changed" in remaining[-1].issues[0].message


def test_local_store_metadata_uses_sdk(stored):
    root, _, _ = stored
    path = root / ".csp_store/csp_store.json"
    assert invoke(path).exit_code == 0
    data = json.loads(path.read_text())
    data["unexpected"] = "bad"
    path.write_text(json.dumps(data))
    assert records(invoke(path))[0]["issues"][0]["field"] == "unexpected"


@pytest.mark.parametrize(
    "target",
    [
        "csp+https://github.com/alice/store",
        "https://example.com/store",
        "csp+file://remote/srv/store",
        "csp+file:///tmp/%2e%2e/store",
        "csp+file:///tmp/encoded%2Fseparator",
    ],
)
def test_unsupported_or_unsafe_uri_never_connects(target):
    result = invoke(target)
    assert result.exit_code != 0


@pytest.mark.parametrize("option", ["--store", "--kind", "--fix", "--strict", "--verbose", "--server"])
def test_removed_options_are_rejected(option):
    assert runner.invoke(app, ["validate", option]).exit_code == 2


def test_help_requires_target_and_puts_validate_before_schema():
    assert runner.invoke(app, ["validate"]).exit_code == 2
    help_result = runner.invoke(app, ["validate", "--help"])
    assert help_result.exit_code == 0
    assert "--server" not in help_result.output
    root = runner.invoke(app, ["--help"]).output
    inspection = root.split("INSPECTION COMMANDS\n")[1].split("OTHER COMMANDS\n")[0]
    assert inspection.index("validate") < inspection.index("schema")


def test_unreadable_file_is_incomplete(draft, monkeypatch):
    def denied(_path):
        raise PermissionError("file cannot be read")

    monkeypatch.setattr("csp.workflow.document_validation._read", denied)
    result = invoke(draft / "CRAFT.md")
    assert result.exit_code == 1
    summary = records(result)[-1]
    assert summary["status"] == "incomplete"
    assert summary["passed"] == summary["failed"] == 0


def test_store_empty_and_orphaned_indices_have_honest_coverage(stored):
    root, store, _ = stored
    index = root / ".csp_store/crafts" / ID / "craft_index.json"
    index.unlink()
    result = invoke(str(store))
    assert result.exit_code == 1
    events = records(result)
    assert events[-1]["status"] == "incomplete"
    assert events[-1]["failed"] == 1
    assert any(issue["code"] == "incomplete_store" for event in events[:-1] for issue in event["issues"])


def test_store_empty_has_one_metadata_result(tmp_path):
    root = tmp_path / "store"
    store, _ = store_files(root)
    import shutil

    shutil.rmtree(root / ".csp_store/crafts")
    result = invoke(str(store))
    assert result.exit_code == 0, result.output
    assert records(result)[-1] == {
        "event_type": "summary",
        "input": str(store),
        "status": "valid",
        "passed": 1,
        "failed": 0,
    }


@pytest.mark.parametrize("entry", ["symlink", "hardlink", "fifo"])
def test_store_rejects_unsafe_supporting_files(stored, entry):
    import os

    root, store, revisions = stored
    file = (
        root
        / ".csp_store/crafts"
        / ID
        / "revisions"
        / revisions[1].digest.removeprefix("sha256:")
        / "references/check.txt"
    )
    file.unlink()
    if entry == "symlink":
        file.symlink_to(root / ".csp_store/csp_store.json")
    elif entry == "hardlink":
        os.link(root / ".csp_store/csp_store.json", file)
    else:
        os.mkfifo(file)
    result = invoke(str(store))
    assert result.exit_code == 1
    assert records(result)[-1]["status"] != "valid"


def test_directory_does_not_repair_an_existing_manifest(draft):
    from csp.workspace.providers.craft_submission_fs import read_revision

    manifest = read_revision(draft).files.get("craft_manifest.json").content
    (draft / "craft_manifest.json").write_bytes(manifest)
    (draft / "CRAFT.md").write_bytes((draft / "CRAFT.md").read_bytes() + b"\nChanged")
    result = invoke(draft)
    assert result.exit_code == 1
    assert (draft / "craft_manifest.json").read_bytes() == manifest
