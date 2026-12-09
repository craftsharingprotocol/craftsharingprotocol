"""Exercise real stdio sessions behind the local HTTP boundary."""

import base64
import hashlib
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from email.message import Message
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import Any, cast
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import yaml
from csp_sdk.backend import (
    BackendOperations,
    FetchResult,
    FileLink,
    FileLinkPolicy,
    ResolveResult,
    StaticBackend,
    UriPrefixAddressing,
)
from csp_sdk.client import StdioRegistration
from csp_sdk.client.stdio import RpcRetrieval
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import NotFoundError, OperationError
from csp_sdk.model import encode_index
from csp_sdk.model.craft_document import split_craft_document
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri, craft_id, new_craft_id
from csp_sdk.model.metadata import CraftMetadata, check_history, parse_metadata
from csp_sdk.model.revision import MAX_BUNDLE_BYTES, File, RevisionFiles, digest
from csp_sdk.model.schemas import document_schema
from csp_sdk.rpc._requests import (
    Delete,
    DeleteRevision,
    Deprecate,
    FetchAsset,
    Publish,
    Revoke,
    StoreCreate,
    StoreUpdate,
    Undeprecate,
    Unrevoke,
    Update,
)
from csp_sdk.rpc.dispatch import Dispatcher
from csp_sdk.rpc.wire import (
    ERROR_NAMES,
    encode_content,
    encode_publication,
    encode_resolve,
    project_fetch,
    string,
)
from jsonschema import Draft202012Validator

from csp_inspector import app
from csp_inspector.discovery import Discovery, discover
from csp_inspector.examples import ExampleProvider, NamedExamples, build_examples
from csp_inspector.revisions import prepare_files
from csp_inspector.server import handler_for


def parse_craft_metadata(raw: bytes) -> CraftMetadata:
    """Parse verified native test documents through their explicit entrypoint."""
    return parse_metadata(split_craft_document(raw)[0])


PEER = """
import json, sys
from pathlib import Path
log = Path(sys.argv[1])
for line in sys.stdin:
    request = json.loads(line)
    first = request[0] if isinstance(request, list) else request
    if first["params"].get("simulate") == "blocked":
        import time
        while not log.with_suffix(".release").exists():
            time.sleep(0.01)
    if isinstance(request, list):
        replies = []
        for item in reversed(request):
            with log.open("a") as out:
                out.write(json.dumps({"id": item["id"], "method": item["method"]}) + "\\n")
            reply = {"jsonrpc": "2.0", "id": item["id"]}
            if item["params"].get("simulate") == "item-error":
                reply["error"] = {"code": 1001, "message": "not-found"}
            else:
                reply["result"] = {"params": item["params"]}
            replies.append(reply)
        print(json.dumps(replies), flush=True)
        continue
    with log.open("a") as out:
        out.write(json.dumps({"id": request["id"], "method": request["method"], "raw": line}) + "\\n")
    if request["method"] == "rpc.discover":
        required = {"stores/resolve": ["store_uri"], "crafts/fetch": ["craft_uri"],
                    "crafts/list": ["store_uri"], "crafts/publish": ["craft_uri", "revision"],
                    "examples/future": ["target"]}
        result = {"openrpc": "1.4.1", "info": {"title": "Peer", "version": "0.19.0"},
                  "methods": [{"name": method,
                               "params": [{"name": field, "required": True} for field in required[method]] +
                                         ([{"name": "source_craft_uri", "required": False}]
                                          if method == "crafts/publish" else [])}
                              for method in
                              ("stores/resolve", "crafts/fetch", "crafts/list",
                               "crafts/publish", "examples/future")]}
    elif request["params"].get("simulate") == "exact":
        sys.stdout.write(' { "jsonrpc": "2.0", "id": ' + str(request["id"]) + ', "result": {"number":1.2300,"count":9007199254740993,"text":"<script>"} }\\n')
        sys.stdout.flush()
        continue
    elif request["params"].get("simulate") == "future-error":
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {"code": 1009, "message": "unavailable", "data": {"reason": "future_reason", "extension": ["future"]}}}), flush=True)
        continue
    elif request["params"].get("simulate") == "eof":
        break
    elif request["params"].get("simulate") in ("read-error", "foreign-error"):
        foreign = request["params"]["simulate"] == "foreign-error"
        data = {"diagnostic_id": "backend-reference", "extension": ["future"]} if foreign else {"resource": {"kind": "revision"}}
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32099 if foreign else 1001, "message": "missing", "data": data}}), flush=True)
        continue
    elif request["params"].get("store_uri") == "csp+demo://example/denied":
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"],
                          "error": {"code": 1003, "message": "permission-denied"}}), flush=True)
        continue
    else:
        result = {"params": request["params"]}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
"""


@contextmanager
def inspector(tmp_path: Path, named_examples: NamedExamples | None = None) -> Iterator[tuple[str, Path]]:
    log = tmp_path / "requests.jsonl"
    session = StdioSession(
        StdioRegistration(
            addressing=UriPrefixAddressing("csp+demo://"), command=(sys.executable, "-u", "-c", PEER, str(log))
        )
    )
    try:
        discovery, discovery_document = discover(session)
        with ThreadingHTTPServer(
            ("127.0.0.1", 0),
            handler_for(
                session,
                discovery,
                "test-token",
                ExampleProvider(session, discovery.methods, RpcRetrieval(session).fetch, None),
                discovery_document=discovery_document,
                named_examples=named_examples,
            ),
        ) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}", log
            finally:
                server.shutdown()
                thread.join()
    finally:
        session.close()


