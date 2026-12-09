"""GitHub publication policy, source binding, and retained revision selection."""

import hashlib
import json
from dataclasses import replace

import pytest
import yaml
from csp_sdk.backend import CraftListRequest, LifecycleChange
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import OperationError
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, RevisionFiles
from csp_sdk.model.revision import digest as revision_digest
from helpers import (
    ID,
    OTHER_ID,
    STAMP,
    STORE,
    URI,
    BackendSetup,
    ConsumerSetup,
    capability,
    revision_files,
    seed,
)


class TestPublicationAcceptance:
    """Publication preserves revision bytes, names, and history."""

    def test_reselection_preserves_revocation_and_publication(self, setup_backend: BackendSetup) -> None:
        """Reselect retained bytes without republishing or clearing revocation."""
        _, target = setup_backend
        original = revision_files()
        first = target.operations.publish(URI, original)
        pinned = CraftUri(STORE, ID, first.revision)
        revoked = target.operations.revoke(pinned, LifecycleChange("Unsafe"), first.index.digest)
        second = target.operations.update(URI, revision_files("retry-bounded", prior=original), revoked.index.digest)

        result = target.operations.update(URI, original, second.index.digest)

        assert result.index.default_revision_digest == first.revision
        assert "name" not in result.index.document()
        assert result.index.revisions[first.revision] == revoked.index.revisions[first.revision]

    def test_publication_preserves_pinned_source(self, setup_backend: BackendSetup) -> None:
        """Retain the pinned publication source from another store."""
        api, target = setup_backend
        seed(api, "alice/upstream")
        upstream = CraftUri(StoreUri("csp+https://github.com/alice/upstream"), ID)
        data = revision_files(evidence=[{"summary": "Observed", "allowed_audience": {"scope": "personal"}}])
        first = target.operations.publish(upstream, data)
        source = CraftUri(upstream.store, ID, first.revision)
        target.operations.publish(CraftUri(STORE, OTHER_ID), revision_files(identity=OTHER_ID))
        result = target.operations.publish(URI, data, source)
        assert result.revision == first.revision
        assert result.index.revisions[first.revision].source == source

    def test_unchanged_legacy_share_requires_a_canonical_manifest(self, setup_backend: BackendSetup) -> None:
        """An unchanged share rejects noncanonical documents from the source store."""
        api, target = setup_backend
        repository = "alice/upstream"
        seed(api, repository)
        upstream = CraftUri(StoreUri("csp+https://github.com/" + repository), ID)
        data = revision_files()
        first = target.operations.publish(upstream, data)
        manifest = File(CRAFT_MANIFEST_FILENAME, data.get(CRAFT_MANIFEST_FILENAME).content + b"\n")
        legacy = RevisionFiles(tuple(manifest if file.path == manifest.path else file for file in data.files))
        selected = revision_digest(manifest.content)

        files = api.files(repository)
        craft = f".csp_store/crafts/{ID}/"
        for file in legacy.files:
            files.pop(f"{craft}revisions/{first.revision[7:]}/{file.path}")
            files[f"{craft}revisions/{selected[7:]}/{file.path}"] = file.content
        index = first.index.document()
        index["default_revision_digest"] = selected
        index["revisions"][selected] = index["revisions"].pop(first.revision)
        files[f"{craft}craft_index.json"] = json.dumps(index).encode()
        api.seed(repository, files)

        source = CraftUri(upstream.store, ID, selected)
        with pytest.raises(OperationError) as error:
            target.operations.publish(URI, legacy, source)
        assert (error.value.code, error.value.reason) == ("InvalidSubmission", "invalid_data")

    def test_multiple_evidence_references_survive_publication(self, setup_backend: BackendSetup) -> None:
        """Preserve bundled file and URL references through backend storage."""
        _, target = setup_backend
        references = [
            {"type": "url", "value": "https://ci.example.com/runs/123"},
            {"type": "file", "value": "references/results.json"},
        ]
        files = revision_files(
            extra=File("references/results.json", b'{"passed":true}'),
            evidence=[
                {
                    "summary": "Observed",
                    "references": references,
                    "environment": {"csp.client.name": "Acme Workbench", "csp.client.version": "1.2.0"},
                    "allowed_audience": {"scope": "public"},
                }
            ],
        )

        result = target.operations.publish(URI, files)
        fetched = target.operations.fetch(CraftUri(STORE, ID, result.revision))

        assert fetched.files.get("CRAFT.md") == files.get("CRAFT.md")
        metadata = yaml.safe_load(split_craft_document(fetched.files.get("CRAFT.md").content)[0])
        assert metadata["evidence"][0]["references"] == references
        assert metadata["evidence"][0]["environment"]["csp.client.name"] == "Acme Workbench"


