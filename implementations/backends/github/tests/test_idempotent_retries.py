"""A resent mutation whose intended result already holds succeeds with current state and commits nothing."""

import json
from functools import partial

import pytest
from csp_sdk.backend import DeletionChange, LifecycleChange, StoreAudience, StoreCreateResult
from csp_sdk.client.testing import check_craft_replays
from csp_sdk.errors import OperationError, UnavailableError
from csp_sdk.model import CraftUri, File, RevisionFiles, StoreUri
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.toolbox.file_store import revision_root
from helpers import ACTOR, STORE, URI, BackendSetup, ConsumerSetup, capability, revision_files, store_tree

from csp_backend_github.testing.fake_github import FakeGitHub

OTHER_ACTOR = "github.com/mallory"


def _write_count(api: FakeGitHub) -> int:
    """Count requests other than reads, including GraphQL commits."""
    return sum(
        method != "GET" and not (path == "graphql" and body["query"].lstrip().startswith("query"))
        for path, method, body in api.calls
    )


def _storage(api: FakeGitHub, repo: str = "alice/store") -> tuple[str, int]:
    """Capture the branch head and number of write requests, including unsuccessful attempts."""
    return api.repos[repo]["head"], _write_count(api)


def _final(error: pytest.ExceptionInfo[OperationError], code: str) -> None:
    assert error.value.code == code
    assert not error.value.retryable


def _two_revisions(setup: BackendSetup) -> tuple[RevisionFiles, RevisionFiles, str]:
    """Publish a Craft and select a second revision, returning both and the current index digest."""
    _, backend = setup
    first = revision_files()
    published = backend.operations.publish(URI, first)
    current = revision_files("renamed", prior=first)
    updated = backend.operations.update(URI, current, published.index.digest)
    return first, current, updated.index.digest


class TestCraftRetries:
    """Publication and lifecycle resends through direct operations and the verified client."""

    @pytest.mark.parametrize("store", [STORE, StoreUri("csp+https://github.com/Alice/Store")])
    def test_craft_replays(self, consumer: ConsumerSetup, store: StoreUri) -> None:
        """Identical requests return current state without a GitHub write."""
        api, _, target = consumer
        first = revision_files()
        check_craft_replays(
            target,
            CraftUri(store, URI.id),
            first,
            revision_files("renamed", prior=first),
            ACTOR,
            partial(_storage, api),
        )

    def test_publish_retry_checks_actor(self, consumer: ConsumerSetup) -> None:
        """A replay still requires the authenticated actor."""
        api, _, target = consumer
        publisher = capability(target, "publish")
        files = revision_files()
        publisher.publish(URI, files)
        before = _storage(api)

        api.actor = "bob"
        with pytest.raises(OperationError) as error:
            publisher.publish(URI, files)

        _final(error, "AlreadyExists")
        assert _storage(api) == before

    @pytest.mark.parametrize("operation", ["publish", "update"])
    @pytest.mark.parametrize("fault", ["retained_file", "audience"])
    def test_retry_validates_current_destination(self, setup_backend: BackendSetup, operation: str, fault: str) -> None:
        """A matching index cannot acknowledge damaged content or a now-incompatible audience."""
        api, backend = setup_backend
        operations = backend.operations
        initial = revision_files()
        files = revision_files(
            "renamed" if operation == "update" else "retry-helper",
            prior=initial if operation == "update" else None,
            extra=File("references/notes.md", b"Related notes.\n"),
            evidence=[{"summary": "Observed", "allowed_audience": {"scope": "personal"}}],
        )
        if operation == "publish":
            send = partial(operations.publish, URI, files)
        else:
            published = operations.publish(URI, initial)
            send = partial(operations.update, URI, files, published.index.digest)
        result = send()

        if fault == "retained_file":
            del store_tree(api)[revision_root(URI.id, result.revision) + "references/notes.md"]
        else:
            api.repos["alice/store"]["collaborators"] = ["alice", "bob"]
        before = _storage(api)

        with pytest.raises(OperationError) as error:
            send()

        _final(error, "InvalidStoredData" if fault == "retained_file" else "InvalidSubmission")
        if fault == "audience":
            assert error.value.reason == "audience_mismatch"
        assert _storage(api) == before

    @pytest.mark.parametrize("operation", ["deprecate", "revoke"])
    def test_lifecycle_actor_must_match_on_resend(self, setup_backend: BackendSetup, operation: str) -> None:
        """An already applied state does not let another actor's request succeed."""
        api, backend = setup_backend
        first = backend.operations.publish(URI, revision_files())
        change = getattr(backend.operations, operation)
        uri = CraftUri(STORE, URI.id, first.revision) if operation == "revoke" else URI
        change(uri, LifecycleChange("Retired"), first.index.digest)
        before = _storage(api)

        api.actor = "bob"
        with pytest.raises(OperationError) as error:
            change(uri, LifecycleChange("Retired"), first.index.digest)

        _final(error, "PreconditionFailed")
        assert _storage(api) == before


