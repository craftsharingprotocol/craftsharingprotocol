"""Store index validation and catalog authorship projection."""

import json
from typing import Any

import pytest
from helpers import ID, OTHER_ID, STAMP, build_revision

from csp_sdk.model import Deprecation, RevisionPublication, Revocation, encode_index, parse_index
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.index import parse_stored_index
from csp_sdk.model.revision import (
    RevisionFiles,
    catalog_entry,
    catalog_index_fields,
    inspect_manifest,
    verify_metadata,
    verify_revision,
)

REPLACEMENT = CraftUri(StoreUri("csp+https://github.com/alice/store"), OTHER_ID, "sha256:" + "a" * 64)
ALTERNATIVE = CraftUri(StoreUri("csp+https://github.com/bob/store"), OTHER_ID)


def index_document(expected: str) -> dict[str, Any]:
    """Build an index whose publisher differs from the craft author."""
    return {
        "csp_spec": "0.19.0",
        "id": ID,
        "default_revision_digest": expected,
        "updated_at": STAMP,
        "revisions": {expected: {"published_at": STAMP, "by": "github.com/bob"}},
    }


def store_identity(store: StoreUri) -> StoreUri:
    """Model an adapter policy for GitHub locations while preserving unknown schemes."""
    return StoreUri(str(store).lower()) if store.scheme == "csp+https" else store


class TestStoreIdentityPolicy:
    """Backend identity rules apply to source validation without rewriting addresses."""

    @pytest.mark.parametrize(
        ("destination", "source"),
        [
            pytest.param(
                "csp+https://github.com/alice/store", "csp+https://github.com/Bob/Store", id="different-owner"
            ),
            pytest.param(
                "csp+https://github.com/alice/store", "csp+https://github.com/alice/other", id="different-repository"
            ),
            pytest.param(
                "csp+https://one.example/alice/store", "csp+https://two.example/alice/store", id="different-host"
            ),
            pytest.param("csp+custom://alice/store", "csp+custom://Alice/Store", id="unknown-scheme"),
            pytest.param("csp+file://workspace/Store", "csp+file://workspace/store", id="case-sensitive-path"),
        ],
    )
    def test_distinct_sources_preserve_spelling(
        self, revision: tuple[RevisionFiles, str], destination: str, source: str
    ) -> None:
        """Retain distinct source addresses and their original document bytes."""
        data = index_document(revision[1])
        address = f"{source}#{ID}@{revision[1]}"
        data["revisions"][revision[1]]["source"] = address
        raw = json.dumps(data).encode()

        index = parse_index(raw, StoreUri(destination), ID, store_identity=store_identity)

        assert str(index.revisions[revision[1]].source) == address
        assert index.raw == raw
        assert index.document() == data

    def test_default_comparison_preserves_opaque_locations(self, revision: tuple[RevisionFiles, str]) -> None:
        """Use exact location comparison when no backend policy is supplied."""
        data = index_document(revision[1])
        address = f"csp+custom://Alice/Store#{ID}@{revision[1]}"
        data["revisions"][revision[1]]["source"] = address

        index = parse_index(json.dumps(data).encode(), StoreUri("csp+custom://alice/store"), ID)

        assert str(index.revisions[revision[1]].source) == address

    @pytest.mark.parametrize(
        ("destination", "source"),
        [
            pytest.param("csp+https://github.com/alice/store", "csp+https://github.com/Alice/store", id="owner-case"),
            pytest.param(
                "csp+https://github.com/alice/store", "csp+https://github.com/alice/Store", id="repository-case"
            ),
            pytest.param(
                "csp+https://github.com/Alice/Store", "csp+https://github.com/alice/store", id="destination-case"
            ),
            pytest.param(
                "csp+https://host.example/alice/store", "csp+https://HOST.example/alice/store", id="host-case"
            ),
        ],
    )
    def test_same_store_source_rejected(
        self, revision: tuple[RevisionFiles, str], destination: str, source: str
    ) -> None:
        """Reject a source whose backend identity matches the destination."""
        data = index_document(revision[1])
        data["revisions"][revision[1]]["source"] = f"{source}#{ID}@{revision[1]}"

        with pytest.raises(InvalidDataError) as error:
            parse_index(json.dumps(data).encode(), StoreUri(destination), ID, store_identity=store_identity)

        assert error.value.path == "craft_index.json:source"
        assert "source must have the same ID in another store" in str(error.value)

    def test_encoding_applies_store_policy(self, revision: tuple[RevisionFiles, str]) -> None:
        """Apply the same source identity guard to index writes."""
        data = index_document(revision[1])
        data["revisions"][revision[1]]["source"] = f"csp+https://github.com/Alice/Store#{ID}@{revision[1]}"

        with pytest.raises(InvalidDataError) as error:
            encode_index(data, StoreUri("csp+https://github.com/alice/store"), store_identity=store_identity)

        assert error.value.path == "craft_index.json:source"
        assert "source must have the same ID in another store" in str(error.value)


