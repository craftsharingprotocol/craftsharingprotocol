"""Host adapter contracts and storage failure boundaries."""

import json
import subprocess
from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange, SearchRequest
from csp_sdk.errors import OperationError
from csp_sdk.model import encode_index
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.model.store import ROOT
from csp_sdk.toolbox.cache import HotCache
from helpers import ID, STORE, URI, BackendSetup, make_backend, revision_files, seed, store_tree
from hypothesis import given
from hypothesis import strategies as st

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.api import GhApi, RefUpdateRejectedError
from csp_backend_github.factory import BackendFactory
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots
from csp_backend_github.repository import Repository
from csp_backend_github.store_reader import StoreReader
from csp_backend_github.testing.fake_github import FakeGitHub


class TestSnapshotFreshness:
    """Resolve one current, caller-bound GitHub view per snapshot."""

    @pytest.mark.parametrize(
        "content", [None, b"# Team craft store\n", b"\xff"], ids=["missing", "plain", "invalid_utf8"]
    )
    def test_resolve_ignores_store_readme(self, setup_backend: BackendSetup, content: bytes | None) -> None:
        """Store resolution accepts README documentation without fetching its blob."""
        api, roles = setup_backend
        tree = store_tree(api)
        path = ".csp_store/README.md"
        entry = tree[path]
        if content is None:
            del tree[path]
        else:
            entry.update(sha=api.blob(content), size=len(content))
        api.calls.clear()

        result = roles.operations.resolve(STORE)

        assert result.store_metadata == api.files("alice/store")[ROOT + "csp_store.json"]
        assert not any(endpoint.endswith("/git/blobs/" + entry["sha"]) for endpoint, _, _ in api.calls)

    def test_warm_resolution_refreshes_metadata_and_audience(self, tmp_path: Path) -> None:
        """Reuse Git objects without reusing permission or head state."""
        api, roles = make_backend(tmp_path)
        roles.operations.resolve(STORE)
        api.calls.clear()

        result = roles.operations.resolve(STORE)

        assert result.store_metadata == api.files("alice/store")[ROOT + "csp_store.json"]
        assert [(endpoint, method) for endpoint, method, _ in api.calls] == [("graphql", "POST")] * 2

    def test_missing_graphql_endpoint_fails_without_rest_requests(self, setup_backend: BackendSetup) -> None:
        """A required API failure cannot trigger another snapshot implementation."""
        api, roles = setup_backend
        api.graphql_supported = False
        with pytest.raises(OperationError) as error:
            roles.operations.resolve(STORE)
        assert error.value.code == "NotFound"
        assert [(endpoint, method) for endpoint, method, _ in api.calls] == [("graphql", "POST")]

    @pytest.mark.parametrize(
        ("field", "invalid"),
        [
            pytest.param("nameWithOwner", 10, id="repository-identity"),
            pytest.param("visibility", ["PRIVATE"], id="visibility"),
            pytest.param("viewerPermission", ["WRITE"], id="permission"),
            pytest.param("defaultBranchRef", {"name": "main", "target": {"oid": "invalid"}}, id="tree"),
        ],
    )
    def test_incomplete_graphql_view_is_not_trusted(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, field: str, invalid: object
    ) -> None:
        """Reject malformed access or branch data without a silent REST fallback."""
        api, roles = setup_backend
        request = api.request

        def malformed(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
            result = request(endpoint, method, body)
            if endpoint == "graphql":
                result["data"]["repository"][field] = invalid
            return result

        monkeypatch.setattr(api, "request", malformed)
        with pytest.raises(OperationError) as error:
            roles.operations.resolve(STORE)

        assert error.value.code == "InvalidStoredData"
        assert [endpoint for endpoint, _, _ in api.calls] == ["graphql"]

    @pytest.mark.parametrize(
        ("error_type", "code"),
        [("FORBIDDEN", "PermissionDenied"), ("NOT_FOUND", "NotFound"), ("UNAVAILABLE", "Unavailable")],
    )
    def test_graphql_errors_do_not_bypass_access(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, error_type: str, code: str
    ) -> None:
        """Report partial GraphQL responses instead of retrying against REST."""
        api, roles = setup_backend
        request = api.request

        def partial(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
            result = request(endpoint, method, body)
            if endpoint == "graphql":
                result["errors"] = [{"type": error_type}]
            return result

        monkeypatch.setattr(api, "request", partial)
        with pytest.raises(OperationError) as error:
            roles.operations.resolve(STORE)

        assert error.value.code == code
        assert [endpoint for endpoint, _, _ in api.calls] == ["graphql"]


class TestImmutableReadCache:
    """Reuse Git objects without reusing authorization or branch state."""

    def test_search_fetch_and_resolve_share_cached_objects(self, tmp_path: Path) -> None:
        """Avoid repeated tree and blob requests across roles and processes."""
        api, backend = make_backend(tmp_path)
        backend.operations.publish(URI, revision_files())
        backend.operations.search(SearchRequest(stores=(STORE,)))
        backend.operations.fetch(URI)
        backend.operations.resolve(STORE)
        api.calls.clear()

        backend.operations.search(SearchRequest(stores=(STORE,)))
        backend.operations.fetch(URI)
        backend.operations.resolve(STORE)
        restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
        restarted.operations.search(SearchRequest(stores=(STORE,)))
        restarted.operations.fetch(URI)
        restarted.operations.resolve(STORE)

        assert not any("/git/trees/" in endpoint or "/git/blobs/" in endpoint for endpoint, _, _ in api.calls)
        assert any(endpoint == "graphql" for endpoint, _, _ in api.calls)

    def test_new_head_is_read_without_stale_objects(self, tmp_path: Path) -> None:
        """Use a new tree and its blobs after publication advances the branch."""
        api, backend = make_backend(tmp_path)
        backend.operations.resolve(STORE)
        published = backend.operations.publish(URI, revision_files())
        api.calls.clear()

        result = backend.operations.fetch(URI)

        assert result.index.default_revision_digest == published.revision
        assert all(endpoint == "graphql" for endpoint, _, _ in api.calls)
        assert any(body["variables"].get("commit") is None for _, _, body in api.calls)

    def test_lost_access_is_not_served_from_cache(self, tmp_path: Path) -> None:
        """Require current read access even when every Git object is cached."""
        api, backend = make_backend(tmp_path)
        backend.operations.publish(URI, revision_files())
        backend.operations.fetch(URI)
        api.repos["alice/store"]["read"] = False
        api.calls.clear()

        with pytest.raises(OperationError):
            backend.operations.fetch(URI)
        with pytest.raises(OperationError):
            backend.operations.resolve(STORE)
        assert all(endpoint == "graphql" for endpoint, _, _ in api.calls)

    def test_cached_blob_still_obeys_current_size_limit(self, setup_backend: BackendSetup, tmp_path: Path) -> None:
        """Check the caller's bound before returning previously fetched bytes."""
        api, _ = setup_backend
        snapshots = FilesystemSnapshots(tmp_path)
        repository = Repository(api, GitHubAddressing("github.com"), HotCache(snapshots), snapshots=snapshots)
        snapshot = repository.snapshot(STORE)
        repository.read(snapshot, ROOT + "csp_store.json", 1_048_576)
        api.calls.clear()

        with pytest.raises(InvalidDataError):
            repository.read(snapshot, ROOT + "csp_store.json", 1)

        assert api.calls == []

    def test_cache_evicts_objects_to_stay_bounded(
        self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Skip objects larger than the configured byte budget."""
        monkeypatch.setattr("csp_backend_github.filesystem_snapshots.MAX_CACHE_BYTES", 1)
        api, _ = setup_backend
        snapshots = FilesystemSnapshots(tmp_path)
        repository = Repository(api, GitHubAddressing("github.com"), snapshots, snapshots=snapshots)
        snapshot = repository.snapshot(STORE)
        repository.read(snapshot, ROOT + "csp_store.json", 1_048_576)
        api.calls.clear()
        snapshot = repository.snapshot(STORE)
        repository.read(snapshot, ROOT + "csp_store.json", 1_048_576)

        assert any("/git/trees/" in endpoint for endpoint, _, _ in api.calls)
        assert any("/git/blobs/" in endpoint for endpoint, _, _ in api.calls)

    def test_cached_search_observes_authoritative_lifecycle(self, tmp_path: Path) -> None:
        """Rebuild catalogs from current indices even with warm immutable objects."""
        api, backend = make_backend(tmp_path)
        first = backend.operations.publish(URI, revision_files())
        assert len(backend.operations.search(SearchRequest(stores=(STORE,))).hits) == 1
        deprecated = backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)

        summary = backend.operations.search(SearchRequest(stores=(STORE,))).hits[0]

        assert json.loads(summary.craft.raw)["deprecated"] is True
        revoked = backend.operations.revoke(
            CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), deprecated.index.digest
        )
        result = backend.operations.search(SearchRequest(stores=(STORE,)))
        assert result.hits == ()
        assert result.errors == ()
        catalog = json.loads(api.files("alice/store")[ROOT + "crafts_catalog.json"])
        assert catalog["crafts"][ID]["deprecated"]["reason"] == "Retired"
        assert catalog["crafts"][ID]["default_revision_revoked"] is True
        assert "revoked" not in catalog["crafts"][ID]
        event = revoked.index.revisions[first.revision].revoked
        assert event is not None
        assert event.reason == "Unsafe"


class TestCacheDisabled:
    """Explicit opt-out must never create persistent or hot caches."""

    def test_disabled_cache_never_creates_files(self, setup_backend: BackendSetup, tmp_path: Path) -> None:
        """An explicit off switch makes repeated reads fetch from the host."""
        api, _ = setup_backend
        repository = Repository(api, GitHubAddressing("github.com"))
        repository.snapshot(STORE)
        api.calls.clear()
        repository.snapshot(STORE)

        assert any("/git/trees/" in endpoint for endpoint, _, _ in api.calls)
        assert list(tmp_path.iterdir()) == []


class TestHostTransportAcceptance:
    """Host-scoped credentials and shell-free request arguments."""

    @pytest.mark.parametrize(
        "endpoint",
        [
            "repos/a/b/contents/file?ref=pinned",
            "repos/contents/store/contents/file?ref=pinned",
            "repos/alice/contents/contents/file?ref=pinned",
        ],
    )
    def test_file_locations_use_object_media_without_inline_payload(
        self, monkeypatch: pytest.MonkeyPatch, endpoint: str
    ) -> None:
        """The registered host supplies location metadata even for files above 1 MiB."""
        run = []

        def execute(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            run.append(args)
            return subprocess.CompletedProcess(args, 0, b'{"type":"file","size":2097152}', b"")

        monkeypatch.setattr(subprocess, "run", execute)
        result = GhApi("enterprise.example.com", "/trusted/bin/gh", {}).request(endpoint)
        assert result == {"type": "file", "size": 2097152}
        assert run == [
            [
                "/trusted/bin/gh",
                "api",
                "--hostname",
                "enterprise.example.com",
                "--method",
                "GET",
                endpoint,
                "--include",
                "--header",
                "Accept: application/vnd.github.object+json",
                "--jq",
                "{type,sha,size,download_url}",
            ]
        ]

    @pytest.mark.parametrize("name", ["alice/contents", "contents/store"])
    def test_snapshot_preserves_contents_owner_and_repository_names(
        self, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """Regular Git and repository reads retain all fields regardless of repository location."""
        fixture = FakeGitHub()
        seed(fixture, name)

        def execute(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            if args[1:3] == ["config", "get"]:
                return subprocess.CompletedProcess(args, 0, b"alice", b"")
            if args[1:3] == ["auth", "token"]:
                return subprocess.CompletedProcess(args, 0, b"saved-login", b"")
            assert "--jq" not in args
            body = json.loads(_kwargs["input"]) if _kwargs.get("input") else None
            data = fixture.request(args[6], args[5], body)
            if "Accept: application/vnd.github.raw+json" in args:
                _kwargs["stdout"].write(fixture.blobs[args[6].rsplit("/", 1)[-1]])
                return subprocess.CompletedProcess(args, 0, None, b"")
            return subprocess.CompletedProcess(args, 0, json.dumps(data).encode(), b"")

        monkeypatch.setattr(subprocess, "run", execute)
        store = StoreUri("csp+https://github.com/" + name)
        reader = StoreReader(Repository(GhApi("github.com", "/trusted/bin/gh", {}), GitHubAddressing("github.com")))

        snapshot = reader.snapshot(store)

        assert snapshot.head == fixture.repos[name]["head"]
        assert json.loads(snapshot.metadata)["uri"] == str(store)

    def test_host_scoped_credentials_and_argv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Keep host selection, credentials, and payload bytes out of shell interpretation."""
        calls = []

        def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, b'{"ok":true}', b"")

        monkeypatch.setattr(subprocess, "run", run)
        api = GhApi(
            "enterprise.example.com",
            "/trusted/bin/gh",
            {
                "GH_TOKEN": "example-secret",
                "GH_ENTERPRISE_TOKEN": "example-secret",
                "GH_HOST": "evil.example",
                "HOME": "/trusted/home",
                "PATH": "/trusted/bin",
            },
        )
        assert api.request("repos/a/b/git/blobs", "POST", {"content": "$(do-not-execute)"}) == {"ok": True}
        args, kwargs = calls[0]
        assert args[:4] == ["/trusted/bin/gh", "api", "--hostname", "enterprise.example.com"]
        assert "GH_TOKEN" not in kwargs["env"]
        assert "GH_ENTERPRISE_TOKEN" not in kwargs["env"]
        assert b"$(do-not-execute)" in kwargs["input"]
        assert "shell" not in kwargs

    def test_history_git_keeps_only_allowed_network_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Continue to use configured proxy and CA settings while isolating Git and its credential."""
        api = GhApi(
            "enterprise.example.com",
            "/trusted/bin/gh",
            {
                "HTTPS_PROXY": "http://proxy.example.com",
                "no_proxy": ".example.org",
                "GIT_SSL_CAINFO": "/trusted/git-certs.pem",
                "SSL_CERT_FILE": "/trusted/http-certs.pem",
                "SSL_CERT_DIR": "/trusted/certs",
                "GIT_SSL_NO_VERIFY": "true",
                "GIT_CONFIG_GLOBAL": "/home/example/.gitconfig",
                "GIT_CONFIG_PARAMETERS": "example",
                "GH_TOKEN": "example-token",
            },
        )
        monkeypatch.setattr(api, "_saved_token", lambda: "saved-token")
        remote = "https://enterprise.example.com/alice/store.git"

        with api.write_scope():
            environment = api.git_environment(remote)

        assert environment["HTTPS_PROXY"] == "http://proxy.example.com"
        assert environment["no_proxy"] == ".example.org"
        assert environment["GIT_SSL_CAINFO"] == "/trusted/git-certs.pem"
        assert environment["GIT_SSL_CAPATH"] == "/trusted/certs"
        assert environment["GIT_CONFIG_GLOBAL"] != "/home/example/.gitconfig"
        assert {"GIT_SSL_NO_VERIFY", "GIT_CONFIG_PARAMETERS", "GH_TOKEN"}.isdisjoint(environment)
        assert environment["GIT_CONFIG_KEY_0"] == f"http.{remote}.extraHeader"


class TestHostTransportRejection:
    """Rejected endpoints and classified host failures."""

    def test_graphql_application_failure_keeps_structured_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Retain typed query failures when gh exits nonzero without an HTTP failure."""
        response = {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]}
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *_args, **_kwargs: subprocess.CompletedProcess(
                [], 1, json.dumps(response).encode(), b"private detail"
            ),
        )

        result = GhApi("github.com", "/trusted/gh", {}).request(
            "graphql", "POST", {"query": "query { viewer { login } }"}
        )

        assert result == response

    @pytest.mark.parametrize(
        "endpoint",
        [
            pytest.param("https://other.example/repos/a/b", id="absolute-url"),
            pytest.param("/repos/a/b", id="leading-slash"),
            pytest.param("--hostname=other.example", id="option"),
        ],
    )
    def test_endpoint_must_be_relative(self, monkeypatch: pytest.MonkeyPatch, endpoint: str) -> None:
        """Reject endpoints that could escape the registered host before invoking gh."""

        def unexpected(*_args: object, **_kwargs: object) -> None:
            pytest.fail("Rejected endpoint reached the subprocess")

        monkeypatch.setattr(subprocess, "run", unexpected)

        with pytest.raises(OperationError) as error:
            GhApi("github.com", "/trusted/bin/gh", {}).request(endpoint)

        assert error.value.code == "InvalidParameter"

    @pytest.mark.parametrize(
        ("status", "method", "code"),
        [
            pytest.param(404, "GET", "NotFound", id="missing-repository"),
            pytest.param(403, "PATCH", "PermissionDenied", id="denied-write"),
            pytest.param(500, "PATCH", "Unavailable", id="unconfirmed-branch-update"),
            pytest.param(500, "POST", "Unavailable", id="failed-object-creation"),
        ],
    )
    def test_error_translation(self, monkeypatch: pytest.MonkeyPatch, status: int, method: str, code: str) -> None:
        """Classify host errors without exposing subprocess diagnostics."""
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, b"", f"HTTP {status}".encode()),
        )
        with pytest.raises(OperationError) as error:
            GhApi("github.com", "/bin/gh", {}).request("repos/a/b", method)
        assert error.value.code == code

    def test_timeout_after_branch_update_is_uncertain(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An unconfirmed branch update is retryable."""

        def run(*_args: object, **_kwargs: object) -> None:
            raise subprocess.TimeoutExpired("gh", 1)

        monkeypatch.setattr(subprocess, "run", run)
        with pytest.raises(OperationError) as error:
            GhApi("github.com", "/bin/gh", {}).request("repos/a/b/git/refs/heads/main", "PATCH", {"force": False})
        assert error.value.code == "Unavailable"
        assert error.value.retryable


class TestRegistrationAcceptance:
    """Canonical locations and factory-owned provider lifetime."""

    def test_canonical_repository_location(self) -> None:
        """Normalize host-owned repository addresses without issuing a request."""
        api = FakeGitHub()
        repo = Repository(api, GitHubAddressing("enterprise.example.com"))

        result = repo.canonical(StoreUri("csp+https://enterprise.example.com/Owner/Repo"))

        assert result == StoreUri("csp+https://enterprise.example.com/owner/repo")
        assert api.calls == []

    def test_factory_configures_disk_cache(self, tmp_path: Path) -> None:
        """Install a private cache in the explicitly selected directory."""
        api = FakeGitHub()
        seed(api)
        directory = tmp_path / "chosen"
        roles = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=directory)

        roles.operations.resolve(STORE)

        assert (directory / "snapshots").exists()
        assert directory.stat().st_mode & 0o077 == 0
        assert (directory / "snapshots").stat().st_mode & 0o077 == 0

    def test_factory_disables_disk_cache(self, tmp_path: Path) -> None:
        """Avoid creating a cache directory when caching is disabled."""
        directory = tmp_path / "disabled"
        BackendFactory().github(
            hosts=("github.com",), apis={"github.com": FakeGitHub()}, cache_dir=directory, cache_enabled=False
        )

        assert not directory.exists()

    def test_factory_reuses_registration(self) -> None:
        """Reuse the same concrete operations throughout a factory registration's lifetime."""
        factory = BackendFactory()
        first = factory.github(hosts=("github.com",), apis={"github.com": FakeGitHub()}, cache_enabled=False)

        result = factory.github(hosts=("github.com",), cache_enabled=False)

        assert result is first

    def test_factories_own_independent_registrations(self) -> None:
        """Keep a factory's provider cache independent of other application roots."""
        first = BackendFactory().github(hosts=("github.com",), apis={"github.com": FakeGitHub()}, cache_enabled=False)

        second = BackendFactory().github(hosts=("github.com",), apis={"github.com": FakeGitHub()}, cache_enabled=False)

        assert second is not first


class TestRegistrationRejection:
    """Host and scheme boundaries before network access."""

    @pytest.mark.parametrize("threshold", [0, -1, True, "1024", None, 1.5])
    def test_link_threshold_requires_positive_integer(self, threshold: object) -> None:
        """Reject invalid local size policy before constructing any host transport."""
        with pytest.raises(ValueError, match="positive integer"):
            BackendFactory(file_link_min_size=threshold)

    @pytest.mark.parametrize(
        "store",
        [
            pytest.param("csp+https://github.com/owner/repo", id="shortcut-on-enterprise"),
            pytest.param("csp+https://other.example/owner/repo", id="other-host"),
            pytest.param("csp+file://owner/repo", id="other-scheme"),
        ],
    )
    def test_snapshot_requires_registered_host(self, store: str) -> None:
        """Reject stores outside the registration before issuing host requests."""
        api = FakeGitHub()
        repo = Repository(api, GitHubAddressing("enterprise.example.com"))

        with pytest.raises(OperationError) as error:
            repo.snapshot(StoreUri(store))

        assert error.value.code == "InvalidParameter"
        assert api.calls == []
        assert error.value.reason == "backend_scope_mismatch"
        assert error.value.details.resource.kind == "store"


class TestStorageAcceptance:
    """Exact bytes and inclusive file limits in the Git adapter."""

    @pytest.mark.property
    @given(content=st.binary(max_size=4096), executable=st.booleans())
    def test_binary_payload_round_trip(self, content: bytes, *, executable: bool) -> None:
        """Preserve arbitrary payload bytes and executable modes through Git object encoding."""
        _, backend = make_backend()
        payload = File("references/payload.bin", content, executable=executable)
        published = backend.operations.publish(URI, revision_files(extra=payload))
        fetched = backend.operations.fetch_file(CraftUri(STORE, ID, published.revision), payload.path)
        assert fetched.content == content
        assert fetched.executable == executable

    def test_payload_index_filename_is_not_an_authoritative_index(self, setup_backend: BackendSetup) -> None:
        """Treat index filenames inside payloads as ordinary content."""
        _, backend = setup_backend
        payload = revision_files(extra=File("references/craft_index.json", b"an example file"))
        published = backend.operations.publish(URI, payload)
        assert (
            backend.operations.fetch_file(
                CraftUri(STORE, ID, published.revision), "references/craft_index.json"
            ).content
            == b"an example file"
        )

    def test_catalog_cache_is_rebuilt_atomically(self, setup_backend: BackendSetup) -> None:
        """Replace stale projections in the publication commit."""
        api, backend = setup_backend
        tree = store_tree(api)
        path, raw = ROOT + "crafts_catalog.json", b'{"stale":true}'
        tree[path] = {"path": path, "type": "blob", "mode": "100644", "size": len(raw), "sha": api.blob(raw)}
        backend.operations.publish(URI, revision_files())
        assert list(json.loads(api.files("alice/store")[path])["crafts"]) == [URI.id]
        assert len(backend.operations.search(SearchRequest(stores=(STORE,))).hits) == 1

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(b"", id="empty"),
            pytest.param(b"ab", id="exact-byte-limit"),
            pytest.param("é".encode(), id="multibyte-exact-limit"),
        ],
    )
    def test_read_accepts_inclusive_byte_limit(self, setup_backend: BackendSetup, content: bytes) -> None:
        """Measure regular file limits in bytes and accept the exact maximum."""
        api, _ = setup_backend
        path = ".csp_store/payload"
        store_tree(api)[path] = {
            "path": path,
            "type": "blob",
            "mode": "100644",
            "size": len(content),
            "sha": api.blob(content),
        }
        repository = Repository(api, GitHubAddressing("github.com"))
        snapshot = repository.snapshot(STORE)

        result = repository.read(snapshot, path, maximum=2)

        assert result.content == content
        assert result.executable is False


