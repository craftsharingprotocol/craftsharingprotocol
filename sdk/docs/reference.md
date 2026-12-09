# SDK reference

- [SDK error codes](errors.md) lists Python exceptions and the action associated with each error.
- [Known limitations](LIMITATIONS.md) describes runtime-dependent Unicode matching and path validation.
- The [data model](../../specification/spec/data-model.md), [protocol](../../specification/spec/protocol.md) and [OpenRPC contract](../../specification/spec/openrpc.json) define the portable formats and operations.

## Store identity and routing

A `StdioRegistration` pairs a trusted local command with its addressing policy.
Use `StoreAddressing(store_uri)` for one exact store and
`UriPrefixAddressing("csp+https://github.com/")` for stores under a host.
String prefixes match at path boundaries. Remote file authorities require an explicit host.
Store search compares the scheme in lowercase and the location literally.

Local file addresses such as `csp+file:/srv/crafts` and `csp+file://localhost/srv/crafts`
normalize to `csp+file:///srv/crafts`. HTTPS addresses normalize scheme, host, default
port and percent escapes. Both built-in schemes reject dot segments, empty segments,
non-root trailing slashes, encoded separators and NUL. Unknown schemes retain their spelling.

The client applies the backend's local identity rule before accessing `IndexState`.
Keep the rule stable across restarts and migrate stored keys if it changes. Backend
authors use the same rule for `FileStoreReader` and `PublicationChecks`.

`client.whoami(store)` returns the acting `UserUri` for a `StoreUri` using the
same credential selection as writes. The result is `None` when the backend
reports no actor. If the connected backend advertises no `auth/whoami`
operation, the client raises `MissingRequiredMethodError`.

## Multiple connections

Pass named registrations with disjoint scopes to `connect_stdio()`. The SDK validates
scopes before starting commands, discovers operations and closes sessions on exit.
The default timeout is 30 seconds. Set `timeout` for all connections or
`timeouts={"work": 60}` for a named connection.

Use `Connections` from `csp_sdk.client.connections` to combine in-process and stdio
backends. Each store routes to one connection by its trusted scope. For a session opened
with `open_stdio()`, register `Connection(backend=remote, retire=remote.close)` and
construct `Client(connections, state, invalid_ack=connections.retire)` so an unverifiable
write acknowledgment retires the affected session. See the
[GitHub factory](../../implementations/backends/github/src/csp_backend_github/factory.py) for an implementation.

## RPC and traversal limits

| Resource | SDK limit |
| --- | --- |
| Source traversal | 32 revisions per chain |
| JSON-RPC batch | 64 items |
| Explicit search scope | 1,000 store URIs |
| Stdio frame | 256 MiB of serialized bytes, including the newline |

Stdio clients honor smaller limits advertised in discovery through `x-csp-limits` and
the search schema's `maxItems`. File reads split into batches within both the item and
estimated response-size budgets. With a downloader, each file gets its own frame.
A request or search scope over the effective limit fails locally with `InvalidParameter`.
After a peer rejects a whole batch, the connection remains usable for a smaller read batch.