def post(
    url: str,
    method: str,
    params: object,
    *,
    token: str = "test-token",
    origin: str | None = None,
    confirm: bool | None = None,
    capture: bool = False,
) -> dict:
    headers = {"Content-Type": "application/json", "X-CSP-Inspector-Token": token}
    if origin is not None:
        headers["Origin"] = origin
    payload = {"method": method, "params": params}
    if confirm is not None:
        payload["confirm"] = confirm
    request = Request(
        url + ("/api/exchange" if capture else "/api/request"),
        json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    with urlopen(request) as response:
        return json.load(response)


def test_discovery_preserves_parameter_schemas_and_references() -> None:
    document = json.loads((Path(__file__).parents[3] / "specification/spec/openrpc.json").read_text())
    session = Mock(spec=StdioSession)
    session.request.return_value = document
    discovered, retained = discover(session)
    search = next(method for method in document["methods"] if method["name"] == "crafts/search")
    assert discovered.parameters["crafts/search"] == search["params"]
    assert discovered.components == document["components"]
    assert discovered.schemas == document["components"]["schemas"]
    assert retained == document
    session.request.assert_called_once_with("rpc.discover", {})


@pytest.mark.parametrize("components", [None, {"schemas": []}])
def test_discovery_rejects_invalid_schema_definitions(components: object) -> None:
    session = Mock(spec=StdioSession)
    session.request.return_value = {
        "openrpc": "1.4.1",
        "info": {"title": "Peer", "version": "0.19.0"},
        "methods": [],
        "components": components,
    }
    with pytest.raises(InvalidDataError, match="invalid discovery schemas"):
        discover(session)


def test_discovery_and_multiple_requests_share_one_process(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, log):
        with urlopen(url + "/api/methods") as response:
            advertised = json.load(response)
            parameters = advertised.pop("parameters")
            assert parameters["crafts/publish"] == [
                {"name": name, "required": True} for name in ("craft_uri", "revision")
            ] + [{"name": "source_craft_uri", "required": False}]
            assert advertised.pop("schemas") == {}
            assert advertised.pop("discovery_document")["info"]["title"] == "Peer"
            actions = advertised.pop("error_action_text")
            root = Path(__file__).parents[3]
            spec = json.loads((root / "specification/spec/openrpc.json").read_text())
            local = json.loads((root / "sdk/error_codes.json").read_text())["operation-errors"]
            jsonrpc = spec["x-csp-jsonrpc-errors"]
            named = {
                **spec["x-csp-errors"],
                **spec["x-csp-client-errors"],
                **local,
                **{error["name"]: error for error in jsonrpc if "name" in error},
            }
            numbered = {str(error["code"]): error for error in jsonrpc if "name" not in error}
            assert actions == {
                name: spec["x-csp-error-actions"][error["action"]] for name, error in (named | numbered).items()
            }
            draft = advertised["examples"].pop("crafts/publish")
            assert draft["craft_uri"].startswith("<store_uri>#craft_")
            publication = Publish.model_validate(
                {**draft, "craft_uri": draft["craft_uri"].replace("<store_uri>", "csp+demo://example/store")}
            )
            uri = CraftUri.parse(publication.craft)
            assert str(uri.store) == "csp+demo://example/store"
            assert parse_craft_metadata(publication.revision.build().files.get("CRAFT.md").content).id == uri.id
            assert advertised == {
                "methods": [
                    "stores/resolve",
                    "crafts/fetch",
                    "crafts/list",
                    "crafts/publish",
                    "examples/future",
                ],
                "read_methods": ["stores/resolve", "crafts/fetch", "crafts/list"],
                "replayable_methods": ["crafts/publish"],
                "required_params": {
                    "stores/resolve": ["store_uri"],
                    "crafts/fetch": ["craft_uri"],
                    "crafts/list": ["store_uri"],
                    "crafts/publish": ["craft_uri", "revision"],
                    "examples/future": ["target"],
                },
                "max_file_bytes": MAX_BUNDLE_BYTES,
                "error_names": {str(code): name for code, name in ERROR_NAMES.items()},
                "search_failures": sorted(spec["x-csp-search-failures"]),
                "preview_types": {},
                "auto_preview_max_bytes": 10_000_000,
                "examples": {
                    "stores/resolve": {"store_uri": "<store_uri>"},
                    "crafts/fetch": {"craft_uri": "<craft_uri>"},
                    "crafts/list": {"store_uri": "<store_uri>"},
                    "examples/future": {"target": "<target>"},
                },
                "named_examples": {},
            }
        for number, store in enumerate(("csp+demo://example/first", "csp+demo://example/second"), start=2):
            assert post(url, "stores/resolve", {"store_uri": store}) == {
                "jsonrpc": "2.0",
                "id": number,
                "result": {"params": {"store_uri": store}},
            }
        with urlopen(url) as response:
            page = response.read().decode()
            assert 'content="test-token"' in page
            assert 'name="csp-inspector-craft-document-filename" content="CRAFT.md"' in page
            assert 'name="csp-inspector-craft-manifest-filename" content="craft_manifest.json"' in page
            assert 'name="csp-inspector-craft-index-filename" content="craft_index.json"' in page
            assert '<img src="/logo.svg"' in page
            assert '<nav id="methods" aria-label="Read-only RPC methods"' in page
            assert '<nav id="write-methods" aria-label="Write RPC methods"' in page
            assert '<div class="request-head">' in page
            assert '<div class="actions">' in page
            assert page.index("<h1>Request</h1>") < page.index('id="request-examples"') < page.index('id="send"')
            assert 'id="reset-example"' not in page
            assert "Examples are illustrative" not in page
            nonce = page.split('name="csp-inspector-style-nonce" content="')[1].split('"')[0]
            assert f"'nonce-{nonce}'" in response.headers["Content-Security-Policy"]
            assert "unsafe-inline" not in response.headers["Content-Security-Policy"]
            assert (
                "img-src 'self' blob:; media-src blob:; frame-src blob:;" in response.headers["Content-Security-Policy"]
            )
            assert "https:" not in response.headers["Content-Security-Policy"]
            assert ">Send</button>" in page
            assert "Cmd+Enter to send" in page
            assert 'id="response-time"' in page
            assert 'role="radiogroup" aria-label="Request and response display"' in page
            assert 'id="display-json" type="radio" name="display-mode" value="json"' in page
            assert 'aria-label="Formatted JSON-RPC response"' in page
        with urlopen(url + "/yaml-editor.bundle.js") as response:
            assert b"CodeMirror" in response.read()
        with urlopen(url + "/frontend/dom.js") as response:
            assert response.headers.get_content_type() == "text/javascript"
            assert b"export class InspectorView" in response.read()
            assert "script-src 'self'" in response.headers["Content-Security-Policy"]
        for path in ("/frontend/missing.js", "/frontend/../app.py", "/frontend/%2e%2e/app.py"):
            with pytest.raises(HTTPError) as rejected:
                urlopen(url + path)
            assert rejected.value.code == HTTPStatus.NOT_FOUND
        for route, title in (("/logo.svg", b"Craft Sharing Protocol"), ("/store-mark.svg", b"CSP Store")):
            with urlopen(url + route) as response:
                assert response.headers.get_content_type() == "image/svg+xml"
                assert b"<title>" + title + b"</title>" in response.read()
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        assert [item["method"] for item in entries] == [
            "rpc.discover",
            "stores/resolve",
            "stores/resolve",
        ]
        assert [item["id"] for item in entries] == [1, 2, 3]


@pytest.mark.parametrize(
    ("method", "params", "token", "origin", "expected"),
    [
        ("crafts/publish", {}, "test-token", None, 403),
        ("stores/resolve", [], "test-token", None, 400),
        ("stores/resolve", {}, "invalid", None, 403),
        ("stores/resolve", {}, "test-token", "https://other.example", 403),
    ],
)
@pytest.mark.parametrize("capture", [False, True])
def test_rejects_unsafe_requests(
    tmp_path: Path, method: str, params: object, token: str, origin: str | None, expected: int, capture: bool
) -> None:
    with inspector(tmp_path) as (url, log):
        with pytest.raises(HTTPError) as exc:
            post(url, method, params, token=token, origin=origin, capture=capture)
        assert exc.value.code == expected
        failure = json.load(exc.value)["inspector_error"]
        assert failure["retryable"] is False
        assert failure["code"] in {"PermissionDenied", "InvalidParameter"}
        assert [json.loads(line)["method"] for line in log.read_text().splitlines()] == ["rpc.discover"]


def test_rejects_dns_rebinding_host(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, log):
        request = Request(url + "/api/methods", headers={"Host": "attacker.example"})
        with pytest.raises(HTTPError) as exc:
            urlopen(request)
        assert exc.value.code == 400
        assert [json.loads(line)["method"] for line in log.read_text().splitlines()] == ["rpc.discover"]


def test_backend_error_is_shown_without_killing_the_session(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, log):
        assert post(url, "stores/resolve", {"store_uri": "csp+demo://example/denied"}) == {
            "jsonrpc": "2.0",
            "id": 2,
            "error": {"code": 1003, "message": "permission-denied"},
        }
        assert post(url, "stores/resolve", {"store_uri": "csp+demo://example/store"}) == {
            "jsonrpc": "2.0",
            "id": 3,
            "result": {"params": {"store_uri": "csp+demo://example/store"}},
        }
        assert len(log.read_text().splitlines()) == 3


def test_advertised_writes_require_confirmation_and_unknown_methods_default_to_write(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, log):
        with pytest.raises(HTTPError) as denied:
            post(url, "examples/future", {})
        assert denied.value.code == 403
        with pytest.raises(HTTPError) as missing:
            post(url, "crafts/update", {}, confirm=True)
        assert missing.value.code == 400
        assert post(url, "crafts/publish", {"value": 1}, confirm=True) == {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"params": {"value": 1}},
        }
        assert post(url, "examples/future", {}, confirm=True) == {"jsonrpc": "2.0", "id": 3, "result": {"params": {}}}
        assert post(url, "crafts/list", {}) == {"jsonrpc": "2.0", "id": 4, "result": {"params": {}}}
        assert [json.loads(line)["method"] for line in log.read_text().splitlines()] == [
            "rpc.discover",
            "crafts/publish",
            "examples/future",
            "crafts/list",
        ]


@pytest.mark.parametrize("capture", [False, True])
def test_retryable_write_failure_is_not_retried(tmp_path: Path, capture: bool) -> None:
    with inspector(tmp_path) as (url, log):
        with pytest.raises(HTTPError) as failure:
            post(url, "crafts/publish", {"simulate": "eof"}, confirm=True, capture=capture)
        assert failure.value.code == 502
        result = json.load(failure.value)
        assert set(result) == ({"request", "inspector_error"} if capture else {"inspector_error"})
        if capture:
            assert result["request"] == json.loads(log.read_text().splitlines()[-1])["raw"]
        assert result["inspector_error"]["code"] == "TransportError"
        assert result["inspector_error"]["data"] == {}
        assert result["inspector_error"]["retryable"] is True
        assert len(log.read_text().splitlines()) == 2


def test_large_published_payload_is_not_cut_off_at_64_kib(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, _):
        content = "x" * 70_000
        assert post(url, "crafts/publish", {"content": content}, confirm=True) == {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"params": {"content": content}},
        }


