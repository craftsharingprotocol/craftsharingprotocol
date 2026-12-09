---
title: "csp store"
---

# `csp store`

Manage stores

```
csp store [OPTIONS] COMMAND [ARGS]...
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--server` | Select a configured backend; otherwise route by URI or search all backends |

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`list`](#csp-store-list) | List local registrations and their source, trust, and destination settings. |
| [`sources`](#csp-store-sources) | Manage sources and explicit trust |
| [`destinations`](#csp-store-destinations) | Manage publishing destinations |
| [`add`](#csp-store-add) | Resolve a store and save its entry. |
| [`remove`](#csp-store-remove) | Delete a store's entry from stores.yml. |
| [`search`](#csp-store-search) | Search store metadata or browse candidate StoreUris. |
| [`resolve`](#csp-store-resolve) | Read metadata, audience scope. |
| [`create`](#csp-store-create) | Create an empty store and return its URI, metadata digest, and audience. |
| [`update`](#csp-store-update) | Replace metadata if the current digest matches the reviewed digest. |

## `csp store list`

List local registrations and their source, trust, and destination settings.

```
csp store list [OPTIONS]
```

## `csp store sources`

Manage sources and explicit trust

```
csp store sources [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`list`](#csp-store-sources-list) | List local registrations and their source, trust, and destination settings. |
| [`add`](#csp-store-sources-add) | Resolve a store through the backend, then add it as a source. |
| [`trust`](#csp-store-sources-trust) | Explicitly trust a configured source. |
| [`untrust`](#csp-store-sources-untrust) | Withdraw trust while keeping the source configured. |
| [`remove`](#csp-store-sources-remove) | Remove a source and withdraw its trust. |

### `csp store sources list`

List local registrations and their source, trust, and destination settings.

```
csp store sources list [OPTIONS]
```

### `csp store sources add`

Resolve a store through the backend, then add it as a source. Trust requires --trusted.

```
csp store sources add [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Known alias, StoreUri such as csp+https://github.com/alice/crafts, or its https:// URL |

## Options

| Flag | Description |
| ---- | ----------- |
| `--alias` | Unique local store name |
| `--trusted` | Explicitly trust this source; content verification still applies |

### `csp store sources trust`

Explicitly trust a configured source.

```
csp store sources trust [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Source alias or StoreUri |

### `csp store sources untrust`

Withdraw trust while keeping the source configured.

```
csp store sources untrust [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Source alias or StoreUri |

### `csp store sources remove`

Remove a source and withdraw its trust.

```
csp store sources remove [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Known alias, StoreUri such as csp+https://github.com/alice/crafts, or its https:// URL |

## `csp store destinations`

Manage publishing destinations

```
csp store destinations [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`list`](#csp-store-destinations-list) | List local registrations and their source, trust, and destination settings. |
| [`add`](#csp-store-destinations-add) | Resolve a store through the backend, then add it as a publishing destination. |
| [`set-default`](#csp-store-destinations-set-default) | Select one default among the configured publishing destinations. |
| [`remove`](#csp-store-destinations-remove) | Remove a publishing destination and clear its default selection. |

### `csp store destinations list`

List local registrations and their source, trust, and destination settings.

```
csp store destinations list [OPTIONS]
```

### `csp store destinations add`

Resolve a store through the backend, then add it as a publishing destination.

```
csp store destinations add [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Known alias, StoreUri such as csp+https://github.com/alice/crafts, or its https:// URL |

## Options

| Flag | Description |
| ---- | ----------- |
| `--alias` | Unique local store name |

### `csp store destinations set-default`

Select one default among the configured publishing destinations.

```
csp store destinations set-default [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Destination alias or StoreUri |

### `csp store destinations remove`

Remove a publishing destination and clear its default selection.

```
csp store destinations remove [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Known alias, StoreUri such as csp+https://github.com/alice/crafts, or its https:// URL |

## `csp store add`

Resolve a store and save its entry. A new entry has no memberships. An existing one keeps its settings.

```
csp store add [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Known alias, StoreUri such as csp+https://github.com/alice/crafts, or its https:// URL |

## Options

| Flag | Description |
| ---- | ----------- |
| `--alias` | Unique local store name |

## `csp store remove`

Delete a store's entry from stores.yml. The store itself is not deleted.

```
csp store remove [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Known alias, StoreUri such as csp+https://github.com/alice/crafts, or its https:// URL |

## Options

| Flag | Description |
| ---- | ----------- |
| `--force` | Delete even while the store is a source or destination |

## `csp store search`

Search store metadata or browse candidate StoreUris.

```
csp store search [OPTIONS] [QUERY]
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `QUERY` | Search store metadata; omit to browse |

## Options

| Flag | Description |
| ---- | ----------- |
| `--store-uri-prefix` | Restrict candidate StoreUris by prefix |
| `--limit` | Maximum candidates per backend [default: `100`] |

## `csp store resolve`

Read metadata, audience scope. Save this JSON for update --expected.

```
csp store resolve [OPTIONS] STORE_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `STORE_URI` | **Required.** Store URI or known alias, e.g. csp+https://github.com/alice/crafts or team |

## `csp store create`

Create an empty store and return its URI, metadata digest, and audience.

```
csp store create [OPTIONS] STORE_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `STORE_URI` | **Required.** Store URI or known alias for the new store |

## Options

| Flag | Description |
| ---- | ----------- |
| `--metadata` | **Required.** Canonical csp_store.json file |
| `--audience-scope` | Requested store audience scope [default: `Scope.personal`] |

## `csp store update`

Replace metadata if the current digest matches the reviewed digest.

```
csp store update [OPTIONS] STORE_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `STORE_URI` | **Required.** Store URI or known alias to update |

## Options

| Flag | Description |
| ---- | ----------- |
| `--metadata` | **Required.** Replacement csp_store.json file |
| `--expected` | **Required.** Saved store resolve, create, or update JSON output |