class TestPublicationRejection:
    """Rejected publications preserve the destination branch."""

    def test_unlisted_second_evidence_file_is_rejected(self, setup_backend: BackendSetup) -> None:
        """Validate every bundled reference before advancing the store."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        files = revision_files(
            extra=File("references/results.json", b'{"passed":true}'),
            evidence=[
                {
                    "summary": "Observed",
                    "references": [
                        {"type": "file", "value": "references/results.json"},
                        {"type": "file", "value": "references/missing.json"},
                    ],
                    "allowed_audience": {"scope": "public"},
                }
            ],
        )

        with pytest.raises(OperationError) as error:
            target.operations.publish(URI, files)

        assert error.value.code == "InvalidSubmission"
        assert "references" in error.value.__cause__.path
        assert api.repos["alice/store"]["head"] == before

    @pytest.mark.parametrize("value", ["file:///private/results.json", "CsP+FiLe:///private/results.json"])
    def test_local_url_in_non_session_evidence_is_rejected(self, setup_backend: BackendSetup, value: str) -> None:
        """Keep local addresses private regardless of evidence kind or URL scheme casing."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        files = revision_files(
            evidence=[
                {
                    "kind": "artifact",
                    "summary": "Observed",
                    "references": [{"type": "url", "value": value}],
                    "allowed_audience": {"scope": "public"},
                }
            ]
        )

        with pytest.raises(OperationError) as error:
            target.operations.publish(URI, files)

        assert error.value.code == "InvalidSubmission"
        assert api.repos["alice/store"]["head"] == before

    def test_negative_effort_is_rejected_before_storage(self, setup_backend: BackendSetup) -> None:
        """Reject invalid measurements without advancing the store."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        original = revision_files()
        document = original.get("CRAFT.md").content
        header, body, _ = split_craft_document(document)
        metadata = yaml.safe_load(header)
        metadata["effort"] = {"model_cost_usd": -1}
        raw = encode_craft_document(metadata, body)
        manifest = json.loads(original.get("craft_manifest.json").content)
        manifest["craft_document"].update(sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
        contents = {"CRAFT.md": raw, "craft_manifest.json": json.dumps(manifest).encode()}
        files = RevisionFiles(tuple(replace(file, content=contents[file.path]) for file in original.files))

        with pytest.raises(OperationError) as error:
            target.operations.publish(URI, files)

        assert error.value.code == "InvalidSubmission"
        assert "model_cost_usd" in str(error.value.__cause__)
        assert api.repos["alice/store"]["head"] == before

    def test_publication_uses_authenticated_identity(self, setup_backend: BackendSetup) -> None:
        """Record the GitHub actor even when the revision credits a separate author."""
        api, target = setup_backend
        api.actor = "bob"
        result = target.operations.publish(URI, revision_files())
        assert result.index.revisions[result.revision].by == "github.com/bob"

    def test_destination_must_be_unpinned(self, setup_backend: BackendSetup) -> None:
        """Reject a publication destination that selects a digest."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        destination = CraftUri(STORE, ID, "sha256:" + "a" * 64)

        with pytest.raises(OperationError) as error:
            target.operations.publish(destination, revision_files())

        assert error.value.code == "InvalidParameter"
        assert api.repos["alice/store"]["head"] == before

    def test_destination_identity_must_match_metadata(self, setup_backend: BackendSetup) -> None:
        """Reject bytes belonging to a different Craft ID."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        destination = CraftUri(STORE, OTHER_ID)

        with pytest.raises(OperationError) as error:
            target.operations.publish(destination, revision_files())

        assert error.value.code == "InvalidSubmission"
        assert error.value.__cause__.path == "CRAFT.md:id"
        assert api.repos["alice/store"]["head"] == before

    def test_local_preference_file_is_rejected(self, setup_backend: BackendSetup) -> None:
        """Keep local preference files out of published revisions."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        files = revision_files(extra=File("local/preferences.yml", b"secret: placeholder"))

        with pytest.raises(OperationError) as error:
            target.operations.publish(URI, files)

        assert error.value.code == "InvalidSubmission"
        assert error.value.reason == "local_data"
        assert not error.value.retryable
        assert error.value.__cause__.path == "local/preferences.yml"
        assert api.repos["alice/store"]["head"] == before

    def test_local_evidence_is_rejected(self, setup_backend: BackendSetup) -> None:
        """Treat evidence without publishable visibility as local data."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        files = revision_files(evidence=[{"summary": "local"}])

        with pytest.raises(OperationError) as error:
            target.operations.publish(URI, files)

        assert error.value.code == "InvalidSubmission"
        assert error.value.reason == "audience_mismatch"
        assert not error.value.retryable
        assert error.value.__cause__.path == "evidence[0].allowed_audience"
        assert api.repos["alice/store"]["head"] == before

    def test_tampered_metadata_is_rejected(self, setup_backend: BackendSetup) -> None:
        """Verify metadata against the original manifest before publication."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]
        original = revision_files()
        files = RevisionFiles(
            tuple(replace(file, content=b"changed") if file.path == "CRAFT.md" else file for file in original.files)
        )

        with pytest.raises(OperationError) as error:
            target.operations.publish(URI, files)

        assert error.value.code == "InvalidSubmission"
        assert error.value.__cause__.code == "file_mismatch"
        assert api.repos["alice/store"]["head"] == before

    def test_rename_and_rollback_use_the_selected_revision_name(self, setup_backend: BackendSetup) -> None:
        """A rename changes the revision and rollback restores that revision's name."""
        _, target = setup_backend
        original = revision_files()
        first = target.operations.publish(URI, original)
        renamed = target.operations.update(URI, revision_files("new-name", prior=original), first.index.digest)
        assert renamed.revision != first.revision
        client = Client(target, MemoryIndexState())
        assert client.fetch(URI).revision.metadata.name == "new-name"
        assert client.fetch(CraftUri(STORE, ID, first.revision)).revision.metadata.name == "retry-helper"

        rolled_back = target.operations.update(URI, original, renamed.index.digest)
        assert rolled_back.revision == first.revision
        listed = target.operations.list_crafts(CraftListRequest(STORE))
        assert [(entry.uri, entry.name) for entry in listed.crafts] == [(URI, "retry-helper")]

    def test_update_requires_published_identity(self, setup_backend: BackendSetup) -> None:
        """Reject updates to a Craft that has never been published."""
        api, target = setup_backend
        before = api.repos["alice/store"]["head"]

        with pytest.raises(OperationError) as error:
            target.operations.update(URI, revision_files(), STAMP)

        assert error.value.code == "NotFound"
        assert api.repos["alice/store"]["head"] == before

    def test_public_store_rejects_internal_evidence(self, setup_backend: BackendSetup) -> None:
        """Enforce destination visibility independently of source provenance."""
        api, target = setup_backend
        seed(api, "alice/public", public=True)
        before = api.repos["alice/public"]["head"]
        destination = CraftUri(StoreUri("csp+https://github.com/alice/public"), ID)
        files = revision_files(evidence=[{"summary": "Observed", "allowed_audience": {"scope": "organization"}}])

        with pytest.raises(OperationError) as error:
            target.operations.publish(destination, files)

        assert error.value.code == "InvalidSubmission"
        assert error.value.reason == "audience_mismatch"
        assert not error.value.retryable
        assert error.value.__cause__.path == "evidence[0].allowed_audience"
        assert api.repos["alice/public"]["head"] == before


