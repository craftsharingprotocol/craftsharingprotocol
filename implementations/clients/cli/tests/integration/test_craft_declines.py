"""Discovery preferences across the CLI, workspace, and protocol search."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from csp_sdk.model.identity import CraftUri, StoreUri

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.workflow.declines import set_declined
from csp.workspace import Workspace
from csp.workspace.declines import Decline
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import config_file, write_config
from tests.decline_helpers import DIGEST as DIGEST
from tests.decline_helpers import ID as ID
from tests.decline_helpers import NEXT as NEXT
from tests.decline_helpers import PINNED as PINNED
from tests.decline_helpers import URI as URI
from tests.decline_helpers import decline_path as decline_path
from tests.decline_helpers import entries as entries
from tests.decline_helpers import invoke as invoke
from tests.decline_helpers import runner as runner
from tests.decline_helpers import search as search
from tests.fakes import FixedClock


def test_offline_round_trip_is_idempotent_and_preserves_other_scopes(tmp_path: Path, monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Discovery preferences attempted backend I/O")

    monkeypatch.setattr("csp.workflow.publication.connect_store", forbidden)
    for target in (ID, DIGEST, DIGEST):
        result = invoke(tmp_path, "craft", "declines", "add", "--search", target)
        assert result.exit_code == 0, result.output
    assert set(entries(tmp_path)) == {ID, DIGEST}
    result = invoke(tmp_path, "craft", "declines", "remove", "--search", DIGEST)
    assert result.exit_code == 0, result.output
    assert "Other matching declines" in json.loads(result.stdout)["message"]
    assert set(entries(tmp_path)) == {ID}
    for _ in range(2):
        result = invoke(tmp_path, "craft", "declines", "remove", "--search", ID)
        assert result.exit_code == 0, result.output
    assert "was not declined" in result.stdout
    assert entries(tmp_path) == {}
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()


def test_allow_whole_craft_preserves_revision_declines(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    set_declined(ws, ID, declined=True, action="search")
    set_declined(ws, DIGEST, declined=True, action="search")
    assert "Other matching declines" in set_declined(ws, ID, declined=False, action="search")
    assert set(entries(tmp_path)) == {DIGEST}


def test_allow_absent_does_not_create_state(tmp_path: Path) -> None:
    assert invoke(tmp_path, "craft", "declines", "remove", "--search", ID).exit_code == 0
    assert not (tmp_path / "vault").exists()


def test_cli_records_optional_reason(tmp_path: Path) -> None:
    result = invoke(tmp_path, "craft", "declines", "add", "--search", DIGEST, "--reason", "Unsafe shell interpolation")
    assert result.exit_code == 0, result.output
    assert entries(tmp_path)[DIGEST].reason == "Unsafe shell interpolation"
    result = invoke(tmp_path, "craft", "declines", "remove", "--search", DIGEST)
    assert result.exit_code == 0, result.output
    assert DIGEST not in entries(tmp_path)


def test_decline_writes_quoted_utc_millisecond_timestamp(tmp_path: Path) -> None:
    moment = datetime(2026, 11, 4, 19, 20, 21, 123456, tzinfo=timezone(timedelta(hours=2)))
    ws = Workspace(root=tmp_path, clock=FixedClock(moment))
    set_declined(ws, ID, declined=True, action="search")
    document = yaml.safe_load(decline_path(tmp_path).read_text())
    assert document == {"at": "2026-11-04T17:20:21.123Z"}


def test_repeated_decline_preserves_timestamp_and_reason_without_writing(tmp_path: Path, monkeypatch) -> None:
    first = datetime(2026, 11, 4, 17, 30, tzinfo=timezone.utc)
    ws = Workspace(root=tmp_path, clock=FixedClock(first))
    set_declined(ws, DIGEST, declined=True, action="search", reason="Review a newer revision")
    later = Workspace(root=tmp_path, clock=FixedClock(first + timedelta(days=1)))
    with monkeypatch.context() as patch:

        def forbidden(*args, **kwargs):
            pytest.fail("An unchanged decline rewrote its timestamp or reason")

        patch.setattr("csp.workspace.providers.declines_fs.write_text_atomic", forbidden)
        set_declined(later, DIGEST, declined=True, action="search")
        set_declined(later, DIGEST, declined=True, action="search", reason="Review a newer revision")
    assert entries(tmp_path)[DIGEST].at == "2026-11-04T17:30:00.000Z"
    assert entries(tmp_path)[DIGEST].reason == "Review a newer revision"
    set_declined(later, DIGEST, declined=True, action="search", reason="Confirmed unsafe interpolation")
    assert entries(tmp_path)[DIGEST].at == "2026-11-04T17:30:00.000Z"
    assert entries(tmp_path)[DIGEST].reason == "Confirmed unsafe interpolation"


def test_existing_date_only_decline_retains_its_precision(tmp_path: Path) -> None:
    path = decline_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("at: '2026-04-20'\n")
    set_declined(Workspace(root=tmp_path), ID, declined=True, action="search", reason="Still irrelevant")
    assert yaml.safe_load(path.read_text()) == {
        "at": "2026-04-20",
        "reason": "Still irrelevant",
    }


@pytest.mark.parametrize("reason", ["", " \t\n", "a" * 2049])
def test_invalid_reason_leaves_existing_decline_unchanged(tmp_path: Path, reason: str) -> None:
    result = invoke(tmp_path, "craft", "declines", "add", "--search", ID, "--reason", "Keep this explanation")
    assert result.exit_code == 0, result.output
    path = decline_path(tmp_path)
    before = path.read_bytes()
    result = invoke(tmp_path, "craft", "declines", "add", "--search", ID, "--reason", reason)
    assert result.exit_code == 1, result.output
    assert path.read_bytes() == before


def test_reason_accepts_2048_characters(tmp_path: Path) -> None:
    result = invoke(tmp_path, "craft", "declines", "add", "--search", ID, "--reason", "a" * 2048)
    assert result.exit_code == 0, result.output
    assert entries(tmp_path)[ID].reason == "a" * 2048


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-11-04T17:30:00Z",
        "2026-11-04T17:30:00.000+00:00",
        "2026-11-04T17:30:00.000000Z",
        "2026-02-30T17:30:00.000Z",
        "2026-11-04T25:30:00.000Z",
        "2026-11-04T17:30:00.000Z\n",
    ],
)
def test_runtime_and_schema_reject_invalid_timestamps(stamp: str) -> None:
    from jsonschema import Draft202012Validator, FormatChecker

    from csp_cli_tools.schemas import workspace_schema

    document = {"at": stamp}
    with pytest.raises(ValueError):
        Decline.model_validate(document)
    checker = FormatChecker()

    @checker.checks("date-time", raises=ValueError)
    def valid_datetime(value: str) -> bool:
        datetime.fromisoformat(value)
        return True

    validator = Draft202012Validator(workspace_schema("decline"), format_checker=checker)
    assert list(validator.iter_errors(document))


def test_declines_preserve_source_trust_destinations_and_audits(tmp_path: Path) -> None:
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+demo://team/crafts"), source=True, trusted=True, destination=True)
    )
    assert invoke(tmp_path, "store", "destinations", "set-default", "csp+demo://team/crafts").exit_code == 0
    registry = config_file(tmp_path, "stores.yml")
    before = registry.read_bytes()
    for command in ("add", "remove"):
        assert invoke(tmp_path, "craft", "declines", command, "--search", DIGEST).exit_code == 0
        assert registry.read_bytes() == before
    assert not (tmp_path / "vault" / "data" / "craft-state").exists()


@pytest.mark.parametrize(
    "target",
    [
        "retry",
        URI,
        PINNED,
        "csp+demo://team/crafts",
        "csp+demo://team/crafts#retry",
        "sha256:abc1234",
        DIGEST.upper(),
        ID + "\n",
        DIGEST + "\n",
    ],
)
def test_invalid_target_does_not_write(tmp_path: Path, target: str) -> None:
    result = invoke(tmp_path, "craft", "declines", "add", "--search", target)
    assert result.exit_code == 1
    assert not (tmp_path / "vault").exists()


@pytest.mark.parametrize("data", ["[]", "false", "broken: [", "schema_version: 99", "at: []"])
@pytest.mark.parametrize("command", ["add", "remove"])
def test_corrupt_state_fails_without_overwrite(tmp_path: Path, data: str, command: str) -> None:
    path = decline_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(data)
    result = invoke(tmp_path, "craft", "declines", command, "--search", ID)
    assert result.exit_code == 1, result.output
    assert "Invalid decline" in json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert path.read_text() == data


@pytest.mark.parametrize("command", ["add", "remove", "list"])
@pytest.mark.parametrize(
    "content", [b"broken: [", b"declined_imports:\n  'csp+https://github.com/alice/*': {at: '2026-01-01'}\n"]
)
def test_legacy_import_decisions_are_untouched(tmp_path: Path, command: str, content: bytes) -> None:
    path = tmp_path / "vault" / "declined_imports.yml"
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    args = [] if command == "list" else [ID]
    assert invoke(tmp_path, "craft", "declines", command, "--search", *args).exit_code == 0
    assert path.read_bytes() == content
    assert set(entries(tmp_path)) == ({ID} if command == "add" else set())


@pytest.mark.parametrize("command", ["decline", "allow"])
def test_removed_commands_are_unavailable(tmp_path: Path, command: str) -> None:
    parent = runner.invoke(app, ["craft", "--help"])
    assert parent.exit_code == 0, parent.output
    assert command not in {line.split()[0] for line in parent.stdout.splitlines() if line.strip()}
    result = invoke(tmp_path, command, ID)
    assert result.exit_code == 2, result.output
    assert f"No such command '{command}'" in result.output
    assert not (tmp_path / "vault").exists()


def test_whole_craft_decline_covers_renames_and_new_revisions_across_stores(tmp_path: Path, search) -> None:
    assert invoke(tmp_path, "craft", "declines", "add", "--search", ID).exit_code == 0
    for digest, name in ((DIGEST, "retry"), (NEXT, "renamed")):
        search.update(digest=digest, name=name)
        result = invoke(tmp_path, "craft", "search", "retry")
        assert result.exit_code == 1, result.output
        report = json.loads(result.stdout)
        assert report["hits"] == []
        assert report["errors"] and report["skipped"]
    search["uri"] = f"csp+demo://other/crafts#{ID}"
    assert invoke(tmp_path, "craft", "search", "retry").exit_code == 1
    search["uri"] = "csp+demo://other/crafts#craft_00000000008008000000000000"
    assert invoke(tmp_path, "craft", "search", "retry").exit_code == 0


def test_digest_decline_allows_updates_but_remembers_rejected_bytes_across_stores(tmp_path: Path, search) -> None:
    assert invoke(tmp_path, "craft", "declines", "add", "--search", DIGEST).exit_code == 0
    for store in ("csp+demo://team/crafts", "csp+demo://other/crafts"):
        search["uri"] = f"{store}#{ID}"
        for digest, code in ((DIGEST, 1), (NEXT, 0), (DIGEST, 1)):
            search["digest"] = digest
            result = invoke(tmp_path, "craft", "search", "--include-content", "retry")
            assert result.exit_code == code, result.output
    assert invoke(tmp_path, "craft", "declines", "remove", "--search", DIGEST).exit_code == 0
    assert invoke(tmp_path, "craft", "search", "retry").exit_code == 0


def test_bad_declines_stop_search_before_backend_io(tmp_path: Path, search, monkeypatch) -> None:
    path = decline_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("at: []")

    def forbidden(*args, **kwargs):
        pytest.fail("Search ignored invalid discovery preferences")

    monkeypatch.setattr("csp.ops.federated_search.connect_backends", forbidden)
    result = invoke(tmp_path, "craft", "search", "retry")
    assert result.exit_code == 1
    assert "Could not load search declines" in result.output


@pytest.mark.parametrize("target", [ID, DIGEST])
def test_declines_reject_a_separate_version_token(target: str) -> None:
    with pytest.raises(ValueError, match="ref"):
        Decline.model_validate({"at": "2026-11-04", "ref": target})


def test_stdio_search_decline_and_direct_fetch(tmp_path: Path) -> None:
    """Use production RPC and GitHub code over simulated storage, without network access."""
    from csp.ops.verified_fetch import verified_fetch

    capture = tmp_path / "responses.jsonl"
    server = {
        "uri_prefixes": ["csp+https://"],
        "command": [
            sys.executable,
            str(Path(__file__).parents[1] / "fixtures" / "craft_rpc_peer.py"),
            str(capture),
            "update",
            "normal",
        ],
    }
    write_config(tmp_path, "servers.yml", yaml.safe_dump({"servers": {"github": server}}))
    assert invoke(tmp_path, "store", "sources", "add", "csp+https://github.com/alice/store").exit_code == 0
    before = invoke(tmp_path, "craft", "search", "Bound")
    assert before.exit_code == 0, before.output
    hit = json.loads(before.stdout)["hits"][0]
    pinned = f"{hit['uri']}@{hit['revision']}"
    assert invoke(tmp_path, "craft", "declines", "add", "--search", hit["revision"]).exit_code == 0
    default = invoke(tmp_path, "craft", "search", "Bound")
    assert default.exit_code == 1, default.output
    assert json.loads(default.stdout)["hits"] == []
    after = invoke(tmp_path, "craft", "search", "--store", "csp+https://github.com/alice/store", "Bound")
    assert after.exit_code == 1, after.output
    assert json.loads(after.stdout)["hits"] == []

    ws = Workspace(root=tmp_path)
    fetched = ws.fetched_fs_provider()
    direct = verified_fetch(
        ws.servers_fs_provider().load().servers,
        CraftUri.parse(pinned),
        state_root=fetched.directory / "index",
        fetched=fetched,
    )
    assert direct.errors == []
    assert direct.craft is not None
    assert direct.craft.for_use().metadata.name == "retry-helper"
    assert invoke(tmp_path, "craft", "declines", "remove", "--search", hit["revision"]).exit_code == 0
    assert invoke(tmp_path, "craft", "search", "Bound").exit_code == 0
    assert invoke(tmp_path, "store", "sources", "remove", "csp+https://github.com/alice/store").exit_code == 0
    captured = capture.read_bytes()
    assert invoke(tmp_path, "craft", "search", "Bound").exit_code == 1
    assert capture.read_bytes() == captured
    explicit = invoke(tmp_path, "craft", "search", "--store", "csp+https://github.com/alice/store", "Bound")
    assert explicit.exit_code == 0, explicit.output
