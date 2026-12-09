# Python SDK

## Create and read your first Craft

A Craft is a set of instructions you can publish and read.

### Install the example

Starting in an empty folder on macOS or Linux, install the SDK and file backend
from Git using uv.

```sh title="Terminal"
uv init --bare --python 3.11
repo=git+https://github.com/craftsharingprotocol/craftsharingprotocol.git
uv add "csp-sdk @ ${repo}#subdirectory=sdk" \
       "csp-backend-file @ ${repo}#subdirectory=implementations/backends/file"
```

### Run the example

```sh title="Terminal"
uv run python -m csp_sdk.examples.read_a_craft
```

The example creates a temporary local store and publishes a sample Craft to it.
Then it reads the Craft back and prints its name, its instructions, and the
address of the store it created:

```text
Craft name: retry-helper
Craft instructions: Retry once, then check the result.
Store address: csp+file:///tmp/tmpk3x9q2/demo
```

The temporary directory name changes on each run.

<details>
<summary>Run from an existing CSP checkout</summary>

If you already have the CSP checkout, run this from its root:

```sh title="Terminal"
uv run --project implementations/backends/file --locked --no-dev python -m csp_sdk.examples.read_a_craft
```

</details>

## How the example works

### 1. Creates a local store

`root` is a temporary directory. The example points a file backend at it,
connects a client, and creates a personal store. Its metadata names the store
and its curator.

```python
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
```

`file_client` starts the file backend inside your Python process and connects a client to it:

```python
backend = BackendFactory().file(roots=(root,), user_uri=user_uri)
return Client(backend, MemoryIndexState(), trusted_stores=(store,))
```

### 2. Publishes a Craft

`DOCUMENT` contains the sample Craft's Markdown. The example gives it an ID,
records who authored the revision, and publishes its files to the store.

```python
identity = new_craft_id()
revision = complete_authored_revision(
    RevisionFiles((File("CRAFT.md", DOCUMENT),)),
    identity=identity,
    by=actor,
    at=utc_timestamp(datetime.now(UTC)),
    environment={"csp.client.name": "quickstart", "csp.client.version": "0.1.0"},
)
client.publisher.publish(CraftUri(store, identity), revision.files)
```

### 3. Reads it back

The example connects a read-only client. It lists the store to find the
published URI. Then it fetches the Craft, prints its instructions,
and prints the store address.

```python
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
```

### Complete example

`read_a_craft.py` calls `create_demo_store` to create the store in a temporary
directory. Then it reads the Craft back.

[View `read_a_craft.py`](src/csp_sdk/examples/read_a_craft.py).

```python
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
```

[View `create_demo_store.py`](src/csp_sdk/examples/create_demo_store.py).

```python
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
```

## What would you like to do?

- [Build a Python client](docs/build-a-client.md) to search the sample store over stdio and read the exact revision you found.
- [Create and verify a Craft](docs/create-and-verify.md) to publish your own files and verify them against the digest returned by the store.
- [Build a Python backend](docs/build-a-backend.md) to expose your own storage and test it through RPC.

The [SDK reference](docs/reference.md) covers errors, addressing and resource limits.
For SDK development, see [contributor commands](CONTRIBUTING.md).
