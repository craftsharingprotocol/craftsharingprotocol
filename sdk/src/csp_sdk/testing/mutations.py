"""Destructive contract checks for caller-provided disposable stores."""

import hashlib
import json
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from functools import partial
from typing import cast

from csp_sdk.backend import (
    Backend,
    DeleteResult,
    DeletionChange,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    RevisionDeleteResult,
)
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftIndex, CraftUri, RevisionFiles, RevisionPublication, parse_index
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, encode_craft_document, split_craft_document
from csp_sdk.model.documents import canonical_json
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import UserUri, craft_identity
from csp_sdk.model.publication import first_publication_holds, prepare_revision
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, Manifest, build_revision, parse_manifest
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.errors import INVALID_PARAMS
from csp_sdk.rpc.wire import ERROR_NAMES, encode_publication
from csp_sdk.testing.checks import check_retrieval
from csp_sdk.testing.reads import check_error, require


def _retained(retrieval: Backend, uri: CraftUri, index: CraftIndex) -> dict[str, RevisionFiles]:
    return {
        digest: check_retrieval(retrieval, CraftUri(uri.store, uri.id, digest)).files
        for digest, record in index.revisions.items()
        if record.deleted is None
    }


def _unchanged_files(retrieval: Backend, uri: CraftUri, retained: dict[str, RevisionFiles]) -> None:
    for digest, files in retained.items():
        actual = check_retrieval(retrieval, CraftUri(uri.store, uri.id, digest)).files
        require(
            {item.path: item for item in actual.files} == {item.path: item for item in files.files},
            "mutation changed retained revision bytes or executable state",
        )


def _accepted(retrieval: Backend, uri: CraftUri, before: CraftIndex, result: MutationResult) -> CraftIndex:
    identity = retrieval.addressing.store_identity
    require(
        craft_identity(result.uri, identity) == craft_identity(uri, identity),
        "mutation acknowledgement has another identity",
    )
    index = parse_index(result.index.raw, uri.store, uri.id, store_identity=identity)
    require(index.updated_at > before.updated_at, "mutation did not advance the index precondition")
    require(
        result.revision == (uri.digest or index.default_revision_digest),
        "acknowledgement digest differs from selection",
    )
    fetched_uri = uri
    if uri.digest is None and index.revisions[index.default_revision_digest].revoked is not None:
        fetched_uri = CraftUri(uri.store, uri.id, index.default_revision_digest)
    require(
        retrieval.operations.fetch(fetched_uri).index.document() == index.document(),
        "acknowledgement differs from committed index",
    )
    return index


def check_update(
    updater: Backend,
    retrieval: Backend,
    uri: CraftUri,
    files: RevisionFiles,
    by: str,
) -> MutationResult:
    """Replace an existing Craft and preserve history.

    An identical retry with the stale digest succeeds with the committed index. A stale change is rejected.
    """
    if updater.operations.update is None:
        raise ValueError("check_update requires update")
    updater.addressing.validate_store(uri.store)
    require(uri.digest is None, "update fixture must be unpinned")
    before = retrieval.operations.fetch(uri).index
    retained = _retained(retrieval, uri, before)
    revision = prepare_revision(files, uri.id)
    require(
        revision.digest not in before.revisions,
        "supply a new revision with valid provenance extending the default revision",
    )
    result = updater.operations.update(uri, files, before.digest)
    index = _accepted(retrieval, uri, before, result)
    require(
        index.default_revision_digest == revision.digest,
        "update selected another revision",
    )
    require(set(index.revisions) == {*before.revisions, revision.digest}, "update changed retained revision membership")
    publication = index.revisions[revision.digest]
    require(
        publication == RevisionPublication(publication.published_at, UserUri(by), None, None),
        "update publication actor, source or revocation differs from the submitted publication",
    )
    require(
        all(index.revisions[key] == value for key, value in before.revisions.items()),
        "update rewrote publication history",
    )
    require(index.deprecated == before.deprecated, "update changed Craft deprecation")
    fetched = check_retrieval(retrieval, uri)
    require(fetched.digest == revision.digest, "default revision retrieval differs from submitted revision")
    _unchanged_files(retrieval, uri, {**retained, revision.digest: files})
    retried = updater.operations.update(uri, files, before.digest)
    require(
        retried.revision == revision.digest and retried.index.document() == index.document(),
        "an identical retried update did not return the committed index",
    )
    check_error(
        lambda: updater.operations.update(uri, retained[before.default_revision_digest], before.digest),
        "PreconditionFailed",
    )
    require(
        retrieval.operations.fetch(uri).index.document() == index.document(), "rejected update changed committed index"
    )
    _unchanged_files(retrieval, uri, {**retained, revision.digest: files})
    return result


