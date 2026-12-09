---
sidebar_position: 7
---
# stores.yml

## Purpose

Local store registry. Known stores have independent source, trust, and publishing destination settings. These settings do not grant backend access or bypass content verification.

Entries with `source: true` select the default scope of
[`csp craft search`](../commands/craft.md#csp-craft-search). Both trusted and untrusted sources are
included. Destination membership alone does not select a store for search.

Store arguments accept a known alias or a StoreUri. Alias resolution does not
require source membership, destination membership, or trust. Publishing checks
destination membership separately for known stores. Validation accepts file-store
aliases when no local path matches.

## Format

```yaml
# ~/.csp/vault/config/stores.yml
schema_version: 4
stores:
  csp+https://github.com/alice/csp-published:
    source: true
    destination: true
    default_destination: true
    alias: work
    user_uri: github.com/alice-personal
```

Each entry is keyed by its store URI. CSP also reads version 3 registries and
writes version 4 when saving the registry.

Set `user_uri` to override the [backend default](servers.yml.md) for this store.
For GitHub, the account must be a saved `gh` login on the store's host. A search
across configured stores uses the selected account for each store.

`csp store add` saves an entry. A new entry is neither a source nor a destination. An existing entry keeps its memberships, trust and default selection. `csp store sources add` and `csp store destinations add` make a store a source or destination. `csp store sources remove` and `csp store destinations remove` withdraw that membership and keep the entry. `csp store remove` deletes the entry itself. It refuses while the store is still a source or destination unless you pass `--force`. It never deletes the store or its crafts.

URI schemes compare without case. Locations compare exactly, with local file URI aliases normalized to one store. Invalid selections and malformed existing registry files are rejected before writing.


## Fields

<!-- generated:stores.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `schema_version` | integer | no | must be `4` | stores.yml format version. A reader seeing a version greater than the one it implements SHOULD refuse the file. |
| `stores` | map of object | no |  | Registered stores keyed by their StoreUri string |

**`stores.*`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `user_uri` | string | no | pattern `^[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+(?![\s\S])` | Account override for this store |
| `alias` | string | no |  | Short local name accepted in place of the URI on the command line |
| `source` | boolean | no | default `false` | Source membership |
| `trusted` | boolean | no | default `false` | Explicit source trust; does not grant access or bypass verification |
| `destination` | boolean | no | default `false` | Publishing destination membership |
| `default_destination` | boolean | no | default `false` | Default publishing destination selection |

<!-- generated:stores.schema.json END -->
