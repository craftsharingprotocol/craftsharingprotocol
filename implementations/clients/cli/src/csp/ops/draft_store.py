"""Attaching the local draft store to the file backend that serves it."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from csp_sdk.backend import StoreAudience

from csp.formats.servers import ServerDef, StdioServerDef

if TYPE_CHECKING:
    from csp_sdk.client import Client
    from csp_sdk.model.identity import StoreUri

DRAFT_SCHEME = "csp+file"
FILE_SERVER = "file"


def with_draft(
    configured: Mapping[str, ServerDef], root: Path, creator: str | None
) -> tuple[str, dict[str, ServerDef]]:
    """Return the name of the server that serves the draft store, and the list that includes it.

    A configured entry serving the draft store's scheme is extended with *root* and keeps its name
    and position. Without one, the file backend is added last under the scheme's name, ``file``,
    rooted at *root*, which is the store's parent. Either way it writes as *creator*, or has no writer when
    *creator* is ``None``.

    Raises ``ValueError`` when more than one entry serves the scheme, the entry cannot be extended,
    or an entry named ``file`` serves another scheme.
    """
    files = {name: entry for name, entry in configured.items() if DRAFT_SCHEME in entry.schemes}
    if len(files) > 1:
        raise ValueError(f"servers.yml entries {sorted(files)} all serve the {DRAFT_SCHEME!r} scheme; keep one")
    if files:
        name, entry = next(iter(files.items()))
        return name, {**configured, name: _extend(name, entry, root, creator)}
    if FILE_SERVER in configured:
        raise ValueError(
            f"servers.yml entry {FILE_SERVER!r} serves {list(configured[FILE_SERVER].schemes)}; "
            f"the name is needed for the {DRAFT_SCHEME!r} backend that serves the draft store"
        )
    from csp_sdk.model.identity import StoreUri

    builtin = StdioServerDef(
        uri_prefixes=[str(StoreUri.from_path(root)).removesuffix("/") + "/"],
        command=[sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(root)]
        + (["--user-uri", creator] if creator else []),
    )
    return FILE_SERVER, {**configured, FILE_SERVER: builtin}


def _extend(name: str, entry: ServerDef, root: Path, creator: str | None) -> StdioServerDef:
    """Use the draft actor for the launch that serves the drafts location."""
    where = f"servers.yml entry {name!r}"
    if entry.schemes != (DRAFT_SCHEME,):
        raise ValueError(
            f"{where} serves {list(entry.schemes)}; the draft server needs an entry serving only 'csp+file'"
        )
    if not entry.is_file:
        raise ValueError(f"{where} must run 'csp-backend-file serve --stdio' to also serve the draft store")
    command = [*entry.file_command(None), "--root", str(root), *(["--user-uri", creator] if creator else [])]
    from csp_sdk.model.identity import StoreUri

    prefix = str(StoreUri.from_path(root)).removesuffix("/") + "/"
    return entry.model_copy(update={"command": command, "uri_prefixes": [*entry.uri_prefixes, prefix]})


def draft_metadata(store: StoreUri, creator: str) -> bytes:
    """Describe the draft store, curated by the draft identity."""
    from csp_sdk.version import CSP_SPEC_VERSION

    return json.dumps(
        {
            "csp_spec": CSP_SPEC_VERSION,
            "uri": str(store),
            "name": "draft",
            "description": "Crafts created on this machine, before they are published to another store.",
            "guidelines": "Drafts stay on this machine until they are published elsewhere.",
            "tags": [],
            "curator": {"uri": creator},
        },
        indent=2,
    ).encode()


def create_draft_store(client: Client, store: StoreUri, metadata: bytes) -> None:
    """Create the draft store through *client*, then require it to resolve as a valid private store.

    An existing store is accepted only if it resolves, because the backend reports ``AlreadyExists``
    for any entry at the store's location. Damaged contents are left untouched.

    """
    from csp_sdk.errors import AlreadyExistsError, MissingRequiredMethodError

    if client.store_creator is None:
        raise MissingRequiredMethodError(f"server does not advertise stores/create for draft store {store}")
    if client.store_resolver is None:
        raise MissingRequiredMethodError(f"server does not advertise stores/resolve for draft store {store}")
    with suppress(AlreadyExistsError):
        client.store_creator.create(store, metadata, StoreAudience(scope="personal"))
    resolved = client.store_resolver.resolve(store)
    scope = resolved.store_audience.scope if resolved.store_audience is not None else "unavailable"
    if scope != "personal":
        raise RuntimeError(f"draft store {store}: the store audience is {scope}, not personal")
