"""Publish one Craft in a temporary file store, then list and read it."""

from pathlib import Path
from tempfile import TemporaryDirectory

from csp_sdk.examples.create_demo_store import create_demo_store, file_client
from csp_sdk.model import StoreUri


def read_crafts(root: Path, store: StoreUri) -> None:
    """List the store and print each Craft's name and instructions."""
    client = file_client(root, store)
    if client.lister is None:
        raise RuntimeError("The demo requires a file backend with Craft listing")

    # Discover the published URI from the store, just as a reader would.
    for entry in client.lister.iterate(store):
        # Check the known lifecycle state before using the fetched instructions.
        craft = client.fetch_content(entry.uri).for_use()
        print(f"Craft name: {craft.metadata.name}")  # noqa: T201
        print(f"Craft instructions: {craft.text.strip()}")  # noqa: T201
    print(f"Store address: {store}")  # noqa: T201


def main() -> None:
    """Create the demo store in a temporary directory and read it back."""
    with TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        read_crafts(root, create_demo_store(root))


if __name__ == "__main__":
    main()