def _check_lifecycle(
    change: Callable[[LifecycleChange | LifecycleClear, str], MutationResult],
    retrieval: Backend,
    uri: CraftUri,
    state: LifecycleChange,
) -> None:
    before = retrieval.operations.fetch(uri).index
    clear = LifecycleClear("Review complete")
    retained = _retained(retrieval, uri, before)
    existing = before.revisions[uri.digest].revoked if uri.digest is not None else before.deprecated
    require(existing is None, "lifecycle fixture must start without the addressed lifecycle state")
    result = change(state, before.digest)
    index = _accepted(retrieval, uri, before, result)
    expected = before.document()
    expected["updated_at"] = index.updated_at
    event = index.revisions[uri.digest].revoked if uri.digest is not None else index.deprecated
    if event is None:
        raise AssertionError("backend omitted the lifecycle event")
    existing_actor = event.by
    target = expected["revisions"][uri.digest] if uri.digest is not None else expected
    target["revoked" if uri.digest is not None else "deprecated"] = {
        "at": index.updated_at,
        "by": existing_actor,
        **state.document(),
    }
    require(index.document() == expected, "lifecycle operation changed unrelated index fields")
    unpinned = CraftUri(uri.store, uri.id)
    rejected_default = uri.digest == index.default_revision_digest
    if rejected_default:
        refusal = check_error(lambda: retrieval.operations.fetch(unpinned), "Revoked", resource_kind="revision")
        require(
            refusal.details.default_revision_digest == index.default_revision_digest,
            "Revoked did not name the default revision",
        )
    _unchanged_files(retrieval, uri, retained)
    retried = change(state, before.digest)
    require(retried.index.document() == index.document(), "an identical retried lifecycle change changed the index")
    check_error(lambda: change(clear, before.digest), "PreconditionFailed")
    require(
        retrieval.operations.fetch(uri).index.document() == index.document(),
        "rejected lifecycle operation changed committed index",
    )
    _unchanged_files(retrieval, uri, retained)
    cleared = _accepted(retrieval, uri, index, change(clear, index.digest))
    restored = before.document()
    restored["updated_at"] = cleared.updated_at
    require(cleared.document() == restored, "clearing lifecycle state changed unrelated index fields")
    if rejected_default:
        require(
            retrieval.operations.fetch(unpinned).index.document() == cleared.document(),
            "clearing the default did not restore fetch",
        )
    _unchanged_files(retrieval, uri, retained)


def check_deprecate(
    deprecator: Backend,
    retrieval: Backend,
    uri: CraftUri,
    state: LifecycleChange,
) -> None:
    """Set, reject a stale clear, and clear deprecation on an initially active test Craft."""
    change_operation = deprecator.operations.deprecate
    if change_operation is None:
        raise ValueError("check_deprecate requires deprecate")
    deprecator.addressing.validate_store(uri.store)
    require(uri.digest is None, "deprecation fixture must be unpinned")

    _check_lifecycle(partial(change_operation, uri), retrieval, uri, state)


