# CSP GitHub Backend

Use the GitHub backend to share crafts with people who have access to a
repository on GitHub.com or GitHub Enterprise. The backend reads the store on
the default branch and writes changes as commits. It uses GitHub's GraphQL and
REST Git Data APIs with a saved `gh` login. The standalone package supports
Python 3.11 through 3.15.

## Start the backend and connect

From the repository root, install the backend and sign in to GitHub. Use this
serve command with a [stdio client](../../../sdk/docs/build-a-client.md)
to launch the process and exchange requests.

```sh title="Terminal"
uv sync --project implementations/backends/github --locked
gh auth login --hostname github.com
uv run --project implementations/backends/github --locked csp-backend-github \
  serve --stdio --host github.com
```

To use an Enterprise host, log in with
`gh auth login --hostname code.example.com` and pass `--host code.example.com`
to the serve command. Repeat `--host` to serve several hosts. To explore the
[saved GitHub requests](inspector_examples.json) in a browser, use
[CSP Inspector](../../../tools/inspector/README.md#inspect-a-github-store).

### Choose an account

The backend uses the active saved `gh` account for each configured host.
Pass `--user-uri github.com/alice` to the serve command to select a different
saved account on that host.

The stdio process binds one account per host on first use. Repository access
still depends on that account's permissions and any required organization SSO
authorization. The backend reads saved logins and ignores ambient GitHub token
overrides.

## Find stores and crafts

[`stores/search`](../../../specification/spec/protocol.md#stores-search)
finds candidate stores in GitHub's code index. Set `store_uri_prefix` to
`csp+https://github.com/acme/` to search one owner, or add a text query to match
the indexed `csp_store.json` metadata. Newly created stores can take time to
appear. Use `stores/resolve` with the exact URI to inspect the store's metadata
and audience. GitHub may limit what the backend can verify about a
private repository's audience. Review access in GitHub when the scope is absent.
See [store discovery limits](docs/LIMITATIONS.md#store-discovery).

A fresh craft listing or search uses a current store snapshot. A listing cursor
continues from the snapshot selected on the first page. Metadata search uses
the store catalog when it can verify that the catalog matches the authoritative
indices. Content search verifies the selected revisions before matching their
files. See the [craft search contract](../../../specification/spec/protocol.md#crafts-search)
for query and result details.

Resolve can return a browser link to the repository. Fetch can return a link
to the selected revision's `CRAFT.md` at the commit used to retrieve it. The
browser uses its own GitHub session.

## Manage a store

### Store creation

[`stores/create`](../../../specification/spec/protocol.md#stores-create)
creates a repository and initializes it with your store metadata and a README.
Choose the requested audience before creating the store.

| Audience | GitHub repository |
| --- | --- |
| `personal` | Private repository under an individual account. |
| `shared` | Private repository under an organization with no base repository access. Manage access through GitHub. |
| `organization` | Internal repository. The audience includes the hosting enterprise. |
| `public` | Public repository on GitHub.com. |

The backend checks the resulting visibility and your admin access. It also
turns off pull requests, issues, wikis, projects, and discussions, and disables
forking for organization-owned private and internal repositories. Use
[GitHub repository settings](docs/LIMITATIONS.md#repository-controls-and-occupied-locations)
for repository controls and conflict details. When a repository occupies the URI, creation
reports `AlreadyExists` unless the requested store already exists with the
submitted metadata, audience, and required settings.

### Conditional store metadata updates

[`stores/update`](../../../specification/spec/protocol.md#stores-update)
replaces the store metadata. It requires repository admin access and the
metadata digest from the last reviewed response. If the store metadata changed,
resolve and review it again. See [SDK store administration](../../../sdk/docs/build-a-client.md#create-or-update-a-store).

### Publication and deletion

Publication and lifecycle changes follow GitHub write permissions and branch
protection. The backend verifies revisions, checks the expected branch head,
and updates the authoritative index and catalog together. When another write
moves the branch, it rechecks the operation against the new head before retrying
a confirmed conflict.

Deleting a craft or a non-default revision requires repository admin access
and Git 2.36 or later. The backend publishes the deletion and its history
rewrite with one conditional update to the default branch. A rewrite requires
the default branch to be the only advertised ref and its rules to allow the
force-push. A file shared with a retained revision can block deletion.

Both deletion RPCs verify the current default branch before reporting success.
Retrying a legacy deletion cleans its history and preserves the original deletion
record. A verified clean retry needs no push. Review the
[history and retention limits](docs/LIMITATIONS.md#retained-history) before
changing visibility or responding to an exposure.

If a mutation returns a retryable `Unavailable`, resend the identical request
with its original precondition. After a transport failure, open a new connection
and reuse the application's index state. An interrupted store creation can leave
a repository to inspect if an identical resend returns `AlreadyExists`. See the
[protocol recovery rules](../../../specification/spec/protocol.md#failures-and-recovery).

## Local cache

The backend keeps verified Git objects and store catalogs in a private local
cache at `~/.cache/csp/github-backend`, or under `$XDG_CACHE_HOME` when set.
Search, retrieval, and writes check access with GitHub when using a store.
Store search can reuse candidate listings for up to one minute. Resolve a
candidate before relying on its current access or metadata.

| Setting | Serve flag | Environment variable |
| --- | --- | --- |
| Cache location | `--cache-dir` | `CSP_GITHUB_CACHE_DIR` |
| Enable or disable caching | `--cache-enabled` or `--no-cache-enabled` | `CSP_GITHUB_CACHE=1` or `0` |
| Retained bytes per tier | `--cache-max-bytes` | `CSP_GITHUB_CACHE_MAX_BYTES` |
| Retained entries per tier | `--cache-max-entries` | `CSP_GITHUB_CACHE_MAX_ENTRIES` |
| Maximum size of a retained disk object | `--cache-max-entry-bytes` | `CSP_GITHUB_CACHE_MAX_ENTRY_BYTES` |

Flags override environment settings. The configurable caches default to 128 MiB
and 32,768 entries per tier, with a 16 MiB maximum per disk object. Keep the cache
private and owned by the account running the backend.

Stop the backend before running `csp-backend-github cache-clear` to clear the
local cache. Supply `--cache-dir` if the process used a custom directory and
the matching environment variable is unset.

### Fetch-only batches

A batch containing only Craft Fetch or asset-fetch requests can reuse a store
snapshot within that batch. Later requests check access and the current head
again.

## Use from Python

After signing in with `gh`, run the example with
`uv run --project implementations/backends/github --locked python`. Substitute
an accessible store and a published craft ID.

```python
from csp_backend_github.factory import BackendFactory
from csp_sdk.client import MemoryIndexState, connect_stdio
from csp_sdk.model import CraftUri

uri = CraftUri.parse("csp+https://github.com/acme/crafts#craft_4z3gq4mysx9j79mr9dby5grfgq")
registration = BackendFactory.github_stdio()

with connect_stdio({"github": registration}, MemoryIndexState(), trusted_stores=(uri.store,)) as client:
    print(client.fetch_content(uri).for_use().metadata.name)
```

The preset launches the installed executable for GitHub.com. Pass
`hosts=("code.example.com",)` for an Enterprise-only registration. To run the
backend in your Python process, use `BackendFactory` as a context manager and
pass `factory.github(hosts=(...))` to the SDK's `Client`.
See [SDK connections](../../../sdk/docs/reference.md#multiple-connections) for other
registration options.

For clients that accept asset download URLs, the default preference is 1 MiB.
Set `serve --file-link-min-size` or `BackendFactory(file_link_min_size=5)` to
change it. See [SDK download guidance](../../../sdk/docs/build-a-client.md#allow-file-downloads).

## Troubleshoot

| What you see | What to check |
| --- | --- |
| `Unauthenticated` with `credential_unavailable` or `credential_rejected` | Log in with `gh` on the store's host and check the selected account. |
| `PermissionDenied` with `sso_authorization_required` or `insufficient_scope` | Authorize the credential for the organization or check its repository permissions. |
| `AlreadyExists` with `repository_without_store` | The URI points to a repository without CSP store metadata. Inspect it or choose another URI. |
| `Unavailable` with `rate_limited` | Wait for `retry_after` when available. |
| `Unavailable` with `store_settings_mismatch` | Inspect the listed settings on the repository this request created (`repositoryCreated: true`). `storeMetadataWritten: false` means CSP stopped before writing metadata; an identical retry won’t finish initialization. `true` means CSP wrote the metadata but couldn’t verify the final settings. |
| `Unavailable` with `store_search_index_incomplete` | Limit the search to one owner, add a text query, or resolve a known store URI. |

GitHub diagnostics appear under `error.data.backend`. See the
[protocol error reference](../../../specification/spec/protocol-errors.md) and
[GitHub error mapping](src/csp_backend_github/errors.py).

## Validation

Run `make -C implementations/backends/github check` for lint, types, and simulator-backed
tests. Use `check-full` for the supported Python matrix and package builds.
See also the [architecture decisions](docs/adr/README.md).
