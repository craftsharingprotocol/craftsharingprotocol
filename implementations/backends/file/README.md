# CSP File Backend

The file backend serves CSP stores on local POSIX filesystems. It can run as a
JSON-RPC subprocess or inside a Python application. The package supports
Python 3.11 through 3.15.

To create your first local store, follow [Create and read your first Craft](../../../sdk/README.md#create-and-read-your-first-craft). Then [search that store over stdio](../../../sdk/docs/build-a-client.md#connect-to-a-file-store).

## Serve a directory

Suppose `/srv/crafts/team` contains a CSP store. From the repository root,
install the backend and use this command to serve the parent directory.

```sh title="Terminal"
uv sync --project implementations/backends/file --locked
uv run --project implementations/backends/file --locked csp-backend-file \
  serve --stdio --root /srv/crafts
```

Pass the serve command to a [stdio client](../../../sdk/docs/build-a-client.md)
to launch the process and exchange requests. To browse in a browser, load the
[saved file-store requests](inspector_examples.json) in
[CSP Inspector](../../../tools/inspector/README.md#inspect-a-local-file-store).
Each `--root` must exist and covers itself and its descendants. Repeat
`--root` for several directories. The backend opens stores read-only by default.

[`csp servers add file --root /srv/crafts`](../../clients/cli/docs/commands/servers.md)
saves the same registration for CLI users.

The store URI names the directory containing `.csp_store/`. Use a canonical
absolute URI in its metadata, for example `csp+file:///srv/team%20crafts` for a
path containing a space. In Python, build it with
`StoreUri.from_path(path.resolve())`. The backend accepts an empty URI host or
`localhost`. See the
[StoreUri rules](../../../specification/spec/data-model.md#store-uri) for URL syntax.

## Storage and access

The backend uses the [standard CSP file layout](../../../specification/spec/data-model.md#storage-layout).
It runs with the permissions of the OS account that launched it. Use `0700` on
`.csp_store` for owner-only access, or `0770` with a dedicated group for shared
access. Keep the store root and its parents protected from writes by untrusted
accounts. Check inherited groups and ACLs before sharing. Published files
inherit the store's group.

The backend refuses stores whose `.csp_store` mode grants access to anyone
beyond the owner and group. Operations stay within the registered directories,
and store reads reject symlinks, hard links, and special files. Resolve can
report a `personal` or `shared` audience from the visible permissions. Review
who can traverse the directory path and who belongs to the group before
publishing. Additional ACL grants can leave the audience unknown.

Use a local filesystem with advisory locks, atomic renames, and file and
directory `fsync`. Leave `.csp_store` in place and make writes through the
backend so that every writer uses the same lock. Power-loss durability depends
on the filesystem and storage device.

## Publication and lifecycle

Add `--user-uri work.example/alice` to the serve command to enable writes.
When embedding the backend, pass `user_uri="work.example/alice"` to the
factory. The backend records this identity for writes. The OS still governs
access.

[`stores/create`](../../../specification/spec/protocol.md#stores-create) takes
store metadata and a URI under a registered root. Its parent must exist.
Creation supports the `personal` audience and initializes `csp_store.json`
and a README together.

A writer can publish and update crafts, change lifecycle state, and delete a
craft or a non-default revision. Updates and lifecycle changes use the reviewed
index digest. Deletion updates the index before removing the files. Backups,
filesystem snapshots, and journals can retain earlier copies.

If a mutation returns a retryable `Unavailable`, resend the identical request.
This lets the backend acknowledge a completed change or finish an interrupted
deletion. Recover missing or damaged indices from a trusted backup. The
[recovery rules](../../../specification/spec/protocol.md#failures-and-recovery) explain
which failures can be retried.

## Search local stores

Send [`stores/search`](../../../specification/spec/protocol.md#stores-search)
with `store_uri_prefix` set to `csp+file:///srv/crafts/` to find stores below
that directory. A text query matches terms in store metadata. Resolve a
candidate to verify it and inspect its audience. Recursive discovery
examines up to 10,000 entries and 128 levels per root. Use a narrower root if
discovery reaches either limit. When searching for crafts directly through the
backend, specify store URIs if discovery finds more than 1,000 stores.

[`crafts/search`](../../../specification/spec/protocol.md#crafts-search)
searches craft metadata by default and can include verified revision content.

## Use from Python

Run the example with `uv run --project implementations/backends/file --locked python`.
Substitute your root, store path, and a published craft ID.

```python
from pathlib import Path

from csp_backend_file.factory import BackendFactory
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model import CraftUri, StoreUri

root = Path("/srv/crafts")
store = StoreUri.from_path((root / "team").resolve())
backend = BackendFactory().file(roots=(root,))
client = Client(backend, MemoryIndexState(), trusted_stores=(store,))
uri = CraftUri(store, "craft_4z3gq4mysx9j79mr9dby5grfgq")
print(client.fetch_content(uri).for_use().metadata.name)
```

To launch it as a subprocess, put `csp-backend-file` on PATH and pass
`BackendFactory.file_stdio(roots=(root,))` to the SDK's
[stdio store example](../../../sdk/docs/build-a-client.md#connect-to-a-file-store).
To inspect standalone options with a checkout, run
`uv run --project implementations/backends/file --locked csp-backend-file serve --help`.

Resolve and Fetch can provide a `file:///` browser link for the store metadata
or the selected craft's `CRAFT.md`. Asset downloads can use file URLs when the
client opts in and trusts the shared directory. The default preference is
1 MiB and can be set with `serve --file-link-min-size`. See
[SDK download guidance](../../../sdk/docs/build-a-client.md#allow-file-downloads).

## Troubleshoot

| What you see | What to check |
| --- | --- |
| `PermissionDenied` with `store_mode_too_open` | Restrict `.csp_store` to its owner and, if needed, a dedicated group. |
| The backend offers read operations only | Check the registration for a write identity and make sure the OS account can write to the store. |
| `InvalidParameter` during creation | Use `personal` scope and check for additional filesystem ACL grants. |
| `Unavailable` during recursive discovery | Try a narrower root or resolve a known store URI directly. |

See the [protocol error reference](../../../specification/spec/protocol-errors.md) and
the backend's [filesystem error mapping](src/csp_backend_file/errors.py).

## Validation

Run `make -C implementations/backends/file check` for lint, types, and isolated filesystem
and stdio tests. Use `check-full` for the supported Python matrix and package
builds.
