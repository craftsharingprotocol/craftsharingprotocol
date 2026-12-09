# Build a Python client

The quickstart ran the backend inside your Python process and listed the store.
A real client works differently. It starts the backend as a separate process and
talks to it through standard input and output (stdio).

## Connect to a file store

In the [uv project from the quickstart](../README.md#install-the-example), create a
demo store on disk. This creates `practice/demo` and publishes `retry-helper`.
You only need to do this once.

```sh title="Terminal"
uv run python -m csp_sdk.examples.create_demo_store practice
```

Save the following as `search_store.py` in your project. It searches the store
for the text you pass on the command line. The registration pairs
a store address with the command that starts its backend. A search hit includes a
digest that identifies the revision. Add that digest to the Craft URI so your
client reads the same revision even if someone publishes an update after the search.

```python title="search_store.py"
import sys
from pathlib import Path

from csp_sdk.backend import SearchQuery, SearchRequest, StoreAddressing
from csp_sdk.client import MemoryIndexState, StdioRegistration, connect_stdio
from csp_sdk.model import CraftUri, StoreUri

if len(sys.argv) != 2:
    raise SystemExit("Usage: python search_store.py TEXT")
root = Path("practice").resolve()
store = StoreUri.from_path(root / "demo")
command = ("csp-backend-file", "serve", "--stdio", "--root", str(root))
registration = StdioRegistration(addressing=StoreAddressing(store), command=command)

with connect_stdio({"local": registration}, MemoryIndexState(), trusted_stores=(store,)) as client:
    # Ask the backend for the store's canonical address.
    if client.store_resolver is None or client.search is None:
        raise SystemExit("This backend must support store resolution and search")
    address = client.store_resolver.resolve(store).store_uri
    result = client.search.search(SearchRequest(stores=(address,), query=SearchQuery(sys.argv[1])))
    if result.errors or result.skipped:
        raise SystemExit(f"Incomplete search: {result.errors} {result.skipped}")

    if not result.hits:
        print("No matches")
    for hit in result.hits:
        craft = hit.craft
        pin = CraftUri(craft.uri.store, craft.uri.id, craft.default_revision_digest)
        revision = client.fetch(pin).for_use()
        print(f"Craft name: {revision.metadata.name}")
        print(f"Craft revision: {revision.digest}")
    print(f"Store address: {address}")
```

```sh title="Terminal"
uv run python search_store.py retry
```

The script prints the Craft's name, the revision it read and the store address:

```text
Craft name: retry-helper
Craft revision: sha256:4f1c...
Store address: csp+file:///home/you/project/practice/demo
```

Search for text that no Craft contains:

```sh title="Terminal"
uv run python search_store.py missing-example
```

The script reports that nothing matched and prints the store address:

```text
No matches
Store address: csp+file:///home/you/project/practice/demo
```

Only the store URI and registration depend on the backend. The rest works with
any backend that supports resolve, search and fetch. To run your own server with
this client, continue to [Build a Python backend](build-a-backend.md).

## Choose what to fetch

| I need | Call inside the client context | Result after `for_use()` |
| --- | --- | --- |
| The Craft's instructions | `client.fetch_content(uri)` | `CraftContent` with parsed `metadata`, Markdown `text` and a manifest listing the files. |
| Instructions and specific assets | `client.fetch_content(uri, files=("references/notes.txt",))` | The same content plus the requested, verified files at the selected revision. Use paths from the manifest. |
| A complete revision to copy or publish | `client.fetch(uri)` | A `VerifiedRevision` with every file verified against the revision digest. |

For a content fetch, the backend verifies the original manifest and document. The client checks
the returned identity, declarations and publication state. `content.materialize()` reconstructs
the control files and includes the requested asset bytes. For requested assets,
`fetch_content()` accepts a `cached_file` callback with the pinned Craft URI, file path and maximum
byte length. Return bytes for the SDK to verify or `None` to download. A result's optional `browser_url` is a link for the user to open.

## Use fetched Crafts safely

`fetch()` and `fetch_content()` return the Craft along with its publication
state. Call `for_use()` to get the content. It raises an error if the Craft or
revision was deleted or revoked, or if the client is too old to check. It does
not decide whether you should trust the content, so review the instructions
before you run them or publish them elsewhere.

A copied Craft records the store it was copied from. The client checks that
store for a deletion or revocation only if it is in `trusted_stores`.
Otherwise, `for_use()` emits a `UserWarning`, `upstream` is `"unknown"` and
`upstream_reason` explains why. Add a source store to `trusted_stores` only
after the user approves it.

## Allow file downloads

Backends can return large files as download URLs. Without a download callback,
the client asks for every file inline. To accept URLs, pass
`download=your_downloader` to `connect_stdio()`. Your callback receives a
`FileLink` and returns the bytes. It should:

- Fetch HTTPS only from origins you trust, and refuse redirects elsewhere.
- Send no RPC credentials or cookies.
- For `file:///` links, read only under trusted directories and refuse
  symlinks. Both processes must share the filesystem.

The SDK checks each file's size and hash. See the
[file retrieval contract](../../specification/spec/protocol.md#crafts-assets-fetch).

## Create or update a store

On a writable backend advertising these operations, pass the store URI, exact metadata
bytes and requested audience to `create`. It returns the store's address and metadata
digest. Pass both to `update`, so it replaces the metadata only if nobody changed it since:

```python
from csp_sdk.backend import StoreAudience

creator, updater = client.store_creator, client.store_updater
if creator is None or updater is None:
    raise RuntimeError("This backend must support store creation and update")

created = creator.create(store, metadata, StoreAudience(scope="personal"))
updater.update(created.store_uri, replacement, created.store_metadata_digest)
```

A retryable `OperationError` can mean the write already took effect. The SDK leaves retries to
the caller. Check `error.retryable` and follow the operation's
[recovery rules](../../specification/spec/protocol.md#failures-and-recovery) before resending.
