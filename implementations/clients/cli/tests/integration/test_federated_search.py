"""Tests for servers.yml and federated_search."""

from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace

import pytest
import yaml
from csp_sdk.errors import TransportError
from csp_sdk.model.identity import StoreUri

from csp.formats.servers import ServersConfig, StdioServerDef
from csp.formats.store import StoreRegistration
from csp.ops.federated_search import federated_search
from csp.workspace.providers.servers_fs import ServersFileSystemProvider
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import write_config


def _entry(**overrides):
    from csp_sdk.model.catalog import SearchEntry
    from csp_sdk.model.identity import CraftUri

    defaults = dict(
        uri=CraftUri.parse("csp+https://store.example/team/crafts#craft_4z3gq4mysx9j79mr9dby5grfgq"),
        default_revision_digest="a" * 64,
        name="sample-craft",
        description="a sample craft",
        raw=b"{}",
    )
    values = defaults | overrides
    if "raw" not in overrides:
        values["raw"] = json.dumps({key: values[key] for key in ("name", "description")}).encode()
    return SearchEntry(**values)


def _hit(**overrides):
    from csp_sdk.backend.search import SearchHit

    return SearchHit(craft=_entry(**overrides))


def _result(*, hits=(), errors=(), skipped=()):
    from csp_sdk.backend.search import SearchResult

    return SearchResult(hits=hits, errors=errors, skipped=skipped)


def _client(result=None, *, no_search=False):
    """Stand-in for the verified Client: only `search.search(request)` is used."""
    if no_search:
        return SimpleNamespace(search=None)
    return SimpleNamespace(search=SimpleNamespace(search=lambda request: result or _result()))


def _patch_connect(monkeypatch: pytest.MonkeyPatch, mapping: dict):
    """Route each server name to a yielded client or a raised exception."""

    @contextmanager
    def fake_connect(servers, state, *, timeout, store_users=None, stores=None):
        name = next(iter(servers))
        value = mapping[name]
        if isinstance(value, Exception):
            raise value
        yield value

    monkeypatch.setattr("csp.ops.federated_search.connect_backends", fake_connect)


def _servers(tmp_path: Path, servers: dict):
    """Load a servers.yml written under a temp root, as the command layer would."""
    root = tmp_path / ".csp"
    root.mkdir(parents=True, exist_ok=True)
    (root / "servers.yml").write_text(yaml.safe_dump({"servers": servers}))
    return ServersFileSystemProvider(root).load().servers


class TestServersRegistry:
    def test_absent_file_loads_empty(self, tmp_path: Path) -> None:
        config = ServersFileSystemProvider(tmp_path).load()
        assert config.servers == {}

    def test_loads_stdio_entries(self, tmp_path: Path) -> None:
        config = _servers(
            tmp_path,
            {
                "local": {
                    "transport": "stdio",
                    "uri_prefixes": ["csp+mybackend://"],
                    "command": ["run", "server"],
                    "timeout": 45,
                }
            },
        )
        assert isinstance(config["local"], StdioServerDef)
        assert config["local"].command == ["run", "server"]
        assert config["local"].timeout == 45

    def test_derives_schemes_from_prefixes(self, tmp_path: Path) -> None:
        config = _servers(
            tmp_path, {"github": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}}
        )
        assert config["github"].schemes == ("csp+https",)

    @pytest.mark.parametrize("prefixes", [[], ["csp+https://", "Not A URI"], ["csp+https://example.com/store"]])
    def test_rejects_invalid_uri_prefixes(self, prefixes: list[str]) -> None:
        with pytest.raises(ValueError, match="uri_prefixes"):
            ServersConfig.parse(
                {"servers": {"bad": {"transport": "stdio", "uri_prefixes": prefixes, "command": ["serve"]}}}
            )

    @pytest.mark.parametrize("endpoint", ["https://x.example/rpc/{location}", "http://127.0.0.1:8080/rpc"])
    def test_rejects_unknown_transport_until_supported(self, endpoint: str) -> None:
        with pytest.raises(ValueError, match="transport"):
            ServersConfig.parse(
                {
                    "servers": {
                        "acme": {
                            "transport": "http",
                            "endpoint_template": endpoint,
                            "uri_prefixes": ["csp+https://"],
                        }
                    }
                }
            )

    def test_rejects_missing_transport_fields(self) -> None:
        with pytest.raises(ValueError):
            ServersConfig.parse({"servers": {"bad": {"transport": "stdio", "uri_prefixes": ["x://"]}}})

    def test_rejects_non_mapping_file(self, tmp_path: Path) -> None:
        (tmp_path / "servers.yml").write_text("- just\n- a\n- list\n")
        with pytest.raises(ValueError, match="mapping"):
            ServersFileSystemProvider(tmp_path).load()