STORE = "csp+https://github.com/alice/store"
OTHER_DIGEST = "sha256:" + "a" * 64


def _lifecycle(data: dict[str, Any], digest: str, field: str, replaced_by: list[str]) -> None:
    state = {"at": STAMP, "by": "github.com/alice", "reason": "Superseded", "replaced_by": replaced_by}
    if field == "deprecated":
        data["deprecated"] = state
    else:
        data["revisions"][digest]["revoked"] = state


class TestSelfReplacement:
    """A lifecycle event cannot name the Craft or revision it retires."""

    @pytest.mark.parametrize(
        ("field", "successor"),
        [
            pytest.param("deprecated", f"{STORE}#{ID}", id="deprecated-unpinned"),
            pytest.param("deprecated", f"{STORE}#{ID}@{OTHER_DIGEST}", id="deprecated-pinned"),
            pytest.param("deprecated", f"csp+https://github.com/Alice/Store#{ID}", id="deprecated-store-identity"),
            pytest.param("revoked", f"{STORE}#{ID}@{{digest}}", id="revoked-same-revision"),
        ],
    )
    def test_self_replacement_rejected(self, revision: tuple[RevisionFiles, str], field: str, successor: str) -> None:
        """Reject a successor that resolves to the retired Craft or revision, at any list position."""
        data = index_document(revision[1])
        _lifecycle(data, revision[1], field, [str(REPLACEMENT), successor.format(digest=revision[1])])

        with pytest.raises(InvalidDataError) as error:
            parse_index(json.dumps(data).encode(), StoreUri(STORE), ID, store_identity=store_identity)

        assert error.value.path == "craft_index.json:replaced_by"
        assert "replacement must not name itself" in str(error.value)

    @pytest.mark.parametrize(
        ("field", "successor"),
        [
            pytest.param("revoked", f"{STORE}#{ID}@{OTHER_DIGEST}", id="revoked-other-revision"),
            pytest.param("revoked", f"{STORE}#{ID}", id="revoked-unpinned-craft"),
            pytest.param("deprecated", f"csp+https://github.com/bob/store#{ID}", id="deprecated-other-store"),
        ],
    )
    def test_other_successor_accepted(self, revision: tuple[RevisionFiles, str], field: str, successor: str) -> None:
        """Accept another revision of the same Craft, or the same ID in another store."""
        data = index_document(revision[1])
        _lifecycle(data, revision[1], field, [successor])

        index = parse_index(json.dumps(data).encode(), StoreUri(STORE), ID, store_identity=store_identity)

        assert index.document() == data

    def test_encoding_rejects_self_replacement(self, revision: tuple[RevisionFiles, str]) -> None:
        """Apply the same guard to index writes."""
        data = index_document(revision[1])
        _lifecycle(data, revision[1], "deprecated", [f"{STORE}#{ID}"])

        with pytest.raises(InvalidDataError) as error:
            encode_index(data, StoreUri(STORE))

        assert error.value.path == "craft_index.json:replaced_by"