def _examples(
    methods: dict[str, tuple[str, ...]], scheme: str, live: FetchResult | None = None, by: str | None = None
) -> dict[str, dict]:
    host = "storage.example" if scheme == "csp+https" else "example"
    uri = CraftUri(StoreUri(f"{scheme}://{host}/store"), "craft_4z3gq4mysx9j79mr9dby5grfgq")
    return build_examples(methods, uri, live, UserUri(by) if by else None)


@pytest.mark.parametrize("store", ["csp+file:///srv/crafts/team", "csp+https://crafts.example/team/library"])
def test_examples_use_the_explicit_store_for_reads_and_writes(store: str) -> None:
    uri = CraftUri(StoreUri(store), "craft_4z3gq4mysx9j79mr9dby5grfgq")
    methods: dict[str, tuple[str, ...]] = {
        "auth/whoami": ("store_uri_prefix",),
        "stores/resolve": ("store_uri",),
        "stores/create": ("store_uri",),
        "crafts/fetch": ("craft_uri",),
        "crafts/assets/fetch": ("craft_uri", "path"),
        "crafts/search": (),
        "crafts/publish": (),
        "stores/search": (),
        "crafts/list": ("store_uri",),
        "crafts/future": ("store_uri", "craft_uri"),
    }
    examples = build_examples(methods, uri)
    assert examples["auth/whoami"] == {"store_uri_prefix": store}
    assert examples["stores/search"] == {}
    assert examples["stores/resolve"] == examples["crafts/list"] == {"store_uri": store}
    assert examples["crafts/search"]["store_uris"] == [store]
    assert examples["crafts/fetch"] == {"craft_uri": str(uri)}
    assert examples["crafts/assets/fetch"]["path"] == "<path>"
    assert examples["stores/create"]["store_uri"] == "<store_uri>"
    assert examples["crafts/future"] == {"store_uri": "<store_uri>", "craft_uri": "<craft_uri>"}
    assert CraftUri.parse(examples["crafts/publish"]["craft_uri"]).store == uri.store


@pytest.mark.parametrize("scheme", ["csp+https", "csp+demo", "csp+acme"])
def test_write_examples_satisfy_wire_contract_and_have_valid_bundles(scheme: str) -> None:
    schemas = {
        "crafts/publish": Publish,
        "crafts/update": Update,
        "crafts/deprecate": Deprecate,
        "crafts/undeprecate": Undeprecate,
        "crafts/revisions/revoke": Revoke,
        "crafts/revisions/unrevoke": Unrevoke,
        "crafts/delete": Delete,
        "crafts/revisions/delete": DeleteRevision,
        "crafts/assets/fetch": FetchAsset,
        "stores/create": StoreCreate,
        "stores/update": StoreUpdate,
    }
    methods: dict[str, tuple[str, ...]] = dict.fromkeys(schemas, ())
    examples = _examples(methods, scheme, by="example.com/Alice")
    examples["stores/create"]["store_uri"] = f"{scheme}://example/new-store"
    examples["crafts/assets/fetch"]["path"] = "references/example.md"
    for method, schema in schemas.items():
        schema.model_validate(examples[method])
    publication = Publish.model_validate(examples["crafts/publish"])
    published_uri = CraftUri.parse(publication.craft)
    another = Publish.model_validate(_examples(methods, scheme)["crafts/publish"])
    assert publication.craft != another.craft
    metadata = parse_craft_metadata(publication.revision.build().files.get("CRAFT.md").content)
    assert metadata.id == published_uri.id
    assert metadata.document()["provenance"][0]["environment"]["csp.client.name"] == "csp-inspector"
    assert metadata.document()["provenance"][0]["by"] == "example.com/Alice"
    assert examples["stores/create"]["audience"] == {"scope": "personal"}
    assert examples["stores/create"]["metadata"]["curator"] == {"uri": "example.com/Alice"}
    files = authored_files(publication.revision.build().files)
    assert prepare_files({"files": files, "craft_id": published_uri.id}) == encode_publication(
        publication.revision.build().files
    )
    assert all("executable" not in file for file in authored_files(publication.revision.build().files))


@pytest.mark.parametrize(
    ("environment", "valid"),
    [
        ({"org.acme.platforms": ["linux", "darwin"], "org.acme.cache.enabled": False}, True),
        ({"org.acme.config": {"cache": True}}, False),
        ({"org.acme.platforms": ["linux", True]}, False),
        ({"os.type": 123}, False),
    ],
)
def test_file_preparation_agrees_with_exported_environment_schema(environment: dict, *, valid: bool) -> None:
    """File authoring schemas and publication preparation enforce the same environment structure."""
    publication = Publish.model_validate(_examples({"crafts/publish": ()}, "csp+demo")["crafts/publish"])
    file = publication.revision.build().files.get("CRAFT.md")
    metadata = parse_craft_metadata(file.content).document()
    metadata["evidence"] = [{"summary": "Observed", "environment": environment}]
    assert Draft202012Validator(document_schema("craft_metadata")).is_valid(metadata) is valid
    _, body, _ = split_craft_document(file.content)
    authored = {"files": [{"path": file.path, "text": "---\n" + yaml.safe_dump(metadata) + "---\n" + body}]}
    if valid:
        result = (
            Publish.model_validate({"craft_uri": publication.craft, **prepare_files(authored)})
            .revision.build()
            .files.get("CRAFT.md")
        )
        assert parse_craft_metadata(result.content).document()["evidence"][0]["environment"] == environment
    else:
        with pytest.raises(InvalidDataError):
            prepare_files(authored)


def test_asset_preview_types_and_templates_are_available_without_backend_reads() -> None:
    session = Mock(
        spec=StdioSession,
        registration=StdioRegistration(
            addressing=UriPrefixAddressing("csp+https://crafts.example/"), command=("backend",)
        ),
    )
    methods: dict[str, tuple[str, ...]] = {"crafts/assets/fetch": ("craft_uri", "path")}
    provider = ExampleProvider(session, methods, Mock(), None)
    with ThreadingHTTPServer(
        ("127.0.0.1", 0), handler_for(session, Discovery(methods, {}, {}), "token", provider)
    ) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/methods") as response:
                advertised = json.load(response)
                assert advertised["examples"]["crafts/assets/fetch"] == {
                    "craft_uri": "<pinned_craft_uri>",
                    "path": "<path>",
                }
                assert advertised["preview_types"]["image/png"] == "image"
                assert advertised["preview_types"]["application/pdf"] == "pdf"
                assert "image/svg+xml" not in advertised["preview_types"]
        finally:
            server.shutdown()
            thread.join()
    session.request.assert_not_called()


def resolution(store: StoreUri) -> ResolveResult:
    """Return valid Resolve metadata for a live example store."""
    return ResolveResult(
        dump(
            {
                "csp_spec": "0.19.0",
                "uri": str(store),
                "name": "fixture",
                "description": "",
                "guidelines": "",
                "tags": [],
                "curator": {"uri": "github.com/alice"},
            }
        )
    )


def authored_files(files: RevisionFiles) -> list[dict]:
    publication = encode_publication(files)
    revision = publication["revision"]
    assert isinstance(revision, dict)
    assets = revision.get("assets", {})
    assert isinstance(assets, dict)
    return [
        {"path": "CRAFT.md", "text": revision["document"]},
        *({"path": path, **asset} for path, asset in assets.items()),
    ]


def live_fixture(*, signals: bool = False, binary: bool = False) -> FetchResult:
    publication = Publish.model_validate(
        _examples({"crafts/publish": ()}, "csp+https", by="github.com/alice")["crafts/publish"]
    )
    uri = CraftUri.parse(publication.craft)
    files = publication.revision.build().files
    if signals or binary:
        bundle = authored_files(publication.revision.build().files)
        if signals:
            bundle.append(
                {
                    "path": "references/first-craft-signals.csv",
                    "text": "signal_id,next_step\nexample,Draft a lesson\n",
                }
            )
        if binary:
            bundle.append({"path": "content/payload.bin", "base64": base64.b64encode(b"\xff" * (1024 * 1024)).decode()})
        files = (
            Publish.model_validate(
                {
                    **publication.model_dump(by_alias=True, exclude_unset=True),
                    **prepare_files({"files": bundle, "craft_id": CraftUri.parse(publication.craft).id}),
                }
            )
            .revision.build()
            .files
        )
    current = digest(files.get("craft_manifest.json").content)
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": uri.id,
            "default_revision_digest": current,
            "updated_at": "2026-10-21T00:00:00.000Z",
            "revisions": {current: {"published_at": "2026-10-21T00:00:00.000Z", "by": "github.com/alice"}},
        },
        uri.store,
    )
    return FetchResult(uri, index, files)


