"""Public exception hierarchy and structured diagnostic fields."""

import pickle

import pytest

from csp_sdk.errors import ErrorDetails, NotFoundError, OperationError, Resource
from csp_sdk.model.errors import CspError, IntegrityError, InvalidDataError, PublicationPolicyError


class TestErrorContract:
    """Exception categories, diagnostic fields, and serialization compatibility."""

    @pytest.mark.parametrize(
        ("category", "code"),
        [
            pytest.param(InvalidDataError, "invalid_document", id="invalid-data"),
            pytest.param(IntegrityError, "missing_file", id="integrity"),
            pytest.param(PublicationPolicyError, "local_data", id="publication-policy"),
        ],
    )
    def test_error_categories_expose_structured_fields(self, category: type[CspError], code: str) -> None:
        """Provide a common base with machine-readable fields and a located display message."""
        error = category("references/example", "Rejected content", code=code)

        assert isinstance(error, CspError)
        assert error.path == "references/example"
        assert error.code == code
        assert error.detail == "Rejected content"
        assert str(error) == "references/example: Rejected content"

    def test_invalid_data_is_not_a_value_error(self) -> None:
        """Keep the two-argument constructor and default code, outside generic ValueError handlers."""
        error = InvalidDataError("CRAFT.md", "Invalid metadata")

        assert not isinstance(error, ValueError)
        assert error.code == "invalid_data"

    @pytest.mark.parametrize(
        "category",
        [
            pytest.param(IntegrityError, id="integrity"),
            pytest.param(PublicationPolicyError, id="publication-policy"),
        ],
    )
    def test_integrity_and_policy_errors_are_separate_from_invalid_data(self, category: type[CspError]) -> None:
        """Keep integrity and publication failures outside invalid-data catch handlers."""
        error = category("references/example", "Rejected content", code="example")

        assert not isinstance(error, InvalidDataError)
        assert not isinstance(error, ValueError)

    @pytest.mark.parametrize(
        ("category", "code"),
        [
            pytest.param(CspError, "example", id="base"),
            pytest.param(InvalidDataError, "invalid_document", id="invalid-data"),
            pytest.param(IntegrityError, "missing_file", id="integrity"),
            pytest.param(PublicationPolicyError, "local_data", id="publication-policy"),
        ],
    )
    def test_pickle_roundtrip_preserves_error_contract(self, category: type[CspError], code: str) -> None:
        """Preserve the exception category, structured fields, display text, and notes."""
        original = category("references/example", "Rejected content", code=code)
        original.add_note("Verification context")

        restored = pickle.loads(pickle.dumps(original))  # noqa: S301

        assert type(restored) is category
        assert restored.path == original.path
        assert restored.detail == original.detail
        assert restored.code == original.code
        assert str(restored) == str(original)
        assert restored.args == original.args
        assert restored.__notes__ == original.__notes__


class TestOperationErrors:
    """Operation failures are a hierarchy of their own, separate from model failures."""

    def test_operation_error_roundtrip(self) -> None:
        """Code and diagnostic state survive serialization without changing the display message."""
        original = NotFoundError("Requested Craft is missing")
        original.add_note("Local context")
        restored = pickle.loads(pickle.dumps(original))  # noqa: S301
        assert not isinstance(restored, CspError)
        assert isinstance(restored, NotFoundError)
        assert restored.code == "NotFound"
        assert restored.message == str(restored) == "Requested Craft is missing"
        assert restored.__notes__ == original.__notes__

    def test_unknown_operation_code_is_rejected(self) -> None:
        """Misspellings fail at their source instead of silently becoming internal RPC errors."""
        with pytest.raises(ValueError, match="not-found"):
            OperationError.from_code("not-found", "Requested Craft is missing")

    def test_remote_error_roundtrip_preserves_extensions(self) -> None:
        """New peer vocabularies survive decoding and exception serialization."""
        details = ErrorDetails(
            reason="future_reason", resource=Resource(kind="future_resource"), diagnostic_id="a" * 32
        )
        original = OperationError.from_code("NotFound", "Missing", details=details)
        original.rpc_code = 1001
        restored = pickle.loads(pickle.dumps(original))  # noqa: S301
        assert restored.code == original.code
        assert restored.rpc_code == original.rpc_code
        assert restored.public_data() == original.public_data() == details.model_dump(by_alias=True, exclude_none=True)

    def test_remote_unavailable_error_stays_retryable_with_peer_details(self) -> None:
        """The operation code alone establishes that a mutation may have been applied."""
        details = ErrorDetails.decode({"reason": "future_reason", "outcome": "not_applied"})
        error = OperationError.from_code("Unavailable", "Unconfirmed", details=details)
        assert error.retryable
        assert error.reason == "future_reason"
        assert error.public_data() == {"reason": "future_reason"}
