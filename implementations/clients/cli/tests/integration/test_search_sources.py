"""Search scope follows the source registry without using trust as a filter."""

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from csp_sdk.backend.search import SearchHit, SearchResult
from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.identity import CraftUri, StoreUri
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import config_file, write_config

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
DIGEST = "sha256:" + "a" * 64
runner = CliRunner()


def invoke(root: Path, *args: str):
    return runner.invoke(app, ["--workspace", str(root), "--output", "json", *args])


@pytest.fixture
def backend(tmp_path: Path, monkeypatch):
    (tmp_path / ".workspace-version").write_text("1\n")
    write_config(
        tmp_path,
        "servers.yml",
        "servers:\n"
        "  demo:\n    uri_prefixes: [csp+demo://]\n    command: [never-run]\n"
        "  local:\n    uri_prefixes: [csp+file://]\n    command: [never-run]\n",
    )
    calls = []

    @contextmanager
    def connect(servers, state, *, timeout, store_users=None, stores=None):
        name = next(iter(servers))

        def search(request):
            calls.append((name, request))
            assert request.stores is not None, "Search widened to backend store search"
            return SearchResult(
                hits=tuple(
                    SearchHit(SearchEntry(CraftUri.parse(f"{store}#{ID}"), DIGEST, "retry", "", b"{}"))
                    for store in request.stores
                )
            )

        yield SimpleNamespace(search=SimpleNamespace(search=search))

    monkeypatch.setattr("csp.ops.federated_search.connect_backends", connect)
    return calls


def test_cli_exact_id_search_reports_the_default_revision(tmp_path: Path, backend) -> None:
    store = "csp+demo://team/trusted"
    result = invoke(tmp_path, "craft", "search", "--craft-id", ID, "--store", store)

    assert result.exit_code == 0, result.output
    assert backend[0][1].craft_id == ID
    assert backend[0][1].query is None
    assert [(hit["uri"], hit["revision"]) for hit in json.loads(result.stdout)["hits"]] == [(f"{store}#{ID}", DIGEST)]


def test_cli_rejects_an_invalid_craft_id_before_contacting_the_backend(tmp_path: Path, backend) -> None:
    result = invoke(tmp_path, "craft", "search", "--craft-id", "retry")
    assert result.exit_code == 2
    assert "expected a complete Craft ID" in result.output
    assert backend == []


def test_default_search_reads_sources_and_routes_them_to_matching_backends(tmp_path: Path, backend) -> None:
    for store, options in (
        ("csp+demo://team/trusted", ("--trusted",)),
        ("csp+demo://team/untrusted", ()),
        ("csp+file://localhost/srv/crafts", ()),
    ):
        StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
            StoreRegistration(StoreUri(store), source=True, trusted=bool(options))
        )
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+demo://team/publish"), destination=True)
    )
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+demo://team/removed"), source=True, trusted=True)
    )
    assert invoke(tmp_path, "store", "sources", "remove", "csp+demo://team/removed").exit_code == 0

    result = invoke(tmp_path, "craft", "search", "retry")

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert {hit["uri"] for hit in report["hits"]} == {
        f"csp+demo://team/trusted#{ID}",
        f"csp+demo://team/untrusted#{ID}",
        f"csp+file:///srv/crafts#{ID}",
    }
    assert [(name, tuple(map(str, request.stores))) for name, request in backend] == [
        ("demo", ("csp+demo://team/trusted", "csp+demo://team/untrusted")),
        ("local", ("csp+file:///srv/crafts",)),
    ]
    assert invoke(tmp_path, "store", "sources", "remove", "csp+demo://team/untrusted").exit_code == 0
    result = invoke(tmp_path, "craft", "search", "retry")
    assert result.exit_code == 0, result.output
    assert f"csp+demo://team/untrusted#{ID}" not in {hit["uri"] for hit in json.loads(result.stdout)["hits"]}


