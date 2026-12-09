"""Generated local identities."""

import secrets


def new_local_user_id() -> str:
    """Return a new generated local identity."""
    return f"local/{secrets.token_hex(6)}"
