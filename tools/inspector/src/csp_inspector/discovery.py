"""Read backend discovery through the shared SDK decoder."""

from typing import cast

from csp_sdk.client.transport import StdioSession
from csp_sdk.rpc.discovery import Discovery, decode_discovery
from csp_sdk.rpc.methods import Method


def discover(session: StdioSession) -> tuple[Discovery, dict]:
    """Retain the capability document for inspection alongside its decoded fields."""
    document = session.request(Method.DISCOVER, {})
    return decode_discovery(document), cast(dict, document)
