---
sidebar_position: 9
---
# servers.yml

RPC backend registrations, stored at `~/.csp/vault/config/servers.yml`. Edit this file to tell
the CLI which backend processes it can launch. An absent or empty file registers
no external backends.

Run `csp servers list --output json` to list backend names and schemes without
starting processes. Add `--store-uri <StoreUri>` to select registrations by
their URI prefixes. Command arguments are not included in this listing.

```yaml
schema_version: 1
servers:
  github:
    transport: stdio
    uri_prefixes: [csp+https://github.com/]
    command: [/home/user/.local/bin/csp-backend-github, serve, --stdio, --host, github.com]
    user_uri: github.com/alice-work
    timeout: 30
    download_origins: [https://raw.githubusercontent.com]
```

`csp servers remove NAME` deletes one entry and leaves the others. It never touches the backend or its stores. Entries serve disjoint URI prefixes, so it refuses while an active source or destination is served by the entry, unless you pass `--force`. Withdraw those memberships first with `csp store sources remove` or `csp store destinations remove`, which keeps the store entries. The draft store does not block removal of the entry that serves `csp+file`, because the CLI then starts the file backend itself for it. Other active file stores served by that entry still block removal.

`command` is an argument list, executed without a shell. Give the executable's
full path to run a backend installed anywhere. `csp servers add github` and
`csp servers add file` write the full path they find, looking next to the Python
that runs `csp` and then on `PATH`. A bare name is looked up on `PATH` each time
the server starts. Configure commands only from software you intend to run.
The client selects a registration by literal URI prefix and verifies store
identity through the backend's Resolve operation.

Set `user_uri` to the default account for a backend registration. The GitHub
backend uses that saved `gh` account for reads and writes on its host. It uses
the active account when no account is selected. A [store entry](stores.yml.md)
can select a different account on the same host.

For operations on known stores, CSP starts each backend with the account for
the first requested store and opens other account sessions as needed. Store
discovery uses the backend registration's default account.

`uri_prefixes` is required and must contain at least one CSP URI prefix ending
in `/`. Commands route a store to the one registration whose prefix matches
its location. Each prefix includes the named location and descendants at path
boundaries. For example, `csp+file:///srv/crafts/` accepts `/srv/crafts` and
`/srv/crafts/team`, but not `/srv/crafts-other`. Accepted URI schemes are derived
from the prefixes. To accept every location in one scheme, explicitly configure
a prefix such as `csp+https://`. Separate HTTPS hosts can use different backends.

These prefixes set the client's trust boundary. Backend command arguments
constrain the server separately. Changing `--host` or `--root` does not grant
the client trust in a new location. Review both settings when changing a
registration's prefixes.

Set `download_origins` to the exact HTTPS origins this backend may use for
file downloads, or `download_roots` to absolute local directories shared by
the client and backend. The CLI opts in to download URLs only
for registrations with one of these settings. File stores outside the trusted
directories use inline retrieval. The client verifies downloaded bytes against
the pinned revision manifest.

The draft store is the store named by `draft_store.store_uri` in
[config.yml](config.yml.md). It is not a server. A file backend serves it, and
the CLI attaches the store to that backend only for commands that need it:
`csp init workspace`, `csp status`, `csp store` on the draft store, and `csp craft` on a craft
in the draft store. `csp craft search` includes it only
when it is a registered source or named with `--store`.

To attach the store, the CLI looks for the entry that serves the store's scheme,
`csp+file`. If there is one, the CLI adds the drafts location to its command as
another `--root`, even when an existing root covers it. That process uses the draft identity
when one is set. Writes to other stores launch the configured file backend with the selected
store account. The entry keeps its name. If there is none, the CLI starts the file backend itself under
the name `file`, as `csp servers add file` would register it, and creates the
backend's root directory when it is missing. `csp init workspace` creates the
store. Until then the backend reports a missing store the way any server does.

The CLI writes to the draft store as the draft identity: `draft_store.user_uri` in
[config.yml](config.yml.md). `csp init workspace` saves the identity the user chose
there, or generates a `local/<id>` one. Until it is set, the draft store is attached
without a writer, and nothing can be written to it. The CLI does not use the GitHub
identity for drafts unless `draft_store.user_uri` names it. A draft belongs to the
machine.

Only one entry may serve `csp+file`, and it must serve only that scheme. Its
command must run `csp-backend-file serve --stdio`, directly, through
`python -m csp_backend_file`, or behind a launcher such as `uv run`. Other
backends have no known way to add a location, so they are rejected. An entry
named `file` that serves another scheme is rejected too, because the CLI needs
the name.

## Fields

<!-- generated:servers.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `schema_version` | integer | no | must be `1` | servers.yml format version. |
| `servers` | map of object | no |  | Known RPC backends, keyed by a caller-chosen name |

**`servers.*`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `transport` | string | no | must be `"stdio"` |  |
| `uri_prefixes` | string[] | yes | min 1 item | Trusted URI prefixes ending in '/'. Each prefix accepts its location and descendants at path boundaries. |
| `command` | string[] | yes | min 1 item | Argv used to launch the backend process |
| `user_uri` | string | no | pattern `^[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+(?![\s\S])` | Default account for stores served by this backend |
| `timeout` | number | no | greater than 0 | Per-request timeout in seconds |
| `download_origins` | string[] | no |  | Trusted HTTPS file download origins |
| `download_roots` | string[] | no |  | Trusted absolute file download directories |

<!-- generated:servers.schema.json END -->