class TestIndexAcceptance:
    """Publication and lifecycle projection without changing authorship."""

    def test_catalog_accepts_verified_metadata_without_payload(self, revision: tuple[RevisionFiles, str]) -> None:
        """Project discovery entries without fetching payload files."""
        bundle, expected = revision
        manifest = inspect_manifest(bundle.get("craft_manifest.json"), expected)
        verified = verify_metadata(bundle.get("CRAFT.md"), manifest)
        index = parse_index(
            json.dumps(index_document(expected)).encode(), StoreUri("csp+https://github.com/alice/store"), ID
        )

        entry = catalog_entry("csp+https://github.com/alice/store", index, verified)

        assert entry["default_revision_digest"] == expected
        assert entry["description"] == verified.metadata.description

    def test_index_digest_ignores_json_formatting(self, revision: tuple[RevisionFiles, str]) -> None:
        """Equivalent index documents have the same conditional-write token."""
        data = index_document(revision[1])
        store = StoreUri("csp+https://github.com/alice/store")
        compact = parse_index(json.dumps(data, separators=(",", ":")).encode(), store, ID)
        pretty = parse_index(json.dumps(data, indent=2, sort_keys=True).encode(), store, ID)
        assert compact.raw != pretty.raw
        assert compact.digest == pretty.digest

    def test_stored_index_preserves_the_document_and_digest(self, revision: tuple[RevisionFiles, str]) -> None:
        """Stored and wire parsers agree on the index and its conditional-write token."""
        data = index_document(revision[1])
        store = StoreUri("csp+https://github.com/alice/store")
        raw = json.dumps(data, indent=2).encode()
        stored = parse_stored_index(raw, store, ID)
        assert stored.raw == raw
        assert stored.document() == data
        assert stored.digest == encode_index(data, store).digest

    @pytest.mark.parametrize("field", ["deprecated", "revoked", "updated_at"])
    def test_index_digest_covers_mutable_state(self, revision: tuple[RevisionFiles, str], field: str) -> None:
        """Content identity alone cannot detect lifecycle or index-only changes."""
        data = index_document(revision[1])
        store = StoreUri("csp+https://github.com/alice/store")
        before = parse_index(json.dumps(data).encode(), store, ID)
        event = {"at": STAMP, "by": "github.com/bob", "reason": "Retired"}
        if field == "revoked":
            data["revisions"][revision[1]]["revoked"] = event
        elif field == "deprecated":
            data[field] = event
        else:
            data[field] = "2026-10-21T00:00:00.000Z"
        after = parse_index(json.dumps(data).encode(), store, ID)
        assert after.default_revision_digest == before.default_revision_digest
        assert after.digest != before.digest

    def test_index_and_catalog_preserve_authorship(self, revision: tuple[RevisionFiles, str]) -> None:
        """Keep publication ownership separate from authorship when projecting catalog entries."""
        verified = verify_revision(*revision)
        index = parse_index(
            json.dumps(index_document(verified.digest)).encode(), StoreUri("csp+https://github.com/alice/store"), ID
        )
        assert isinstance(index.revisions[verified.digest], RevisionPublication)
        assert index.revisions[verified.digest].by == "github.com/bob"
        assert index.revisions[verified.digest].revoked is None
        assert index.deprecated is None
        entry = catalog_entry("csp+https://github.com/alice/store", index, verified)
        assert entry["authors"] == ["github.com/alice"]
        assert entry["default_revision_name"] == verified.metadata.name
        assert entry["uri"] == f"csp+https://github.com/alice/store#{ID}"

    def test_index_preserves_source_from_another_store(self, revision: tuple[RevisionFiles, str]) -> None:
        """Retain a source address for the same craft in another store."""
        data = index_document(revision[1])
        source = f"csp+https://github.com/upstream/store#{ID}@{revision[1]}"
        data["revisions"][revision[1]]["source"] = source
        index = parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)
        assert str(index.revisions[revision[1]].source) == source

    @pytest.mark.parametrize(
        ("replacement_fields", "expected_replacement"),
        [
            pytest.param({}, (), id="without-replacement"),
            pytest.param({"replaced_by": [str(REPLACEMENT)]}, (REPLACEMENT,), id="with-replacement"),
            pytest.param(
                {"replaced_by": [str(ALTERNATIVE), str(REPLACEMENT)]},
                (ALTERNATIVE, REPLACEMENT),
                id="with-ordered-replacements",
            ),
        ],
    )
    def test_catalog_projects_revoked_default_and_preserves_deprecation(
        self,
        revision: tuple[RevisionFiles, str],
        replacement_fields: dict[str, list[str]],
        expected_replacement: tuple[CraftUri, ...],
    ) -> None:
        """Report the default status in the catalog and preserve lifecycle records in the index."""
        verified = verify_revision(*revision)
        data = index_document(verified.digest)
        older = "sha256:" + "a" * 64
        data["revisions"][older] = {"published_at": STAMP, "by": "github.com/bob"}
        revoked = {"at": STAMP, "by": "github.com/moderator", "reason": "Unsafe advice", **replacement_fields}
        data["revisions"][older]["revoked"] = revoked
        data["revisions"][verified.digest]["revoked"] = {**revoked, "reason": "Incomplete correction"}
        data["deprecated"] = {
            "at": STAMP,
            "by": "github.com/maintainer",
            "reason": "Superseded",
            **replacement_fields,
        }
        index = parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)
        publication = index.revisions[verified.digest]
        assert isinstance(publication, RevisionPublication)
        assert isinstance(index.deprecated, Deprecation)
        assert isinstance(publication.revoked, Revocation)
        assert not isinstance(index.deprecated, Revocation)
        assert not isinstance(publication.revoked, Deprecation)
        assert index.deprecated.document() == data["deprecated"]
        assert publication.revoked.document() == data["revisions"][verified.digest]["revoked"]
        assert index.deprecated.replaced_by == expected_replacement
        assert publication.revoked.replaced_by == expected_replacement
        assert index.document() == data
        entry = catalog_entry("csp+https://github.com/alice/store", index, verified)
        assert entry["deprecated"] == data["deprecated"]
        assert entry["default_revision_revoked"] is True
        assert entry["authors"] == ["github.com/alice"]

        del data["revisions"][verified.digest]["revoked"]
        index = parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)
        entry = catalog_entry("csp+https://github.com/alice/store", index, verified)
        assert entry["default_revision_revoked"] is False
        assert index.revisions[older].revoked is not None

    def test_default_revocation_follows_the_selected_default(self, revision: tuple[RevisionFiles, str]) -> None:
        """Revoking another revision leaves the default flag alone, and a new default recomputes it."""
        verified = verify_revision(*revision)
        older = "sha256:" + "a" * 64
        data = index_document(verified.digest)
        data["revisions"][older] = {
            "published_at": STAMP,
            "by": "github.com/bob",
            "revoked": {"at": STAMP, "by": "github.com/moderator", "reason": "Unsafe advice"},
        }

        def flag(default: str) -> object:
            data["default_revision_digest"] = default
            index = parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)
            return catalog_index_fields(index)["default_revision_revoked"]

        assert flag(verified.digest) is False
        assert flag(older) is True


