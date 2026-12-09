# Build a Python backend

In [Build a Python client](build-a-client.md), `search_store.py` started the
shipped file backend, `csp-backend-file`. This tutorial replaces it with a
backend you write. A backend answers CSP requests by reading and writing your
storage. You start with a read-only server that reuses the file backend's
storage code. Then you check it and replace that code with your own.

## Write a read-only server

Work in the project folder from the [client tutorial](build-a-client.md). It already has the
`practice/demo` store and `search_store.py`.

Save the following as `file_backend.py`. It serves the stores inside the
directory you pass on the command line.

```python title="file_backend.py"
import sys
from pathlib import Path

from csp_backend_file.filesystem import FileStores
from csp_backend_file.reading import FileResolution, FileRetrieval
from csp_backend_file.search import FileSearch
from csp_backend_file.store_search import FileStoreSearch
from csp_sdk.backend import BackendOperations, StaticBackend
from csp_sdk.server import serve_stdio
from csp_sdk.toolbox.cache import ProjectionCache

def make_backend(root: Path) -> StaticBackend:
    stores = FileStores((root,))
    retrieval = FileRetrieval(stores)
    store_search = FileStoreSearch(stores)
    search = FileSearch(stores, store_search.store_uris, ProjectionCache(), ProjectionCache())
    # Register the storage functions that this server supports.
    operations = BackendOperations(
        resolve=FileResolution(stores).resolve,
        list_crafts=search.list_crafts,
        search=search.search,
        fetch=retrieval.fetch,
        fetch_file=retrieval.fetch_file,
        fetch_scope=retrieval.fetch_scope,
    )
    return StaticBackend(operations, stores.addressing)

if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    print(f"Serving stores under {root}", file=sys.stderr)
    serve_stdio(make_backend(root))
```

Each entry in `BackendOperations` connects a protocol method to the function in
your backend that answers it:

| Entry | Method | Returns |
| --- | --- | --- |
| `resolve` | `stores/resolve` | The store's canonical address, metadata and who can read it. |
| `list_crafts` | `crafts/list` | One page of the store's Crafts in name order. |
| `search` | `crafts/search` | The Crafts that match the search text. |
| `fetch` | `crafts/fetch` | A revision's manifest and instructions, with the store's index for the Craft. |
| `fetch_file` | `crafts/assets/fetch` | One other file from a revision. |
| `fetch_scope` | None | A context that lets the file backend read one consistent snapshot of a store while it serves a request. |

The SDK answers `rpc.discover` itself and advertises only the methods you
supply. It exchanges protocol messages on stdin and stdout, so the server
prints its startup line to stderr. `FileStores` limits the server to the
directory you pass. The [file backend factory](../../implementations/backends/file/src/csp_backend_file/factory.py)
registers the same functions in the shipped backend.

## Point the client at your server

`search_store.py` starts its backend with the `command` line. To point it at
your new backend, replace that line with the following and keep the rest of the
script:

```python title="search_store.py"
command = (sys.executable, "file_backend.py", str(root))
```

`sys.executable` is the Python running `search_store.py`, so your server can
import the SDK and the file backend from the same project. You don't start the
server yourself. `connect_stdio()` runs `command` as a child process and stops
it when the `with` block ends.

```sh title="Terminal"
uv run python search_store.py retry
```

The first line comes from your server. The rest matches the client tutorial,
because your server reads the same store:

```text
Serving stores under /home/you/project/practice
Craft name: retry-helper
Craft revision: sha256:4f1c...
Store address: csp+file:///home/you/project/practice/demo
```

## Check your server's reads

Save the following as `check_backend.py`. It finds the Craft you name and
checks your server's reads for it.

```python title="check_backend.py"
import sys
from pathlib import Path

from csp_sdk.backend import CraftListRequest
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.model.identity import new_craft_id
from csp_sdk.testing import check_rpc_reads

from file_backend import make_backend

if len(sys.argv) != 2:
    raise SystemExit("Usage: python check_backend.py NAME")
root = Path("practice").resolve()
store = StoreUri.from_path(root / "demo")
backend = make_backend(root)
crafts = backend.operations.list_crafts(CraftListRequest(store)).crafts
entry = next((craft for craft in crafts if craft.name == sys.argv[1]), None)
if entry is None:
    raise SystemExit(f"No Craft named {sys.argv[1]}")
check_rpc_reads(backend, entry.uri, CraftUri(store, new_craft_id()))
print(f"Checked reads for: {entry.name}")
```

`check_rpc_reads` sends protocol messages to your backend in the same process.
It checks that each read returns what your functions return when called
directly, and that the missing Craft returns a not-found error. It also checks
that `rpc.discover` lists exactly the methods you supplied, that listing returns
each Craft once in name order, and that search finds the Craft.

```sh title="Terminal"
uv run python check_backend.py retry-helper
```

The script prints the name of the Craft it checked:

```text
Checked reads for: retry-helper
```

If a check fails, the script stops with an `InvalidDataError` that names the
difference. For example, without the `search` entry it reports:

```text
csp_sdk.model.errors.InvalidDataError: backend contract: discovery differs from supplied operations; crafts/list and crafts/search are required
```

## Replace the storage

Start with `resolve`. It accepts a store URI and returns the store's metadata
and who can read it. [The file implementation](../../implementations/backends/file/src/csp_backend_file/reading.py)
shows where it opens the store and checks access. Then replace the other file
backend functions one at a time. Each function's type in
[`operations.py`](../src/csp_sdk/backend/operations.py) gives its arguments,
its result and the protocol section it implements. Run `check_backend.py`
after each change.

## Add writes

When you add writes, run the [backend conformance guide](../../tools/conformance/README.md#test-your-own-backend)
against a disposable store. It tests publication, updates and retries.