@pytest.mark.parametrize("source_supplied", [False, True])
@pytest.mark.parametrize("change", ["replace-result", "redact-summary", "remove", "reorder", "prepend", "append"])
def test_update_selects_revision_evidence(consumer: ConsumerSetup, change: str, *, source_supplied: bool) -> None:
    """Select evidence for a new revision while retaining the original published bytes."""
    api, backend, target = consumer
    failure = {
        "summary": "Expected no duplicate charges; observed two duplicates.",
        "result": "failure",
        "at": "2026-11-17T00:00:00.000Z",
        "allowed_audience": {"scope": "public"},
    }
    note = {
        "summary": "Investigated the retry implementation.",
        "at": "2026-11-18T00:00:00.000Z",
        "allowed_audience": {"scope": "public"},
    }
    original = revision_files(evidence=[failure, note])
    source = None
    if source_supplied:
        seed(api, "alice/upstream")
        upstream = CraftUri(StoreUri("csp+https://github.com/alice/upstream"), ID)
        published = backend.operations.publish(upstream, original)
        source = CraftUri(upstream.store, ID, published.revision)
    first = capability(target, "publish").publish(URI, original)
    evidence = [dict(failure), dict(note)]
    success = {
        "summary": "Expected no duplicate charges on the next run; observed no duplicates.",
        "result": "success",
        "allowed_audience": {"scope": "public"},
    }
    if change == "replace-result":
        evidence[0] = success
    elif change == "redact-summary":
        evidence[0]["summary"] = "Expected no duplicates; observed duplicates in a sanitized test."
    elif change == "remove":
        evidence.clear()
    elif change == "reorder":
        evidence.reverse()
    elif change == "prepend":
        evidence.insert(0, success)
    else:
        evidence.append(success)
    child = revision_files(prior=original, evidence=evidence or None)

    result = capability(target, "update").update(URI, child, first.index.digest, source)

    assert result.revision != first.revision
    assert set(result.index.revisions) == {first.revision, result.revision}
    for digest, expected in ((first.revision, original), (result.revision, child)):
        fetched = backend.operations.fetch(CraftUri(STORE, ID, digest))
        assert {file.path: file for file in fetched.files.files} == {file.path: file for file in expected.files}
    selected = Client(backend, MemoryIndexState()).fetch(URI).for_use().metadata.document()
    assert selected.get("evidence") == (evidence or None)


