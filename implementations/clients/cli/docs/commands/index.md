---
title: "CLI command reference"
sidebar_position: 1
slug: /
---

# CLI command reference

> Auto-generated from `csp --help`.

Find, create, and share reusable crafts.

```
csp [OPTIONS] COMMAND [ARGS]...
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--output` | Output format: rich, plain, json [default: `plain`] |
| `--workspace` | Workspace directory (env: `CSP_WORKSPACE`) [default: `~/.csp`] |
| `--debug` | Write debug logs |
| `--user-uri` | Override user (env: CSP_USER_URI) |
| `--verbose` | Include installation details with --version |

## Commands

| Command | Description |
| ------- | ----------- |
| [`config`](./config.md) | Manage configuration |
| [`craft`](./craft.md) | Manage crafts |
| [`init`](./init.md) | Initialize workspace |
| [`schema`](./schema.md) | Inspect schemas |
| [`servers`](./servers.md) | Configure backend servers |
| [`sessions`](./sessions.md) | Manage sessions |
| [`status`](./status.md) | Show workspace status, servers, and stores |
| [`store`](./store.md) | Manage stores |
| [`telemetry`](./telemetry.md) | Control product telemetry |
| [`usage`](./usage.md) | Inspect CSP usage metrics |
| [`validate`](./validate.md) | Validate crafts, preferences, and store metadata |
| [`workspace`](./workspace.md) | Upgrade the workspace format |
