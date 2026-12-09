---
title: "csp status"
---

# `csp status`

Show workspace status, servers, and stores.

Report the workspace in use.
Check server startup and protocol compatibility through RPC discovery. Resolve
every registered store and the draft store through its backend, showing local
source, trust, and destination settings alongside validity and audience scope.
Destination membership does not establish write permission. Failed checks
remain visible alongside successful results and cause a nonzero exit.
Backend error fields contain SDK error documents in JSON and recovery details
in terminal output. Local diagnostics use text.

```
csp status [OPTIONS] [COMMAND] [ARGS]...
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--with-plugin` | Include CSP plugin setup checks |

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`access`](#csp-status-access) | Check that CSP can write its workspace, reach backends and start an agent. |
| [`latest-release`](#csp-status-latest-release) | Check for a newer CSP release than the one installed |

## `csp status access`

Check that CSP can write its workspace, reach backends and start an agent.

Each check reports a failure class when it is unavailable: network,
permission, read_only_fs, process_start, or other for a failure that is not an
environment limit. The exit status is nonzero when any check is
unavailable.

```
csp status access [OPTIONS]
```

## `csp status latest-release`

Check for a newer CSP release than the one installed

```
csp status latest-release [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--refresh` | Bypass the 24h cache and check GitHub now. |