def test_replacement_evidence_can_replace_supporting_file(consumer: ConsumerSetup) -> None:
    """Each revision binds only its own selected evidence and supporting files."""
    _, backend, target = consumer
    original = revision_files(
        extra=File("references/first-check.md", b"Observed duplicate charges."),
        evidence=[
            {
                "summary": "Expected no duplicate charges; observed two duplicates.",
                "result": "failure",
                "references": [{"type": "file", "value": "references/first-check.md"}],
                "allowed_audience": {"scope": "public"},
            }
        ],
    )
    first = capability(target, "publish").publish(URI, original)
    child = revision_files(
        prior=original,
        extra=File("references/next-check.md", b"Observed no duplicate charges."),
        evidence=[
            {
                "summary": "Expected no duplicate charges on the next run; observed no duplicates.",
                "result": "success",
                "references": [{"type": "file", "value": "references/next-check.md"}],
                "allowed_audience": {"scope": "public"},
            }
        ],
    )

    result = capability(target, "update").update(URI, child, first.index.digest)

    reader = Client(backend, MemoryIndexState())
    for digest, expected in ((first.revision, original), (result.revision, child)):
        fetched = reader.fetch(CraftUri(STORE, ID, digest)).for_use()
        assert {file.path: file for file in fetched.files.files} == {file.path: file for file in expected.files}


def test_reviewed_cross_store_projection_preserves_source_binding(consumer: ConsumerSetup) -> None:
    """A first publication can filter and redact source observations before destination approval."""
    api, backend, target = consumer
    seed(api, "alice/upstream")
    upstream = CraftUri(StoreUri("csp+https://github.com/alice/upstream"), ID)
    original = revision_files(
        evidence=[
            {
                "summary": "Expected no duplicates; observed two duplicates.",
                "result": "failure",
                "allowed_audience": {"scope": "public"},
            },
            {"summary": "Internal troubleshooting.", "allowed_audience": {"scope": "organization"}},
        ]
    )
    first = backend.operations.publish(upstream, original)
    source = CraftUri(upstream.store, ID, first.revision)
    child = revision_files(
        prior=original,
        evidence=[
            {"summary": "Sanitized failed validation.", "result": "failure", "allowed_audience": {"scope": "public"}}
        ],
    )
    result = capability(target, "publish").publish(URI, child, source)
    assert result.index.revisions[result.revision].source == source
    fetched = Client(backend, MemoryIndexState(), trusted_stores=(upstream.store,)).fetch(URI)
    assert fetched.upstream == "clear"
    assert fetched.for_use().metadata.document()["evidence"][0]["summary"] == "Sanitized failed validation."