@pytest.mark.parametrize("setup", ["absent", "empty", "destination", "removed"])
def test_no_sources_never_queries_a_backend(tmp_path: Path, backend, monkeypatch, setup: str) -> None:
    if setup == "empty":
        path = config_file(tmp_path, "stores.yml")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("schema_version: 4\nstores: {}\n")
    elif setup == "destination":
        StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
            StoreRegistration(StoreUri("csp+demo://team/publish"), destination=True)
        )
    elif setup == "removed":
        StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
            StoreRegistration(StoreUri("csp+demo://team/crafts"), source=True)
        )
        assert invoke(tmp_path, "store", "sources", "remove", "csp+demo://team/crafts").exit_code == 0

    def forbidden(*args):
        pytest.fail("Search without sources contacted a backend")

    monkeypatch.setattr("csp.ops.federated_search.connect_backends", forbidden)
    result = invoke(tmp_path, "craft", "search", "retry")

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout) == {"pattern": "retry", "total_hits": 0, "hits": [], "errors": [], "skipped": []}


@pytest.mark.parametrize("include_content", [False, True])
@pytest.mark.parametrize("output_position", [0, 1, 2])
def test_explicit_stores_replace_sources_and_skip_unrelated_backends(
    tmp_path: Path, backend, output_position: int, *, include_content: bool
) -> None:
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+file:///srv/crafts"), source=True)
    )
    options = ["--include-content"] if include_content else []
    command = ["craft", "search"]
    command[output_position:output_position] = ["--output", "json"]
    result = runner.invoke(
        app,
        [
            "--workspace",
            str(tmp_path),
            *command,
            "--store",
            "csp+demo://team/other",
            "--store",
            "csp+demo://team/other",
            *options,
            "retry",
        ],
    )

    assert result.exit_code == 0, result.output
    assert [hit["uri"] for hit in json.loads(result.stdout)["hits"]] == [f"csp+demo://team/other#{ID}"]
    assert len(backend) == 1
    name, request = backend[0]
    assert name == "demo"
    assert tuple(map(str, request.stores)) == ("csp+demo://team/other",)
    assert request.target == ("all" if include_content else "metadata")


def test_options_after_the_pattern_are_accepted(tmp_path: Path, backend) -> None:
    result = invoke(
        tmp_path,
        "craft",
        "search",
        "retry",
        "--store",
        "csp+demo://team/other",
        "--include-content",
    )

    assert result.exit_code == 0, result.output
    assert [hit["uri"] for hit in json.loads(result.stdout)["hits"]] == [f"csp+demo://team/other#{ID}"]
    assert len(backend) == 1
    name, request = backend[0]
    assert name == "demo"
    assert tuple(map(str, request.stores)) == ("csp+demo://team/other",)
    assert request.target == "all"


@pytest.mark.parametrize("target", [ID, DIGEST])
@pytest.mark.parametrize("explicit", [False, True])
def test_declines_apply_across_backends_to_sources_and_one_off_stores(
    tmp_path: Path, backend, target: str, *, explicit: bool
) -> None:
    stores = ("csp+demo://team/crafts", "csp+file:///srv/crafts")
    for store in stores:
        StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
            StoreRegistration(StoreUri(store), source=True)
        )
    assert invoke(tmp_path, "craft", "declines", "add", "--search", target).exit_code == 0
    selected = ("csp+demo://other/crafts", "csp+file:///srv/other") if explicit else stores
    options = [arg for store in selected for arg in ("--store", store)] if explicit else []

    result = invoke(tmp_path, "craft", "search", *options, "retry")

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["hits"] == []
    assert len(backend) == 2
    assert invoke(tmp_path, "craft", "declines", "remove", "--search", target).exit_code == 0
    result = invoke(tmp_path, "craft", "search", *options, "retry")
    assert result.exit_code == 0, result.output
    assert {hit["uri"] for hit in json.loads(result.stdout)["hits"]} == {f"{store}#{ID}" for store in selected}


@pytest.mark.parametrize("document", ["[]", "false", "broken: [", "schema_version: 99", "stores: []"])
def test_invalid_sources_fail_before_backend_io(tmp_path: Path, backend, document: str) -> None:
    path = config_file(tmp_path, "stores.yml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document)

    result = invoke(tmp_path, "craft", "search", "retry")

    assert result.exit_code == 2, result.output
    assert "Could not load sources" in result.output
    assert backend == []
    assert path.read_text() == document


def test_search_rejects_parent_server_selection_before_backend_io(tmp_path: Path, backend) -> None:
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+demo://team/crafts"), source=True)
    )

    result = invoke(tmp_path, "craft", "--server", "demo", "search", "retry")

    assert result.exit_code == 2
    assert "No such option: --server" in result.output
    assert backend == []


