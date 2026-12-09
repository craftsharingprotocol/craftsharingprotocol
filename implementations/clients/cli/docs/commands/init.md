---
title: "csp init"
---

# `csp init`

Initialize workspace

```
csp init [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`plugin`](#csp-init-plugin) | Configure CSP plugin permissions in Claude Code for an existing workspace. |
| [`workspace`](#csp-init-workspace) | Initialize a local CSP workspace. |

## `csp init plugin`

Configure CSP plugin permissions in Claude Code for an existing workspace.

```
csp init plugin [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--check` | Check readiness without changing files or contacting backends |

## `csp init workspace`

Initialize a local CSP workspace.

```
csp init workspace [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--check` | Check readiness without changing files or contacting backends |
| `--draft-user-uri` | Draft identity, such as github.com/alice; keep a saved one or generate a local one |
| `--telemetry`, `--no-telemetry` | Choose product telemetry after reading `csp telemetry notice`. Without it, a terminal asks, and any other caller turns telemetry off. |
