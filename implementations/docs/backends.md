# Store backends

<img src="../../docs/logos/implementation/csp-store-backends-banner.svg" width="680" alt="" />

A CSP backend serves one or more stores and enforces access rules. You can use a
backend directly through the SDK or connect to it over the CSP protocol. With
[stdio](../../specification/spec/protocol.md#stdio), the client launches the backend as a
local RPC server. The backend can read local files or connect to a remote service.

## Use a reference backend

| Backend | Where it stores Crafts |
| --- | --- |
| [File](../backends/file/README.md) | Configured local directories on POSIX systems. |
| [GitHub](../backends/github/README.md) | Repositories on GitHub.com or GitHub Enterprise. |

## How workspaces use stores

- **Draft store.** Keep drafts locally while you revise them.
- **Search sources.** Add stores you can read so CSP includes them in searches.
- **Publishing destinations.** Add stores you can write to so you can share crafts there.

A store can be both a search source and a publishing destination. A single
workspace can use several backends. CSP selects one using the store's URI, and
the backend enforces access. [Connect to a store](../plugins/docs/connect-to-a-store.md).

## Build your own backend

Follow [Build a backend](backends/build-a-backend.md) to serve Crafts from another storage system.
