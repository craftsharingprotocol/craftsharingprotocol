"""Resolve cleaning destinations through production CSP backends over stdio."""

import json
import sys
from pathlib import Path

import pytest
from csp_sdk.errors import InvalidParameterError, OperationError, UnsupportedSchemeError
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri

from csp.formats.servers import StdioServerDef
from csp.workflow.clean import _resolve_destinations
from csp.workspace import Workspace

STORE = "csp+https://github.com/alice/store"


@pytest.fixture
def ws(tmp_path):
    return Workspace(root=tmp_path / ".csp")


def github(ws, mode="normal") -> Path:
    capture = ws.root / "responses.jsonl"
    peer = ws.root / "csp-backend-github"
    peer.parent.mkdir(parents=True, exist_ok=True)
    peer.symlink_to(Path(__file__).parents[1] / "fixtures" / "store_rpc_peer.py")
    ws.servers_fs_provider().add(
        "company",
        StdioServerDef(
            uri_prefixes=["csp+https://"],
            command=[
                sys.executable,
                str(peer),
                str(capture),
                mode,
            ],
        ),
    )
    return capture


def test_store_actor_comes_from_the_backend_even_with_a_local_host_pin(ws, monkeypatch):
    def local_login(*args, **kwargs):
        pytest.fail("store actor used local gh")

    monkeypatch.setattr("csp.providers.github.host.GitHubHostProvider.current_user", local_login)
    capture = github(ws)
    config = ws.config_fs_provider()
    config.save(config.load().model_copy(update={"user_ids": {"github.com": "github.com/local"}}))

    assert ws.identity.resolve_for_store(StoreUri(STORE)) == "github.com/alice"
    response = json.loads(capture.read_text().splitlines()[-1])["response"]
    assert response["result"] == {"user_uri": "github.com/alice"}


def test_destination_uses_backend_metadata(ws):
    capture = github(ws)

    (destination,) = _resolve_destinations([STORE], ws)

    responses = [json.loads(line)["response"] for line in capture.read_text().splitlines()]
    assert responses[-1]["result"]["store"]["metadata"]["uri"] == STORE
    assert destination.store_audience is not None
    assert destination.store_audience.scope == "personal"
    assert (destination.store_uri, destination.name, destination.store_audience.scope) == (
        STORE,
        "store",
        "personal",
    )


@pytest.mark.parametrize(
    ("mode", "store"),
    [
        ("normal", "csp+https://github.com/alice/missing"),
        ("invalid-metadata", STORE),
        ("mismatched-metadata", STORE),
        ("unavailable", STORE),
        ("permission", STORE),
    ],
)
def test_failed_resolution_raises(ws, mode, store):
    github(ws, mode)
    with pytest.raises((ValueError, OperationError, CspError)):
        _resolve_destinations([store], ws)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_destination_requires_one_configured_backend(ws, ambiguous):
    if ambiguous:
        github(ws)
        ws.servers_fs_provider().add("other", StdioServerDef(uri_prefixes=["csp+https://"], command=["never-run"]))
    error_type = InvalidParameterError if ambiguous else UnsupportedSchemeError
    with pytest.raises(error_type) as raised:
        _resolve_destinations([STORE], ws)
    if not ambiguous:
        assert raised.value.reason == "backend_scope_mismatch"


def test_file_store_resolves_through_its_backend(ws, tmp_path):
    store = tmp_path / "destination"
    metadata = store / ".csp_store" / "csp_store.json"
    metadata.parent.mkdir(parents=True, mode=0o700)
    metadata.write_text(
        json.dumps(
            {
                "csp_spec": "0.19.0",
                "uri": ("csp+" + store.as_uri()),
                "name": "files",
                "description": "Testing",
                "guidelines": "Reviewed content",
                "tags": [],
                "curator": {"uri": "github.com/alice"},
            }
        )
    )
    ws.servers_fs_provider().add(
        "local",
        StdioServerDef(
            uri_prefixes=["csp+file://"],
            command=[
                sys.executable,
                "-m",
                "csp_backend_file",
                "serve",
                "--stdio",
                "--root",
                str(store),
            ],
        ),
    )
    (destination,) = _resolve_destinations(["csp+" + store.as_uri()], ws)
    assert (destination.store_uri, destination.name, destination.store_audience.scope) == (
        ("csp+" + store.as_uri()),
        "files",
        "personal",
    )
