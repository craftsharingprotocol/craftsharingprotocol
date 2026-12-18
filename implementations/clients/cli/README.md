# CSP CLI

Use `csp` in a terminal to find and review crafts, work with local drafts, and
publish reviewed revisions to a store.

## Install the CLI

If you use CSP in Claude Code, follow the [plugin quickstart](../../plugins/docs/get-started.md).
For a standalone install, [install uv](https://docs.astral.sh/uv/getting-started/installation/),
then run the installer from the root of your CSP checkout. It installs the CLI
and both reference backends from that checkout.

```sh title="Terminal"
bash implementations/plugins/csp/scripts/install_csp_cli.sh
csp --version
```

## Set up a workspace

From any directory, create your workspace and check that it is ready.

```sh title="Terminal"
csp init workspace
csp init workspace --check
```

The workspace holds your draft store, settings, and store connections under
`~/.csp` by default. To use a different directory, set `CSP_WORKSPACE` before
initializing, or pass `--workspace /path/to/workspace` before the subcommand
on each call. See the [workspace layout](docs/workspace/layout.md).

Run `csp status` to inspect your workspace, servers, and stores. If you use
Claude Code with an existing workspace, `csp init plugin` configures its
permissions and `csp init plugin --check` checks that integration.

## Search a store

This example uses an existing GitHub store. Replace the sample URI with a store
your account can read.

```sh title="Terminal"
gh auth login --hostname github.com
csp servers add github
csp store sources add csp+https://github.com/acme/crafts --alias team
csp craft search "retry"
```

`csp servers add` checks that the backend starts and saves its launch settings in
[`servers.yml`](docs/workspace/servers.yml.md). Adding a source
resolves the store and includes it in future searches. To try a store once,
use `csp craft search "retry" --store team` with an alias or store URI.

Use `csp craft show` with a craft URI from the results to fetch, verify, and
audit the selected craft. Pass the full revision digest on the URI to review
that exact revision. See the [craft command reference](docs/commands/craft.md)
for search and review options.

For GitHub Enterprise, pass `--host code.example.com` to `csp servers add github`.
See [`servers.yml`](docs/workspace/servers.yml.md) for selecting a
saved account. To connect to a local store, use
`csp servers add file --root /srv/crafts` with the directory that contains it.
See the [file backend](../../backends/file/README.md#storage-and-access) for
filesystem requirements.

## Choose a publishing destination

A source is a store you search. A destination is a store you publish to. A
store can be both. After reviewing the store's audience and publishing
guidelines, add it as a destination and optionally make it your default.

```sh title="Terminal"
csp store destinations add team
csp store destinations set-default team
csp store list
```

These commands save your choices in
[`stores.yml`](docs/workspace/stores.yml.md). The backend enforces
write permissions. See [Share a craft](../../plugins/docs/crafts/share-a-craft.md) for
what to review before publishing.

## Backend store operations

Use `csp store search` to find candidate stores and `csp store resolve` to
inspect a store's metadata and reported audience. Select a single backend with
`csp store --server github search`.

For a backend that supports metadata updates, save and review the resolved
store, then submit the complete replacement
[`csp_store.json`](../../../specification/spec/data-model.md#store-metadata).

```sh title="Terminal"
csp store resolve team > reviewed-store.json
csp store update team --metadata replacement.json --expected reviewed-store.json
```

The update checks the reviewed metadata digest. On `PreconditionFailed`,
resolve the store again and review the intervening edit. See the
[store command reference](docs/commands/store.md) for creation and update options.

## Workspace upgrades

The workspace records its own format in `.workspace-version`. The current
format is 1, including older workspaces without the marker. If the CLI reports
that a workspace needs an upgrade, preview the plan first.

```sh title="Terminal"
csp workspace upgrade --check
```

The preview lists conversions and any interrupted upgrade it would recover.
After reviewing it, run `csp workspace upgrade` to apply the plan. The upgrade
takes an exclusive workspace lock and keeps originals of changed files in
`.backups/workspace/`. Once the format advances, use a CLI that supports the
new format. See the
[workspace upgrade command](docs/commands/workspace.md#csp-workspace-upgrade).

Python callers that work directly with workspace configuration should hold
`workspace.access()` for the entire operation. Format refusals return a
`condition`, version details, and `next_steps` in JSON. Developers adding a
conversion should register it in
[`csp.workspace.migrations`](src/csp/workspace/migrations.py).

## Scripting and reference

- [Command reference](docs/commands/index.md) covers flags, arguments, and subcommands.
- [Analytics and telemetry hooks](docs/commands/automation.md) covers event recording and telemetry delivery.
- [Python SDK](../../../sdk/README.md) covers programmatic access to stores and crafts.

Use `csp --output json` before a command for machine-readable output. Commands
that support this mode write results and handled failures to stdout and
diagnostics to stderr. SDK failures use the
[SDK error document](../../../sdk/docs/errors.md) under `error`. Readiness checks
report `ready` and `findings` and exit with status 1 when attention is needed.

Use `--debug` to record handled SDK failures in the selected workspace’s
`logs/csp_debug.log`. Entries include the command and structured error details
the SDK received, not the exception message, request arguments, or backend
subprocess output. JSON output is unchanged.

`csp --version` reports the installed version. Add `--verbose` for Python,
package location, and installation provenance when available.

## Development

Run `make test-csp-cli` from the repository root. See the [CLI test guide](tests/README.md)
for focused runs. Use `make cli-reference` to regenerate command references and
`make schemas` to regenerate workspace schemas and field tables.
