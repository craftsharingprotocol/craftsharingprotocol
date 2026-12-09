"""CLI mutation transport, concurrency review, and publication safety contracts."""

import base64
import json

import pytest
from csp_sdk.version import CSP_SPEC_VERSION

from csp.cli import app
from csp.ops.results import RETRY_NOTE
from csp.testing.auditors import record_audit
from csp.workspace import Workspace
from tests.fixtures.craft_rpc_peer import revision
from tests.rpc_helpers import (
    ID,
    REVISION,
    URI,
    MutationWorkspace,
    configure,
    index_digest,
    invoke,
    method,
    records,
    runner,
    write_revision,
)


class TestMutationTransport:
    @pytest.mark.parametrize(
        "operation",
        ["publish", "update", "deprecate", "undeprecate", "revoke", "unrevoke", "delete", "delete_revision"],
    )
    def test_help_is_offline(self, mutation_workspace: MutationWorkspace, operation: str) -> None:
        root, _ = mutation_workspace
        result = runner.invoke(
            app,
            [
                "--workspace",
                str(root),
                "craft",
                *{
                    "revoke": ["revisions", "revoke"],
                    "unrevoke": ["revisions", "unrevoke"],
                    "delete_revision": ["revisions", "delete"],
                }.get(operation, [operation]),
                "--help",
            ],
        )
        assert result.exit_code == 0, result.output
        assert not (root / "vault" / "config" / "servers.yml").exists()

    @pytest.mark.parametrize("operation", ["publish", "update", "deprecate", "revoke", "delete", "delete_revision"])
    @pytest.mark.parametrize(
        "mode,code",
        [
            ("read-only", "MissingRequiredMethod"),
            ("permission", "PermissionDenied"),
            ("uncertain", "Unavailable"),
            ("empty-ack", "TransportError"),
        ],
    )
    def test_failures_are_typed_and_never_retry_writes(
        self, mutation_workspace: MutationWorkspace, operation: str, mode: str, code: str
    ) -> None:
        result, capture = invoke(mutation_workspace, operation, mode=mode)
        assert result.exit_code == 1, f"{result.output} {result.exception}"
        value = json.loads(result.stdout)
        assert value["error"]["code"] == code
        assert "outcome" not in value["error"]
        requests = records(capture)
        assert len([r for r in requests if r["request"]["method"] == method(operation)]) == (
            0 if mode == "read-only" else 1
        )
        if mode in ("uncertain", "empty-ack"):
            (note,) = value["notes"]
            assert note.startswith(f"Attempted: {URI}")
            assert note.endswith(RETRY_NOTE)
        else:
            assert "notes" not in value

    @pytest.mark.parametrize("operation", ["publish", "update", "deprecate", "revoke"])
    def test_success_uses_rpc_and_returns_reviewable_publication(
        self, mutation_workspace: MutationWorkspace, operation: str
    ) -> None:
        if operation == "update":
            write_revision(mutation_workspace.authoring, revision(revised=True))
        document = (mutation_workspace.authoring / "CRAFT.md").read_bytes()
        result, capture = invoke(mutation_workspace, operation)
        assert result.exit_code == 0, f"{result.output} {result.exception}"
        output = json.loads(result.stdout)
        assert "uri" not in output
        assert "craft_uri" not in output
        assert output["index_digest"].startswith("sha256:")
        assert output["index"]["id"] == ID
        requests = records(capture)
        assert requests[0]["request"]["method"] == "rpc.discover"
        mutations = [r for r in requests if r["request"]["method"] == method(operation)]
        assert len(mutations) == 1
        mutation = mutations[0]
        wire = mutation["response"]["result"]["craft"]
        assert wire["index"] == {**output["index"], "csp_spec": CSP_SPEC_VERSION}
        assert "csp_spec" not in output["index"]
        assert output["index_digest"] == wire["index_digest"]
        if operation in ("publish", "update"):
            assert set(wire) == {"index", "index_digest", "browser_url"}
            assert output["browser_url"] == wire["browser_url"]
            assert output["revision"] == wire["index"]["default_revision_digest"]
            params = mutation["request"]["params"]
            assert params["expected_revision_digest"] == output["revision"]
            assert params["revision"]["document"].encode() == document
            stored = mutation["files"]
            submitted = f"/revisions/{output['revision'].removeprefix('sha256:')}/CRAFT.md"
            craft_files = [base64.b64decode(content) for path, content in stored.items() if path.endswith(submitted)]
            assert craft_files == [document]
            assert output["index"]["default_revision_digest"] == output["revision"]
            assert len(output["index"]["revisions"]) == (2 if operation == "update" else 1)
        else:
            assert set(wire) == {"index", "index_digest"}
            assert "revision" not in output
            if operation == "deprecate":
                assert output["index"]["deprecated"]["reason"] == "Use replacement"
            else:
                assert output["index"]["revisions"][REVISION.digest]["revoked"]["reason"] == "Unsafe"


