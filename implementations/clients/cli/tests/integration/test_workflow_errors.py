"""SDK failures retain their contract through workspace workflows."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from csp_sdk.errors import (
    BackendDetail,
    InvalidParameterError,
    InvalidSubmissionError,
    Resource,
    UnauthenticatedError,
    document,
)
from csp_sdk.model.identity import CraftUri

from csp.ops.results import BackendFailure
from csp.ops.verified_fetch import VerifiedFetchReport
from csp.workflow import audit, create, preferences, publication
from csp.workspace import Workspace
from csp.workspace.identity import Identity
from tests.rpc_helpers import ID

URI = CraftUri.parse(f"csp+https://store.example/team/crafts#{ID}")


@pytest.mark.parametrize(
    ("operation", "uri", "message"),
    [
        ("deprecate", f"{URI}@sha256:" + "a" * 64, "deprecation requires an unpinned CraftUri"),
        ("revoke", str(URI), "revocation requires a pinned CraftUri"),
    ],
)
def test_invalid_lifecycle_uri_fails_before_identity_or_backend_io(tmp_path, monkeypatch, operation, uri, message):
    workspace = Workspace(root=tmp_path / "workspace")

    def forbidden(*args, **kwargs):
        pytest.fail("invalid lifecycle URI attempted identity or backend I/O")

    monkeypatch.setattr(Identity, "resolve_for_store", forbidden)
    monkeypatch.setattr(publication, "connect_store", forbidden)

    with pytest.raises(InvalidParameterError) as caught:
        getattr(publication, operation)(workspace, uri, expected_index_digest="sha256:" + "b" * 64, reason="Unsafe")

    assert document(caught.value) == {
        "code": "InvalidParameter",
        "action": "fix_request",
        "message": message,
    }
    assert not caught.value.retryable
    assert not workspace.root.exists()


@pytest.mark.parametrize("workflow", ["audit", "preferences"])
def test_remote_failures_preserve_the_original_sdk_error(tmp_path, monkeypatch, workflow):
    workspace = Workspace(root=tmp_path)
    cause = OSError("credential file unavailable")
    error = UnauthenticatedError(
        "credentials expired",
        resource=Resource(kind="store"),
        backend=BackendDetail(namespace="github", reason="bad_credentials"),
    )
    error.__cause__ = cause

    if workflow == "audit":

        @contextmanager
        def connect(*args):
            def fetch(*args):
                raise error

            yield SimpleNamespace(fetch=fetch)

        monkeypatch.setattr(audit, "connect_store", connect)

        def operation():
            return audit.audit_remote_craft(URI, workspace)
    else:
        report = VerifiedFetchReport(URI, errors=[BackendFailure("work", error, URI.store)])
        monkeypatch.setattr("csp.ops.verified_fetch.verified_fetch", lambda *args, **kwargs: report)

        def operation():
            return preferences.set_craft_preferences(workspace, URI, {"region": "west"})

    with pytest.raises(UnauthenticatedError) as caught:
        operation()

    assert caught.value is error
    assert caught.value.__cause__ is cause
    assert document(caught.value)["backend"] == {"namespace": "github", "reason": "bad_credentials"}
    assert not workspace.fetched_fs_provider().directory.exists()
    assert not workspace.vault.craft_state_fs_provider().has_audit_records(ID)


@pytest.mark.parametrize("workflow", ["create", "publish", "update"])
def test_malformed_authored_content_is_an_invalid_submission(tmp_path, monkeypatch, workflow):
    workspace = Workspace(root=tmp_path / "workspace")
    workspace.identity.choose_draft()
    authored = tmp_path / "authored"
    authored.mkdir()
    (authored / "CRAFT.md").write_text("Missing frontmatter.\n")
    monkeypatch.setattr(
        publication, "connect_store", lambda *args: pytest.fail("invalid submission launched a backend")
    )

    with pytest.raises(InvalidSubmissionError) as caught:
        if workflow == "create":
            create.create_craft(
                workspace, authored, environment={"csp.client.name": "test", "csp.client.version": "1.0"}
            )
        elif workflow == "publish":
            publication.publish(workspace, authored, approved_revision="sha256:" + "0" * 64, store=str(URI.store))
        else:
            publication.update(
                workspace,
                str(URI),
                authored,
                approved_revision="sha256:" + "0" * 64,
                expected_index_digest="sha256:" + "a" * 64,
            )

    error = caught.value
    assert error.action == "fix_request"
    assert not error.retryable
    assert error.__cause__ is not None
    if workflow != "create":
        assert error.resource == Resource(kind="craft_metadata", path="CRAFT.md")


FILE_URI = CraftUri.parse(f"csp+file:///srv/crafts/team#{ID}")
LIFECYCLE_CLEARS = [("deprecate", str(FILE_URI)), ("revoke", f"{FILE_URI}@sha256:" + "a" * 64)]


def _file_workspace(tmp_path, actor: str | None = None) -> Workspace:
    from csp.formats.servers import StdioServerDef

    workspace = Workspace(root=tmp_path / "workspace")
    workspace.servers_fs_provider().add(
        "files",
        StdioServerDef(
            uri_prefixes=["csp+file:///srv/"],
            command=["csp-backend-file", "serve", "--stdio", "--root", "/srv/"]
            + (["--user-uri", actor] if actor else []),
        ),
    )
    return workspace


@pytest.mark.parametrize(("operation", "uri"), LIFECYCLE_CLEARS)
def test_clearing_a_lifecycle_state_needs_the_stores_identity_before_any_backend_call(
    tmp_path, monkeypatch, operation, uri
):
    workspace = _file_workspace(tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("a clear reached the backend for a store with no identity")

    monkeypatch.setattr(publication, "connect_store", forbidden)

    with pytest.raises(UnauthenticatedError, match="no identity"):
        getattr(publication, operation)(
            workspace, uri, expected_index_digest="sha256:" + "b" * 64, reason="Review complete", clear=True
        )


@pytest.mark.parametrize(("operation", "uri"), LIFECYCLE_CLEARS)
def test_clearing_a_lifecycle_state_with_the_stores_identity_reaches_the_backend(tmp_path, monkeypatch, operation, uri):
    workspace = _file_workspace(tmp_path, "github.com/alice")

    def reached(*args, **kwargs):
        raise RuntimeError("reached the backend")

    monkeypatch.setattr(publication, "connect_store", reached)

    with pytest.raises(RuntimeError, match="reached the backend"):
        getattr(publication, operation)(
            workspace, uri, expected_index_digest="sha256:" + "b" * 64, reason="Review complete", clear=True
        )
