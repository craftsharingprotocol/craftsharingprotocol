---
title: Connect to a store
sidebar_position: 1
---
# <img src="../../../docs/logos/concepts/csp-store-mark.svg" width="32" height="32" alt="" /> Connect to a store

Start with the [CSP plugin set up](get-started.md#set-up-your-workspace) and the StoreUri of a store you can access. A source is a store you search. A publishing destination is a store you share to. Configure the store for either use or both.

## Choose a backend

A backend connects CSP to the place that holds the store. For an existing store, use the backend that serves its StoreUri.

- **GitHub** serves stores in repositories such as `csp+https://github.com/alice/crafts`. Use it when readers already have access to the repository. The backend uses your GitHub login for that host.
- **File** serves stores in local directories such as `csp+file:///home/alice/crafts`. Use it for a store on a supported local filesystem. The directory must be under a trusted path, and access follows local filesystem permissions.

If CSP reports that no backend serves the StoreUri, ask `/csp:connect` to register the GitHub host or trusted local directory, then retry. For a new store, choose who should be able to read it before you create it. See [Check who can read the destination](crafts/share-a-craft.md#check-who-can-read-the-destination).

## Add a source

In your agent session, replace the example StoreUri with the one you want to use.

```user title="AI agent"
/csp:connect Add csp+https://github.com/alice/crafts as a source with alias crafts.
```

```agent title="Sample response"
⏺ Added csp+https://github.com/alice/crafts as the source crafts. CSP will include it when searching your sources.
```

### A note on new stores

When you add a remote store as a source, your agent reminds you that the store is new to you and that CSP doesn't know who runs it. Crafts can make their way into your agent's context and change its behavior, so use caution when loading crafts from unknown stores. CSP audits crafts before use, but that check isn't infallible, so your own judgment matters too. Local `csp+file://` stores don't show the reminder.

## Add a publishing destination

Register a store you can write to as a destination. For a local file store, [configure a write identity](../../backends/file/README.md#storage-and-access).

```user title="AI agent"
/csp:connect Add csp+https://github.com/alice/crafts as a publishing destination with alias crafts.
```

```agent title="Sample response"
⏺ Added csp+https://github.com/alice/crafts as the publishing destination crafts.
```

Use `crafts` or the StoreUri when you run `/csp:share`. If you need a new store, ask `/csp:connect` to set up a publishing store for the intended readers.

## Check your search sources

Ask `/csp:connect` to list your sources and look for the alias or StoreUri you added. You can also ask it to remove a named source when you want discovery to stop searching that store. In a terminal, use [`csp store sources list`](../../clients/cli/docs/commands/store.md#csp-store-sources-list) to check the list.
