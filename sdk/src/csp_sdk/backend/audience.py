"""Validation of portable store audience observations."""

from pydantic import ValidationError

from csp_sdk.model.audience import Audience as StoreAudience
from csp_sdk.model.errors import InvalidDataError


def validate_audience(value: object) -> StoreAudience:
    """Validate a backend's audience scope."""
    try:
        return StoreAudience.model_validate(value)
    except ValidationError as exc:
        raise InvalidDataError("store_audience", "invalid store audience") from exc