def check_revoke(
    revoker: Backend,
    retrieval: Backend,
    uri: CraftUri,
    state: LifecycleChange,
) -> None:
    """Set, reject a stale clear, and clear revocation on an initially unrevoked test revision."""
    change_operation = revoker.operations.revoke
    if change_operation is None:
        raise ValueError("check_revoke requires revoke")
    revoker.addressing.validate_store(uri.store)
    require(uri.digest is not None, "revocation fixture must be pinned")

    _check_lifecycle(partial(change_operation, uri), retrieval, uri, state)


def check_delete(  # noqa: PLR0913
    deleter: Backend,
    retrieval: Backend,
    uri: CraftUri,
    files: RevisionFiles,
    deletion: DeletionChange,
    *,
    actor: str | None = None,
) -> DeleteResult:
    """Delete a disposable published Craft, then require Deleted from every operation that resolves its ID.

    `files` must be the Craft's current revision, used to check that its ID cannot be published again.
    """
    operation = deleter.operations.delete
    if operation is None:
        raise ValueError("check_delete requires delete")
    deleter.addressing.validate_store(uri.store)
    require(uri.digest is None, "deletion fixture must be unpinned")
    before = retrieval.operations.fetch(uri).index
    retained = _retained(retrieval, uri, before)
    check_error(lambda: operation(uri, deletion, "sha256:" + "0" * 64), "PreconditionFailed")
    check_error(
        lambda: operation(CraftUri(uri.store, uri.id, before.default_revision_digest), deletion, before.digest),
        "InvalidParameter",
    )
    require(
        retrieval.operations.fetch(uri).index.document() == before.document(), "rejected deletion changed the index"
    )
    _unchanged_files(retrieval, uri, retained)
    result = operation(uri, deletion, before.digest)
    identity = retrieval.addressing.store_identity
    tombstone = result.index
    require(craft_identity(result.uri, identity) == craft_identity(uri, identity), "deletion has another identity")
    require(tombstone.id == uri.id, "tombstone has another identity")
    require(tombstone.updated_at > before.updated_at, "deletion did not advance the index precondition")
    require(tombstone.deleted.at == tombstone.updated_at, "deletion time differs from updated_at")
    require(
        tombstone.deleted.reason == deletion.reason and (actor is None or tombstone.deleted.by == actor),
        "tombstone differs from the requested deletion",
    )
    operations = retrieval.operations
    calls: list[Callable[[], object]] = [partial(operations.fetch, uri)]
    calls += [partial(operations.fetch, CraftUri(uri.store, uri.id, digest)) for digest in before.revisions]
    if operations.fetch_file is not None:
        fetch_file = operations.fetch_file
        calls += [partial(fetch_file, CraftUri(uri.store, uri.id, digest), "CRAFT.md") for digest in before.revisions]
    writes = deleter.operations
    retried = operation(uri, deletion, "sha256:" + "0" * 64)
    require(
        retried.index.raw == tombstone.raw,
        "a retried deletion did not return the committed tombstone",
    )
    if writes.publish is not None:
        calls.append(partial(writes.publish, uri, files))
    if writes.update is not None:
        calls.append(partial(writes.update, uri, files, before.digest))
    state = LifecycleChange("Rejected")
    if writes.deprecate is not None:
        calls.append(partial(writes.deprecate, uri, state, before.digest))
    if writes.revoke is not None:
        calls.append(
            partial(writes.revoke, CraftUri(uri.store, uri.id, before.default_revision_digest), state, before.digest)
        )
    for call in calls:
        check_error(call, "Deleted", resource_kind="craft")
    return result