class TestStorageRejection:
    """Malformed storage and denied writes cannot change authoritative state."""

    def test_missing_write_access_does_not_stage_objects(self, setup_backend: BackendSetup) -> None:
        """Reject unauthorized writes before creating Git objects."""
        api, backend = setup_backend
        api.repos["alice/store"]["write"] = False
        with pytest.raises(OperationError) as error:
            backend.operations.publish(URI, revision_files())
        assert error.value.code == "PermissionDenied"
        assert not any(method != "GET" and endpoint != "graphql" for endpoint, method, _ in api.calls)

    def test_search_reports_missing_authoritative_index(self, setup_backend: BackendSetup) -> None:
        """Report retained revisions without an index as a store failure."""
        api, backend = setup_backend
        backend.operations.publish(URI, revision_files())
        store_tree(api).pop(f"{ROOT}crafts/{ID}/craft_index.json")

        result = backend.operations.search(SearchRequest(stores=(STORE,)))
        assert result.hits == ()
        assert result.errors[0].code == "InvalidStoredData"
        assert result.skipped or result.errors

    def test_publication_requires_authoritative_index_recovery(self, setup_backend: BackendSetup) -> None:
        """Never reconstruct missing publication history from retained bytes."""
        api, backend = setup_backend
        backend.operations.publish(URI, revision_files())
        store_tree(api).pop(f"{ROOT}crafts/{ID}/craft_index.json")
        before = api.repos["alice/store"]["head"]

        with pytest.raises(OperationError) as error:
            backend.operations.publish(URI, revision_files())

        assert error.value.code == "InvalidStoredData"
        assert error.value.__cause__.path.startswith(f"{ROOT}crafts/{ID}/")
        assert api.repos["alice/store"]["head"] == before

    def test_corrupt_retained_revision_is_not_adopted(self, setup_backend: BackendSetup) -> None:
        """Verify an unlisted retained revision even when the Craft has a valid index."""
        api, backend = setup_backend
        original = revision_files()
        first = backend.operations.publish(URI, original)
        retained = revision_files(prior=original)
        second = backend.operations.update(URI, retained, first.index.digest)
        tree = store_tree(api)
        index_path = f"{ROOT}crafts/{ID}/craft_index.json"
        index = json.loads(api.blobs[tree[index_path]["sha"]])
        index["revisions"].pop(second.revision)
        index["default_revision_digest"] = first.revision
        raw = json.dumps(index).encode()
        tree[index_path].update(sha=api.blob(raw), size=len(raw))
        path = f"{ROOT}crafts/{ID}/revisions/{second.revision[7:]}/CRAFT.md"
        raw = api.blobs[tree[path]["sha"]]
        changed = raw.replace(b"Use a bound.", b"Use a fault.")
        assert changed != raw
        assert len(changed) == len(raw)
        tree[path]["sha"] = api.blob(changed)
        before = api.repos["alice/store"]["head"]

        with pytest.raises(OperationError) as error:
            backend.operations.update(URI, retained, encode_index(index, STORE).digest)

        assert error.value.code == "InvalidStoredData"
        assert error.value.__cause__.code == "file_mismatch"
        assert api.repos["alice/store"]["head"] == before

    def test_read_rejects_one_byte_over_limit(self, setup_backend: BackendSetup) -> None:
        """Reject oversized UTF-8 content before downloading its blob."""
        api, _ = setup_backend
        content = "éx".encode()
        path = ".csp_store/payload"
        store_tree(api)[path] = {
            "path": path,
            "type": "blob",
            "mode": "100644",
            "size": len(content),
            "sha": api.blob(content),
        }
        repository = Repository(api, GitHubAddressing("github.com"))
        snapshot = repository.snapshot(STORE)
        api.calls.clear()

        with pytest.raises(InvalidDataError) as error:
            repository.read(snapshot, path, maximum=2)

        assert error.value.code == "invalid_data"
        assert error.value.path == path
        assert api.calls == []