class TestMutationReview:
    @pytest.mark.parametrize("operation", ["update", "deprecate", "revoke", "delete_revision"])
    def test_stale_review_never_sends_a_mutation(self, mutation_workspace: MutationWorkspace, operation: str) -> None:
        result, capture = invoke(mutation_workspace, operation, digest="sha256:" + "0" * 64)
        assert result.exit_code == 1, result.output
        assert json.loads(result.stdout)["error"]["code"] == "PreconditionFailed"
        assert not [r for r in records(capture) if r["request"]["method"] == method(operation)]

    @pytest.mark.parametrize("operation", ["update", "deprecate", "revoke", "delete_revision"])
    def test_invalid_review_digest_never_sends_a_mutation(
        self, mutation_workspace: MutationWorkspace, operation: str
    ) -> None:
        result, capture = invoke(mutation_workspace, operation, digest="not-a-digest")
        assert result.exit_code == 1, result.output
        assert not [r for r in records(capture) if r["request"]["method"] == method(operation)]


class TestPublicationRejection:
    @pytest.mark.parametrize("operation", ["publish", "update"])
    @pytest.mark.parametrize("kind", ["symlink", "extra-root", "corrupt-manifest", "bad-metadata"])
    def test_invalid_local_content_fails_before_connecting(
        self, mutation_workspace: MutationWorkspace, operation: str, kind: str
    ) -> None:
        root, authoring = mutation_workspace
        if kind == "symlink":
            (authoring / "references").mkdir()
            (authoring / "references" / "external").symlink_to(root / "outside")
        elif kind == "extra-root":
            (authoring / "unexpected.txt").write_text("not permitted at revision root")
        elif kind == "corrupt-manifest":
            (authoring / "scripts" / "retry.sh").write_text("changed after review")
        else:
            (authoring / "CRAFT.md").write_text("not a craft document")
        result, capture = invoke(mutation_workspace, operation, audited=False)
        assert result.exit_code == 1, result.output
        assert records(capture) == []

    @pytest.mark.parametrize("operation", ["publish", "update"])
    def test_bytes_other_than_the_approved_revision_are_refused_before_connecting(
        self, mutation_workspace: MutationWorkspace, operation: str
    ) -> None:
        from csp.workspace.providers.craft_submission_fs import read_revision

        root, authoring = mutation_workspace
        approved = read_revision(authoring).digest
        (authoring / "scripts" / "retry.sh").write_text("#!/bin/sh\necho replaced after approval\n")
        (authoring / "craft_manifest.json").unlink(missing_ok=True)

        result, capture = invoke(mutation_workspace, operation, approved=approved)

        assert result.exit_code == 1, result.output
        assert "differs from the approved revision" in result.output
        assert records(capture) == []

    @pytest.mark.parametrize("operation", ["publish", "update"])
    @pytest.mark.parametrize("difference", ["omitted", "bytes", "executable"])
    def test_audit_must_cover_the_pinned_files_before_publishing(
        self, mutation_workspace: MutationWorkspace, operation: str, difference: str
    ) -> None:
        from dataclasses import replace

        from csp.formats.craft_state import AuditedFile
        from tests.rpc_helpers import write_revision

        root, authoring = mutation_workspace
        candidate = revision(revised=operation == "update")
        write_revision(authoring, candidate)
        observed = {file.path: file for file in candidate.files.files}
        script = observed.pop("scripts/retry.sh")
        if difference == "bytes":
            observed[script.path] = replace(script, content=b"other script")
        elif difference == "executable":
            observed[script.path] = replace(script, executable=False)
        record_audit(
            root,
            candidate,
            audited_files={path: AuditedFile.from_file(file) for path, file in observed.items()},
            context="publication",
        )
        result, capture = invoke(mutation_workspace, operation, audited=False)
        assert result.exit_code == 1, result.output
        assert "Audit required before publishing" in result.output
        assert records(capture) == []