def check_delete_revision(  # noqa: PLR0913
    deleter: Backend,
    retrieval: Backend,
    uri: CraftUri,
    files: RevisionFiles,
    deletion: DeletionChange,
    *,
    actor: str | None = None,
) -> RevisionDeleteResult:
    """Delete a disposable non-default revision, then require Deleted from every operation that selects it.

    `uri` pins a published revision other than the default, and `files` are that revision's exact files.
    """
    operation = deleter.operations.delete_revision
    if operation is None:
        raise ValueError("check_delete_revision requires delete_revision")
    deleter.addressing.validate_store(uri.store)
    if uri.digest is None:
        raise ValueError("revision deletion fixture must be pinned")
    unpinned = CraftUri(uri.store, uri.id)
    before = retrieval.operations.fetch(unpinned).index
    require(uri.digest != before.default_revision_digest, "revision deletion fixture must not be the default revision")
    retained = _retained(retrieval, uri, before)
    default = CraftUri(uri.store, uri.id, before.default_revision_digest)
    check_error(lambda: operation(uri, deletion, "sha256:" + "0" * 64), "PreconditionFailed")
    check_error(lambda: operation(default, deletion, before.digest), "InvalidParameter")
    check_error(lambda: operation(unpinned, deletion, before.digest), "InvalidParameter")
    require(
        retrieval.operations.fetch(unpinned).index.document() == before.document(),
        "rejected revision deletion changed the index",
    )
    _unchanged_files(retrieval, uri, retained)
    result = operation(uri, deletion, before.digest)
    identity = retrieval.addressing.store_identity
    index = result.index
    require(craft_identity(result.uri, identity) == craft_identity(uri, identity), "deletion has another identity")
    require(index.updated_at > before.updated_at, "deletion did not advance the index precondition")
    record = index.revisions.get(uri.digest)
    if record is None or record.deleted is None:
        raise InvalidDataError("backend contract", "index does not record the deletion")
    require(record.deleted.at == index.updated_at, "deletion time differs from updated_at")
    require(
        record.deleted.reason == deletion.reason and (actor is None or record.deleted.by == actor),
        "deletion differs from the request",
    )
    require(record.revoked is None, "a deleted revision kept its revocation")
    require(
        index.default_revision_digest == before.default_revision_digest,
        "revision deletion changed the default revision",
    )
    remaining = {digest: files for digest, files in retained.items() if digest != uri.digest}
    _unchanged_files(retrieval, uri, remaining)
    current = retrieval.operations.fetch(unpinned).index
    require(current.document() == index.document(), "fetch does not return the committed deletion")
    operations = retrieval.operations
    calls: list[Callable[[], object]] = [partial(operations.fetch, uri)]
    if operations.fetch_file is not None:
        calls.append(partial(operations.fetch_file, uri, "CRAFT.md"))
    writes = deleter.operations
    retried = operation(uri, deletion, before.digest)
    require(
        retried.index.document() == index.document(),
        "a retried revision deletion did not return the current index",
    )
    if writes.update is not None:
        calls.append(partial(writes.update, unpinned, files, current.digest))
    if writes.revoke is not None:
        calls.append(partial(writes.revoke, uri, LifecycleChange("Rejected"), current.digest))
    for call in calls:
        check_error(call, "Deleted", resource_kind="revision")
    require(
        retrieval.operations.fetch(unpinned).index.document() == index.document(),
        "a rejected operation on the deleted revision changed the index",
    )
    return result


