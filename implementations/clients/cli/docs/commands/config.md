---
title: "csp config"
---

# `csp config`

Manage configuration

```
csp config [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`get`](#csp-config-get) | Resolve CSP environment. |
| [`reset`](#csp-config-reset) | Remove a personal value and restore its fallback. |
| [`set`](#csp-config-set) | Set one declared local configuration value. |
| [`set-user-id`](#csp-config-set-user-id) | Set (or remove) the network discovery identity for a host in... |
| [`whoami`](#csp-config-whoami) | List every identity CSP knows about, or resolve just one with --host. |

## `csp config get`

Resolve CSP environment. Omit KEY for the full environment.

```
csp config get [OPTIONS] [KEY]
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `KEY` | Dotted key to resolve (e.g. plugin.root). Omit for all. |

## `csp config reset`

Remove a personal value and restore its fallback.

```
csp config reset [OPTIONS] KEY
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `KEY` | **Required.** Declared config key to restore to its fallback value |

## `csp config set`

Set one declared local configuration value.

```
csp config set [OPTIONS] KEY [VALUE]
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `KEY` | **Required.** Declared config key, e.g. plugin.craft_hint.enabled |
| `VALUE` | Value to validate and persist, e.g. false |

## Options

| Flag | Description |
| ---- | ----------- |
| `--file` | Read the value from a UTF-8 file |

## `csp config set-user-id`

Set (or remove) the network discovery identity for a host in ~/.csp/vault/config/config.yml.

CSP uses these host identities for network discovery. For store operations,
set user_uri in servers.yml or stores.yml. Setting a discovery identity
checks the current gh login and warns on a mismatch.

```
csp config set-user-id [OPTIONS] USER_ID
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `USER_ID` | **Required.** Identity as host/username, e.g. github.com/alice |

## Options

| Flag | Description |
| ---- | ----------- |
| `--remove`, `-r` | Remove the identity for this identity's host instead of setting it |

## `csp config whoami`

List every identity CSP knows about, or resolve just one with --host.

With no options, lists every host -\> identity pair CSP knows about:
config.yml's persistent `user_ids` map, plus the identity CSP would
auto-resolve for the default host (via the identity cache or `gh api
user`) if that host isn't already pinned there. Identities aren't limited
to GitHub -- a host can be on GitHub, PyPI, or any other identity provider.
Also lists any other host `gh` is authenticated against (from `gh`'s own
multi-account config) that CSP hasn't recorded, marked "not added" with
the `csp config set-user-id` command to pin it.

Pass `--host` to resolve and print just one host's identity instead.
Network identity resolution uses --user-uri / CSP_USER_URI, then the per-host
map in config.yml, then the identity cache, then `gh api user`.
`csp status` reads this same cache, so a
`--refresh` here also freshens what they report.

```
csp config whoami [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--host` | Resolve just this host's identity (e.g. github.com) instead of listing every identity CSP knows about. Use this in scripts that need one specific host's login. |
| `--refresh` | Bypass the 24h identity cache and re-fetch via `gh api user` (e.g. after switching gh accounts). |