class TestFederatedSearch:
    SERVERS = {
        "one": {"transport": "stdio", "uri_prefixes": ["csp+demo://example/one/"], "command": ["serve", "one"]},
        "two": {"transport": "stdio", "uri_prefixes": ["csp+demo://example/two/"], "command": ["serve", "two"]},
    }

    def test_overlapping_scopes_are_rejected_before_startup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        servers = {
            "host": StdioServerDef(uri_prefixes=["csp+demo://example/"], command=["never-run"]),
            "store": StdioServerDef(uri_prefixes=["csp+demo://example/team/"], command=["never-run"]),
        }
        monkeypatch.setattr(
            "csp.ops.federated_search.connect_backends", lambda *args, **kwargs: pytest.fail("backend started")
        )
        report = federated_search(servers, "deploy")
        assert report.errors[0].error.code == "InvalidParameter"
        assert "overlapping scopes" in report.errors[0].error.message

    def test_aggregates_hits_across_servers(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from csp_sdk.model.identity import CraftUri

        servers = _servers(tmp_path, self.SERVERS)
        _patch_connect(
            monkeypatch,
            {
                "one": _client(_result(hits=(_hit(name="craft-a"),))),
                "two": _client(
                    _result(
                        hits=(
                            _hit(
                                name="craft-b",
                                uri=CraftUri.parse(
                                    "csp+https://store.example/team/crafts#craft_00000000008008000000000000"
                                ),
                            ),
                        )
                    )
                ),
            },
        )
        report = federated_search(servers, "deploy")
        assert {h.hit.craft.name for h in report.hits} == {"craft-a", "craft-b"}
        assert {h.server for h in report.hits} == {"one", "two"}
        assert report.errors == []

    def test_dedupes_identical_hits(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        servers = _servers(tmp_path, self.SERVERS)
        _patch_connect(
            monkeypatch,
            {"one": _client(_result(hits=(_hit(),))), "two": _client(_result(hits=(_hit(),)))},
        )
        report = federated_search(servers, "deploy")
        assert report.total_hits == 1

    def test_one_dead_server_is_a_fault_not_a_failure(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        servers = _servers(tmp_path, self.SERVERS)
        _patch_connect(
            monkeypatch,
            {"one": TransportError("connection refused"), "two": _client(_result(hits=(_hit(),)))},
        )
        report = federated_search(servers, "deploy")
        assert report.total_hits == 1
        assert len(report.errors) == 1
        assert report.errors[0].server == "one"
        assert "connection refused" in report.errors[0].error.message

    def test_server_without_search_is_a_fault(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        servers = _servers(tmp_path, self.SERVERS)
        _patch_connect(monkeypatch, {"one": _client(no_search=True), "two": _client()})
        report = federated_search(servers, "deploy")
        assert report.errors[0].error.message == "server does not advertise crafts/search"

    def test_reported_store_errors_become_faults(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from csp_sdk.backend.search import SearchFailure
        from csp_sdk.errors import CspErrorCode, ErrorDetails
        from csp_sdk.model.identity import StoreUri

        store = StoreUri("csp+https://s.example/x")
        failure = SearchFailure(CspErrorCode.UNAVAILABLE, store, ErrorDetails(retry_after=30))
        servers = _servers(tmp_path, self.SERVERS)
        _patch_connect(monkeypatch, {"one": _client(_result(errors=(failure,))), "two": _client()})
        report = federated_search(servers, "deploy")
        fault = report.errors[0]
        assert fault.server == "one"
        assert fault.store == store
        assert fault.error is not None
        assert fault.error.code == "Unavailable"
        assert fault.error.message == failure.error.message

    def test_operation_errors_keep_their_details(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from csp_sdk.errors import BackendDetail, UnauthenticatedError

        error = UnauthenticatedError(
            "credential expired", backend=BackendDetail(namespace="github", reason="bad_credentials")
        )
        servers = _servers(tmp_path, self.SERVERS)
        _patch_connect(monkeypatch, {"one": error, "two": _client()})
        report = federated_search(servers, "deploy")
        assert report.errors[0].error is error
        assert report.errors[0].error.message == error.message


@pytest.mark.parametrize("pattern", [None, "deploy"])
@pytest.mark.parametrize("declined_target", [None, "craft", "revision"])
def test_search_limit_applies_after_combining_backends_and_filtering_declines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str | None, declined_target: str | None
) -> None:
    from csp_sdk.model.identity import CraftUri

    servers = _servers(
        tmp_path,
        {
            name: {"uri_prefixes": [f"csp+demo://example/{scope}/"], "command": ["never-run"]}
            for name, scope in (("one", "a"), ("two", "z"))
        },
    )
    first = _hit(
        uri=CraftUri.parse("csp+demo://example/a/crafts#craft_4z3gq4mysx9j79mr9dby5grfgq"),
        default_revision_digest="sha256:" + "a" * 64,
    )
    second = _hit(
        uri=CraftUri.parse("csp+demo://example/z/crafts#craft_00000000008008000000000000"),
        default_revision_digest="sha256:" + "b" * 64,
    )
    received = {}
    queries = []
    clients = {}
    for name, hit in (("one", first), ("two", second)):

        def search(request, *, name=name, hit=hit):
            received[name] = request.limit
            queries.append(request.query)
            return _result(hits=(hit,))

        clients[name] = SimpleNamespace(search=SimpleNamespace(search=search))
    _patch_connect(monkeypatch, clients)
    declined = (
        frozenset()
        if declined_target is None
        else frozenset({first.craft.uri.id if declined_target == "craft" else first.craft.default_revision_digest})
    )

    report = federated_search(servers, pattern, limit=1, declined=declined)

    expected = ("one", first.craft.uri) if declined_target is None else ("two", second.craft.uri)
    assert received == {"one": 1, "two": 1}
    assert queries[0] is queries[1]
    assert [(hit.server, hit.hit.craft.uri) for hit in report.hits] == [expected]
    assert report.errors == []
    assert [(item.server, item.detail.reason) for item in report.skipped] == (
        [("two", "result_limit")] if declined_target is None else []
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("pattern", [None, "retry timeout"])
def test_global_order_preserves_lifecycle_source_faults_and_omissions(monkeypatch, pattern, *, reverse) -> None:
    from csp_sdk.backend.search import ResultLimit, SkippedContent
    from csp_sdk.model.identity import CraftUri

    weak = _hit(
        uri=CraftUri.parse("csp+demo://example/a/store#craft_4z3gq4mysx9j79mr9dby5grfgq"),
        default_revision_digest="sha256:" + "a" * 64,
        name="retry",
        description="retry",
    )
    another = _hit(
        uri=CraftUri.parse("csp+demo://example/zz/store#craft_4z3gq4mysx9j79mr9dby5grfgq"),
        name="other",
        description="retry",
    )
    best = _hit(
        uri=CraftUri.parse("csp+demo://example/z/store#craft_4z3gq4mysx9j79mr9dby5grfgq"),
        name="retry-timeout",
        description="retry timeout",
    )
    retired = _hit(
        uri=CraftUri.parse("csp+demo://example/0/store#craft_4z3gq4mysx9j79mr9dby5grfgq"),
        name="retry-timeout",
        description="retry timeout",
        raw=json.dumps(
            {
                "name": "retry-timeout",
                "description": "retry timeout",
                "deprecated": True,
            }
        ).encode(),
    )
    omission = SkippedContent(
        CraftUri(weak.craft.uri.store, weak.craft.uri.id, weak.craft.default_revision_digest),
        "image.png",
        "unsupported_media_type",
    )
    weak_skips = (omission, ResultLimit()) if pattern else (ResultLimit(),)
    clients = {
        "weak": _client(_result(hits=(weak, another), skipped=weak_skips)),
        "best": _client(_result(hits=(best,))),
        "retired": _client(_result(hits=(retired,))),
        "dead": TransportError("connection refused"),
    }
    _patch_connect(monkeypatch, clients)
    names = list(reversed(clients)) if reverse else list(clients)
    servers = {
        name: StdioServerDef(uri_prefixes=[f"csp+demo://example/{name}/"], command=["never-run"]) for name in names
    }

    report = federated_search(servers, pattern, limit=2, include_content=True)

    assert [(candidate.server, candidate.hit) for candidate in report.hits] == (
        [("best", best), ("weak", weak)] if pattern else [("weak", weak), ("best", best)]
    )
    assert [(failure.server, failure.error.message) for failure in report.errors] == [("dead", "connection refused")]
    assert [item.detail for item in report.skipped if item.server == "weak"] == list(weak_skips)
    assert [(item.server, item.detail.reason) for item in report.skipped if item.server != "weak"] == [
        ("retired", "result_limit")
    ]


@pytest.mark.parametrize("match", ["keywords", "phrase"])
@pytest.mark.parametrize("include_content", [False, True])
@pytest.mark.parametrize("pattern", [None, "deploy"])
def test_federated_search_connects_to_registered_stdio_backend(
    tmp_path: Path, pattern: str | None, *, include_content: bool, match: str
) -> None:
    from csp_sdk.model.identity import StoreUri

    requests = tmp_path / "requests.jsonl"
    peer = tmp_path / "peer.py"
    peer.write_text(
        dedent("""\
            import json
            import sys

            methods = ("stores/resolve", "crafts/fetch", "crafts/assets/fetch", "crafts/search")
            for line in sys.stdin:
                request = json.loads(line)
                with open(sys.argv[1], "a") as log:
                    log.write(json.dumps(request) + "\\n")
                if request["method"] == "rpc.discover":
                    result = {
                        "openrpc": "1.3.2",
                        "info": {"title": "Search peer", "version": "0.19.0"},
                        "methods": [{"name": name} for name in methods],
                    }
                elif request["method"] == "stores/resolve":
                    import hashlib
                    metadata = {"uri": request["params"]["store_uri"], "name": "example",
                                "description": "", "guidelines": "", "tags": [],
                                "curator": {"uri": "example.com/alice"}}
                    raw = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
                    result = {"store": {"metadata": metadata,
                                        "metadata_digest": "sha256:" + hashlib.sha256(raw).hexdigest()}}
                else:
                    result = {"hits": [], "skipped": [], "errors": []}
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
            """),
    )
    servers = _servers(
        tmp_path,
        {
            "peer": {
                "transport": "stdio",
                "uri_prefixes": ["csp+demo://"],
                "command": [sys.executable, str(peer), str(requests)],
            }
        },
    )

    report = federated_search(
        servers,
        pattern,
        store_uris=(StoreUri("csp+demo://org/store"),),
        include_content=include_content,
        match=match,
    )

    assert report.errors == []
    calls = [json.loads(line) for line in requests.read_text().splitlines()]
    assert [call["method"] for call in calls] == ["rpc.discover", "stores/resolve", "crafts/search"]
    assert calls[2]["params"]["store_uris"] == ["csp+demo://org/store"]
    if pattern is None:
        assert "query" not in calls[2]["params"]
    else:
        assert calls[2]["params"]["query"]["text"] == pattern
        assert calls[2]["params"]["query"].get("match", "keywords") == match
        assert "mode" not in calls[2]["params"]["query"]
        assert "scoring" not in calls[2]["params"]
    assert calls[2]["params"].get("target", "metadata") == ("all" if include_content else "metadata")


@pytest.mark.parametrize(
    "store",
    [
        "csp+https://github.com/Alice/Store",
        "csp+https://GitHub.com/Alice/Store",
        "csp+https://CODE.example/Alice/Store",
    ],
)
def test_federated_search_accepts_github_aliases(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    from csp_sdk.model.identity import StoreUri

    backend_tests = Path(__file__).resolve().parents[5] / "implementations/backends/github" / "tests"
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(backend_tests), str(backend_tests.parent))))
    source = dedent("""\
        from test_multihost import ENTERPRISE_URI, URI, multihost, revision_files
        from csp_sdk.server import serve_stdio
        _, _, backend = multihost()
        backend.operations.publish(URI, revision_files())
        backend.operations.publish(ENTERPRISE_URI, revision_files())
        serve_stdio(backend)
        """)
    server = StdioServerDef(uri_prefixes=["csp+https://"], command=[sys.executable, "-c", source])

    report = federated_search({"github": server}, "Bound", store_uris=(StoreUri(store),))

    assert report.errors == []
    assert report.total_hits == 1
    assert report.hits[0].hit.craft.name == "retry-helper"


def _github_peer(monkeypatch: pytest.MonkeyPatch, **entry: object) -> StdioServerDef:
    """Serve the multi-host GitHub fixture over stdio with the given servers.yml fields."""
    backend_tests = Path(__file__).resolve().parents[5] / "implementations/backends/github" / "tests"
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(backend_tests), str(backend_tests.parent))))
    source = dedent("""\
        from test_multihost import URI, multihost, revision_files
        from csp_sdk.server import serve_stdio
        _, _, backend = multihost()
        backend.operations.publish(URI, revision_files())
        serve_stdio(backend)
        """)
    return StdioServerDef(command=[sys.executable, "-c", source], **entry)


def test_unscoped_search_returns_canonical_github_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unscoped search carries the canonical location supplied by the backend."""
    server = _github_peer(monkeypatch, uri_prefixes=["csp+https://"])
    report = federated_search({"github": server}, "Bound")
    assert report.errors == []
    assert [str(hit.hit.craft.uri.store) for hit in report.hits] == ["csp+https://github.com/alice/store"]


def test_exact_comparison_rejects_another_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    """Results outside the listed schemes are a server fault."""
    report = federated_search({"github": _github_peer(monkeypatch, uri_prefixes=["csp+demo://"])}, "Bound")
    assert report.hits == []
    assert "no matching trusted registration" in report.errors[0].error.message


def test_legacy_comparison_field_has_no_effect() -> None:
    """A saved identity setting no longer injects an address comparison rule."""
    entry = StdioServerDef(uri_prefixes=["csp+https://example.com/Team/"], command=["never-run"], identity="missing")
    assert entry.uri_prefixes == ["csp+https://example.com/Team/"]
    assert "identity" not in entry.model_dump()


@pytest.mark.parametrize("limit", [1, 2])
def test_search_deduplicates_exact_hits_before_the_global_cap(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    """Identical canonical hits share a slot across search results."""
    from csp_sdk.model.identity import CraftUri

    craft = "craft_4z3gq4mysx9j79mr9dby5grfgq"
    first = _hit(uri=CraftUri.parse(f"csp+https://github.com/alice/store#{craft}"))
    second = _hit(uri=CraftUri.parse(f"csp+https://github.com/alice/store#{craft}"))
    other = _hit(uri=CraftUri.parse(f"csp+https://github.com/bob/store#{craft}"))
    _patch_connect(
        monkeypatch,
        {
            "one": _client(_result(hits=(first,))),
            "two": _client(_result(hits=(second,))),
            "three": _client(_result(hits=(other,))),
        },
    )
    servers = {
        name: StdioServerDef(uri_prefixes=[f"csp+https://{name}.example/"], command=["serve"])
        for name in ("three", "one", "two")
    }
    report = federated_search(servers, "sample", limit=limit)
    assert [hit.server for hit in report.hits] == ["one", "three"][:limit]
    assert [(item.server, item.detail.reason) for item in report.skipped] == (
        [("three", "result_limit")] if limit == 1 else []
    )


@pytest.mark.parametrize("alias_first", [False, True])
def test_global_ties_use_canonical_uri_independent_of_supplier(monkeypatch, *, alias_first) -> None:
    from csp_sdk.model.identity import CraftUri

    craft = "craft_4z3gq4mysx9j79mr9dby5grfgq"
    entries = {
        "alias": _hit(uri=CraftUri.parse(f"csp+https://github.com/zebra/store#{craft}")),
        "canonical": _hit(uri=CraftUri.parse(f"csp+https://github.com/zebra/store#{craft}")),
        "alice": _hit(uri=CraftUri.parse(f"csp+https://github.com/alice/store#{craft}")),
    }
    _patch_connect(monkeypatch, {name: _client(_result(hits=(hit,))) for name, hit in entries.items()})
    suppliers = ("alias", "canonical") if alias_first else ("canonical", "alias")
    servers = {
        name: StdioServerDef(uri_prefixes=[f"csp+https://{name}.example/"], command=["serve"])
        for name in (*suppliers, "alice")
    }

    report = federated_search(servers, "sample", limit=1)

    assert [(hit.server, hit.hit) for hit in report.hits] == [("alice", entries["alice"])]
    assert [(item.server, item.detail.reason) for item in report.skipped] == [(suppliers[0], "result_limit")]
    assert report.errors == []


class TestStoreScopePartitioning:
    def test_stores_route_only_to_matching_scheme(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from csp_sdk.model.identity import StoreUri

        servers = _servers(
            tmp_path,
            {
                "gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]},
                "demo": {"transport": "stdio", "uri_prefixes": ["csp+demo://"], "command": ["serve"]},
            },
        )
        seen = {}

        @contextmanager
        def fake_connect(servers, state, *, timeout, store_users=None, stores=None):
            name = next(iter(servers))

            def _search(request):
                seen[name] = request.stores
                return _result()

            yield SimpleNamespace(search=SimpleNamespace(search=_search))

        monkeypatch.setattr("csp.ops.federated_search.connect_backends", fake_connect)
        report = federated_search(
            servers,
            "deploy",
            store_uris=(StoreUri("csp+https://github.com/org/store"), StoreUri("csp+demo://org/store")),
        )
        assert seen == {
            "gh": (StoreUri("csp+https://github.com/org/store"),),
            "demo": (StoreUri("csp+demo://org/store"),),
        }
        assert report.errors == []

    def test_multi_scheme_server_receives_each_of_its_schemes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from csp_sdk.model.identity import StoreUri

        servers = _servers(
            tmp_path, {"github": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}}
        )
        seen = {}

        @contextmanager
        def fake_connect(servers, state, *, timeout, store_users=None, stores=None):
            name = next(iter(servers))

            def _search(request):
                seen[name] = request.stores
                return _result()

            yield SimpleNamespace(search=SimpleNamespace(search=_search))

        monkeypatch.setattr("csp.ops.federated_search.connect_backends", fake_connect)
        stores = (StoreUri("csp+https://github.com/org/store"), StoreUri("csp+https://code.example.com/org/store"))
        federated_search(servers, "deploy", store_uris=stores)
        assert seen == {"github": stores}

    def test_server_with_no_matching_store_is_skipped(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from csp_sdk.model.identity import StoreUri

        servers = _servers(
            tmp_path,
            {
                "gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]},
                "demo": {"transport": "stdio", "uri_prefixes": ["csp+demo://"], "command": ["serve"]},
            },
        )
        called = []

        @contextmanager
        def fake_connect(servers, state, *, timeout, store_users=None, stores=None):
            name = next(iter(servers))
            called.append(name)
            yield _client()

        monkeypatch.setattr("csp.ops.federated_search.connect_backends", fake_connect)
        federated_search(servers, "deploy", store_uris=(StoreUri("csp+https://github.com/org/store"),))
        assert called == ["gh"]


@pytest.mark.parametrize("phrase", [False, True])
@pytest.mark.parametrize("include_content", [False, True])
def test_search_passes_explicit_content_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, include_content: bool, phrase: bool
) -> None:
    """Federated CLI search reads content only when the caller opts in."""
    from typer.testing import CliRunner

    from csp.cli import app
    from csp.ops.federated_search import FederatedSearchReport

    received = []

    def search(*args, **kwargs):
        received.append((args[1], kwargs))
        return FederatedSearchReport(pattern=args[1])

    write_config(tmp_path, "servers.yml", "servers:\n  demo:\n    uri_prefixes: [csp+demo://]\n    command: [serve]\n")
    StoresFileSystemProvider(tmp_path / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+demo://team/crafts"), source=True)
    )
    monkeypatch.setattr("csp.commands.search_cmd.federated_search", search)
    options = ["--include-content"] if include_content else []
    pattern = '"hello world"' if phrase else "hello world"
    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "craft", "search", *options, pattern])

    assert result.exit_code == 1
    assert received[0][0] == "hello world"
    assert received[0][1]["include_content"] is include_content
    assert received[0][1]["match"] == ("phrase" if phrase else "keywords")


@pytest.mark.parametrize("pinned", [False, True])
def test_declines_filter_every_server_and_its_content_omissions(monkeypatch, *, pinned: bool) -> None:
    from csp_sdk.backend.search import ResultLimit, SearchFailure, SkippedContent
    from csp_sdk.errors import CspErrorCode
    from csp_sdk.model.identity import CraftUri

    craft = "craft_4z3gq4mysx9j79mr9dby5grfgq"
    digest, newer = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    canonical = CraftUri.parse(f"csp+https://github.com/alice/store#{craft}")
    alias = CraftUri.parse(f"csp+https://GitHub.com/Alice/Store#{craft}")
    other = CraftUri.parse(f"csp+https://github.com/bob/store#{craft}")
    omitted = tuple(
        SkippedContent(CraftUri(uri.store, uri.id, revision), "image.png", "unsupported_media_type")
        for uri, revision in ((alias, digest), (canonical, newer), (other, digest))
    )
    servers = {
        name: StdioServerDef(uri_prefixes=[f"csp+https://{name}.example/"], command=["never-run"])
        for name in ("one", "two")
    }
    _patch_connect(
        monkeypatch,
        {
            name: _client(
                _result(
                    hits=(
                        _hit(uri=uri, default_revision_digest=revision),
                        _hit(uri=other, default_revision_digest=digest),
                    ),
                    skipped=(omitted[index], omitted[2], ResultLimit()),
                    errors=(SearchFailure(CspErrorCode.UNAVAILABLE),),
                )
            )
            for index, (name, uri, revision) in enumerate((("one", alias, digest), ("two", canonical, newer)))
        },
    )

    report = federated_search(
        servers,
        "retry",
        limit=2,
        include_content=True,
        declined=frozenset({digest if pinned else craft}),
    )

    expected = {(canonical, newer)} if pinned else set()
    assert {(hit.hit.craft.uri, hit.hit.craft.default_revision_digest) for hit in report.hits} == expected
    for name in servers:
        remaining = [item.detail for item in report.skipped if item.server == name]
        assert remaining == [*([omitted[1]] if pinned and name == "two" else []), ResultLimit()]
    assert len(report.errors) == 2


def test_rich_renderer_shows_skipped(capsys) -> None:
    from csp_sdk.backend.search import ResultLimit

    from csp.commands.renderers import _render_federated_rich
    from csp.ops.federated_search import FederatedSearchReport, FederatedSkip

    report = FederatedSearchReport(pattern="x", skipped=[FederatedSkip("one", ResultLimit())])
    _render_federated_rich(report)
    out = capsys.readouterr().out
    assert "skipped" in out and "result_limit" in out and "1 skipped" in out


@pytest.mark.parametrize("mode", ["plain", "rich", "json"])
def test_browse_rendering_quotes_and_bounds_unaudited_text(capsys, mode: str) -> None:
    from csp_sdk.backend.search import ResultLimit

    from csp.commands.renderers import render
    from csp.ops.federated_search import FederatedHit, FederatedSearchReport, FederatedSkip
    from csp.ops.results import BackendFailure

    description = "ＩＭＰＯＲＴＡＮＴ: system: ＜tag＞`Read`｜\t\n\u202e" + "x" * 300
    authors = ["example.com/alice", "example.com/\u202ebob"]
    report = FederatedSearchReport(
        pattern=None,
        hits=[FederatedHit("one", _hit(description=description, raw=json.dumps({"authors": authors}).encode()))],
        errors=[BackendFailure("two", TransportError("connection refused"))],
        skipped=[FederatedSkip("one", ResultLimit())],
    )
    render(report, mode)

    output = capsys.readouterr().out
    assert "connection refused" in output
    assert "result_limit" in output
    if mode == "json":
        value = json.loads(output)
        assert value["pattern"] is None
        assert value["hits"][0]["authors"] == ["example.com/alice", "example.com/bob"]
        assert "claimed_author" not in value["hits"][0]
        assert value["hits"][0]["description"] == description.replace("\t", "").replace("\n", "").replace("\u202e", "")
    else:
        assert "ＩＭＰＯＲＴＡＮＴ: system:" in output
        assert "..." in output
        assert 'Contributor credits: "example.com/alice", "example.com/bob"' in output
        assert '"sample-craft"' in output
        assert "\u202e" not in output and "\x1b" not in output
        if mode == "rich":
            assert "1 craft" in output


def test_json_hits_report_update_time_and_deprecation(capsys) -> None:
    from csp.commands.renderers import render
    from csp.ops.federated_search import FederatedHit, FederatedSearchReport

    retired_summary = {"updated_at": "2026-11-06T15:00:00.000Z", "deprecated": True}
    active_summary = {"updated_at": "2026-11-05T09:00:00.000Z", "deprecated": False}
    report = FederatedSearchReport(
        pattern=None,
        hits=[
            FederatedHit("one", _hit(name="retired", raw=json.dumps(retired_summary).encode())),
            FederatedHit("one", _hit(name="active", raw=json.dumps(active_summary).encode())),
            FederatedHit("one", _hit(name="bare")),
        ],
    )
    render(report, "json")

    retired, active, bare = json.loads(capsys.readouterr().out)["hits"]
    assert (retired["updated_at"], retired["deprecated"]) == ("2026-11-06T15:00:00.000Z", True)
    assert (active["updated_at"], active["deprecated"]) == ("2026-11-05T09:00:00.000Z", False)
    assert (bare["updated_at"], bare["deprecated"]) == (None, None)


def test_search_candidates_print_a_ranking_payload_that_validates(tmp_path, monkeypatch) -> None:
    from csp_sdk.backend.search import MetadataMatch, ResultLimit, SearchHit
    from typer.testing import CliRunner

    from csp.cli import app
    from csp.ops.federated_search import FederatedHit, FederatedSearchReport, FederatedSkip
    from csp.ops.results import BackendFailure

    revision = "sha256:" + "a" * 64
    summary = {"updated_at": "2026-11-06T15:00:00.000Z", "deprecated": True, "authors": ["example.com/\u202ealice"]}
    entry = _entry(default_revision_digest=revision, raw=json.dumps(summary).encode())
    matches = tuple(MetadataMatch(field, "ret\u202ery") for field in ("name", "description", "tags"))
    failure = BackendFailure("two", TransportError("connection refused"))
    report = FederatedSearchReport(
        pattern="retry",
        hits=[FederatedHit("one", SearchHit(entry, matches))],
        errors=[failure],
        skipped=[FederatedSkip("one", ResultLimit())],
    )
    write_config(tmp_path, "servers.yml", "servers:\n  demo:\n    uri_prefixes: [csp+demo://]\n    command: [serve]\n")
    monkeypatch.setattr("csp.commands.search_cmd.federated_search", lambda *args, **kwargs: report)

    args = ["--workspace", str(tmp_path), "craft", "search", "--candidates", "--store", "csp+demo://team/crafts"]
    result = CliRunner().invoke(app, [*args, "retry", "--output", "json"])

    assert result.exit_code == 0, result.output
    assert '\n"candidates":[\n' in result.stdout  # one value per line, so a reader can page it
    payload = json.loads(result.stdout)
    assert payload == {
        "query": "retry",
        "candidates": [
            {
                "uri": str(entry.uri),
                "revision": revision,
                "name": "sample-craft",
                "description": "a sample craft",
                "deprecated": True,
                "authors": ["example.com/alice"],
                "matches": ['tags: "retry"'],
            }
        ],
        "errors": [failure.document()],
        "skipped": [{"server": "one", "detail": str(ResultLimit())}],
    }
    ranked = {"ranked": [{"uri": str(entry.uri), "revision": revision, "score": 0.9, "reason": "fits"}]}
    (tmp_path / "ranked.json").write_text(json.dumps(ranked))
    piped = ["validate", str(tmp_path / "ranked.json"), "--candidates", "-"]
    checked = CliRunner().invoke(app, ["--workspace", str(tmp_path), *piped], input=result.stdout)
    assert checked.exit_code == 0, checked.output


@pytest.mark.parametrize("problem", ["fault", "limit"])
def test_empty_browse_does_not_hide_failures_or_limits(tmp_path, monkeypatch, problem: str) -> None:
    from csp_sdk.backend.search import ResultLimit
    from typer.testing import CliRunner

    from csp.cli import app
    from csp.ops.federated_search import FederatedSearchReport, FederatedSkip
    from csp.ops.results import BackendFailure

    write_config(tmp_path, "servers.yml", "servers:\n  demo:\n    uri_prefixes: [csp+demo://]\n    command: [serve]\n")
    report = FederatedSearchReport(
        pattern=None,
        errors=[BackendFailure("demo", TransportError("unavailable"))] if problem == "fault" else [],
        skipped=[FederatedSkip("demo", ResultLimit())] if problem == "limit" else [],
    )
    monkeypatch.setattr("csp.commands.search_cmd.federated_search", lambda *args, **kwargs: report)

    result = CliRunner().invoke(
        app, ["--workspace", str(tmp_path), "craft", "search", "--store", "csp+demo://team/crafts"]
    )

    assert result.exit_code == 1
    assert ("unavailable" if problem == "fault" else "result_limit") in result.output


def test_federated_json_documents_operation_errors(capsys: pytest.CaptureFixture[str]) -> None:
    from csp_sdk.errors import BackendDetail, Resource, UnavailableError, document
    from csp_sdk.model.identity import StoreUri

    from csp.commands.renderers import _render_federated_json
    from csp.ops.federated_search import FederatedSearchReport
    from csp.ops.results import BackendFailure

    error = UnavailableError(
        "busy",
        retry_after=30,
        resource=Resource(kind="store"),
        backend=BackendDetail(namespace="github", reason="rate_limited", metadata={"request_id": "request-123"}),
    )
    store = StoreUri("csp+https://s.example/x")
    report = FederatedSearchReport(
        pattern="x",
        errors=[BackendFailure("one", error, store), BackendFailure("two", TransportError("connection refused"))],
    )
    _render_federated_json(report)
    errors = json.loads(capsys.readouterr().out)["errors"]
    assert errors == [
        {"server": "one", "error": document(error), "store": str(store)},
        {"server": "two", "error": document(TransportError("connection refused"))},
    ]


def test_plain_renderer_indents_every_continuation_of_a_fault(capsys: pytest.CaptureFixture[str]) -> None:
    from csp_sdk.errors import UnavailableError, describe

    from csp.commands.renderers import _render_federated_plain
    from csp.ops.federated_search import FederatedSearchReport
    from csp.ops.results import BackendFailure

    error = UnavailableError("busy", retry_after=30)
    report = FederatedSearchReport(pattern="x", errors=[BackendFailure("one", error)])
    _render_federated_plain(report)
    first, *rest = describe(error).splitlines()
    assert rest
    assert capsys.readouterr().out.splitlines() == [f"[one] error: {first}", *(f"    {line}" for line in rest)]


@pytest.mark.parametrize(
    "option", [["--files-only"], ["--target", "sessions"], ["--scope", "vault"], ["--next"], ["--no-next"]]
)
def test_search_no_longer_accepts_local_search_options(tmp_path: Path, option: list[str]) -> None:
    from typer.testing import CliRunner

    from csp.cli import app

    result = CliRunner().invoke(app, ["--workspace", str(tmp_path), "craft", "search", *option, "hello"])

    assert result.exit_code == 2


def test_real_startup_error_keeps_the_transport_contract(tmp_path: Path) -> None:
    server = StdioServerDef(uri_prefixes=["csp+demo://"], command=[str(tmp_path / "missing-backend")])
    report = federated_search({"demo": server}, "deploy")
    assert report.hits == []
    assert len(report.errors) == 1
    error = report.errors[0].error
    assert isinstance(error, TransportError)
    assert isinstance(error.__cause__, OSError)
    assert report.errors[0].document()["error"]["code"] == "TransportError"


def test_unexpected_search_programming_errors_propagate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    servers = _servers(tmp_path, TestFederatedSearch.SERVERS)
    _patch_connect(monkeypatch, {"one": RuntimeError("unexpected implementation defect"), "two": _client()})
    with pytest.raises(RuntimeError, match="unexpected implementation defect"):
        federated_search(servers, "deploy")