class TestDeletionRetries:
    """Deletion resends keep admin and actor checks."""

    def test_craft_delete_resend_requires_admin(self, setup_backend: BackendSetup) -> None:
        """An existing tombstone does not authorize a caller without admin."""
        api, backend = setup_backend
        _, _, digest = _two_revisions(setup_backend)
        backend.operations.delete(URI, DeletionChange(), digest)
        before = _storage(api)
        api.repos["alice/store"]["admin"] = False

        with pytest.raises(OperationError) as error:
            backend.operations.delete(URI, DeletionChange(), digest)

        _final(error, "PermissionDenied")
        assert _storage(api) == before

    def test_revision_delete_resend_requires_admin(self, setup_backend: BackendSetup) -> None:
        """An already deleted revision does not authorize a caller without admin."""
        api, backend = setup_backend
        _, _, digest = _two_revisions(setup_backend)
        index = backend.operations.fetch(URI).index
        old = CraftUri(STORE, URI.id, next(key for key in index.revisions if key != index.default_revision_digest))
        deleted = backend.operations.delete_revision(old, DeletionChange(), digest)
        before = _storage(api)
        api.repos["alice/store"]["admin"] = False

        with pytest.raises(OperationError) as error:
            backend.operations.delete_revision(old, DeletionChange(), deleted.index.digest)

        _final(error, "PermissionDenied")
        assert _storage(api) == before


