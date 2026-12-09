---
title: "csp servers"
---

# `csp servers`

Configure backend servers

```
csp servers [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`add`](#csp-servers-add) | Check backend RPC startup and add its registration to servers.yml. |
| [`list`](#csp-servers-list) | List configured backend names and schemes without starting them. |
| [`remove`](#csp-servers-remove) | Delete a backend registration from servers.yml. |

## `csp servers add`

Check backend RPC startup and add its registration to servers.yml.

```
csp servers add [OPTIONS] BACKEND
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `BACKEND` | **Required.** Installed backend preset: github or file |

## Options

| Flag | Description |
| ---- | ----------- |
| `--host` | GitHub host to register (repeatable). Defaults to github.com when omitted. |
| `--root` | File backend directory to trust (required for file; repeatable). |
| `--user-uri` | File backend identity used for writes. Omit for read-only access. |

## `csp servers list`

List configured backend names and schemes without starting them.

```
csp servers list [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--store-uri` | List backends that serve this StoreUri |

## `csp servers remove`

Delete a backend registration from servers.yml. The backend and its stores are not touched.

```
csp servers remove [OPTIONS] NAME
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `NAME` | **Required.** Registered backend name, as shown by csp servers list |

## Options

| Flag | Description |
| ---- | ----------- |
| `--force` | Remove even if active stores would lose their backend |
