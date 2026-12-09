"""Strict parsing of untrusted JSON and YAML document bytes."""

import json
from typing import Any, Never

import pytest
from hypothesis import given
from hypothesis import strategies as st

from csp_sdk.model import documents
from csp_sdk.model.documents import canonical_json, dump, load
from csp_sdk.model.errors import InvalidDataError

json_text = st.text(st.characters(exclude_categories=("Cs",)), max_size=20)
json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False, allow_infinity=False) | json_text,
    lambda children: st.lists(children, max_size=5) | st.dictionaries(json_text, children, max_size=5),
    max_leaves=20,
)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), 2**53, -(2**53)])
def test_canonical_json_rejects_unsupported_numbers(value: float) -> None:
    """Reject nonfinite floats and integers outside the serializer's safe integer domain."""
    with pytest.raises(InvalidDataError) as error:
        canonical_json({"value": value})
    assert error.value.__cause__ is not None


class TestDocumentAcceptance:
    """Documents that preserve their values through serialization."""

    @pytest.mark.property
    @given(document=st.dictionaries(json_text, json_values, max_size=5))
    def test_json_roundtrip_preserves_nested_values(self, document: dict[str, Any]) -> None:
        """Preserve generated nested JSON values across SDK and standard-library encoders."""
        raw = dump(document)

        assert json.loads(raw) == document
        assert load(raw, "document.json") == document
        assert load(json.dumps(document, ensure_ascii=False).encode(), "document.json") == document


class TestDocumentRejection:
    """Malformed documents and propagation of unexpected parser failures."""

    @pytest.mark.parametrize(
        ("raw", "yaml_document"),
        [
            pytest.param(b'{"a":1,"a":2}', False, id="duplicate-json-key"),
            pytest.param(b'{"a":NaN}', False, id="nonfinite-json-number"),
            pytest.param(b"\xef\xbb\xbf{}", False, id="byte-order-mark"),
            pytest.param(b"a: 1\na: 2", True, id="duplicate-yaml-key"),
            pytest.param(b"a: &x [1]\nb: *x", True, id="yaml-alias"),
            pytest.param(b"a: !!python/object:x {}", True, id="yaml-object-construction"),
        ],
    )
    def test_strict_documents(self, raw: bytes, *, yaml_document: bool) -> None:
        """Reject duplicate keys, nonfinite values, BOMs, aliases, and object construction."""
        with pytest.raises(InvalidDataError):
            load(raw, "test", yaml_document=yaml_document)

    @pytest.mark.parametrize("yaml_document", [False, True])
    def test_nonobject_documents_keep_public_error_type(self, *, yaml_document: bool) -> None:
        """Translate non-object document roots into path-specific SDK validation errors."""
        with pytest.raises(InvalidDataError, match="expected an object") as error:
            load(b"[]", "test", yaml_document=yaml_document)
        assert error.value.path == "test"
        assert isinstance(error.value.__cause__, TypeError)

    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param(b"field: !!map [a, b]", id="mapping-tag-on-sequence"),
            pytest.param(b"field: !!set [a, b]", id="set-tag-on-sequence"),
            pytest.param(b"field: !!map scalar", id="mapping-tag-on-scalar"),
        ],
    )
    def test_yaml_mapping_tags_require_mapping_nodes(self, raw: bytes) -> None:
        """Reject malformed mapping constructors through the public document error contract."""
        with pytest.raises(InvalidDataError) as error:
            load(raw, "CRAFT.md", yaml_document=True)
        assert error.value.path == "CRAFT.md"
        assert error.value.code == "invalid_document"
        assert error.value.__cause__ is not None

    def test_parser_does_not_rewrap_existing_sdk_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Propagate an existing SDK exception with its code and cause intact."""
        original = InvalidDataError("nested.field", "invalid value", code="invalid_document")

        def fail(*_args: object, **_kwargs: object) -> Never:
            raise original

        monkeypatch.setattr(documents.json, "loads", fail)
        with pytest.raises(InvalidDataError) as caught:
            load(b"{}", "document.json")
        assert caught.value.path == "nested.field"
        assert caught.value.code == "invalid_document"
        assert caught.value.detail == "invalid value"
        assert caught.value.__cause__ is None

    @pytest.mark.parametrize(
        "error_type",
        [pytest.param(TypeError, id="type-error"), pytest.param(AttributeError, id="attribute-error")],
    )
    def test_parser_does_not_disguise_programming_errors(
        self, monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
    ) -> None:
        """Let unexpected parser failures reach the caller unchanged."""
        original = error_type("parser bug")

        def fail(*_args: object, **_kwargs: object) -> Never:
            raise original

        monkeypatch.setattr(documents.json, "loads", fail)
        with pytest.raises(error_type) as caught:
            load(b"{}", "document.json")
        assert type(caught.value) is error_type
        assert str(caught.value) == "parser bug"
