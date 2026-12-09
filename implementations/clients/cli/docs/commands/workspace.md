---
title: "csp workspace"
---

# `csp workspace`

Upgrade the workspace format

```
csp workspace [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`upgrade`](#csp-workspace-upgrade) | Convert the workspace to this CLI's format. |

## `csp workspace upgrade`

Convert the workspace to this CLI's format.

--check describes each conversion and changes nothing. Originals of changed
files are kept under .backups/workspace/; there is no restore command. An
interrupted upgrade is restored before retrying. A current workspace is left
unchanged.

```
csp workspace upgrade [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--check` | List the conversions without changing files |