def test_live_update_uses_a_template_when_backend_identity_is_unavailable() -> None:
    live = live_fixture(signals=True)
    methods: dict[str, tuple[str, ...]] = {"crafts/fetch": (), "crafts/update": ()}
    examples = build_examples(methods, live=live)
    assert examples["crafts/fetch"] == {"craft_uri": str(live.uri)}
    assert examples["crafts/update"]["expected_index_digest"] == "sha256:" + "0" * 64


@pytest.mark.parametrize("outcome", ["valid", "inline", "wrong-hash", "untrusted", "redirect"])
def test_app_downloads_verified_files_for_examples_and_update(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], outcome: str
) -> None:
    """The application root wires one origin policy into both explicit file-loading flows."""
    live = live_fixture(binary=True)
    payload = live.files.get("content/payload.bin")
    provider = Mock(
        side_effect=lambda uri, file: FileLink(
            file.path, "https://storage.example/file?secret=capability", uri, len(file.content)
        )
    )
    operations = BackendOperations(
        fetch=Mock(side_effect=lambda uri: replace(live, uri=uri)),
        resolve=Mock(return_value=resolution(live.uri.store)),
        file_link=FileLinkPolicy().wrap(provider),
        update=Mock(side_effect=AssertionError("loading files must not write")),
    )
    addressing = UriPrefixAddressing("csp+https://")
    dispatcher = Dispatcher(StaticBackend(replace(operations, whoami=lambda _prefix: "github.com/alice"), addressing))
    session = Mock(spec=StdioSession, registration=StdioRegistration(addressing=addressing, command=("backend",)))
    session.request.side_effect = dispatcher.call
    monkeypatch.setattr(app, "StdioSession", Mock(return_value=session))
    response = MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = b"\x00" * len(payload.content) if outcome == "wrong-hash" else payload.content
    opener = Mock()
    opener.open.return_value = response
    if outcome == "redirect":
        opener.open.side_effect = HTTPError(
            "https://storage.example/file?secret=capability", 302, "redirect", Message(), None
        )
    monkeypatch.setattr("csp_sdk.client.downloads.build_opener", Mock(return_value=opener))
    monkeypatch.setattr(app.secrets, "token_urlsafe", Mock(return_value="token"))
    servers = []
    ready = Event()

    def start(address: tuple[str, int], handler: type) -> ThreadingHTTPServer:
        server = ThreadingHTTPServer(address, handler)
        servers.append(server)
        ready.set()
        return server

    monkeypatch.setattr(app, "ThreadingHTTPServer", start)
    origin = "https://other.example" if outcome == "untrusted" else "https://storage.example"
    options = [] if outcome == "inline" else ["--download-origin", origin]
    arguments = ["--uri-prefix", "csp+https://", "--port", "0", *options]
    example = ["--example-craft", str(live.uri)]
    downloadable = outcome in {"valid", "inline"}
    if not downloadable:
        with pytest.raises(SystemExit) as raised:
            app.main([*arguments, *example, "--", "backend"])
        assert raised.value.code == 1
        error = capsys.readouterr().err
        assert error.startswith(f"csp-inspector: --example-craft {live.uri}: ")
        assert "capability" not in error
        assert not servers
    thread = Thread(target=app.main, args=([*arguments, *(example if downloadable else []), "--", "backend"],))
    thread.start()
    assert ready.wait(5)
    server = servers[0]
    root = f"http://127.0.0.1:{server.server_port}"
    try:
        requests = [
            *([Request(root + "/api/methods")] if downloadable else []),
            Request(
                root + "/api/update-files",
                json.dumps(
                    {
                        "craft_uri": str(live.uri),
                        "expected_index_digest": live.index.digest,
                    }
                ).encode(),
                headers={"Content-Type": "application/json", "X-CSP-Inspector-Token": "token", "Origin": root},
            ),
        ]
        for request in requests:
            if downloadable:
                with urlopen(request) as received:
                    value = json.load(received)
                prepared = value["examples"]["crafts/update"] if request.data is None else value
                assert (
                    Update.model_validate(prepared).revision.build().files.get(payload.path).content == payload.content
                )
            else:
                with pytest.raises(HTTPError) as failure:
                    urlopen(request)
                assert failure.value.code == 400
                message = json.loads(failure.value.read())["inspector_error"]["message"]
                assert "capability" not in message
                assert (
                    message
                    == {
                        "wrong-hash": f"{payload.path}: file membership, size, hash or executable state does not match manifest",
                        "untrusted": "Restart Inspector with `--download-origin https://storage.example` to load this file.",
                        "redirect": "file download failed",
                    }[outcome]
                )
        if outcome == "inline":
            session.request_batch.assert_not_called()
            assert all("accept" not in call.args[1] for call in session.request.call_args_list)
        if outcome in {"inline", "untrusted"}:
            opener.open.assert_not_called()
        else:
            assert opener.open.call_count == 2
        if outcome == "inline":
            provider.assert_not_called()
    finally:
        server.shutdown()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert session.close.call_count == (1 if downloadable else 2)


@pytest.mark.parametrize("signals", [True, False])
def test_live_examples_use_real_state_and_consistent_publication_identity(signals: bool) -> None:
    live = live_fixture(signals=signals)
    methods: dict[str, tuple[str, ...]] = dict.fromkeys(
        [
            "crafts/fetch",
            "crafts/assets/fetch",
            "crafts/publish",
            "crafts/update",
            "crafts/deprecate",
            "crafts/revisions/revoke",
        ],
        (),
    )
    examples = _examples(methods, "csp+https", live, "github.com/alice")
    update = Update.model_validate(examples["crafts/update"])
    assert update.craft == str(live.uri)
    assert update.expected_index_digest == live.index.digest
    before = parse_craft_metadata(live.files.get("CRAFT.md").content)
    after = parse_craft_metadata(update.revision.build().files.get("CRAFT.md").content)
    check_history(before, after, live.index.default_revision_digest)
    assert after.document()["provenance"][-1]["by"] == "github.com/alice"
    assert after.document()["provenance"][-1]["environment"]["csp.client.name"] == "csp-inspector"
    assert (
        split_craft_document(update.revision.build().files.get("CRAFT.md").content)[1]
        == split_craft_document(live.files.get("CRAFT.md").content)[1]
    )
    fetch = examples["crafts/assets/fetch"]
    assert CraftUri.parse(fetch["craft_uri"]).digest == live.index.default_revision_digest
    if signals:
        assert FetchAsset.model_validate(fetch).path == "references/first-craft-signals.csv"
    else:
        assert fetch["path"] == "<path>"
    assert Deprecate.model_validate(examples["crafts/deprecate"]).expected_index_digest == live.index.digest
    assert Revoke.model_validate(examples["crafts/revisions/revoke"]).expected_index_digest == live.index.digest
    first = Publish.model_validate(examples["crafts/publish"])
    second = Publish.model_validate(_examples(methods, "csp+https", live, "github.com/alice")["crafts/publish"])
    assert len({first.craft, second.craft, str(live.uri)}) == 3
    assert (
        parse_craft_metadata(first.revision.build().files.get("CRAFT.md").content).id == CraftUri.parse(first.craft).id
    )
    assert CraftUri.parse(first.craft).store == live.uri.store
    files = authored_files(first.revision.build().files)
    assert prepare_files({"files": files, "craft_id": CraftUri.parse(first.craft).id}) == encode_publication(
        first.revision.build().files
    )