@pytest.mark.parametrize("operation", ["publish", "update", "deprecate", "revoke", "delete", "delete_revision"])
def test_unconfirmed_commit_resend_commits_nothing(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """A commit that landed without acknowledgement is retryable, and the identical resend succeeds."""
    api, backend = setup_backend
    monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    operations = backend.operations
    files = revision_files()
    if operation == "publish":
        send = partial(operations.publish, URI, files)
    else:
        _, current, digest = _two_revisions(setup_backend)
        index = operations.fetch(URI).index
        old = CraftUri(STORE, URI.id, next(key for key in index.revisions if key != index.default_revision_digest))
        send = {
            "update": partial(operations.update, URI, revision_files("third-name", prior=current), digest),
            "deprecate": partial(operations.deprecate, URI, LifecycleChange("Retired"), digest),
            "revoke": partial(operations.revoke, old, LifecycleChange("Unsafe"), digest),
            "delete": partial(operations.delete, URI, DeletionChange(), digest),
            "delete_revision": partial(operations.delete_revision, old, DeletionChange(), digest),
        }[operation]
    api.uncertain = True
    api.calls.clear()

    with pytest.raises(OperationError) as error:
        send()

    assert error.value.code == "Unavailable"
    assert error.value.retryable
    assert sum(method == "PATCH" for _, method, _ in api.calls) == 1
    api.uncertain = False
    before = _storage(api)
    send()
    assert _storage(api) == before


class TestStoreRetries:
    """Store creation and metadata replacement resends."""

    NEW = StoreUri("csp+https://github.com/alice/new-store")

    def _metadata(self, description: str = "Retry protocol test") -> bytes:
        return json.dumps(
            {
                "csp_spec": "0.19.0",
                "uri": str(self.NEW),
                "name": "new-store",
                "description": description,
                "guidelines": "Reviewed content only",
                "tags": [],
                "curator": {"uri": ACTOR},
            }
        ).encode()

    @pytest.mark.parametrize("use_alias", [False, True])
    def test_create(self, setup_backend: BackendSetup, *, use_alias: bool) -> None:
        """An identical creation returns the created store; other metadata or audience is a conflict."""
        api, backend = setup_backend
        audience = StoreAudience(scope="personal")
        store = StoreUri("csp+https://github.com/Alice/New-Store") if use_alias else self.NEW
        raw = json.dumps({**json.loads(self._metadata()), "uri": str(store)}).encode()
        created = backend.operations.create_store(store, raw, audience)
        before = _storage(api, "alice/new-store")

        again = backend.operations.create_store(store, raw, audience)

        assert (
            again
            == created
            == StoreCreateResult(
                store_uri=self.NEW,
                browser_url="https://github.com/alice/new-store",
                store_metadata_digest=store_metadata_digest(self._metadata()),
                store_audience=audience,
            )
        )
        assert _storage(api, "alice/new-store") == before
        for metadata, scope in ((self._metadata("Different"), "personal"), (self._metadata(), "shared")):
            with pytest.raises(OperationError) as conflict:
                backend.operations.create_store(self.NEW, metadata, StoreAudience(scope=scope))
            _final(conflict, "AlreadyExists")
        assert _storage(api, "alice/new-store") == before

    def test_create_resend_unavailable(self, setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
        """Failure to inspect an existing store preserves the original retry information."""
        api, backend = setup_backend
        audience = StoreAudience(scope="personal")
        backend.operations.create_store(self.NEW, self._metadata(), audience)
        original = api.request
        failure = UnavailableError("GitHub could not inspect the store", retry_after=15)

        def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
            if endpoint == "graphql":
                raise failure
            return original(endpoint, method, body)

        api.calls.clear()
        monkeypatch.setattr(api, "request", request)
        with pytest.raises(UnavailableError) as error:
            backend.operations.create_store(self.NEW, self._metadata(), audience)

        assert error.value is failure
        assert error.value.retryable
        assert _write_count(api) == 0

    def test_create_resend_requires_admin(self, setup_backend: BackendSetup) -> None:
        """A caller without admin access cannot adopt an identical existing store."""
        api, backend = setup_backend
        audience = StoreAudience(scope="personal")
        backend.operations.create_store(self.NEW, self._metadata(), audience)
        api.repos["alice/new-store"]["admin"] = False
        api.calls.clear()

        with pytest.raises(OperationError) as error:
            backend.operations.create_store(self.NEW, self._metadata(), audience)

        _final(error, "AlreadyExists")
        assert _write_count(api) == 0

    def test_update_with_stale_digest(self, setup_backend: BackendSetup) -> None:
        """An identical replacement succeeds with a stale digest; a different one still fails."""
        api, backend = setup_backend
        raw = backend.operations.resolve(STORE).store_metadata
        expected = store_metadata_digest(raw)
        replacement = json.dumps({**json.loads(raw), "description": "Reviewed replacement"}).encode()
        committed = backend.operations.update_store(STORE, replacement, expected)
        before = _storage(api)

        assert backend.operations.update_store(STORE, replacement, expected) == committed
        assert _storage(api) == before
        other = json.dumps({**json.loads(raw), "description": "Other replacement"}).encode()
        with pytest.raises(OperationError) as stale:
            backend.operations.update_store(STORE, other, expected)
        _final(stale, "PreconditionFailed")
        assert _storage(api) == before

    def test_update_resend_requires_admin(self, setup_backend: BackendSetup) -> None:
        """Current metadata equal to the submission does not authorize a caller without admin access."""
        api, backend = setup_backend
        raw = backend.operations.resolve(STORE).store_metadata
        api.repos["alice/store"]["admin"] = False
        before = _storage(api)

        with pytest.raises(OperationError) as error:
            backend.operations.update_store(STORE, raw, store_metadata_digest(raw))

        _final(error, "PermissionDenied")
        assert _storage(api) == before