def check_mutation_rejections(  # noqa: PLR0913
    writer: Backend,
    retrieval: Backend,
    uri: CraftUri,
    files: RevisionFiles,
    by: str,
    *,
    absent: tuple[CraftUri, RevisionFiles],
) -> None:
    """Reject invalid mutations before any change, for each mutation the backend supports.

    `uri` must be a published, unpinned Craft whose current default revision is `files`. `absent` is a valid
    unpublished Craft in the same store. Resending a publication whose result already holds succeeds unchanged.
    """
    operations = writer.operations
    require(uri.digest is None, "rejection fixture must be unpinned")
    require(
        absent[0].store == uri.store and absent[0].id != uri.id and absent[0].digest is None, "invalid absent fixture"
    )
    before = retrieval.operations.fetch(uri).index
    retained = _retained(retrieval, uri, before)
    stale = "sha256:" + "0" * 64
    require(stale != before.digest, "fixture index digest must differ from the all-zero digest")
    pinned = CraftUri(uri.store, uri.id, before.default_revision_digest)
    unlisted = CraftUri(uri.store, uri.id, stale)
    state = LifecycleChange("Rejected")
    revision = prepare_revision(files, uri.id)
    require(revision.digest == before.default_revision_digest, "rejection fixture files must be the default revision")
    cases: list[tuple[Callable[[], object], str, str | None]] = []
    settled: list[Callable[[], MutationResult]] = []
    if operations.publish is not None:
        publish = operations.publish
        if first_publication_holds(before, revision, by):
            settled.append(partial(publish, uri, files))
        else:
            cases.append((partial(publish, uri, files), "AlreadyExists", None))
        cases.append((partial(publish, pinned, files), "InvalidParameter", None))
    if operations.update is not None:
        update = operations.update
        settled.append(partial(update, uri, files, stale))
        cases += [
            (partial(update, pinned, files, before.digest), "InvalidParameter", None),
            (partial(update, absent[0], absent[1], before.digest), "NotFound", "craft"),
        ]
    if operations.deprecate is not None:
        deprecate = operations.deprecate
        cases += [
            (partial(deprecate, uri, state, stale), "PreconditionFailed", None),
            (partial(deprecate, absent[0], state, before.digest), "NotFound", "craft"),
            (partial(deprecate, pinned, state, before.digest), "InvalidParameter", None),
        ]
    if operations.revoke is not None:
        revoke = operations.revoke
        cases += [
            (partial(revoke, pinned, state, stale), "PreconditionFailed", None),
            (partial(revoke, CraftUri(uri.store, absent[0].id, stale), state, before.digest), "NotFound", "craft"),
            (partial(revoke, uri, state, before.digest), "InvalidParameter", None),
            (partial(revoke, unlisted, state, before.digest), "NotFound", "revision"),
        ]
    if operations.delete is not None:
        delete = operations.delete
        deletion = DeletionChange("Rejected")
        cases += [
            (partial(delete, uri, deletion, stale), "PreconditionFailed", None),
            (partial(delete, absent[0], deletion, before.digest), "NotFound", "craft"),
            (partial(delete, pinned, deletion, before.digest), "InvalidParameter", None),
        ]
    if operations.delete_revision is not None:
        delete_revision = operations.delete_revision
        deletion = DeletionChange("Rejected")
        cases += [
            (partial(delete_revision, pinned, deletion, stale), "PreconditionFailed", None),
            (
                partial(delete_revision, CraftUri(uri.store, absent[0].id, stale), deletion, before.digest),
                "NotFound",
                "craft",
            ),
            (partial(delete_revision, uri, deletion, before.digest), "InvalidParameter", None),
            (partial(delete_revision, unlisted, deletion, before.digest), "NotFound", "revision"),
            (partial(delete_revision, pinned, deletion, before.digest), "InvalidParameter", None),
        ]
    require(bool(cases), "check_mutation_rejections requires at least one mutation")
    for call, code, resource_kind in cases:
        check_error(call, code, resource_kind=resource_kind)
    for retry in settled:
        require(retry().index.document() == before.document(), "a request whose result held changed the index")
    require(
        retrieval.operations.fetch(uri).index.document() == before.document(),
        "rejected mutation changed committed index",
    )
    _unchanged_files(retrieval, uri, retained)


def _noncanonical_manifest(files: RevisionFiles) -> RevisionFiles:
    return RevisionFiles(
        tuple(
            File(file.path, file.content + b"\n") if file.path == CRAFT_MANIFEST_FILENAME else file
            for file in files.files
        )
    )