@pytest.mark.parametrize("source,destination", [(False, False), (True, False), (False, True)])
@pytest.mark.parametrize("uri", ["csp+demo://team/crafts", "csp+file:///srv/drafts"])
def test_aliases_route_like_uris_and_deduplicate(
    tmp_path: Path, backend, uri: str, *, source: bool, destination: bool
) -> None:
    provider = StoresFileSystemProvider(tmp_path / "vault" / "config")
    provider.configure(StoreRegistration(StoreUri(uri), alias="team", source=source, destination=destination))
    before = (tmp_path / "vault/config/stores.yml").read_bytes()
    result = invoke(tmp_path, "craft", "search", "--store", "team", "--store", uri, "retry")

    assert result.exit_code == 0, result.output
    assert [hit["uri"] for hit in json.loads(result.stdout)["hits"]] == [f"{uri}#{ID}"]
    assert [(name, tuple(map(str, request.stores))) for name, request in backend] == [
        ("local" if uri.startswith("csp+file:") else "demo", (uri,))
    ]
    assert (tmp_path / "vault/config/stores.yml").read_bytes() == before


def test_unknown_alias_fails_before_backend_io(tmp_path: Path, backend) -> None:
    result = invoke(tmp_path, "craft", "search", "--store", "missing", "retry")

    assert result.exit_code == 2
    assert "known alias from stores.yml or a valid StoreUri" in result.output
    assert backend == []


@pytest.mark.parametrize(
    "pattern",
    ["", " \t\u2003", "bad\nquery", "x" * 1025, '""', '"bad\nquery"', '\n"retry"\n', '\r"retry"\r'],
)
def test_invalid_query_fails_before_backend_io(tmp_path: Path, backend, pattern: str) -> None:
    result = invoke(tmp_path, "craft", "search", "--store", "csp+demo://team/crafts", pattern)

    assert result.exit_code == 2
    assert "expected a nonempty, bounded single-line query" in result.output
    assert backend == []


@pytest.mark.parametrize(
    "pattern,text,match",
    [
        ("retry timeout", "retry timeout", "keywords"),
        ('"retry timeout"', "retry timeout", "phrase"),
        ('"retry  timeout"', "retry  timeout", "phrase"),
        ('  " retry timeout "  ', " retry timeout ", "phrase"),
        ('retry "timeout"', 'retry "timeout"', "keywords"),
        ('"retry', '"retry', "keywords"),
    ],
)
def test_cli_translates_whole_query_quotes_and_preserves_entered_pattern(
    tmp_path: Path, backend, pattern: str, text: str, match: str
) -> None:
    result = invoke(tmp_path, "craft", "search", "--store", "csp+demo://team/crafts", pattern)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["pattern"] == pattern
    assert len(backend) == 1
    query = backend[0][1].query
    assert query is not None
    assert (query.text, query.match) == (text, match)


def test_search_rejects_literal_flag_before_backend_io(tmp_path: Path, backend) -> None:
    result = invoke(tmp_path, "craft", "search", "--literal", "retry")

    assert result.exit_code == 2
    assert "No such option: --literal" in result.output
    assert backend == []


@pytest.mark.parametrize("explicit", [False, True])
def test_browse_uses_the_same_source_scope_and_declines(tmp_path: Path, backend, *, explicit: bool) -> None:
    store = StoreUri("csp+demo://team/crafts")
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(store, source=True, alias="team")
    )
    options = ["--store", "team"] if explicit else []

    result = invoke(tmp_path, "craft", "search", *options)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["pattern"] is None
    assert backend[0][1].query is None
    assert backend[0][1].stores == (store,)
    assert invoke(tmp_path, "craft", "declines", "add", "--search", ID).exit_code == 0
    result = invoke(tmp_path, "craft", "search", *options)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["hits"] == []


def test_invalid_registry_also_blocks_explicit_search(tmp_path: Path, backend) -> None:
    path = tmp_path / "vault/config/stores.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("broken: [")

    result = invoke(tmp_path, "craft", "search", "--store", "csp+demo://team/crafts", "retry")

    assert result.exit_code == 2
    assert "Could not load sources" in result.output
    assert backend == []
    assert path.read_text() == "broken: ["
