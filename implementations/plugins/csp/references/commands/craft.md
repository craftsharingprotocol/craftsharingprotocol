---
title: "csp craft"
---

# `csp craft`

Manage crafts

```
csp craft [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`search`](#csp-craft-search) | Search crafts |
| [`list`](#csp-craft-list) | List the crafts in one store, a page at a time. |
| [`show`](#csp-craft-show) | Show a craft fetched through the RPC server registered for its store URI. |
| [`preferences`](#csp-craft-preferences) | Set local preference values for a craft |
| [`candidates`](#csp-craft-candidates) | Author candidate crafts in a temporary folder |
| [`create`](#csp-craft-create) | Create a craft in the draft store from an authored folder. |
| [`stage`](#csp-craft-stage) | Stage an editable working copy of a published or draft revision |
| [`clean`](#csp-craft-clean) | Stage a draft or store craft cleaned for one destination |
| [`audit`](#csp-craft-audit) | Audit a local craft folder or a complete revision fetched through its CSP... |
| [`publish`](#csp-craft-publish) | Publish a first revision from exact local files. |
| [`update`](#csp-craft-update) | Publish a replacement revision only if the reviewed publication is still... |
| [`declines`](#csp-craft-declines) | Manage local search and publishing declines |
| [`deprecate`](#csp-craft-deprecate) | Deprecate a craft, or discard a draft. |
| [`undeprecate`](#csp-craft-undeprecate) | Clear a craft's deprecation, including a discarded draft. |
| [`delete`](#csp-craft-delete) | Delete a published craft and every revision. |
| [`revisions`](#csp-craft-revisions) | Manage published revisions |

## `csp craft search`

Search crafts in your configured sources.

PATTERN matches any whitespace-separated keyword in metadata by default.
Surround the complete query with double quotes to match one phrase.
Preserve those quotes in the shell with single quotes: '"retry timeout"'.
Search operators are plain text.
Omit PATTERN to browse metadata. Use --craft-id to match a complete Craft ID
and compare the default revision across matching stores.
Add sources with csp store sources add. Both trusted and untrusted sources
are searched. With no sources, no backend is queried. Use --include-content
to search revision files too, or repeat --store URI_OR_ALIAS for a one-off search
instead of your sources. Name the draft store to search it. Local craft and
revision declines apply in both cases. Backend errors and result_limit
warnings remain visible. Return at most 100 results ranked across all sources.
An empty browse succeeds. A text or ID search with no matches exits 1.

```
csp craft search [OPTIONS] [PATTERN]
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `PATTERN` | Match any whitespace-separated keyword; omit to browse metadata |

## Options

| Flag | Description |
| ---- | ----------- |
| `--store` | Search this store URI or known alias instead of configured sources (repeatable) [default: `[]`] |
| `--include-content` | Search revision content as well as metadata |
| `--craft-id` | Match a complete Craft ID exactly |
| `--candidates` | Print the JSON ranking payload for csp validate |

## `csp craft list`

List the crafts in one store, a page at a time.

Lists every published Craft in name and ID order, including deprecated Crafts and
Crafts with revoked defaults. Each entry shows its default revision digest.
Pass the printed next_cursor to --cursor for the following page, or use
--all-pages. If the cursor expires, start over without it. Append
@\<revision.digest\> to the printed URI to identify the exact revision.