@pytest.mark.parametrize(
    "options",
    [
        ["--by", "github.com/alice"],
        ["--download-origin", "http://storage.example"],
        ["--download-origin", "https://storage.example/file"],
        ["--example-craft", "csp+demo://owner/store#craft_4z3gq4mysx9j79mr9dby5grfgq"],
        [
            "--example-craft",
            "csp+https://github.com/owner/store#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:" + "0" * 64,
        ],
    ],
)
def test_bad_example_configuration_fails_before_starting_backend(
    options: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def start(_registration: object) -> None:
        pytest.fail("backend must not start for invalid example configuration")

    monkeypatch.setattr(app, "StdioSession", start)
    with pytest.raises(SystemExit) as raised:
        app.main(["--uri-prefix", "csp+https://", *options, "--", "backend"])
    assert raised.value.code == 2


def test_malformed_example_craft_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(app, "StdioSession", Mock(side_effect=AssertionError("started a backend")))
    with pytest.raises(SystemExit) as raised:
        app.main(
            [
                "--uri-prefix",
                "csp+https://",
                "--example-craft",
                "csp+https://github.com/owner/store",
                "--",
                "x",
            ]
        )
    assert raised.value.code == 2
    error = capsys.readouterr().err
    assert "--example-craft: CraftUri: missing typed ID fragment" in error
    assert "Traceback" not in error


@pytest.mark.parametrize(
    "content",
    [
        None,
        "[]",
        '{"crafts/fetch": {" ": {}}}',
        '{"crafts/fetch": {"Retry helper": []}}',
        '{"crafts/fetch": {"Retry helper": {}, "Retry helper": {}}}',
        '{"crafts/fetch": {"Retry helper": {"value": 1e400}}}',
    ],
)
def test_bad_named_examples_are_rejected_before_launch(
    content: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "examples.json"
    if content is not None:
        path.write_text(content)
    monkeypatch.setattr(app, "StdioSession", Mock(side_effect=AssertionError("started a backend")))
    with pytest.raises(SystemExit) as raised:
        app.main(["--uri-prefix", "csp+demo://", "--examples", str(path), "--", "backend"])
    assert raised.value.code == 2
    assert "--examples:" in capsys.readouterr().err


def test_inspector_serves_named_examples_for_advertised_methods_only(tmp_path: Path) -> None:
    read = {"Inspect team store": {"store_uri": "csp+demo://example/team"}}
    named = {"stores/resolve": read, "stores/create": {"Create test store": {}}}
    with inspector(tmp_path, named) as (url, log):
        for suffix in ("", "?refresh=1"):
            with urlopen(url + "/api/methods" + suffix) as response:
                discovered = json.load(response)
                assert discovered["named_examples"] == {"stores/resolve": read}
                assert discovered["examples"]["stores/resolve"] == {"store_uri": "<store_uri>"}
        assert [json.loads(line)["method"] for line in log.read_text().splitlines()] == ["rpc.discover"]


@pytest.mark.parametrize("command", [["/nonexistent/backend"], ["sh", "-c", "exit 3"]])
def test_backend_that_cannot_start_is_reported_without_a_traceback(
    command: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        app.main(["--uri-prefix", "csp+https://", "--", *command])
    assert raised.value.code == 1
    error = capsys.readouterr().err
    assert error.startswith("csp-inspector: ")
    assert "Traceback" not in error


@pytest.mark.parametrize(
    ("arguments", "address", "expected"),
    [
        (
            ["--uri-prefix", "csp+https://"],
            "csp+https://github.com/Alice/Store",
            "csp+https://github.com/Alice/Store",
        ),
        (
            ["--uri-prefix", "csp+https://"],
            "csp+https://GitHub.com/Alice/Store",
            "csp+https://github.com/Alice/Store",
        ),
        (
            ["--uri-prefix", "csp+https://"],
            "csp+https://CODE.example/Alice/Store",
            "csp+https://code.example/Alice/Store",
        ),
        (["--uri-prefix", "csp+demo://"], "csp+demo://Alice/Store", "csp+demo://Alice/Store"),
    ],
)
def test_startup_preserves_literal_registration(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], address: str, expected: str
) -> None:
    start = Mock(return_value=Mock())
    monkeypatch.setattr(app, "StdioSession", start)
    monkeypatch.setattr(app, "discover", Mock(side_effect=KeyboardInterrupt))

    assert app.main([*arguments, "--", "backend"]) == 0

    registration = start.call_args.args[0]
    assert registration.addressing.store_identity(StoreUri(address)) == StoreUri(expected)
    family = {arguments[1].split(":", 1)[0]}
    assert registration.addressing.schemes == frozenset(family)
    start.return_value.close.assert_called_once()


def test_startup_leaves_identity_and_store_selection_to_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    prefix = "csp+https://crafts.example/"
    methods: dict[str, tuple[str, ...]] = {"auth/whoami": ("store_uri_prefix",), "stores/create": ("store_uri",)}
    session = Mock(
        spec=StdioSession,
        registration=StdioRegistration(addressing=UriPrefixAddressing(prefix), command=("backend",)),
    )
    monkeypatch.setattr(app, "StdioSession", Mock(return_value=session))
    monkeypatch.setattr(app, "discover", Mock(return_value=(Discovery(methods, {}, {}), {})))
    handler = Mock()
    monkeypatch.setattr(app, "handler_for", handler)
    monkeypatch.setattr(app, "ThreadingHTTPServer", MagicMock())

    assert app.main(["--uri-prefix", prefix, "--", "backend"]) == 0

    provider = handler.call_args.args[3]
    examples = provider.get()
    session.request.assert_not_called()
    assert examples["auth/whoami"] == {"store_uri_prefix": "<store_uri_prefix>"}
    assert examples["stores/create"]["store_uri"] == "<store_uri>"


def preload_session(monkeypatch: pytest.MonkeyPatch, fetch: Mock, failure: OperationError | None = None) -> Mock:
    addressing = UriPrefixAddressing("csp+https://")
    operations = BackendOperations(
        fetch=fetch,
        resolve=lambda store: resolution(store),
        whoami=lambda _prefix: "github.com/alice",
    )
    dispatcher = Dispatcher(StaticBackend(operations, addressing))

    def request(method: str, params: dict) -> object:
        if failure and method == "crafts/fetch":
            raise failure
        return dispatcher.call(method, params)

    session = Mock(spec=StdioSession, registration=StdioRegistration(addressing=addressing, command=("backend",)))
    session.request.side_effect = request
    monkeypatch.setattr(app, "StdioSession", Mock(return_value=session))
    methods: dict[str, tuple[str, ...]] = dict.fromkeys(
        ["auth/whoami", "crafts/fetch", "crafts/assets/fetch", "crafts/update", "crafts/revisions/revoke"], ()
    )
    monkeypatch.setattr(app, "discover", Mock(return_value=(Discovery(methods, {}, {}), {})))
    return session


def test_startup_preloads_live_examples_before_serving(monkeypatch: pytest.MonkeyPatch) -> None:
    live = live_fixture(signals=True)
    fetch = Mock(side_effect=lambda uri: replace(live, uri=uri))
    session = preload_session(monkeypatch, fetch)
    handler = Mock(side_effect=lambda *_args, **_kwargs: fetch.assert_called())
    monkeypatch.setattr(app, "handler_for", handler)
    monkeypatch.setattr(app, "ThreadingHTTPServer", MagicMock())

    assert app.main(["--uri-prefix", "csp+https://", "--example-craft", str(live.uri), "--", "backend"]) == 0

    sent = session.request.call_count
    examples = handler.call_args.args[3].get()
    assert session.request.call_count == sent
    pinned = f"{live.uri}@{live.index.default_revision_digest}"
    assert examples["crafts/assets/fetch"] == {"craft_uri": pinned, "path": "references/first-craft-signals.csv"}
    revoke = Revoke.model_validate(examples["crafts/revisions/revoke"])
    assert (revoke.craft, revoke.expected_index_digest) == (pinned, live.index.digest)
    update = Update.model_validate(examples["crafts/update"])
    assert update.expected_index_digest == live.index.digest
    after = parse_craft_metadata(update.revision.build().files.get("CRAFT.md").content)
    assert after.document()["provenance"][-1]["by"] == "github.com/alice"


def test_startup_exits_when_the_example_craft_is_unreachable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    uri = "csp+https://crafts.example/team/store#craft_4z3gq4mysx9j79mr9dby5grfgq"
    session = preload_session(monkeypatch, Mock(), NotFoundError("No such Craft"))
    server = MagicMock()
    monkeypatch.setattr(app, "ThreadingHTTPServer", server)

    with pytest.raises(SystemExit) as raised:
        app.main(["--uri-prefix", "csp+https://", "--example-craft", uri, "--", "backend"])

    assert raised.value.code == 1
    error = capsys.readouterr().err
    assert error.startswith(f"csp-inspector: --example-craft {uri}: ")
    assert "No such Craft" in error
    assert "Traceback" not in error
    server.assert_not_called()
    session.close.assert_called_once()


@pytest.mark.parametrize(
    "arguments",
    [
        ["--uri-prefix", "csp+https://", "--identity", "missing"],
    ],
)
def test_startup_rejects_retired_comparison_flag(monkeypatch: pytest.MonkeyPatch, arguments: list[str]) -> None:
    monkeypatch.setattr(app, "StdioSession", Mock(side_effect=AssertionError("started a backend")))
    with pytest.raises(SystemExit):
        app.main([*arguments, "--", "backend"])


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["--scheme", "csp+https"],
        ["--uri-prefix", "csp+https://github.com/store"],
        ["--uri-prefix", "https://github.com/"],
        ["--uri-prefix", "csp+https://github.com/", "--scheme", "csp+https"],
    ],
)
def test_startup_requires_uri_prefixes_before_launch(monkeypatch: pytest.MonkeyPatch, arguments: list[str]) -> None:
    monkeypatch.setattr(app, "StdioSession", Mock(side_effect=AssertionError("started a backend")))
    with pytest.raises(SystemExit) as error:
        app.main([*arguments, "--", "backend"])
    assert error.value.code == 2