class TestIndexRejection:
    """Invalid index fields and source identities."""

    @pytest.mark.parametrize("field", ["current", "default-revision", "default_revision"])
    @pytest.mark.parametrize("retain_default", [False, True])
    def test_revision_selection_requires_the_wire_field(
        self, revision: tuple[RevisionFiles, str], field: str, *, retain_default: bool
    ) -> None:
        """Reject legacy revision selectors at both index entry points."""
        data = index_document(revision[1])
        data[field] = data["default_revision_digest"] if retain_default else data.pop("default_revision_digest")
        raw = json.dumps(data).encode()
        store = StoreUri("csp+https://github.com/alice/store")
        for parse in (parse_index, parse_stored_index):
            with pytest.raises(InvalidDataError, match=field):
                parse(raw, store, ID)

    @pytest.mark.parametrize(("field", "value"), [("name", "store-label"), ("aliases", ["older-label"])])
    def test_stored_index_rejects_legacy_labels(
        self, revision: tuple[RevisionFiles, str], field: str, value: str | list[str]
    ) -> None:
        """Reject publication labels in an otherwise current stored index."""
        data = {**index_document(revision[1]), field: value}
        with pytest.raises(InvalidDataError, match=field):
            parse_stored_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)

    def test_catalog_rejects_nondefault_revision(self, revision: tuple[RevisionFiles, str]) -> None:
        """Reject older metadata even when its revision remains published."""
        older = verify_revision(*revision)
        metadata = older.metadata.document()
        metadata["description"] = "Retry transient failures with backoff"
        metadata["provenance"].append(
            {
                "action": "revised",
                "at": STAMP,
                "by": "github.com/alice",
                "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
                "parent": older.digest,
            }
        )
        current = verify_revision(*build_revision(metadata))
        data = index_document(current.digest)
        data["revisions"][older.digest] = {"published_at": STAMP, "by": "github.com/bob"}
        index = parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)
        manifest = inspect_manifest(older.files.get("craft_manifest.json"), older.digest)

        for stale in (older, verify_metadata(older.files.get("CRAFT.md"), manifest)):
            with pytest.raises(InvalidDataError, match="revision and index do not agree") as error:
                catalog_entry("csp+https://github.com/alice/store", index, stale)
            assert error.value.path == "catalog"

    def test_catalog_rejects_different_craft(self, revision: tuple[RevisionFiles, str]) -> None:
        """Reject another Craft even when the selected digest matches."""
        verified = verify_revision(*revision)
        data = index_document(verified.digest)
        data["id"] = OTHER_ID
        index = parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), OTHER_ID)
        manifest = inspect_manifest(verified.files.get("craft_manifest.json"), verified.digest)

        for mismatched in (verified, verify_metadata(verified.files.get("CRAFT.md"), manifest)):
            with pytest.raises(InvalidDataError, match="revision and index do not agree") as error:
                catalog_entry("csp+https://github.com/alice/store", index, mismatched)
            assert error.value.path == "catalog"

    @pytest.mark.parametrize(
        ("changes", "path"),
        [
            pytest.param({"id": OTHER_ID}, "craft_index.json:id", id="different-craft"),
            pytest.param(
                {"default_revision_digest": "sha256:" + "0" * 64}, "craft_index.json", id="unpublished-current"
            ),
            pytest.param({"aliases": ["renamed"]}, "craft_index.json", id="unknown-index-field"),
            pytest.param({"csp_spec": "0.2.0"}, "craft_index.json", id="unsupported-specification"),
        ],
    )
    def test_index_constraints(
        self, revision: tuple[RevisionFiles, str], changes: dict[str, object], path: str
    ) -> None:
        """Reject inconsistent identities, default revisions, fields, and versions."""
        data = index_document(revision[1])
        data.update(changes)
        with pytest.raises(InvalidDataError) as error:
            parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)
        assert error.value.path == path

    @pytest.mark.parametrize(
        ("store", "craft_id"),
        [
            pytest.param("csp+https://github.com/alice/store", ID, id="same-store"),
            pytest.param("csp+https://github.com/upstream/store", OTHER_ID, id="different-craft"),
        ],
    )
    def test_index_rejects_invalid_source_identity(
        self, revision: tuple[RevisionFiles, str], store: str, craft_id: str
    ) -> None:
        """Require sources to identify the same craft in a different store."""
        data = index_document(revision[1])
        data["revisions"][revision[1]]["source"] = f"{store}#{craft_id}@{revision[1]}"
        with pytest.raises(InvalidDataError) as error:
            parse_index(json.dumps(data).encode(), StoreUri("csp+https://github.com/alice/store"), ID)
        assert error.value.path == "craft_index.json:source"

    def test_malformed_json_preserves_parser_diagnostics(self, revision: tuple[RevisionFiles, str]) -> None:
        """Keep index parse failures located and chained to the JSON parser."""
        raw = json.dumps(index_document(revision[1])).encode()[:-1]

        with pytest.raises(InvalidDataError) as error:
            parse_index(raw, StoreUri("csp+https://github.com/alice/store"), ID)
        assert error.value.path == "craft_index.json"
        assert error.value.code == "invalid_document"
        assert isinstance(error.value.__cause__, json.JSONDecodeError)
        assert error.value.detail == str(error.value.__cause__)