def _schema_invalid_document(files: RevisionFiles, manifest: Manifest, document: File) -> RevisionFiles:
    """Replace CRAFT.md and rehash the manifest without the metadata validation build_revision applies."""
    record = manifest.files[document.path]
    records = {
        **manifest.files,
        document.path: replace(record, sha256=hashlib.sha256(document.content).hexdigest(), size=len(document.content)),
    }
    original = json.loads(files.get(CRAFT_MANIFEST_FILENAME).content)
    raw = canonical_json({**Manifest("", records).document(), "csp_spec": original["csp_spec"]})
    return RevisionFiles(
        tuple(
            File(CRAFT_MANIFEST_FILENAME, raw)
            if file.path == CRAFT_MANIFEST_FILENAME
            else document
            if file.path == document.path
            else file
            for file in files.files
        )
    )


def _invalid_publication_cases(files: RevisionFiles, uri: CraftUri) -> tuple[tuple[RevisionFiles, str], ...]:
    revision = prepare_revision(files, uri.id)
    manifest = parse_manifest(files.get(CRAFT_MANIFEST_FILENAME).content, revision.digest)
    authored = tuple(file for file in files.files if file.path != CRAFT_MANIFEST_FILENAME)
    metadata = revision.metadata.document()
    _, body, _ = split_craft_document(files.get(CRAFT_DOCUMENT_FILENAME).content)
    media_types = {name: entry.media_type for name, entry in manifest.files.items()}
    document = files.get(CRAFT_DOCUMENT_FILENAME)
    noncanonical_document = File(document.path, document.content.replace(b"---\n", b"---\r\n", 1))
    preference_path = "local/preferences.yml"
    # InvalidSubmission names no field, so isolate the cause instead: rebuilt with the valid name,
    # the bundle must equal the valid input, leaving the name as the only invalid_data cause.
    # A bundle that does not rebuild is the caller's input at fault, not the backend under test.
    if _schema_invalid_document(files, manifest, File(document.path, encode_craft_document(metadata, body))) != files:
        msg = "check_publication_profile requires a bundle with canonical CRAFT.md and manifest bytes"
        raise ValueError(msg)
    cases = [
        (
            build_revision(
                RevisionFiles(
                    tuple(noncanonical_document if file.path == document.path else file for file in authored)
                ),
                media_types=media_types,
            ).files,
            "invalid_data",
        ),
        (
            build_revision(
                RevisionFiles((*authored, File(preference_path, b"region: local\n"))),
                media_types={**media_types, preference_path: "application/yaml"},
            ).files,
            "local_data",
        ),
        (
            _schema_invalid_document(
                files,
                manifest,
                File(CRAFT_DOCUMENT_FILENAME, encode_craft_document({**metadata, "name": "Retry Helper"}, body)),
            ),
            "invalid_data",
        ),
    ]
    fields = (
        ({"effort": {"sources": [{"reference": "claude-code://session/example"}]}}, "local_data"),
        ({"evidence": [{"summary": "Local evidence"}]}, "audience_mismatch"),
        ({"extensions": {"example.com/local": {"value": "draft"}}}, "audience_mismatch"),
    )
    for change, reason in fields:
        entry = File(CRAFT_DOCUMENT_FILENAME, encode_craft_document({**metadata, **change}, body))
        bundle = RevisionFiles(tuple(entry if file.path == entry.path else file for file in authored))
        cases.append((build_revision(bundle, media_types=media_types).files, reason))
    return tuple(cases)