class TestLifecycleOptions:
    @pytest.mark.parametrize("operation", ["deprecate", "revoke"])
    @pytest.mark.parametrize("options", [[], ["--reason", "why", "--clear"]])
    def test_invalid_lifecycle_options_fail_without_a_backend(
        self, mutation_workspace: MutationWorkspace, operation: str, options: list[str]
    ) -> None:
        root, _ = mutation_workspace
        command = ["revisions", "revoke"] if operation == "revoke" else ["deprecate"]
        uri = URI + "@" + REVISION.digest if operation == "revoke" else URI
        result = runner.invoke(
            app,
            [
                "--workspace",
                str(root),
                "craft",
                *command,
                uri,
                "--expected-index-digest",
                "sha256:" + "0" * 64,
                *options,
            ],
        )
        assert result.exit_code == 2
        assert not (root / "vault" / "config" / "servers.yml").exists()

    @pytest.mark.parametrize("operation", ["deprecate", "revoke"])
    def test_repeated_replacements_are_sent_in_order(
        self, mutation_workspace: MutationWorkspace, operation: str
    ) -> None:
        successors = [f"csp+https://github.com/alice/server#{ID}", f"csp+https://github.com/alice/browser#{ID}"]
        result, capture = invoke(
            mutation_workspace, operation, "--replaced-by", successors[0], "--replaced-by", successors[1]
        )
        assert result.exit_code == 0, result.output
        mutation = next(row for row in records(capture) if row["request"]["method"] == method(operation))
        assert mutation["request"]["params"]["replaced_by"] == successors

    @pytest.mark.parametrize("operation", ["deprecate", "revoke"])
    def test_clear_lifecycle_sends_actor_and_reason(
        self, mutation_workspace: MutationWorkspace, operation: str
    ) -> None:
        root, _ = mutation_workspace
        clear_operation = "unrevoke" if operation == "revoke" else "undeprecate"
        capture = configure(root, clear_operation)
        expected = index_digest(clear_operation)
        command = ["revisions", clear_operation] if operation == "revoke" else [clear_operation]
        uri = URI + "@" + REVISION.digest if operation == "revoke" else URI
        result = runner.invoke(
            app,
            [
                "--workspace",
                str(root),
                "--user-uri",
                "github.com/alice",
                "--output",
                "json",
                "craft",
                *command,
                uri,
                "--expected-index-digest",
                expected,
                "--reason",
                "Review complete",
            ],
        )
        assert result.exit_code == 0, result.output
        inverse = "crafts/revisions/unrevoke" if operation == "revoke" else "crafts/undeprecate"
        mutation = next(row for row in records(capture) if row["request"]["method"] == inverse)
        assert mutation["request"]["params"] == {
            "craft_uri": uri,
            "expected_index_digest": expected,
            "reason": "Review complete",
        }
        wire = mutation["response"]["result"]["craft"]
        cleared_index = wire["index"]
        if operation == "revoke":
            assert "revoked" not in cleared_index["revisions"][REVISION.digest]
        else:
            assert "deprecated" not in cleared_index
        assert wire["index_digest"] != expected
        assert json.loads(result.stdout) == {
            "index": {key: value for key, value in cleared_index.items() if key != "csp_spec"},
            "index_digest": wire["index_digest"],
        }