def test_example_outside_trusted_prefix_is_rejected_before_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "StdioSession", Mock(side_effect=AssertionError("started a backend")))
    with pytest.raises(SystemExit) as error:
        app.main(
            [
                "--uri-prefix",
                "csp+https://github.com/",
                "--example-craft",
                "csp+https://other.example/team/store#craft_4z3gq4mysx9j79mr9dby5grfgq",
                "--",
                "backend",
            ]
        )
    assert error.value.code == 2


@pytest.mark.parametrize("changed_revision", [False, True])
@pytest.mark.parametrize("alias", [False, True])
def test_example_refresh_uses_latest_index_and_verified_cached_files(
    monkeypatch: pytest.MonkeyPatch, changed_revision: bool, alias: bool
) -> None:
    live = live_fixture()
    requested = (
        replace(
            live.uri,
            store=StoreUri(str(live.uri.store).replace("/store", "/STORE")),
        )
        if alias
        else live.uri
    )
    data = live.index.document()
    data["updated_at"] = "2026-10-22T00:00:00.000Z"
    files = live.files
    if changed_revision:
        update = Update.model_validate(
            _examples({"crafts/update": ()}, "csp+https", live, "github.com/alice")["crafts/update"]
        )
        files = update.revision.build().files
        current = digest(files.get("craft_manifest.json").content)
        data["default_revision_digest"] = current
        data["revisions"][current] = {"published_at": data["updated_at"], "by": "github.com/alice"}
    latest = replace(live, index=encode_index(data, live.uri.store), files=files)
    calls = []

    class Session:
        registration = StdioRegistration(addressing=UriPrefixAddressing("csp+https://"), command=("backend",))

        def request(self, method: str, params: dict) -> dict:
            calls.append(method)
            if method == "auth/whoami":
                assert params == {"store_uri_prefix": str(live.uri.store)}
                return {"user_uri": "github.com/alice"}
            if method == "stores/resolve":
                return encode_resolve(resolution(live.uri.store))
            assert method == "crafts/fetch"
            assert params == {"craft_uri": str(live.uri)}
            return project_fetch(latest)

    def fetch(_self: object, uri: CraftUri) -> FetchResult:
        first = "verified-fetch" not in calls
        calls.append("verified-fetch")
        assert uri == live.uri
        return live if first else latest

    monkeypatch.setattr(RpcRetrieval, "fetch", fetch)
    methods: dict[str, tuple[str, ...]] = {"crafts/update": (), "auth/whoami": ("store_uri_prefix",)}
    session = cast(StdioSession, Session())
    examples = ExampleProvider(session, methods, RpcRetrieval(session).fetch, requested)
    assert calls == []
    examples.get(refresh=True)
    handler = handler_for(session, Discovery(methods, {}, {}), "token", examples)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            digests = []
            for suffix in ["", "?refresh=1"]:
                with urlopen(f"http://127.0.0.1:{server.server_port}/api/methods{suffix}") as response:
                    digests.append(json.load(response)["examples"]["crafts/update"]["expected_index_digest"])
            assert digests == [live.index.digest, latest.index.digest]
            resolves = ["stores/resolve"] * (1 if requested.store == live.uri.store else 2)
            assert calls == [*resolves, "verified-fetch", "auth/whoami", "crafts/fetch"] + (
                ["verified-fetch"] if changed_revision else []
            ) + ["auth/whoami"]
        finally:
            server.shutdown()
            thread.join()


def test_file_preparation_rejects_negative_effort() -> None:
    """Reject invalid measurements before preparing a publication bundle."""
    example = authored_files(
        Publish.model_validate(_examples({"crafts/publish": ()}, "csp+https")["crafts/publish"]).revision.build().files
    )
    craft = next(file for file in example if file["path"] == "CRAFT.md")
    craft["text"] = string(craft["text"]).replace("\n---\n", "\neffort:\n  model_cost_usd: -1\n---\n", 1)

    with pytest.raises(InvalidDataError, match="model_cost_usd"):
        prepare_files({"files": example})


def test_file_preparation_preserves_model_usage() -> None:
    """Preserve model identities, input totals, cache details, zeros, and omitted counts when preparing a publication."""
    example = authored_files(
        Publish.model_validate(_examples({"crafts/publish": ()}, "csp+https")["crafts/publish"]).revision.build().files
    )
    craft = next(file for file in example if file["path"] == "CRAFT.md")
    header, body, _ = split_craft_document(string(craft["text"]).encode())
    data = yaml.safe_load(header)
    data["effort"] = {
        "model": {"name": "same-name"},
        "model_usage": [
            {"model": {"name": "same-name"}, "input_tokens": 1000, "cache_read_tokens": 900, "cache_write_tokens": 0},
            {"model": {"name": "partial"}, "cache_read_tokens": 900},
        ],
    }
    craft["text"] = "---\n" + yaml.safe_dump(data) + "---\n" + body

    prepared = prepare_files({"files": example})
    revision = prepared["revision"]
    assert isinstance(revision, dict)
    prepared_bytes = string(revision["document"]).encode()
    assert split_craft_document(prepared_bytes)[1] == body
    assert parse_craft_metadata(prepared_bytes).document() == data


def test_file_preparation_preserves_selected_evidence_order() -> None:
    """Prepare revision evidence in the publisher's order regardless of observation times."""
    publication = Publish.model_validate(_examples({"crafts/publish": ()}, "csp+https")["crafts/publish"])
    bundle = authored_files(publication.revision.build().files)
    craft = next(file for file in bundle if file["path"] == "CRAFT.md")
    header, body, _ = split_craft_document(string(craft["text"]).encode())
    data = yaml.safe_load(header)
    evidence = [
        {
            "summary": "Expected no duplicate charges; observed no duplicate charges.",
            "result": "success",
            "at": "2026-11-18T10:00:00.000Z",
        },
        {"summary": "Earlier supporting observation.", "at": "2026-11-17T10:00:00.000Z"},
    ]
    data["evidence"] = evidence
    craft["text"] = "---\n" + yaml.safe_dump(data) + "---\n" + body

    prepared = (
        Publish.model_validate(
            {
                **publication.model_dump(by_alias=True, exclude_unset=True),
                **prepare_files({"files": bundle, "craft_id": CraftUri.parse(publication.craft).id}),
            }
        )
        .revision.build()
        .files
    )

    prepared_bytes = prepared.get("CRAFT.md").content
    assert split_craft_document(prepared_bytes)[1] == body
    assert parse_craft_metadata(prepared_bytes).document()["evidence"] == evidence