def check_publication_profile(
    backend: Backend, uri: CraftUri, original: RevisionFiles, replacement: RevisionFiles
) -> MutationResult:
    """Check publication profile rejection before and after a valid first publication."""
    publish, update = backend.operations.publish, backend.operations.update
    if publish is None or update is None:
        raise ValueError("check_publication_profile requires publish and update")
    # Built first, so an input bundle that cannot be checked fails before the backend is called.
    original_cases = _invalid_publication_cases(original, uri)
    replacement_cases = _invalid_publication_cases(replacement, uri)
    dispatcher = Dispatcher(backend, strict=True)

    def check_rejection(
        files: RevisionFiles, reason: str, *, expected: str | None = None, include_manifest: bool = False
    ) -> None:
        params = {"craft_uri": str(uri), **encode_publication(files)}
        if include_manifest:
            revision = cast("dict", params["revision"])
            revision["assets"] = {CRAFT_MANIFEST_FILENAME: {"text": "{}"}}
        if expected is None:
            operation, method = partial(publish, uri, files), "crafts/publish"
        else:
            operation, method = partial(update, uri, files, expected), "crafts/update"
            params["expected_index_digest"] = expected
        error = check_error(operation, "InvalidSubmission")
        require(error.reason == reason and not error.retryable, f"{method}: unexpected direct rejection")
        try:
            dispatcher.call(method, params)
        except RpcError as error:
            rejected = (
                error.code == INVALID_PARAMS if include_manifest else ERROR_NAMES.get(error.code) == "InvalidSubmission"
            )
            require(
                rejected
                and isinstance(error.data, dict)
                and error.data.get("reason") == ("invalid_file_paths" if include_manifest else reason),
                f"{method}: RPC did not preserve the published profile rejection",
            )
        else:
            raise InvalidDataError("backend contract", f"{method}: invalid publication succeeded over RPC")

    check_rejection(_noncanonical_manifest(original), "invalid_data", include_manifest=True)
    for bundle, reason in original_cases:
        check_rejection(bundle, reason)
        check_error(partial(backend.operations.fetch, uri), "NotFound", resource_kind="craft")
    first = publish(uri, original)
    check_rejection(
        _noncanonical_manifest(replacement), "invalid_data", expected=first.index.digest, include_manifest=True
    )
    for bundle, reason in replacement_cases:
        check_rejection(bundle, reason, expected=first.index.digest)
        require(backend.operations.fetch(uri).index.raw == first.index.raw, "rejected update changed the index")
    _unchanged_files(backend, uri, {first.revision: original})
    return first


def check_publication_validation(
    backend: Backend,
    uri: CraftUri,
    valid_update: RevisionFiles,
    invalid_history: RevisionFiles,
    *,
    corrupt: Callable[[str], AbstractContextManager[None]],
) -> None:
    """Check direct/RPC error parity using reversible corruption of a disposable published Craft.

    The hook temporarily corrupts store_metadata, index, or revision and restores it on exit.
    Supply a valid update and a structurally valid revision with unrelated provenance.
    """
    update = backend.operations.update
    if update is None:
        raise ValueError("check_publication_validation requires update")
    before = backend.operations.fetch(uri).index
    retained = _retained(backend, uri, before)
    dispatcher = Dispatcher(backend, strict=True)
    cases = [
        ("history", invalid_history, "InvalidSubmission"),
        ("store_metadata", valid_update, "InvalidStoredData"),
        ("index", valid_update, "InvalidStoredData"),
        ("revision", valid_update, "InvalidStoredData"),
    ]
    for failure, files, expected in cases:
        with nullcontext() if failure == "history" else corrupt(failure):
            try:
                update(uri, files, before.digest)
            except OperationError as error:
                require(error.code == expected, f"{failure}: expected {expected}, received {error.code}")
                require(not error.retryable, f"{failure}: rejection before mutation is retryable")
            else:
                raise InvalidDataError("backend contract", f"{failure}: invalid publication succeeded")
            try:
                dispatcher.call(
                    "crafts/update",
                    {
                        "craft_uri": str(uri),
                        **encode_publication(files),
                        "expected_index_digest": before.digest,
                    },
                )
            except RpcError as error:
                require(ERROR_NAMES.get(error.code) == expected, f"{failure}: RPC did not preserve {expected}")
                require(
                    "outcome" not in (error.data if isinstance(error.data, dict) else {}),
                    f"{failure}: RPC rejection carries an outcome",
                )
            else:
                raise InvalidDataError("backend contract", f"{failure}: invalid RPC publication succeeded")
        require(
            backend.operations.fetch(uri).index.document() == before.document(), "rejected update changed the index"
        )
        _unchanged_files(backend, uri, retained)
