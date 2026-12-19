"""Real CLI commands and SDK stdio clients against production GitHub operations."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.store import store_metadata_digest
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.ops.results import RETRY_NOTE
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import config_file, write_config

STORE = "csp+https://github.com/alice/store"
runner = CliRunner()


@pytest.fixture
def peer(tmp_path: Path):
    def configure(mode: str = "normal"):
        capture = tmp_path / "responses.jsonl"
        server = {
            "uri_prefixes": ["csp+https://"],
            "command": [
                sys.executable,
                str(Path(__file__).parents[1] / "fixtures" / "store_rpc_peer.py"),
                str(capture),
                mode,
            ],
        }
        write_config(tmp_path, "servers.yml", yaml.safe_dump({"servers": {"github": server}}))
        return capture

    return configure


def invoke(tmp_path: Path, *command: str):
    return runner.invoke(app, ["--workspace", str(tmp_path), "--output", "json", "store", *command])


def metadata(uri: str = STORE, description: str = "Testing") -> dict:
    return {
        "csp_spec": "0.19.0",
        "uri": uri,
        "name": "store",
        "description": description,
        "guidelines": "Reviewed content only",
        "tags": [],
        "curator": {"uri": "github.com/alice"},
    }


def test_resolve_preserves_exact_metadata_for_conditional_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager
    from types import SimpleNamespace

    from csp_sdk.backend import ResolveResult

    value = metadata(description="line\x1b[2J\u202e" + "x" * 2000)
    raw = json.dumps(value).encode()
    resolved = ResolveResult(raw)

    @contextmanager
    def client(*args):
        yield SimpleNamespace(store_resolver=SimpleNamespace(resolve=lambda _: resolved))

    monkeypatch.setattr("csp.commands.stores_cmd._client", client)
    result = invoke(tmp_path, "resolve", STORE)
    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)["store"]
    assert shown["metadata"] == value
    assert shown["metadata_digest"] == store_metadata_digest(raw)
    assert "\x1b" not in result.stdout and "\u202e" not in result.stdout
    assert "\\u001b" in result.stdout and "\\u202e" in result.stdout


def inputs(tmp_path: Path, uri: str = STORE) -> tuple[Path, bytes, Path]:
    raw = json.dumps(metadata(uri, "Reviewed update"), indent=3).encode() + b"\n"
    submitted = tmp_path / "csp_store.json"
    submitted.write_bytes(raw)
    expected = tmp_path / "expected.json"
    expected.write_text(
        json.dumps({"store": {"metadata_digest": store_metadata_digest(json.dumps(metadata(uri)).encode())}})
    )
    return submitted, raw, expected


def snapshots(capture: Path) -> list[dict]:
    return [json.loads(line) for line in capture.read_text().splitlines()]


@pytest.mark.parametrize("options", [(), ("--server", "missing")])
def test_local_configuration_stays_offline_with_remote_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: tuple[str, ...]
) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Local configuration attempted to load or connect a remote backend")

    monkeypatch.setattr("csp.commands.stores_cmd.connect_backends", forbidden)
    monkeypatch.setattr("csp.workspace.providers.servers_fs.ServersFileSystemProvider.load", forbidden)
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(
            StoreUri("csp+custom://acme/crafts"), alias="team", source=True, trusted=True, destination=True
        )
    )
    commands = [
        ("destinations", "set-default", "team"),
        ("sources", "untrust", "team"),
        ("sources", "trust", "team"),
        ("sources", "remove", "team"),
        ("destinations", "list"),
        ("destinations", "remove", "team"),
        ("sources", "list"),
    ]
    for command in commands:
        result = invoke(tmp_path, *options, *command)
        assert result.exit_code == 0, f"{command}: {result.output} {result.exception}"
    result = invoke(tmp_path, *options, "list")
    assert json.loads(result.stdout) == {
        "stores": [
            {
                "uri": "csp+custom://acme/crafts",
                "alias": "team",
                "source": False,
                "trusted": False,
                "destination": False,
                "default_destination": False,
            }
        ]
    }
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()
    assert not (tmp_path / "stores").exists()


@pytest.mark.parametrize("group", ["sources", "destinations"])
@pytest.mark.parametrize("explicit", [False, True])
def test_add_resolves_through_selected_backend_before_registering(
    tmp_path: Path, peer, group: str, explicit: bool
) -> None:
    capture = peer()
    servers = yaml.safe_load((config_file(tmp_path, "servers.yml")).read_text())
    servers["servers"]["selected"] = servers["servers"].pop("github")
    servers["servers"]["unrelated"] = {"uri_prefixes": ["csp+other://"], "command": ["missing-csp-backend"]}
    write_config(tmp_path, "servers.yml", yaml.safe_dump(servers))
    options = ("--server", "selected") if explicit else ()
    result = invoke(tmp_path, *options, group, "add", STORE, "--alias", "mine")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["uri"] == STORE
    assert snapshots(capture)[-1]["response"]["result"]["store"]["metadata"]["uri"] == STORE
    saved = yaml.safe_load((config_file(tmp_path, "stores.yml")).read_text())["stores"][STORE]
    assert saved["source" if group == "sources" else "destination"] is True
    assert not (tmp_path / "stores").exists()


@pytest.mark.parametrize("group", ["sources", "destinations"])
@pytest.mark.parametrize(
    ("mode", "target", "code"),
    [
        ("normal", "csp+https://github.com/alice/missing", "NotFound"),
        ("invalid-metadata", STORE, "InvalidStoredData"),
        ("mismatched-metadata", STORE, "InvalidStoredData"),
        ("normal", "csp+demo://alice/store", "UnsupportedScheme"),
        ("unavailable", STORE, "Unavailable"),
        ("permission", STORE, "PermissionDenied"),
    ],
)
@pytest.mark.parametrize("existing", [False, True])
def test_failed_resolution_does_not_change_registry(
    tmp_path: Path, peer, group: str, mode: str, target: str, code: str, existing: bool
) -> None:
    peer(mode)
    path = config_file(tmp_path, "stores.yml")
    if existing:
        StoresFileSystemProvider(path.parent).configure(StoreRegistration(StoreUri(target), alias="mine"))
    before = path.read_bytes() if existing else None
    result = invoke(tmp_path, group, "add", "mine" if existing else target, "--alias", "renamed")
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["error"]["code"] == code
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize("group", ["sources", "destinations"])
def test_add_requires_a_configured_backend(tmp_path: Path, group: str) -> None:
    result = invoke(tmp_path, group, "add", STORE)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["reason"] == "backend_scope_mismatch"
    assert result.stderr == ""
    assert not (tmp_path / "vault" / "config" / "stores.yml").exists()


def test_store_help_exposes_local_and_remote_operations(tmp_path: Path) -> None:
    root = invoke(tmp_path, "--help")
    assert root.exit_code == 0, root.output
    for command in ("list", "sources", "destinations", "search", "resolve", "create", "update"):
        assert command in root.stdout
        result = invoke(tmp_path, command, "--help")
        assert result.exit_code == 0, f"{command}: {result.output}"
        if command == "search":
            assert "--store-uri-prefix" in result.stdout
            assert "--prefix" not in result.stdout
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()
    assert not (tmp_path / "vault").exists()


def test_search_and_resolve(tmp_path: Path, peer) -> None:
    peer()
    result = invoke(tmp_path, "search", "--store-uri-prefix", "csp+https://github.com/alice/", "--limit", "1")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"hits": [{"store": {"uri": STORE}}]}
    result = invoke(tmp_path, "resolve", "csp+https://GitHub.com/Alice/Store")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "store": {
            "metadata": metadata(),
            "metadata_digest": store_metadata_digest(json.dumps(metadata()).encode()),
            "audience": {"scope": "personal"},
            "browser_url": "https://github.com/alice/store",
        },
    }
    assert not (tmp_path / "vault" / "config" / "stores.yml").exists()
    assert not (tmp_path / "stores").exists()


@pytest.mark.parametrize(
    ("query", "field", "text"),
    [
        ("TESTING", "description", "Testing"),
        ("reviewed content", "guidelines", "Reviewed content only"),
        ("missing", None, None),
    ],
)
def test_store_metadata_search(tmp_path: Path, peer, query: str, field: str | None, text: str | None) -> None:
    peer()
    result = invoke(tmp_path, "search", query, "--store-uri-prefix", "csp+https://github.com/alice/", "--limit", "1")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "hits": [{"store": {"uri": STORE}, "match": {"field": field, "text": text}}] if field else []
    }
    removed = invoke(tmp_path, "discover")
    assert removed.exit_code != 0
    assert "No such command" in removed.output


@pytest.mark.parametrize(
    ("owner", "visibility"),
    [("alice", "private"), ("alice", "public"), ("acme", "private"), ("acme", "public"), ("acme", "internal")],
)
def test_creation_preserves_metadata_and_visibility(tmp_path: Path, peer, owner: str, visibility: str) -> None:
    capture = peer()
    uri = f"csp+https://github.com/{owner}/new-store"
    submitted, raw, _ = inputs(tmp_path, uri)
    scope = (
        "shared"
        if owner == "acme" and visibility == "private"
        else {"private": "personal", "internal": "organization", "public": "public"}[visibility]
    )
    result = invoke(
        tmp_path,
        "create",
        uri,
        "--metadata",
        str(submitted),
        "--audience-scope",
        scope,
    )
    assert result.exit_code == 0, result.output
    state = snapshots(capture)[-1]
    assert (
        json.loads(result.stdout)
        == state["response"]["result"]
        == {
            "store": {
                "uri": uri,
                "metadata_digest": store_metadata_digest(raw),
                "audience": {"scope": scope},
                "browser_url": f"https://github.com/{owner}/new-store",
            },
        }
    )
    assert json.loads(state["metadata"][f"{owner}/new-store"]) == json.loads(raw)
    creates = [(path, body) for path, method, body in state["calls"] if method == "POST" and path.endswith("repos")]
    endpoint = "user/repos" if owner == "alice" else "orgs/acme/repos"
    expected = {"private": visibility == "private"} if owner == "alice" else {"visibility": visibility}
    assert creates == [(endpoint, {"name": "new-store", "auto_init": True, **expected})]


@pytest.mark.parametrize("reviewed_from", ["resolve", "create", "update"])
def test_update_uses_saved_digest_and_returns_verified_committed_digest(
    tmp_path: Path, peer, reviewed_from: str
) -> None:
    capture = peer()
    if reviewed_from == "resolve":
        reviewed = invoke(tmp_path, "resolve", STORE)
    else:
        submitted, _, expected = inputs(tmp_path)
        submitted.write_text(json.dumps(metadata()))
        args = ["--metadata", str(submitted)]
        if reviewed_from == "update":
            args += ["--expected", str(expected)]
        reviewed = invoke(tmp_path, reviewed_from, STORE, *args)
    assert reviewed.exit_code == 0, reviewed.output
    submitted, raw, expected = inputs(tmp_path)
    expected.write_text(reviewed.stdout)
    result = invoke(tmp_path, "update", STORE, "--metadata", str(submitted), "--expected", str(expected))
    assert result.exit_code == 0, result.output
    state = snapshots(capture)[-1]
    assert (
        json.loads(result.stdout)
        == state["response"]["result"]
        == {
            "store": {"metadata_digest": store_metadata_digest(raw)},
        }
    )
    assert json.loads(state["metadata"]["alice/store"]) == json.loads(raw)


def test_stale_precondition_does_not_write(tmp_path: Path, peer) -> None:
    capture = peer()
    submitted, _, expected = inputs(tmp_path)
    reviewed = json.loads(expected.read_text())
    stale_metadata = json.dumps(metadata(description="Stale review")).encode()
    reviewed["store"]["metadata_digest"] = store_metadata_digest(stale_metadata)
    expected.write_text(json.dumps(reviewed))
    result = invoke(tmp_path, "update", STORE, "--metadata", str(submitted), "--expected", str(expected))
    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "PreconditionFailed"
    assert "notes" not in json.loads(result.stdout)
    state = snapshots(capture)[-1]
    assert json.loads(state["metadata"]["alice/store"]) == metadata()
    assert all(
        method == "GET" or (path == "graphql" and "mutation" not in body["query"])
        for path, method, body in state["calls"]
    )


def test_retryable_update_failure_is_not_retried_and_says_resending_is_safe(tmp_path: Path, peer) -> None:
    capture = peer("uncertain")
    submitted, _, expected = inputs(tmp_path)
    result = invoke(tmp_path, "update", STORE, "--metadata", str(submitted), "--expected", str(expected))
    assert result.exit_code == 1
    value = json.loads(result.stdout)
    assert value["error"]["code"] == "Unavailable"
    assert value["notes"] == [f"Attempted: {STORE}. {RETRY_NOTE}"]
    discovery, resolved, failed = snapshots(capture)
    assert "methods" in discovery["response"]["result"]
    assert resolved["response"]["result"]["store"]["metadata"]["uri"] == STORE
    assert failed["response"]["error"]["message"] == "unavailable"


def test_retryable_update_failure_is_explained_in_plain_output(tmp_path: Path, peer) -> None:
    peer("uncertain")
    submitted, _, expected = inputs(tmp_path)
    args = ["--workspace", str(tmp_path), "store", "update", STORE]
    result = runner.invoke(app, [*args, "--metadata", str(submitted), "--expected", str(expected)])
    assert result.exit_code == 1
    assert "ERROR: Unavailable" in result.stderr
    assert RETRY_NOTE in result.stderr


@pytest.mark.parametrize("debug", [False, True])
def test_store_create_logs_rpc_error_only_with_debug(tmp_path: Path, peer, debug: bool) -> None:
    peer("create-unavailable")
    uri = "csp+https://github.com/alice/new-store"
    submitted, _, _ = inputs(tmp_path, uri)
    args = [
        sys.executable,
        "-c",
        "from csp.cli import run; run()",
        "--workspace",
        str(tmp_path),
        "store",
        "create",
        uri,
        "--metadata",
        str(submitted),
        "--output",
        "json",
    ]
    if debug:
        args.append("--debug")
    result = subprocess.run(args, env={**os.environ, "CSP_DEBUG": "0"}, capture_output=True, text=True, timeout=10)

    backend = {"namespace": "github", "reason": "http_error", "metadata": {"status": 503}}
    assert result.returncode == 1
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "error": {
            "code": "Unavailable",
            "message": "unavailable",
            "action": "retry_later",
            "retry_after": 30,
            "backend": backend,
        },
        "notes": [f"Attempted: {uri}. {RETRY_NOTE}"],
    }
    log = tmp_path / "logs" / "csp_debug.log"
    if debug:
        contents = log.read_text()
        entry = next(line for line in contents.splitlines() if "store create failed: " in line)
        _, record = entry.split(" failed: ", 1)
        assert json.loads(record) == {"code": "Unavailable", "retry_after": 30, "backend": backend}
        assert uri not in contents
        assert "private upstream message" not in contents
    else:
        assert not log.exists()
    assert "http_error" not in (tmp_path / "logs" / "csp_err.log").read_text()


def test_empty_update_acknowledgement_is_retryable_and_not_retried(tmp_path: Path, peer) -> None:
    capture = peer("empty-ack")
    submitted, raw, expected = inputs(tmp_path)
    result = invoke(tmp_path, "update", STORE, "--metadata", str(submitted), "--expected", str(expected))
    assert result.exit_code == 1
    value = json.loads(result.stdout)
    assert value["error"]["code"] == "TransportError"
    assert value["notes"] == [f"Attempted: {STORE}. {RETRY_NOTE}"]
    state = snapshots(capture)
    assert len(state) == 3
    assert state[1]["response"]["result"]["store"]["metadata"]["uri"] == STORE
    assert json.loads(state[-1]["metadata"]["alice/store"]) == json.loads(raw)


@pytest.mark.parametrize(
    "review", [{"store_metadata": {}}, {"store_metadata_digest": 123}, {"store": {}}, {"store": []}, []]
)
def test_missing_reviewed_digest_fails_before_update(tmp_path: Path, peer, review: object) -> None:
    capture = peer()
    submitted, _, expected = inputs(tmp_path)
    expected.write_text(json.dumps(review))
    result = invoke(tmp_path, "update", STORE, "--metadata", str(submitted), "--expected", str(expected))
    assert result.exit_code == 1
    assert "Run csp store resolve again" in json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert len(snapshots(capture)) == 1


def test_invalid_reviewed_digest_is_rejected_by_sdk_before_mutation(tmp_path: Path, peer) -> None:
    capture = peer()
    submitted, _, expected = inputs(tmp_path)
    expected.write_text(json.dumps({"store_metadata_digest": "not-a-digest"}))
    result = invoke(tmp_path, "update", STORE, "--metadata", str(submitted), "--expected", str(expected))
    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "InvalidSubmission"
    assert "notes" not in json.loads(result.stdout)
    assert len(snapshots(capture)) == 1


@pytest.mark.parametrize("backend", ["rpc", "file"])
def test_invalid_store_name_names_the_field_and_rule(tmp_path: Path, peer, backend: str) -> None:
    if backend == "rpc":
        capture = peer()
        uri = "csp+https://github.com/alice/new-store"
        options: tuple[str, ...] = ()
    else:
        root = tmp_path / "stores"
        root.mkdir()
        command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(root)]
        entry = {"uri_prefixes": ["csp+file://"], "command": [*command, "--user-uri", "github.com/alice"]}
        write_config(tmp_path, "servers.yml", yaml.safe_dump({"servers": {"file": entry}}))
        uri = "csp+" + (root / "new-store").as_uri()
        options = ("--server", "file")
    submitted = tmp_path / "csp_store.json"
    submitted.write_text(json.dumps({**metadata(uri), "name": "ServiceNow team lessons (test)"}))
    result = invoke(tmp_path, *options, "create", uri, "--metadata", str(submitted))
    assert result.exit_code == 1, result.output
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "InvalidSubmission"
    assert "name: must fully match [a-z][a-z0-9]*(-[a-z0-9]+)*" in error["message"]
    assert "ServiceNow" not in error["message"]
    if backend == "rpc":
        assert not any(method == "POST" for state in snapshots(capture) for _, method, _ in state["calls"])
    else:
        assert not any(root.iterdir())


@pytest.mark.parametrize("command", ["search", "create", "update"])
def test_missing_optional_capabilities_fail_without_mutation(tmp_path: Path, peer, command: str) -> None:
    capture = peer("read-only")
    submitted, _, expected = inputs(tmp_path)
    args = [] if command == "search" else [STORE, "--metadata", str(submitted)]
    if command == "update":
        args += ["--expected", str(expected)]
    result = invoke(tmp_path, command, *args)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "MissingRequiredMethod"
    assert len(snapshots(capture)) == 1


def test_registration_scope_rejects_another_scheme(tmp_path: Path, peer) -> None:
    capture = peer()
    result = invoke(tmp_path, "resolve", "csp+demo://alice/store")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "UnsupportedScheme"
    assert not capture.exists()


def test_explicit_server_does_not_fall_back_to_another_registration(tmp_path: Path, peer) -> None:
    capture = peer()
    servers = yaml.safe_load((config_file(tmp_path, "servers.yml")).read_text())
    servers["servers"]["other"] = {"uri_prefixes": ["csp+other://"], "command": ["missing-csp-backend"]}
    write_config(tmp_path, "servers.yml", yaml.safe_dump(servers))
    result = invoke(tmp_path, "--server", "other", "resolve", STORE)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["reason"] == "backend_scope_mismatch"
    assert not capture.exists()


def test_unconfigured_server_does_not_launch(tmp_path: Path, peer) -> None:
    capture = peer()
    result = invoke(tmp_path, "--server", "missing", "search")
    assert result.exit_code == 1
    assert "not configured" in json.loads(result.stdout)["error"]["message"]
    assert result.stderr == ""

    assert not capture.exists()


def test_invalid_store_uri_is_a_usage_error(tmp_path: Path) -> None:
    result = invoke(tmp_path, "resolve", "not-a-uri")
    assert result.exit_code == 2
    assert "STORE_URI" in result.stderr


def test_invalid_expected_json_is_reported_without_update(tmp_path: Path, peer) -> None:
    capture = peer()
    submitted, _, expected = inputs(tmp_path)
    expected.write_text("{invalid")
    result = invoke(tmp_path, "update", STORE, "--metadata", str(submitted), "--expected", str(expected))
    assert result.exit_code == 1
    assert "Expecting property name" in json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert len(snapshots(capture)) == 1


@pytest.mark.parametrize("mode", ["settings-mismatch", "final-settings-mismatch"])
def test_store_create_reports_github_settings_mismatches(tmp_path: Path, peer, mode: str) -> None:
    capture = peer(mode)
    uri = "csp+https://github.com/alice/new-store"
    submitted, _, _ = inputs(tmp_path, uri)

    result = invoke(tmp_path, "create", uri, "--metadata", str(submitted))

    assert result.exit_code == 1
    assert result.stderr == ""
    initial = mode == "settings-mismatch"
    output = json.loads(result.stdout)
    assert output["error"] == {
        "code": "Unavailable",
        "action": "retry_later",
        "message": "unavailable",
        "backend": {
            "namespace": "github",
            "reason": "store_settings_mismatch",
            "metadata": {
                "repositoryCreated": True,
                "storeMetadataWritten": not initial,
                "hasPullRequests": "not_returned",
                "hasIssues": "enabled",
                "hasWiki": "invalid",
            },
        },
    }
    assert output["notes"] == [f"Attempted: {uri}. {RETRY_NOTE}"]
    response = snapshots(capture)[-1]
    assert "alice/new-store" in response["repositories"]
    assert ("alice/new-store" in response["metadata"]) == (not initial)


@pytest.mark.parametrize("command", ["resolve", "create", "update"])
def test_remote_operations_accept_aliases_without_destination_membership(tmp_path: Path, peer, command: str) -> None:
    capture = peer()
    uri = "csp+https://github.com/alice/new-store" if command == "create" else STORE
    provider = StoresFileSystemProvider(tmp_path / "vault" / "config")
    provider.configure(StoreRegistration(StoreUri(uri), alias="team", source=True))
    registry = tmp_path / "vault/config/stores.yml"
    before = registry.read_bytes()
    submitted, raw, expected = inputs(tmp_path, uri)
    options = [] if command == "resolve" else ["--metadata", str(submitted)]
    if command == "update":
        options += ["--expected", str(expected)]

    result = invoke(tmp_path, command, "team", *options)

    assert result.exit_code == 0, f"{result.output} {result.exception}"
    output = json.loads(result.stdout)
    if command == "resolve":
        assert output["store"]["metadata"]["uri"] == uri
    else:
        assert output["store"]["metadata_digest"] == store_metadata_digest(raw)
        assert json.loads(
            snapshots(capture)[-1]["metadata"][uri.removeprefix("csp+https://github.com/")]
        ) == json.loads(raw)
    assert registry.read_bytes() == before


@pytest.mark.parametrize(
    "command",
    [
        ("resolve",),
        ("create",),
        ("update",),
        ("sources", "add"),
        ("destinations", "add"),
        ("sources", "remove"),
        ("destinations", "remove"),
        ("sources", "trust"),
        ("sources", "untrust"),
        ("destinations", "set-default"),
    ],
)
def test_unknown_alias_reports_alias_or_uri_before_connecting(tmp_path: Path, peer, command: tuple[str, ...]) -> None:
    capture = peer()
    submitted, _, expected = inputs(tmp_path)
    options = ["--metadata", str(submitted)] if command[0] in {"create", "update"} else []
    if command[0] == "update":
        options += ["--expected", str(expected)]

    result = invoke(tmp_path, *command, "missing", *options)

    assert result.exit_code == (2 if len(command) == 1 else 1)
    assert "known alias from stores.yml or a valid StoreUri" in result.output
    assert not capture.exists()
    assert not (tmp_path / "vault/config/stores.yml").exists()


def test_search_sanitizes_and_bounds_match_evidence_and_preserves_store_fields(tmp_path: Path, monkeypatch) -> None:
    from csp_sdk.backend.search import MetadataMatch, StoreSearchHit

    from csp.commands import stores_cmd

    hit = StoreSearchHit(
        StoreUri(STORE),
        MetadataMatch("descr\u202eiption", "\x1b[2J\u202e" + "x" * 1500),
        "https://github.com/Alice/Store",
    )
    monkeypatch.setattr(stores_cmd, "search_stores", lambda *_args, **_kwargs: (hit,))

    result = invoke(tmp_path, "search")

    assert result.exit_code == 0, result.output
    (found,) = json.loads(result.output)["hits"]
    assert found["store"] == {"uri": STORE, "browser_url": hit.browser_url}
    assert found["match"] == {"field": "description", "text": "[2J" + "x" * 1018 + "..."}
    assert len(hit.match.text) == 1505


def test_create_on_a_read_only_file_backend_names_the_registration_fix(tmp_path: Path) -> None:
    root = tmp_path / "stores"
    root.mkdir(mode=0o700)
    store = f"csp+{(root / 'team').resolve().as_uri()}"
    submitted, _, _ = inputs(tmp_path, store)
    command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(root.resolve())]
    entry = {"uri_prefixes": [f"csp+{root.resolve().as_uri()}/"], "command": command}
    write_config(tmp_path, "servers.yml", yaml.safe_dump({"servers": {"file": entry}}))

    result = invoke(tmp_path, "create", store, "--metadata", str(submitted))

    assert result.exit_code == 1, result.output
    error = json.loads(result.stdout)["error"]
    assert "registered read-only" in error
    assert "csp servers remove file" in error
    assert "--user-uri" in error
    assert not (root / "team").exists()

    entry["command"] = [*command, "--user-uri", "github.com/alice"]
    write_config(tmp_path, "servers.yml", yaml.safe_dump({"servers": {"file": entry}}))
    result = invoke(tmp_path, "create", store, "--metadata", str(submitted))
    assert result.exit_code == 0, result.output