def test_file_preparation_preserves_exact_bytes_and_attachment_metadata() -> None:
    example = _examples({"crafts/update": ()}, "csp+https")["crafts/update"]
    assert isinstance(example, dict)
    binary = b"\x00\xff\r\n"
    files = authored_files(Update.model_validate(example).revision.build().files)
    files.append(
        {
            "path": "references/tool.bin",
            "base64": base64.b64encode(binary).decode(),
            "media_type": "application/x-tool",
            "executable": True,
        }
    )
    craft = next(file for file in files if file["path"] == "CRAFT.md")
    craft["text"] = string(craft["text"]) + "\r\nCafé <script>alert(1)</script>\n"
    prepared = prepare_files({"files": files})
    update = Update.model_validate({**example, **prepared})
    revision = update.revision.build()
    assert revision.files.get("CRAFT.md").content == string(craft["text"]).encode()
    assert revision.files.get("references/tool.bin") == File("references/tool.bin", binary, executable=True)
    record = json.loads(revision.files.get("craft_manifest.json").content)["assets"]["references/tool.bin"]
    assert record == {
        "sha256": hashlib.sha256(binary).hexdigest(),
        "size": len(binary),
        "media_type": "application/x-tool",
        "executable": True,
    }


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_publish_identity_generation_and_preparation_never_call_backend(tmp_path: Path, newline: str) -> None:
    bundle = authored_files(
        Publish.model_validate(_examples({"crafts/publish": ()}, "csp+https")["crafts/publish"]).revision.build().files
    )
    metadata = next(file for file in bundle if file["path"] == "CRAFT.md")
    metadata["text"] = (
        string(metadata["text"]).replace("\n", newline) + f"## Café{newline}Keep **every byte**.{newline}"
    )
    original_body = split_craft_document(string(metadata["text"]).encode())[1]
    original = parse_craft_metadata(string(metadata["text"]).encode()).document()
    metadata["base64"] = base64.b64encode(string(metadata.pop("text")).encode()).decode()
    with inspector(tmp_path) as (url, log):

        def local_post(path: str, body: object, token: str = "test-token") -> Any:
            request = Request(
                url + path,
                json.dumps(body).encode(),
                headers={
                    "Content-Type": "application/json",
                    "X-CSP-Inspector-Token": token,
                },
            )
            with urlopen(request) as response:
                return json.load(response)

        identities = [local_post("/api/craft_id", {})["craft_id"] for _ in range(2)]
        assert identities[0] != identities[1]
        assert all(craft_id(identity) == identity for identity in identities)
        synchronized = local_post(
            "/api/craft_id", {"craft_id": identities[-1], "metadata": {"base64": metadata["base64"]}}
        )
        assert synchronized["craft_id"] == identities[-1]
        assert parse_craft_metadata(synchronized["metadata"]["text"].encode()).document() == {
            **original,
            "id": identities[-1],
        }
        assert split_craft_document(synchronized["metadata"]["text"].encode())[1] == original_body
        partial = local_post("/api/craft_id", {"metadata": {"text": "---\nname: unfinished\n---\nUnfinished body.\n"}})
        assert f"id: {partial['craft_id']}\n" in partial["metadata"]["text"]
        assert "name: unfinished\n" in partial["metadata"]["text"]
        assert split_craft_document(partial["metadata"]["text"].encode())[1] == "Unfinished body.\n"
        prepared = local_post("/api/prepare", {"files": bundle, "craft_id": identities[-1]})
        files = (
            Publish.model_validate(
                {
                    "craft_uri": f"csp+https://github.com/owner/store#{identities[-1]}",
                    **prepared,
                }
            )
            .revision.build()
            .files
        )
        assert parse_craft_metadata(files.get("CRAFT.md").content).document() == {**original, "id": identities[-1]}
        assert split_craft_document(files.get("CRAFT.md").content)[1] == original_body
        assert prepare_files({"files": authored_files(files), "craft_id": identities[-1]}) == prepared
        with pytest.raises(HTTPError) as rejected:
            local_post("/api/craft_id", {}, "invalid")
        assert rejected.value.code == 403
        with pytest.raises(HTTPError) as rejected:
            local_post("/api/craft_id", {"unexpected": True})
        assert rejected.value.code == 400
        for body in [
            {"craft_id": "invalid"},
            {"metadata": {"text": "id: ["}},
            {"metadata": {"text": "id: first\nid: second\n"}},
        ]:
            with pytest.raises(HTTPError) as rejected:
                local_post("/api/craft_id", body)
            assert rejected.value.code == 400
        assert [json.loads(line)["method"] for line in log.read_text().splitlines()] == ["rpc.discover"]


@pytest.mark.parametrize(
    "identity, text",
    [
        ("invalid", "id: example"),
        (None, "[]"),
        (None, "id: ["),
        (None, "id: first\nid: second\n"),
        (None, "id: &identity example\nname: *identity\n"),
    ],
)
def test_publish_identity_preparation_rejects_invalid_input(identity: str | None, text: str) -> None:
    with pytest.raises((InvalidDataError, ValueError)):
        prepare_files(
            {"craft_id": identity or new_craft_id(), "files": [{"path": "CRAFT.md", "text": f"---\n{text}\n---\n"}]}
        )


@pytest.mark.parametrize(
    "entry",
    [
        {"path": "../escape", "text": "bad"},
        {"path": "/absolute", "text": "bad"},
        {"path": "CRAFT.md", "text": "duplicate"},
        {"path": "craft.md", "text": "collision"},
        {"path": "references/bad.bin", "base64": "!!!"},
        {"path": "references/bad", "text": "", "base64": ""},
        {"path": "references/bad", "text": "", "executable": "true"},
        {"path": "craft_manifest.json", "text": "{}"},
    ],
)
def test_local_file_preparation_rejects_bad_entries_without_calling_backend(tmp_path: Path, entry: dict) -> None:
    bundle = authored_files(
        Publish.model_validate(_examples({"crafts/publish": ()}, "csp+https")["crafts/publish"]).revision.build().files
    )
    bundle.append(entry)
    with inspector(tmp_path) as (url, log):
        request = Request(
            url + "/api/prepare",
            json.dumps({"files": bundle}).encode(),
            headers={"Content-Type": "application/json", "X-CSP-Inspector-Token": "test-token"},
        )
        with pytest.raises(HTTPError) as raised:
            urlopen(request)
        assert raised.value.code == HTTPStatus.BAD_REQUEST
        assert json.load(raised.value)["inspector_error"]["retryable"] is False
        assert len(log.read_text().splitlines()) == 1


def test_local_file_preparation_authenticates_and_never_publishes(tmp_path: Path) -> None:
    example = _examples({"crafts/publish": ()}, "csp+https")["crafts/publish"]
    assert isinstance(example, dict)
    bundle = authored_files(
        Publish.model_validate({k: v for k, v in example.items() if k != "expected_index_digest"})
        .revision.build()
        .files
    )
    with inspector(tmp_path) as (url, log):
        for token, origin, expected in [
            ("wrong", url, 403),
            ("test-token", "https://foreign.example", 403),
            ("test-token", url, 200),
        ]:
            request = Request(
                url + "/api/prepare",
                json.dumps({"files": bundle}).encode(),
                headers={"Content-Type": "application/json", "X-CSP-Inspector-Token": token, "Origin": origin},
            )
            if expected == 200:
                with urlopen(request) as response:
                    assert json.load(response) == prepare_files({"files": bundle})
            else:
                with pytest.raises(HTTPError) as raised:
                    urlopen(request)
                assert raised.value.code == expected
        assert len(log.read_text().splitlines()) == 1


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "alias",
        "stale",
        "corrupt",
        "bad-token",
        "bad-origin",
        "bad-digest",
        "pinned",
        "wrong-scheme",
        "missing-uri",
        "extra",
    ],
)
def test_update_file_loading_checks_index_and_integrity_before_replacing_draft(case: str) -> None:
    live = live_fixture()
    requested = (
        replace(
            live.uri,
            store=StoreUri(str(live.uri.store).upper().replace("csp+https://github.com/", "csp+https://github.com/")),
        )
        if case == "alias"
        else live.uri
    )
    calls = []

    class Session:
        registration = StdioRegistration(addressing=UriPrefixAddressing("csp+https://"), command=("backend",))

        def request(self, method: str, params: dict) -> dict:
            calls.append((method, params))
            if method == "auth/whoami":
                assert params == {"store_uri_prefix": str(live.uri.store)}
                return {"user_uri": "github.com/alice"}
            if method == "stores/resolve":
                return encode_resolve(resolution(live.uri.store))
            if method == "crafts/fetch":
                result = project_fetch(live)
                if case == "corrupt":
                    result["craft"]["revision"]["content"]["text"] = "corrupt"
                return result
            assert method == "crafts/assets/fetch"
            assert params["craft_uri"] == f"{live.uri}@{live.index.default_revision_digest}"
            file = live.files.get(params["path"])
            content = b"corrupt" if case == "corrupt" and file.path == "CRAFT.md" else file.content
            return {"asset": {"size": len(content), **encode_content(file.path, content)}}

    methods: dict[str, tuple[str, ...]] = dict.fromkeys(
        ["crafts/fetch", "crafts/assets/fetch", "stores/resolve", "crafts/update", "auth/whoami"], ()
    )
    session = cast(StdioSession, Session())
    examples = ExampleProvider(session, methods, RpcRetrieval(session).fetch, None)
    handler = handler_for(session, Discovery(methods, {}, {}), "token", examples)
    assert calls == []
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            params: dict = {
                "craft_uri": str(requested),
                "expected_index_digest": live.index.digest,
            }
            if case in ("stale", "bad-digest"):
                params["expected_index_digest"] = "sha256:" + "0" * 64 if case == "stale" else "invalid"
            if case == "pinned":
                params["craft_uri"] += "@" + live.index.default_revision_digest
            if case == "wrong-scheme":
                params["craft_uri"] = params["craft_uri"].replace("csp+https:", "csp+other:", 1)
            if case == "missing-uri":
                del params["craft_uri"]
            if case == "extra":
                params["confirm"] = True
            request = Request(
                url + "/api/update-files",
                json.dumps(params).encode(),
                headers={
                    "Content-Type": "application/json",
                    "X-CSP-Inspector-Token": "wrong" if case == "bad-token" else "token",
                    "Origin": "https://foreign.example" if case == "bad-origin" else url,
                },
            )
            if case in ("valid", "alias"):
                with urlopen(request) as response:
                    prepared = Update.model_validate(json.load(response))
                assert prepared.expected_index_digest == live.index.digest
                before = parse_craft_metadata(live.files.get("CRAFT.md").content)
                after = parse_craft_metadata(prepared.revision.build().files.get("CRAFT.md").content)
                check_history(before, after, live.index.default_revision_digest)
                assert (
                    split_craft_document(prepared.revision.build().files.get("CRAFT.md").content)[1]
                    == split_craft_document(live.files.get("CRAFT.md").content)[1]
                )
            else:
                with pytest.raises(HTTPError) as raised:
                    urlopen(request)
                assert raised.value.code == (
                    403 if case in ("bad-token", "bad-origin") else 409 if case == "stale" else 400
                )
                assert json.load(raised.value)["inspector_error"]["retryable"] is False
                if case == "stale":
                    assert [method for method, _ in calls] == ["stores/resolve", "crafts/fetch"]
                elif case != "corrupt":
                    assert calls == []
        finally:
            server.shutdown()
            thread.join()


