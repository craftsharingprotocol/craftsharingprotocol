---
title: Troubleshoot a missing craft
sidebar_position: 8
---
# Troubleshoot a missing craft

Use this when you expect to find a craft but discovery comes back empty or the agent cannot load a result. Run the CLI against the same workspace your agent uses. If the agent uses a custom workspace, add `--workspace <path>` to each command.

## Check the workspace and the source

```sh title="Terminal"
csp init workspace --check
csp store sources list --output json
```

A failing readiness check lists findings to resolve before continuing. In the source list, look for the store's StoreUri or alias. An empty list (`{"stores": []}`) means the workspace has no configured sources. If the entry is missing, use the [store source command](../commands/store.md#csp-store-sources-add) to add the source and check backend access. A publishing destination can also be configured as a source.

## Search for the craft

```sh title="Terminal"
csp craft search "duplicate retry" --output json
```

Use a term from the craft's name or description. If `hits` is empty and the report has backend errors or skipped searches, check the reported store and reason first. A search that runs and finds no matches exits with status 1. It returns a report that includes these empty lists.

```json
{"hits": [], "errors": [], "skipped": []}
```

Try a different search term or add `--include-content` to search revision files as well as metadata.

## Check the exact result

Copy the `uri` and full `revision` from the same search hit. Join them with `@` and keep the quotes around the combined value.

```sh title="Terminal"
csp craft show '<CraftUri>@<revision>' --output json
```

A successful load verifies and audits the revision before returning its content. If the output reports `audit_blocked`, share the revision and the reported finding with the craft owner or choose another result. See [Audit records](audit-records.md) for what CSP saves and when it reuses a result. If the output reports a fetch error, use the store and error details to check access or availability.

See the [craft command reference](../commands/craft.md) for search and inspection options.
