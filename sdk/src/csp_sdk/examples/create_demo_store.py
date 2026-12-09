"""Create a demo store in a new directory and publish one sample Craft to it."""

import argparse
from datetime import UTC, datetime
from pathlib import Path

from csp_sdk.backend import StoreAudience
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import new_craft_id
from csp_sdk.model.publication import utc_timestamp
from csp_sdk.model.revision import File, RevisionFiles, complete_authored_revision
from csp_sdk.version import CSP_SPEC_VERSION

try:
    # pyrefly: ignore [missing-import]
    from csp_backend_file.factory import BackendFactory
except ModuleNotFoundError as error:
    if error.name != "csp_backend_file":
        raise
    BackendFactory = None

# The header describes the Craft. The Markdown body holds the instructions a reader sees.
DOCUMENT = b"""---
name: retry-helper
description: Retry a transient failure.
kinds: [procedure]
applicability_contexts: [Transient failures]
---
Retry once, then check the result.
"""


def file_client(root: Path, store: StoreUri, user_uri: str | None = None) -> Client:
    """Connect a client to the file stores under root, writing as user_uri when given."""
    if BackendFactory is None:
        raise SystemExit("Install csp-backend-file in this Python environment to run this example.")
    backend = BackendFactory().file(roots=(root,), user_uri=user_uri)
    return Client(backend, MemoryIndexState(), trusted_stores=(store,))


def create_demo_store(root: Path) -> StoreUri:
    """Create the demo store under root and publish the sample Craft."""
    actor = "example.com/author"

    store = StoreUri.from_path(root / "demo")
    client = file_client(root, store, user_uri=actor)

    # Create a personal store with the same actor as its curator and its writer.
    metadata = {
        "csp_spec": CSP_SPEC_VERSION,
        "uri": str(store),
        "name": "demo",
        "description": "Quickstart store",
        "guidelines": "Use for local examples.",
        "tags": [],
        "curator": {"uri": actor},
    }
    if client.store_creator is None or client.publisher is None:
        raise RuntimeError("The demo requires a writable file backend")
    client.store_creator.create(store, dump(metadata), StoreAudience(scope="personal"))

    # Give the Craft its own ID and record who authored its first revision.
    identity = new_craft_id()
    revision = complete_authored_revision(
        RevisionFiles((File("CRAFT.md", DOCUMENT),)),
        identity=identity,
        by=actor,
        at=utc_timestamp(datetime.now(UTC)),
        environment={"csp.client.name": "quickstart", "csp.client.version": "0.1.0"},
    )
    client.publisher.publish(CraftUri(store, identity), revision.files)
    return store


def main() -> None:
    """Create the demo store in a new directory and print its URI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new directory to hold the demo store")
    directory = parser.parse_args().directory
    try:
        directory.mkdir()
    except FileExistsError:
        parser.error(f"{directory} already exists. Choose a new directory.")
    print(f"Store address: {create_demo_store(directory.resolve())}")  # noqa: T201


if __name__ == "__main__":
    main()
