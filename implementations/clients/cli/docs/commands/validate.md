---
title: "csp validate"
---

# `csp validate`

Validate crafts, preferences, and store metadata.

Local files are CRAFT.md, preferences.yml, or csp_store.json.
A Craft directory includes supporting files and local preferences.
Local drafts do not require a manifest.

A file store or CraftUri also checks preferences saved for that store.

A file CraftUri checks its pinned or default revision. A file StoreUri
checks store metadata and every Craft's default revision, including revoked
defaults. File store aliases are accepted when no local path matches.
File URIs are read directly from disk.

JSON output streams one result per check, followed by a summary.
With --candidates, TARGET is a ranked JSON result; output is the validated result.
Exit codes: 0 valid, 1 invalid or incomplete, 2 invalid usage.

```
csp validate [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** Local file, Craft directory, file store URI or alias, or file CraftUri. |

## Options

| Flag | Description |
| ---- | ----------- |
| `--candidates` | Validate TARGET as ranked JSON against this candidate payload |
