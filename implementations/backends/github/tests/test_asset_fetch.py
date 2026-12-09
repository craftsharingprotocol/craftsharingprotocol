"""Pinned file retrieval verifies exact bytes without reading unrelated payloads."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from csp_sdk.backend import FileLink, LifecycleChange
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.client.stdio import RpcAssetRetrieval, RpcRetrieval
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, RevisionFiles, build_revision
from csp_sdk.rpc.discovery import LOCAL_LIMITS
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.wire import decode_asset
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, make_backend, revision_files, store_tree

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.factory import BackendFactory

INVALID_STORED_DATA = 1008


class TestFileFetchAcceptance:
    """Exact revision bytes through the supported backend operation."""

    @pytest.mark.parametrize("path", ["craft_manifest.json", "CRAFT.md"])
    def test_retrieves_exact_revision_file(self, setup_backend: BackendSetup, path: str) -> None:
        """Return metadata, manifest, and entrypoint without serialization changes."""
        api, backend = setup_backend
        files = revision_files()
        published = backend.operations.publish(URI, files)
        registered = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
        assert registered.operations.fetch_file is not None

        result = registered.operations.fetch_file(CraftUri(STORE, ID, published.revision), path)

        assert result == files.get(path)

    @pytest.mark.parametrize("executable", [False, True])
    def test_retrieves_binary_and_executable_state(self, setup_backend: BackendSetup, *, executable: bool) -> None:
        """Preserve arbitrary bytes and the portable executable mode."""
        _, backend = setup_backend
        payload = File("references/payload.bin", b"\x00\xff\r\n", executable=executable)
        published = backend.operations.publish(URI, revision_files(extra=payload))
        assert backend.operations.fetch_file is not None

        assert backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), payload.path) == payload

    @pytest.mark.parametrize("downloaded", ["valid", "wrong-hash", "wrong-size", "denied", "missing"])
    def test_verified_client_uses_application_downloader(
        self, monkeypatch: pytest.MonkeyPatch, downloaded: str
    ) -> None:
        """A stdio client verifies application-downloaded bytes against the pinned manifest."""
        _, backend = make_backend(file_link_min_size=1)
        payload = File("references/payload.bin", b"\xff" * (1024 * 1024))
        published = backend.operations.publish(URI, revision_files(extra=payload))
        pinned = CraftUri(STORE, ID, published.revision)
        registration = StdioRegistration(addressing=GitHubAddressing(), command=("test-backend",))
        session = Mock(spec=StdioSession, registration=registration, limits=LOCAL_LIMITS)
        session.request.side_effect = Dispatcher(backend).call
        session.request_batch.side_effect = lambda method, params: [
            Dispatcher(backend).call(method, item) for item in params
        ]
        monkeypatch.setattr("csp_sdk.client.stdio.StdioSession", Mock(return_value=session))
        content = {"valid": payload.content, "wrong-hash": b"\x00" * len(payload.content)}.get(downloaded, b"")
        download = Mock(return_value=content)
        if downloaded == "denied":
            download.side_effect = PermissionError("origin is not trusted")
        with connect_stdio(
            {"github": registration}, MemoryIndexState(), download=None if downloaded == "missing" else download
        ) as client:
            if downloaded in {"valid", "missing"}:
                assert client.fetch(pinned).for_use().files.get(payload.path).content == payload.content
            else:
                error = {
                    "wrong-hash": IntegrityError,
                    "wrong-size": InvalidDataError,
                    "denied": PermissionError,
                }[downloaded]
                with pytest.raises(error):
                    client.fetch(pinned)
        if downloaded == "missing":
            download.assert_not_called()
        else:
            download.assert_called_once()
            link = download.call_args.args[0]
            assert (link.craft_uri, link.path, link.size) == (pinned, payload.path, len(payload.content))
        session.close.assert_called()

    @pytest.mark.parametrize(("host", "scheme"), [("github.com", "gh"), ("enterprise.example.com", "csp+https")])
    def test_binary_link_uses_verified_snapshot_and_fresh_host_locations(
        self, setup_backend: BackendSetup, tmp_path: Path, host: str, scheme: str
    ) -> None:
        """The production RPC path pins Contents queries and retains the registered host."""
        api, _ = setup_backend
        if host != "github.com":
            api.download_host = host
        backend = BackendFactory(file_link_min_size=1).github(hosts=(host,), apis={host: api}, cache_dir=tmp_path)
        store = STORE if scheme == "gh" else type(STORE)(f"csp+https://{host}/alice/store")
        if scheme == "csp+https":
            metadata = store_tree(api)[".csp_store/csp_store.json"]
            data = json.loads(api.blobs[metadata["sha"]])
            data["uri"] = str(store)
            raw = json.dumps(data).encode()
            metadata.update(sha=api.blob(raw), size=len(raw))
        uri = CraftUri(store, ID)
        payload = File("references/file name.bin", b"\x00\xff" * (1024 * 512))
        published = backend.operations.publish(uri, revision_files(extra=payload))
        pinned = CraftUri(store, ID, published.revision)
        backend.operations.update(
            uri, revision_files("next", prior=revision_files(extra=payload)), published.index.digest
        )
        session = Mock(
            spec=StdioSession, registration=StdioRegistration(addressing=backend.addressing, command=("test-backend",))
        )
        session.request.side_effect = Dispatcher(backend).call
        api.calls.clear()
        retrieval = RpcAssetRetrieval(session)

        first = retrieval.fetch_asset_or_link(pinned, payload.path)
        second = retrieval.fetch_asset_or_link(pinned, payload.path)

        assert first.path == second.path == payload.path
        assert first.url != second.url
        assert "/" + api.repos["alice/store"]["head"] + "/" in first.url
        locations = [endpoint for endpoint, _, _ in api.calls if "/contents/" in endpoint]
        expected = (
            f"repos/alice/store/contents/.csp_store/crafts/{ID}/revisions/{published.revision[7:]}/"
            f"references/file%20name.bin?ref={api.repos['alice/store']['head']}"
        )
        assert locations == [expected, expected]
        assert backend.operations.fetch_file(pinned, payload.path).content == payload.content

    @pytest.mark.parametrize("path", ["references/payload.bin", "references/signals.csv"])
    def test_pinned_link_avoids_backend_blob_transfer(self, path: str) -> None:
        """Return a capability using control files and immutable Git metadata alone."""
        api, writer = make_backend()
        payload = File(path, (b"\x00\xff" if path.endswith(".bin") else b"0\n") * (1024 * 1024))
        published = writer.operations.publish(URI, revision_files(extra=payload))
        pinned = CraftUri(STORE, ID, published.revision)
        target = ".csp_store/crafts/" + ID + "/revisions/" + published.revision[7:] + "/" + payload.path
        oid = store_tree(api)[target]["sha"]
        blob_endpoint = f"repos/alice/store/git/blobs/{oid}"
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_enabled=False)
        dispatcher = Dispatcher(backend)
        params = {"craft_uri": str(pinned), "path": payload.path}

        api.calls.clear()
        linked = dispatcher.call("crafts/assets/fetch", {**params, "accept": ["text", "base64", "url"]})
        assert set(linked["asset"]) == {"size", "url"}
        assert linked["asset"]["size"] == len(payload.content)
        assert blob_endpoint not in [endpoint for endpoint, _, _ in api.calls]
        assert any(
            endpoint == f"repos/alice/store/contents/{target}?ref={api.repos['alice/store']['head']}"
            for endpoint, _, _ in api.calls
        )

        api.calls.clear()
        inline = dispatcher.call("crafts/assets/fetch", params)
        assert decode_asset(inline, payload.path) == payload
        assert [endpoint for endpoint, _, _ in api.calls].count(blob_endpoint) == 1
        assert not any("/contents/" in endpoint for endpoint, _, _ in api.calls)

    @pytest.mark.parametrize(
        ("payload", "accept"),
        [
            (File("references/first-craft-signals.csv", b"signal_id,next_step\nexample,Draft a lesson\n"), ["url"]),
            (File("references/data", b"\xff"), ["text", "url"]),
        ],
    )
    def test_small_assets_return_verified_links_when_inline_is_unusable(self, payload: File, accept: list[str]) -> None:
        """Prefer inline bytes and still honor a client that needs a pinned link."""
        api, backend = make_backend()
        published = backend.operations.publish(URI, revision_files(extra=payload))
        pinned = CraftUri(STORE, ID, published.revision)
        server = Dispatcher(backend)
        params = {"craft_uri": str(pinned), "path": payload.path}
        target = f"repos/alice/store/contents/.csp_store/crafts/{ID}/revisions/{published.revision[7:]}/{payload.path}"
        commit = api.repos["alice/store"]["head"]

        api.calls.clear()
        inline = server.call("crafts/assets/fetch", {**params, "accept": ["text", "base64", "url"]})
        assert decode_asset(inline, payload.path) == payload
        assert not any("/contents/" in endpoint for endpoint, _, _ in api.calls)

        api.calls.clear()
        linked = server.call("crafts/assets/fetch", {**params, "accept": accept})
        asset = linked["asset"]
        assert set(asset) == {"size", "url"}
        assert asset["size"] == len(payload.content)
        assert f"/alice/store/{commit}/" in asset["url"]
        assert [endpoint for endpoint, _, _ in api.calls if "/contents/" in endpoint] == [f"{target}?ref={commit}"]

    @pytest.mark.parametrize("fault", ["origin", "repository", "commit", "file", "query"])
    def test_link_without_exact_binding_is_retrieved_inline(self, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
        """Never return a provider URL whose path can select another object."""
        api, backend = make_backend()
        payload = File("references/payload.bin", b"\xff" * (1024 * 1024))
        published = backend.operations.publish(URI, revision_files(extra=payload))
        original = api.request

        def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
            result = original(endpoint, method, body)
            if "/contents/" in endpoint:
                original_url = result["download_url"]
                result["download_url"] = {
                    "origin": original_url.replace("raw.githubusercontent.com", "other.example"),
                    "repository": original_url.replace("/alice/store/", "/another/repository/"),
                    "commit": original_url.replace("/" + api.repos["alice/store"]["head"] + "/", "/main/"),
                    "file": original_url.replace("/payload.bin?", "/other.bin?"),
                    "query": original_url + "&ref=main",
                }[fault]
            return result

        monkeypatch.setattr(api, "request", request)
        params = {
            "craft_uri": str(CraftUri(STORE, ID, published.revision)),
            "path": payload.path,
            "accept": ["text", "base64", "url"],
        }

        assert decode_asset(Dispatcher(backend).call("crafts/assets/fetch", params), payload.path) == payload

    @pytest.mark.parametrize("fault", ["sha", "size", "type", "url", "url-type", "url-empty", "unavailable"])
    def test_link_metadata_must_match_verified_file(self, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
        """Reject mismatched objects and return inline bytes for unusable links."""
        api, backend = make_backend(file_link_min_size=1)
        payload = File("references/payload.bin", b"\xff" * (1024 * 1024))
        published = backend.operations.publish(URI, revision_files(extra=payload))
        original = api.request

        def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
            result = original(endpoint, method, body)
            if "/contents/" in endpoint:
                key, value = {
                    "sha": ("sha", "wrong"),
                    "size": ("size", True),
                    "type": ("type", "symlink"),
                    "url": ("download_url", "http://storage.example/file"),
                    "url-type": ("download_url", True),
                    "url-empty": ("download_url", ""),
                    "unavailable": ("download_url", None),
                }[fault]
                result[key] = value
            return result

        monkeypatch.setattr(api, "request", request)
        params = {
            "craft_uri": str(CraftUri(STORE, ID, published.revision)),
            "path": payload.path,
            "accept": ["text", "base64", "url"],
        }
        server = Dispatcher(backend)
        if fault in {"url", "url-type", "url-empty", "unavailable"}:
            assert decode_asset(server.call("crafts/assets/fetch", params), payload.path) == payload
        else:
            with pytest.raises(RpcError) as error:
                server.call("crafts/assets/fetch", params)
            assert error.value.code == INVALID_STORED_DATA

    @pytest.mark.parametrize(
        ("failure", "rpc_code"),
        [("Unavailable", None), ("PermissionDenied", 1003), ("NotFound", 1001), ("InvalidStoredData", 1008)],
    )
    def test_link_lookup_failure_falls_back_only_for_unavailability(
        self, monkeypatch: pytest.MonkeyPatch, failure: str, rpc_code: int | None
    ) -> None:
        """Optional link lookup failures retain inline bytes unless access or integrity is uncertain."""
        api, backend = make_backend(file_link_min_size=1)
        payload = File("references/payload.bin", b"\x00\xff\r\n" * (1024 * 256))
        published = backend.operations.publish(URI, revision_files(extra=payload))
        original = api.request

        def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
            if "/contents/" in endpoint:
                raise OperationError.from_code(failure, "download location lookup failed")
            return original(endpoint, method, body)

        monkeypatch.setattr(api, "request", request)
        params = {
            "craft_uri": str(CraftUri(STORE, ID, published.revision)),
            "path": payload.path,
            "accept": ["text", "base64", "url"],
        }
        server = Dispatcher(backend)
        if rpc_code is None:
            assert decode_asset(server.call("crafts/assets/fetch", params), payload.path) == payload
        else:
            with pytest.raises(RpcError) as error:
                server.call("crafts/assets/fetch", params)
            assert error.value.code == rpc_code

    @pytest.mark.parametrize(
        ("threshold", "size", "linked"),
        [
            (None, 1048575, False),
            (None, 1048576, True),
            (2, 2097151, False),
            (2, 2097152, True),
            (2, 2097153, True),
            (1, 0, False),
        ],
    )
    def test_backend_controls_original_byte_threshold(self, threshold: int | None, size: int, *, linked: bool) -> None:
        """The same client request follows the backend's configured inclusive byte cutoff."""
        api, backend = make_backend() if threshold is None else make_backend(file_link_min_size=threshold)
        payload = File("references/payload.bin", b"\xff" * size)
        published = backend.operations.publish(URI, revision_files(extra=payload))
        pinned = CraftUri(STORE, ID, published.revision)
        session = Mock(
            spec=StdioSession, registration=StdioRegistration(addressing=GitHubAddressing(), command=("test-backend",))
        )
        session.request.side_effect = Dispatcher(backend).call
        api.calls.clear()

        result = RpcAssetRetrieval(session).fetch_asset_or_link(pinned, payload.path)

        if linked:
            assert isinstance(result, FileLink)
        else:
            assert result == payload
        assert any("/contents/" in endpoint for endpoint, _, _ in api.calls) == linked

    def test_pinned_file_survives_new_default_revision(self, setup_backend: BackendSetup) -> None:
        """Keep retrieval on the selected revision after a later publication."""
        _, backend = setup_backend
        files = revision_files()
        first = backend.operations.publish(URI, files)
        backend.operations.update(URI, revision_files("retry-helper-v2", prior=files), first.index.digest)
        assert backend.operations.fetch_file is not None

        assert backend.operations.fetch_file(CraftUri(STORE, ID, first.revision), "CRAFT.md") == files.get("CRAFT.md")

    def test_retrieves_manifest_listed_supporting_file(self, setup_backend: BackendSetup) -> None:
        """Manifest membership permits immutable files outside the content directory."""
        _, backend = setup_backend
        license_file = File("references/LICENSE", b"License text\n")
        published = backend.operations.publish(URI, revision_files(extra=license_file))
        assert backend.operations.fetch_file is not None

        assert backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), license_file.path) == license_file

    def test_revoked_file_remains_available_for_inspection(self, setup_backend: BackendSetup) -> None:
        """A current revocation does not prevent inspecting the immutable bytes."""
        _, backend = setup_backend
        files = revision_files()
        published = backend.operations.publish(URI, files)
        pinned = CraftUri(STORE, ID, published.revision)
        backend.operations.revoke(pinned, LifecycleChange("Unsafe"), published.index.digest)
        assert backend.operations.fetch_file(pinned, "CRAFT.md") == files.get("CRAFT.md")

    @pytest.mark.parametrize("extras", [0, 10, 50])
    def test_verified_rpc_fetch_has_linear_blob_reads(self, setup_backend: BackendSetup, extras: int) -> None:
        """A complete client retrieves each attachment once after the content projection."""
        api, backend = setup_backend
        files = [file for file in revision_files().files if file.path != "craft_manifest.json"]
        payloads = [File(f"references/extra-{number}.md", f"Payload {number}".encode()) for number in range(extras)]
        files.extend(payloads)
        revision = build_revision(
            RevisionFiles(tuple(files)),
            media_types={file.path: "text/markdown" for file in files},
        )
        backend.operations.publish(URI, revision.files)
        session = Mock(
            spec=StdioSession,
            registration=StdioRegistration(addressing=GitHubAddressing(), command=("test-backend",)),
        )
        session.request.side_effect = Dispatcher(backend).call
        api.calls.clear()

        session.request_batch.side_effect = lambda method, params: [
            Dispatcher(backend).call(method, item) for item in params
        ]
        fetched = RpcRetrieval(session).fetch(URI)

        assert {file.path: file for file in fetched.files.files} == {file.path: file for file in revision.files.files}
        for file in [*payloads, revision.files.get("CRAFT.md")]:
            prefix = f".csp_store/crafts/{ID}/revisions/{revision.digest[7:]}/"
            blob = store_tree(api)[prefix + file.path]["sha"]
            reads = sum(endpoint.endswith("/git/blobs/" + blob) for endpoint, _, _ in api.calls)
            assert reads == (extras if file.path == "CRAFT.md" else 1)