```
csp craft list [OPTIONS] STORE
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `STORE` | **Required.** Store URI or known alias |

## Options

| Flag | Description |
| ---- | ----------- |
| `--limit` | Crafts per page [default: `1000`] |
| `--cursor` | The next_cursor of the previous page |
| `--all-pages` | Follow cursors until every craft is listed |

## `csp craft show`

Show a craft fetched through the RPC server registered for its store URI.

Crafts in the local draft store are fetched from the file server that serves it.

Showing CRAFT.md audits the guide. Selecting any other file requires a
passing audit of the complete pinned revision before delivery. Repeat
``--file PATH`` to select additional files. Selected text files are displayed. For binary files, the
output gives their local path. With no selection, show the entrypoint body,
preferences, and remaining file inventory. Resolve every referenced preference
before using the entrypoint. Use --preview to read the entrypoint with preferences
unsubstituted and no use recorded. Compare also shows unsubstituted review text.
Use --compare with the held revision digest to review every changed manifest
file. A usable CRAFT.md records a verified content delivery. If the backend
rejects an unpinned URI because its default is revoked, retry with the exact
revision URI. A pinned revoked or audit-blocked revision is refused with
index_digest and the Craft index in the JSON output.

```
csp craft show [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** CraftUri: \<store_uri\>#craft_\<id\>[@sha256:\<digest\>] |

## Options

| Flag | Description |
| ---- | ----------- |
| `--file` | Manifest file to fetch and show (repeatable). |
| `--compare` | Held revision digest to compare with this revision. |
| `--preview` | Review the entrypoint without substituting preferences. |

## `csp craft preferences`

Set local preference values for a craft

```
csp craft preferences [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`set`](#csp-craft-preferences-set) | Set local values for preferences declared in a craft's CRAFT.md. |

### `csp craft preferences set`

Set local values for preferences declared in a craft's CRAFT.md.

The craft is fetched, verified, and audited before its declarations are used.
Values are saved locally for this craft in the selected store.
Keys must be declared and values must be nonempty. Other resolved values are
preserved. A malformed preferences.yml is repaired by this write.

```
csp craft preferences set [OPTIONS] CRAFT_URI PAIRS...
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** CraftUri: \<store_uri\>#craft_\<id\>[@sha256:\<digest\>] |
| `PAIRS` | **Required.** One or more KEY=VALUE pairs to resolve. |

## `csp craft candidates`

Author candidate crafts in a temporary folder

```
csp craft candidates [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`finish`](#csp-craft-candidates-finish) | Remove a candidates folder and everything left in it. |
| [`start`](#csp-craft-candidates-start) | Allocate a temporary folder to author candidate crafts in. |

### `csp craft candidates finish`

Remove a candidates folder and everything left in it.

```
csp craft candidates finish [OPTIONS] RUN
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `RUN` | **Required.** The run that `candidates start` returned |

### `csp craft candidates start`

Allocate a temporary folder to author candidate crafts in.

Returns run and path. Write each candidate as path/\<name\>/CRAFT.md.
`csp craft create` removes a candidate folder once its craft is created,
and the folder itself when it is empty. A folder nobody finishes is removed after 4 hours.

```
csp craft candidates start [OPTIONS]
```

## `csp craft create`

Create a craft in the draft store from an authored folder.

CRAFT.md frontmatter holds the author's metadata without csp_spec, id or
provenance, which create mints. The folder is left unchanged, unless it is
a candidate folder from `csp craft candidates start`. That folder is removed
once the craft is created.
Returns craft_uri, revision, index and index_digest. A retryable failure may
have created the craft. Its attempt object carries the craft_uri and revision.

```
csp craft create [OPTIONS] PATH
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `PATH` | **Required.** Directory containing an authored CRAFT.md and optional supporting files _path_ |

## `csp craft stage`

Stage an editable working copy of a published or draft revision

```
csp craft stage [OPTIONS] CRAFT
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT` | **Required.** Pinned CraftUri of the published or draft revision to edit. |

## Options

| Flag | Description |
| ---- | ----------- |
| `--replace` | Discard an existing working copy of this craft. |

## `csp craft clean`

Stage a draft or store craft cleaned for one destination

```
csp craft clean [OPTIONS] [CRAFT]
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT` | CraftUri of a draft, or of a craft in another store, to stage for selected destinations. |

## Options

| Flag | Description |
| ---- | ----------- |
| `--store` | **Required.** Destination store URI or alias to resolve through its CSP backend (repeatable). |
| `--path` | Folder with your edited copy of a craft, instead of a CraftUri. Requires --base. |
| `--base` | Pinned CraftUri of the revision --path was copied from. Its digest is the new revision's parent. |
| `--context` | Sharing context or answers for the cleaner; does not override verified access facts. [default: ``] |
| `--replace-pending` | Replace a copy with a pending publication after reviewing each destination's result. |

## `csp craft audit`

Audit a local craft folder or a complete revision fetched through its CSP backend.

```
csp craft audit [OPTIONS] CRAFT
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT` | **Required.** Local craft folder or CRAFT.md, or CraftUri to fetch through its registered CSP backend. |

## `csp craft publish`

Publish a first revision from exact local files. Existing crafts require update.

Content must already be cleaned and approved by the caller. Stores other than
the draft store also require a cleared `csp craft audit` verdict for these exact bytes,
recorded for the destination by auditing the working copy `csp craft clean` prepared for it.
--approved-revision is the digest of the revision the user approved.
A working copy staged by `csp craft clean \<CraftUri\>` publishes only to its selected stores,
records the source it was copied from, and remains until every selected store succeeds.
Call publish once per selected store. Completed and pending writes are recorded.
Resolve sharing questions before publishing. Changed destination metadata or audience
require fresh cleaning, audit and approval before a new write.
Returns revision, index and index_digest in the JSON-RPC result.
After a retryable failure, retry the identical command. If sharing conditions changed,
the retry checks for the exact published revision without sending a write.

```
csp craft publish [OPTIONS] PATH
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `PATH` | **Required.** Directory containing CRAFT.md and optional supporting files _path_ |

## Options

| Flag | Description |
| ---- | ----------- |
| `--approved-revision` | **Required.** Digest of the revision the user approved |
| `--store` | Destination URI or alias; defaults to the configured destination |
| `--source` | Pinned source CraftUri for a copy or derivation |

## `csp craft update`

Publish a replacement revision only if the reviewed publication is still current.

Content must already be cleaned and approved by the caller. Stores other than
the draft store also require a cleared `csp craft audit` verdict for these exact bytes,
recorded for the destination by auditing the working copy `csp craft clean` prepared for it.
--approved-revision is the digest of the revision the user approved.
Returns revision, index and index_digest in the JSON-RPC result.
Conflicts require a new review. After a retryable failure, resending the identical command is safe.
After a successful update, the working copy that `csp craft stage` made from the replaced
revision is removed, because it is outdated. Stage the new revision to edit again.

```
csp craft update [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** Unpinned CraftUri of the existing publication |

## Options

| Flag | Description |
| ---- | ----------- |
| `--path` | **Required.** Directory containing the complete replacement revision |
| `--approved-revision` | **Required.** Digest of the replacement revision the user approved |
| `--expected-index-digest` | **Required.** Digest of the reviewed Craft index |
| `--source` | Pinned source CraftUri for a copy or derivation |

## `csp craft declines`

Manage local search and publishing declines

```
csp craft declines [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`add`](#csp-craft-declines-add) | Record one local decline, preserving its timestamp and existing reason unless... |
| [`list`](#csp-craft-declines-list) | List both kinds of local declines, with their target, timestamp, and optional... |
| [`remove`](#csp-craft-declines-remove) | Remove one local decline. |

### `csp craft declines add`

Record one local decline, preserving its timestamp and existing reason unless supplied.

```
csp craft declines add [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** CraftId for all revisions, or full sha256: revision digest across stores |

## Options

| Flag | Description |
| ---- | ----------- |
| `--search` | Exclude the craft or revision from search results |
| `--publish` | Block publishing the craft or revision across destinations |
| `--reason` | Optional explanation (1-2048 characters) |

### `csp craft declines list`

List both kinds of local declines, with their target, timestamp, and optional reason.

```
csp craft declines list [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--search` | List search declines |
| `--publish` | List publishing declines |

### `csp craft declines remove`

Remove one local decline. Other declines, trust, and audit requirements remain effective.

```
csp craft declines remove [OPTIONS] TARGET
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `TARGET` | **Required.** CraftId or full sha256: revision digest matching the recorded decline |

## Options

| Flag | Description |
| ---- | ----------- |
| `--search` | Remove a search decline |
| `--publish` | Remove a publishing decline |

## `csp craft deprecate`

Deprecate a craft, or discard a draft.

A draft deprecated without --replaced-by is discarded: clean, publish and update
refuse it until craft undeprecate restores it. Backend assigns the event
time and returns index and index_digest.
Conflicts require a new review. After a retryable failure, resending the identical command is safe.

```
csp craft deprecate [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** Unpinned craft URI |

## Options

| Flag | Description |
| ---- | ----------- |
| `--expected-index-digest` | **Required.** Digest of the reviewed Craft index |
| `--reason` | **Required.** Reason for the deprecation |
| `--replaced-by` | Replacement CraftUri (repeatable, most preferred first) |

## `csp craft undeprecate`

Clear a craft's deprecation, including a discarded draft.

Returns index and index_digest. Conflicts require a new review.
After a retryable failure, resending the identical command is safe.

```
csp craft undeprecate [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** Unpinned craft URI |

## Options

| Flag | Description |
| ---- | ----------- |
| `--expected-index-digest` | **Required.** Digest of the reviewed Craft index |
| `--reason` | **Required.** Reason for clearing the deprecation |

## `csp craft delete`

Delete a published craft and every revision. This cannot be undone.

Requires admin access to the store and --yes. The store keeps a tombstone that
reserves the craft ID. Returns the deleted craft's index. Copies may remain in backend history or caches.
Rotate any exposed credential. After a retryable failure, resending the identical command is safe.

```
csp craft delete [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** Unpinned craft URI |

## Options

| Flag | Description |
| ---- | ----------- |
| `--expected-index-digest` | **Required.** Digest of the reviewed Craft index |
| `--reason` | Why the craft was deleted. Never restate the deleted content. |
| `--yes` | Confirm a deletion that cannot be undone |

## `csp craft revisions`

Manage published revisions

```
csp craft revisions [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`delete`](#csp-craft-revisions-delete) | Delete the files of one published revision. |
| [`revoke`](#csp-craft-revisions-revoke) | Revoke one published revision with an explicit publication precondition. |
| [`unrevoke`](#csp-craft-revisions-unrevoke) | Clear the revocation of one published revision. |

### `csp craft revisions delete`

Delete the files of one published revision. This cannot be undone.

Requires admin access to the store and --yes. The default revision cannot be
deleted; select another with update first. The index keeps the revision's
record, marked deleted. Returns the index and index_digest. Copies may remain in backend history or
caches. Rotate any exposed credential. After a retryable failure, resending the identical command is safe.

```
csp craft revisions delete [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** Pinned revision URI |

## Options

| Flag | Description |
| ---- | ----------- |
| `--expected-index-digest` | **Required.** Digest of the reviewed Craft index |
| `--reason` | Why the revision was deleted. Never restate the deleted content. |
| `--yes` | Confirm a deletion that cannot be undone |

### `csp craft revisions revoke`

Revoke one published revision with an explicit publication precondition.

Backend assigns the event time.
Returns the JSON-RPC result: index and index_digest.
Conflicts require a new review. After a retryable failure, resending the identical command is safe.

```
csp craft revisions revoke [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** Pinned revision URI |

## Options

| Flag | Description |
| ---- | ----------- |
| `--expected-index-digest` | **Required.** Digest of the reviewed Craft index |
| `--reason` | **Required.** Reason for the revocation |
| `--replaced-by` | Replacement CraftUri (repeatable, most preferred first) |

### `csp craft revisions unrevoke`

Clear the revocation of one published revision.

Returns index and index_digest. Conflicts require a new review.
After a retryable failure, resending the identical command is safe.

```
csp craft revisions unrevoke [OPTIONS] CRAFT_URI
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `CRAFT_URI` | **Required.** Pinned revision URI |

## Options

| Flag | Description |
| ---- | ----------- |
| `--expected-index-digest` | **Required.** Digest of the reviewed Craft index |
| `--reason` | **Required.** Reason for clearing the revocation |