def test_read_error_preserves_resource_context(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, _):
        failure = post(url, "crafts/fetch", {"simulate": "read-error"})["error"]
        assert failure["code"] == 1001
        assert failure["data"] == {"resource": {"kind": "revision"}}


def test_foreign_error_preserves_opaque_data_for_inspection(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, _):
        failure = post(url, "crafts/fetch", {"simulate": "foreign-error"})["error"]
        assert failure["code"] == -32099
        assert failure["data"] == {"diagnostic_id": "backend-reference", "extension": ["future"]}


def test_backend_response_bytes_are_forwarded_without_serialization(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, _):
        request = Request(
            url + "/api/request",
            b'{"method":"crafts/fetch","params":{"simulate":"exact"}}',
            headers={"Content-Type": "application/json", "X-CSP-Inspector-Token": "test-token"},
        )
        with urlopen(request) as response:
            assert response.read() == (
                b' { "jsonrpc": "2.0", "id": 2, "result": '
                b'{"number":1.2300,"count":9007199254740993,"text":"<script>"} }\n'
            )


def test_raw_write_error_keeps_future_details_and_the_session(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, log):
        response = post(url, "crafts/publish", {"simulate": "future-error"}, confirm=True)
        assert response == {
            "jsonrpc": "2.0",
            "id": 2,
            "error": {
                "code": 1009,
                "message": "unavailable",
                "data": {"reason": "future_reason", "extension": ["future"]},
            },
        }
        assert post(url, "crafts/publish", {}, confirm=True) == {"jsonrpc": "2.0", "id": 3, "result": {"params": {}}}
        assert len(log.read_text().splitlines()) == 3


def test_exchange_captures_actual_sent_bytes_and_matching_request_ids(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, log):
        for expected_id in (2, 3):
            exchange = post(url, "crafts/fetch", {"text": "café", "value": False}, capture=True)
            sent = json.loads(log.read_text().splitlines()[-1])["raw"]
            assert exchange["request"] == sent
            assert json.loads(sent) == {
                "jsonrpc": "2.0",
                "id": expected_id,
                "method": "crafts/fetch",
                "params": {"text": "café", "value": False},
            }
            assert json.loads(exchange["response"])["id"] == expected_id
            assert set(exchange) == {"request", "response"}


def test_exchange_preserves_response_number_formatting(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, _):
        exchange = post(url, "crafts/fetch", {"simulate": "exact"}, capture=True)
        assert exchange["response"] == (
            ' { "jsonrpc": "2.0", "id": 2, "result": {"number":1.2300,"count":9007199254740993,"text":"<script>"} }\n'
        )


@pytest.mark.parametrize("batch", [False, True])
def test_exchange_streams_sent_request_before_backend_can_reply(tmp_path: Path, batch: bool) -> None:
    with inspector(tmp_path) as (url, log):
        params = [{"simulate": "blocked", "text": "café"}, {"value": False}] if batch else {"simulate": "blocked"}
        request = Request(
            url + "/api/exchange",
            json.dumps({"method": "crafts/fetch", "params": params}).encode(),
            headers={
                "Content-Type": "application/json",
                "X-CSP-Inspector-Token": "test-token",
                "Accept": "application/x-ndjson",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=2) as response:
                assert response.headers.get_content_type() == "application/x-ndjson"
                event = json.loads(response.readline())
                assert set(event) == {"request"}
                sent = json.loads(event["request"])
                calls = sent if batch else [sent]
                assert [call["id"] for call in calls] == ([0, 1] if batch else [2])
                assert [call["params"] for call in calls] == (params if batch else [params])
                assert not log.with_suffix(".release").exists()
                log.with_suffix(".release").touch()
                terminal = json.loads(response.readline())
                assert set(terminal) == {"response"}
                replies = json.loads(terminal["response"])
                assert ([reply["id"] for reply in replies] if batch else [replies["id"]]) == ([1, 0] if batch else [2])
                assert response.read() == b""
        finally:
            log.with_suffix(".release").touch()


def test_exchange_stream_keeps_sent_request_when_backend_exits(tmp_path: Path) -> None:
    with inspector(tmp_path) as (url, _):
        request = Request(
            url + "/api/exchange",
            json.dumps({"method": "crafts/fetch", "params": {"simulate": "eof"}}).encode(),
            headers={
                "Content-Type": "application/json",
                "X-CSP-Inspector-Token": "test-token",
                "Accept": "application/x-ndjson",
            },
            method="POST",
        )
        with urlopen(request) as response:
            assert json.loads(json.loads(response.readline())["request"])["id"] == 2
            terminal = json.loads(response.readline())
            assert terminal["inspector_error"]["code"] == "TransportError"
            assert "response" not in terminal


def test_inspector_forwards_read_batch_and_independent_errors(tmp_path: Path) -> None:
    """The HTTP adapter retains the backend array, including reversed response IDs."""
    with inspector(tmp_path) as (url, _):
        params = [{"craft_uri": "good"}, {"simulate": "item-error"}]
        exchange = post(url, "crafts/fetch", params, capture=True)
        sent = json.loads(exchange["request"])
        assert sent == [
            {"jsonrpc": "2.0", "id": index, "method": "crafts/fetch", "params": item}
            for index, item in enumerate(params)
        ]
        replies = json.loads(exchange["response"])
        assert [reply["id"] for reply in replies] == [1, 0]
        assert replies[0]["error"]["message"] == "not-found"
        assert replies[1]["result"] == {"params": {"craft_uri": "good"}}


def test_inspector_never_sends_a_confirmed_write_batch(tmp_path: Path) -> None:
    """Read-only batch inspection rejects writes even with a confirmation flag."""
    with inspector(tmp_path) as (url, log):
        with pytest.raises(HTTPError) as caught:
            post(url, "crafts/publish", [{}, {}], confirm=True)
        assert caught.value.code == HTTPStatus.FORBIDDEN
        assert len(log.read_text().splitlines()) == 1


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
@pytest.mark.parametrize("streaming", [False, True])
def test_nonfinite_request_is_rejected_without_retiring_backend(tmp_path: Path, number: str, streaming: bool) -> None:
    with inspector(tmp_path) as (url, log):
        headers = {"Content-Type": "application/json", "X-CSP-Inspector-Token": "test-token"}
        if streaming:
            headers["Accept"] = "application/x-ndjson"
        request = Request(
            url + ("/api/exchange" if streaming else "/api/request"),
            ('{"method":"stores/resolve","params":{"limit":' + number + "}}").encode(),
            headers=headers,
            method="POST",
        )
        with pytest.raises(HTTPError) as caught:
            urlopen(request)
        assert caught.value.code == HTTPStatus.BAD_REQUEST
        failure = json.load(caught.value)["inspector_error"]
        assert failure["retryable"] is False
        assert len(log.read_text().splitlines()) == 1
        assert post(url, "stores/resolve", {})["result"] == {"params": {}}