class TestFileFetchRejection:
    """No unsafe, unpublished, unlisted, or unverified requested bytes escape."""

    @pytest.mark.parametrize("fault", ["corrupt", "denied", "unpublished"])
    def test_link_requests_enforce_verification_before_issuing_location(
        self, setup_backend: BackendSetup, fault: str
    ) -> None:
        """Download locations never bypass stored-byte, access, or publication checks."""
        api, backend = setup_backend
        payload = File("references/payload.bin", b"\xff")
        published = backend.operations.publish(URI, revision_files(extra=payload))
        selected = published.revision
        if fault == "corrupt":
            path = f".csp_store/crafts/{ID}/revisions/{selected[7:]}/{payload.path}"
            store_tree(api)[path]["sha"] = api.blob(b"x")
        elif fault == "denied":
            api.repos["alice/store"]["read"] = False
        else:
            selected = "sha256:" + "0" * 64
        api.calls.clear()
        with pytest.raises(RpcError):
            Dispatcher(backend).call(
                "crafts/assets/fetch",
                {"craft_uri": str(CraftUri(STORE, ID, selected)), "path": payload.path},
            )
        assert not any("/contents/" in endpoint for endpoint, _, _ in api.calls)

    def test_unpinned_uri_rejected_before_read(self, setup_backend: BackendSetup) -> None:
        """Reject a moving revision before any remote request."""
        api, backend = setup_backend
        assert backend.operations.fetch_file is not None

        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(URI, "CRAFT.md")

        assert error.value.code == "InvalidParameter"
        assert api.calls == []

    @pytest.mark.parametrize("path", ["", "../CRAFT.md", "/CRAFT.md", "references//x", "references/./x", "content\\x"])
    def test_unsafe_path_rejected_before_read(self, setup_backend: BackendSetup, path: str) -> None:
        """Reject traversal and noncanonical paths before remote requests."""
        api, backend = setup_backend
        assert backend.operations.fetch_file is not None

        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(CraftUri(STORE, ID, "sha256:" + "0" * 64), path)

        assert error.value.code == "InvalidParameter"
        assert api.calls == []

    @pytest.mark.parametrize(
        ("path", "code"),
        [
            ("references/missing.md", "NotFound"),
            ("craft_index.json", "InvalidParameter"),
            (".csp_store/csp_store.json", "InvalidParameter"),
        ],
    )
    def test_missing_or_external_file(self, setup_backend: BackendSetup, path: str, code: str) -> None:
        """Only files belonging to the pinned revision are retrievable."""
        _, backend = setup_backend
        published = backend.operations.publish(URI, revision_files())
        assert backend.operations.fetch_file is not None

        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), path)

        assert error.value.code == code

    @pytest.mark.parametrize("identity", [ID, OTHER_ID])
    def test_unpublished_revision_or_craft(self, setup_backend: BackendSetup, identity: str) -> None:
        """Require both published craft identity and published digest membership."""
        _, backend = setup_backend
        backend.operations.publish(URI, revision_files())
        assert backend.operations.fetch_file is not None

        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(CraftUri(STORE, identity, "sha256:" + "0" * 64), "CRAFT.md")

        assert error.value.code == "NotFound"

    def test_index_cannot_be_returned_from_revision(self, setup_backend: BackendSetup) -> None:
        """Lifecycle state remains outside every immutable revision."""
        _, backend = setup_backend
        published = backend.operations.publish(URI, revision_files())
        assert backend.operations.fetch_file is not None

        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), "craft_index.json")

        assert error.value.code == "InvalidParameter"
        assert error.value.public_data() == {
            "reason": "not_in_revision",
            "resource": {"kind": "craft_index"},
        }

    def test_corrupt_other_file_blocks_complete_fetch_only(self, setup_backend: BackendSetup) -> None:
        """Partial retrieval preserves healthy bytes while complete retrieval rejects corruption."""
        api, backend = setup_backend
        payload = File("references/other.md", b"valid")
        published = backend.operations.publish(URI, revision_files(extra=payload))
        tree = store_tree(api)
        path = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/{payload.path}"
        tree[path]["sha"] = api.blob(b"wrong")
        assert backend.operations.fetch_file is not None

        pinned = CraftUri(STORE, ID, published.revision)
        assert backend.operations.fetch_file(pinned, "CRAFT.md") == revision_files().get("CRAFT.md")
        session = Mock(
            spec=StdioSession,
            registration=StdioRegistration(addressing=GitHubAddressing(), command=("test-backend",)),
        )
        session.request.side_effect = Dispatcher(backend).call
        with pytest.raises(RpcError) as error:
            RpcRetrieval(session).fetch(URI)
        assert error.value.code == INVALID_STORED_DATA
        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(pinned, payload.path)
        assert error.value.public_data() == {
            "reason": "file_mismatch",
            "resource": {"kind": "file", "path": payload.path},
        }
        assert isinstance(error.value.__cause__, IntegrityError)

    @pytest.mark.parametrize("fault", ["bytes", "size", "mode", "missing"])
    def test_requested_file_integrity(self, setup_backend: BackendSetup, fault: str) -> None:
        """Reject corruption of the requested bytes, size, executable state, or membership."""
        api, backend = setup_backend
        published = backend.operations.publish(URI, revision_files())
        path = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/CRAFT.md"
        tree = store_tree(api)
        entry = tree[path]
        if fault == "missing":
            del tree[path]
        elif fault == "mode":
            entry["mode"] = "100755"
        else:
            content = b"x" * (entry["size"] + (fault == "size"))
            entry.update(sha=api.blob(content), size=len(content))
        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), "CRAFT.md")
        assert error.value.code == "InvalidStoredData"
        assert error.value.resource.kind == "craft_metadata"
        assert isinstance(error.value.__cause__, (IntegrityError, InvalidDataError))

    def test_repeated_file_fetch_rechecks_access(self, setup_backend: BackendSetup) -> None:
        """Previously readable content cannot authorize a request after access is lost."""
        api, backend = setup_backend
        published = backend.operations.publish(URI, revision_files())
        pinned = CraftUri(STORE, ID, published.revision)
        backend.operations.fetch_file(pinned, "CRAFT.md")
        api.repos["alice/store"]["read"] = False
        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(pinned, "CRAFT.md")
        assert error.value.code == "NotFound"

    def test_unlisted_file_prevents_return(self, setup_backend: BackendSetup) -> None:
        """Reject a stored path that the pinned manifest never declared."""
        api, backend = setup_backend
        published = backend.operations.publish(URI, revision_files())
        tree = store_tree(api)
        prefix = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/"
        tree[prefix + "references/extra.md"] = {**tree[prefix + "CRAFT.md"], "path": prefix + "references/extra.md"}
        assert backend.operations.fetch_file is not None

        with pytest.raises(OperationError) as error:
            backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), "references/extra.md")
        assert error.value.code == "NotFound"
        assert error.value.resource.kind == "file"
