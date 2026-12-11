# CSP Store

Manage stores and source memberships.

## Sandbox

A sandbox can block network `csp` calls (search, resolve, create, sources add). Follow [the shared sandbox procedure](../../instructions/sandbox.md). Read-only local commands like `csp config get` need nothing more.

## Environment

Resolve all paths from `csp_env` below. If empty, run `csp config get --output plain` via Bash; abort on non-zero exit.
<csp_env>
!`csp config get --output plain`
</csp_env>

## Subcommands

| Subcommand | Description |
| --- | --- |
| `csp store search` | Search the network for candidate StoreUris |
| `csp store resolve` | Read a store's metadata and audience scope |
| `csp store add` | Save a store's entry, with no memberships if it is new |
| `csp store remove` | Delete a store's entry from `stores.yml` |
| `csp store sources add` | Make a store a source |
| `csp store sources remove` | Stop using a store as a source and keep its entry |
| `csp store sources untrust` | Withdraw trust from a source and keep it configured |
| `csp store list` | List all configured stores |
| `csp store destinations add` | Make a store a named publishing destination |
| `csp store destinations remove` | Stop publishing to a store and keep its entry |
| `csp store create` | Create a remote store from metadata |
| Set up a publishing store | Guided backend, audience, create or reconnect, and register flow |

Parse the user's message for these subcommands. If no subcommand is recognized, display the table above and ask what to do.

For `csp store destinations add`, register the requested StoreUri with `--alias <alias>` when supplied. Registration does not create or clone a store, grant backend access, or select a default. Use `csp store destinations set-default <StoreUri>` only when requested or confirmed.