class TestSharedReaderIntegration:
    """Keep storage guarantees intact across the shared file-reader boundary."""

    def test_reads_remain_on_selected_commit(self, setup_backend: BackendSetup) -> None:
        """A concurrent publication cannot mix a newer index into an earlier snapshot."""
        api, backend = setup_backend
        original = revision_files()
        first = backend.operations.publish(URI, original)
        reader = StoreReader(Repository(api, GitHubAddressing("github.com")))
        snapshot = reader.snapshot(STORE)
        replacement = revision_files(name="renamed-helper", prior=original)
        second = backend.operations.update(URI, replacement, first.index.digest)

        index = reader.indices(snapshot)[ID]
        verified = reader.revision(snapshot, index, index.default_revision_digest)

        assert index.raw == first.index.raw
        assert verified.digest == first.revision
        metadata = reader.metadata(snapshot, index)
        assert metadata.digest == first.revision
        assert metadata.metadata.name == "retry-helper"
        assert backend.operations.fetch(URI).index.default_revision_digest == second.revision
        assert first.revision != second.revision

    def test_empty_directory_is_not_lost_in_translation(self, setup_backend: BackendSetup) -> None:
        """Preserve directory entries so the SDK can reject incomplete revision layouts."""
        api, backend = setup_backend
        result = backend.operations.publish(URI, revision_files())
        second = backend.operations.update(URI, revision_files(prior=revision_files()), result.index.digest)
        path = f"{ROOT}crafts/{ID}/revisions/{result.revision[7:]}/empty"
        store_tree(api)[path] = {"path": path, "type": "tree", "mode": "040000", "sha": api.key()}

        with pytest.raises(OperationError) as error:
            backend.operations.update(URI, revision_files(), second.index.digest)
        assert "empty or unlisted directory" in str(error.value.__cause__)
        assert error.value.public_data() == {"reason": "invalid_data", "resource": {"kind": "revision"}}
        assert not error.value.retryable


@pytest.mark.parametrize("status", [409, 422])
def test_confirmed_ref_rejection_is_backend_local(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """Git ref contention stays outside the portable CSP error vocabulary."""
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, b"", f"HTTP {status}".encode()),
    )
    with pytest.raises(RefUpdateRejectedError):
        GhApi("github.com", "/bin/gh", {}).request("repos/a/b/git/refs/heads/main", "PATCH")