class TestDeletion:
    def test_deletion_requires_yes_before_contacting_a_backend(self, mutation_workspace: MutationWorkspace) -> None:
        root, _ = mutation_workspace
        args = ["--workspace", str(root), "craft", "delete", URI, "--expected-index-digest", index_digest()]
        result = runner.invoke(app, args)
        assert result.exit_code == 2
        assert "cannot be undone" in result.output
        assert not (root / "vault" / "config" / "servers.yml").exists()

    def test_deletion_returns_index_and_removes_revision_files(self, mutation_workspace: MutationWorkspace) -> None:
        result, capture = invoke(mutation_workspace, "delete")
        assert result.exit_code == 0, f"{result.output} {result.exception}"
        output = json.loads(result.stdout)
        assert output["index"]["id"] == ID
        assert set(output) == {"index"}
        assert output["index"]["deleted"]["reason"] == "Wrong store"
        last = records(capture)[-1]
        assert last["request"]["method"] == "crafts/delete"
        assert last["response"]["result"] == {"craft": {"tombstone": {**output["index"], "csp_spec": CSP_SPEC_VERSION}}}
        assert not [path for path in last["files"] if "/revisions/" in path]

    def test_deletion_discards_local_revision_copies(self, mutation_workspace: MutationWorkspace) -> None:
        root, _ = mutation_workspace
        fetched = Workspace(root=root).fetched_fs_provider()
        fetched.materialize(ID, REVISION.digest, [REVISION.files.get("CRAFT.md")])
        result, _ = invoke(mutation_workspace, "delete")
        assert result.exit_code == 0, f"{result.output} {result.exception}"
        assert fetched.read_file(ID, REVISION.digest, "CRAFT.md") is None


class TestRevisionDeletion:
    def test_revision_deletion_requires_yes_before_contacting_a_backend(
        self, mutation_workspace: MutationWorkspace
    ) -> None:
        root, _ = mutation_workspace
        pinned = URI + "@" + REVISION.digest
        args = ["--workspace", str(root), "craft", "revisions", "delete", pinned, "--expected-index-digest", "x"]
        result = runner.invoke(app, args)
        assert result.exit_code == 2
        assert "cannot be undone" in result.output
        assert not (root / "vault" / "config" / "servers.yml").exists()

    def test_revision_deletion_returns_index_and_removes_only_that_revision(
        self, mutation_workspace: MutationWorkspace
    ) -> None:
        result, capture = invoke(mutation_workspace, "delete_revision")
        assert result.exit_code == 0, f"{result.output} {result.exception}"
        output = json.loads(result.stdout)
        assert set(output) == {"index", "index_digest"}
        record = output["index"]["revisions"][REVISION.digest]
        assert record["deleted"]["reason"] == "Leaked a token"
        assert output["index"]["default_revision_digest"] != REVISION.digest
        last = records(capture)[-1]
        assert last["request"]["method"] == "crafts/revisions/delete"
        assert last["response"]["result"] == {
            "craft": {**output, "index": {**output["index"], "csp_spec": CSP_SPEC_VERSION}}
        }
        hex_digest = REVISION.digest.removeprefix("sha256:")
        assert not [path for path in last["files"] if f"/revisions/{hex_digest}/" in path]
        assert [path for path in last["files"] if "/revisions/" in path]

    def test_revision_deletion_discards_only_the_local_revision_copy(
        self, mutation_workspace: MutationWorkspace
    ) -> None:
        root, _ = mutation_workspace
        fetched = Workspace(root=root).fetched_fs_provider()
        fetched.materialize(ID, REVISION.digest, [REVISION.files.get("CRAFT.md")])
        current = revision(revised=True)
        fetched.materialize(ID, current.digest, [current.files.get("CRAFT.md")])
        result, _ = invoke(mutation_workspace, "delete_revision")
        assert result.exit_code == 0, f"{result.output} {result.exception}"
        assert fetched.read_file(ID, REVISION.digest, "CRAFT.md") is None
        assert fetched.read_file(ID, current.digest, "CRAFT.md") is not None