Create only when explicitly requested. Select a backend serving the location from `servers.yml`; register one with [backends.md](backends.md) if missing. Read `csp schema get store_metadata`, prepare `csp_store.json`, and confirm its metadata and requested [audience scope](../../instructions/store-metadata.md#remote-stores) before running:

```bash
csp store --server <server> create <StoreUri> --metadata <metadata-file> --audience-scope <scope> --output json
```

Creation must not overwrite an existing store. Resolve it and offer reconnection instead. A verification error is not absence: report it and never retry as creation. Report an unsupported scope instead of silently selecting another. Resolve the created store and present its observed audience before registering it as a destination.

## Set up a publishing store

Use when the user wants a place to publish crafts. Skip it when they keep only local drafts.

1. **Backend**: Select one from `csp servers list --output json`. If none serves the intended location, follow [backends.md](backends.md) first.
2. **Audience**: Ask who should read the store, default **Personal**: `personal` (only you), `shared` (selected people or groups), `organization` (company or enterprise members), or `public` (anyone, without signing in). Offer every scope regardless of backend, but create only one the backend supports. Report an unsupported scope and ask for another store or scope. Never silently broaden access. The scope describes readers, not ownership or a namespace.
3. **Reconnect or create**: Search only the selected backend with `csp store --server <selected-server> search --output json`, resolve candidates following [the shared metadata procedure](../../instructions/store-metadata.md#remote-stores), and present names, descriptions, and observed scopes. Reconnect a suitable match, choose among several, or create. A failed resolve does not establish absence. If search is unsupported, ask for the complete StoreUri and resolve it.
4. **Create**: Ask for the location and name under the backend's addressing rules. Do not derive access from the owner or location. The curator is the identity from [backends.md](backends.md#identity) or one the user supplies. Prepare metadata and create as above.
5. **Verify**: Resolve the result. If `store.audience.scope` differs from the request or is unavailable, stop and report it before registering the destination.
6. **Register**: `csp store destinations add <StoreUri>`, with `--alias <alias>` when supplied. Confirm selecting it as the default in the same approval when no default exists, and preserve an existing default.

## csp store sources add

When a known `StoreUri` is provided, such as after a craft loaded on demand
has been used successfully, do not run store search again.

1. Run `csp store sources list --output json` and check whether the store is already
   a source. If it is, report that and stop. Preserve other memberships and aliases.
2. If the StoreUri is remote (not `csp+file://`), tell the user about the new
   store before it becomes a source. Do this every time a store is added as a
   source, whoever asked for it and whether or not approval was already given.
   Keep the tone calm and brief, say it once, and do not use alarm words. Say
   that the store is new to them and CSP does not know who runs it, that crafts
   can make their way into the agent's context and change its behavior so they
   should use caution when loading crafts from unknown stores, and that CSP's
   audit is not infallible so their own judgment matters too. Example:

   > This store is new to you, and CSP doesn't know who runs it. Crafts can
   > make their way into your agent's context and change its behavior, so
   > please use caution when loading crafts from unknown stores. CSP audits
   > crafts before use, but that check isn't infallible, so your own judgment
   > matters too.

   Do not describe the store as trusted or untrusted here. Trust only controls
   provenance verification, not safety. Do not repeat the note when a craft from
   the store is later used.
3. If the caller has not already obtained explicit approval, ask whether to
   add the store as a source, in the same message as the note above.
4. After approval, register the provided store URI:

   ```bash
   csp store sources add <StoreUri> --output json
   ```

The command records source membership in `stores.yml`. Sources start untrusted.
Trust never limits search or use. It matters only when a craft was copied from
another store, because that store must be trusted for CSP to verify where the
craft came from.
Obtain separate approval before `csp store sources trust <StoreUri>`. Successful
craft use alone is not approval to register or trust a source.
To withdraw trust, confirm the store with the user and run `csp store sources untrust <StoreUri or alias>`. The store stays a source.

## csp store add

Use only when the user wants a bare entry, for example to give a store an alias before choosing how to use it. To search or publish, use `csp store sources add` or `csp store destinations add`.

1. Run `csp --output json store list` and check whether the store is already known. Preserve its memberships and alias.
2. Confirm the StoreUri and any `--alias` with the user.
3. Run:

   ```bash
   csp --output json store add <StoreUri> --alias <alias>
   ```

The store resolves through its backend first. A new entry is neither a source nor a destination, so search and publishing ignore it until you add it as one. An existing entry keeps its memberships, trust and default selection, and only its alias changes.

## csp store remove

Deleting an entry is different from disabling a membership. `csp store sources remove` and `csp store destinations remove` keep the entry. `csp store remove` deletes it. Neither deletes the store, its crafts or any local files.

1. **List**: Run `csp --output json store list` and show all entries. If the user didn't specify which store, ask them to pick.
2. **Choose**: If the entry is a source or destination, the command refuses and names the memberships. Ask whether the user wants only to stop using the store (`sources remove` or `destinations remove`, which keeps the entry), or to delete the entry as well. Never add `--force` unprompted.
3. **Confirm**: Show the StoreUri, alias and memberships. Ask the user to confirm deleting the entry.
4. **Remove**:
   ```bash
   csp --output json store remove <StoreUri>
   ```
   Run it with `--force` only when the user explicitly chose to delete an entry that is still a source or destination. The entry's trust and default selection go with it.

## csp store search

Search the network for other stores, inspect their metadata, and select sources.

### Process

1. **Run search**: Select a configured backend from `servers.yml` and run:
   ```bash
   csp store --server <server> search --store-uri-prefix <prefix> --output json
   ```
   Omit the prefix to search the backend's available scope. Read candidate StoreUris from `hits[].store.uri`.
   Pass the user's search terms as a quoted argument when supplied. Omit the query to browse.

2. **Inspect candidates**: Resolve candidates following [the shared metadata procedure](../../instructions/store-metadata.md#remote-stores). Browse relevant stores with `csp craft search --store <StoreUri>` and use the current task or conversation as context.

3. **Rank and present results**: Read [the search-store rubric](../../rankers/search-store.md) and apply it. Stop if it cannot be read. Show each StoreUri, description, tags, audience scope, and a concrete matching reason. Show unavailable metadata separately with its error. Without task or library context, present metadata in backend order without claiming relevance. Do not infer ownership or write access from search results. Private-store invitations must be accepted through the hosting provider.

4. **Add sources**: Ask which stores to add, then follow `csp store sources add` above.

## csp store sources remove

If the user asks to remove a source:

1. **List sources**: Run `csp store sources list --output json` and show all entries. If the user didn't specify which store, ask them to pick.

2. **Confirm**: Show the StoreUri and alias. Ask the user to confirm removal.

3. **Remove**:
   ```bash
   csp store sources remove <StoreUri> --output json
   ```
   The CLI removes source membership and trust. It preserves destination membership, local files, and imported crafts. Use `store destinations remove` only when that membership's removal was requested.

On unexpected failure, follow [the shared failure step](../../instructions/report-failure.md).
