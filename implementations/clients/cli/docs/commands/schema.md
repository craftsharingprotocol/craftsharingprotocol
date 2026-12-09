---
title: "csp schema"
---

# `csp schema`

Inspect SDK document JSON Schemas.

Use craft_metadata for CRAFT.md frontmatter and store_metadata for csp_store.json.
Output is JSON. Schemas describe field structure; SDK parsing also checks
semantic constraints.

```
csp schema [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`get`](#csp-schema-get) | Dump one SDK document JSON Schema, or all with --all-schemas. |
| [`list`](#csp-schema-list) | List available SDK document schema names as JSON. |

## `csp schema get`

Dump one SDK document JSON Schema, or all with --all-schemas.

```
csp schema get [OPTIONS] [NAME]
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `NAME` | SDK document schema name |

## Options

| Flag | Description |
| ---- | ----------- |
| `--all-schemas` | Dump all SDK document JSON Schemas keyed by name |

## `csp schema list`

List available SDK document schema names as JSON.

```
csp schema list [OPTIONS]
```
