---
sidebar_position: 4
---
# declines/

Local search and publishing decisions recorded by `csp craft declines add` and
removed by `csp craft declines remove`. Inspect them with `csp craft declines list`.
The commands work offline.

## Layout

Each action and target has its own YAML file:

```text
~/.csp/vault/data/declines/
├── search/
│   └── craft_4z3gq4mysx9j79mr9dby5grfgq.yml
└── publish/
    └── sha256-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.yml
```

The directory identifies the action. A CraftId filename covers all revisions of
that craft across stores. A digest filename covers those exact revision bytes
across stores. Digest filenames replace `sha256:` with `sha256-` and retain all
64 hexadecimal characters.

Each file contains the decision's timestamp and optional reason:

```yaml
at: "2026-11-05T01:00:00.000Z"
reason: "Keep private."
```

Repeating an addition preserves its original timestamp and saved reason unless
`--reason` supplies a replacement. Removing one decision leaves other matching
decisions effective. Search declines filter discovery results. Publishing declines block matching
publication and update requests. See the [CLI reference](../commands/craft.md#csp-craft-declines).

## Concurrent access

Mutations lock only the affected action and target, then read its latest value
and atomically replace or remove its file. Unrelated decisions do not share a
lock. A mutation fails with the record's path if its lock remains busy for five
seconds. Process exit releases the lock.

Hidden `.<filename>.lock` files remain after removal to keep lock identities
stable. They contain no decisions. Readers need no locks. Listing tolerates
files removed during the scan and can reflect concurrent changes. Invalid
records fail with their path instead of being silently ignored.

## Fields

<!-- generated:decline.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `at` | string | yes |  | When the decline was recorded, as a quoted UTC timestamp with millisecond precision. Existing date-only records retain their original YYYY-MM-DD value. |
| `reason` | string | no | pattern `\S`; 1-2048 chars | Optional explanation of why this craft or revision was declined |

<!-- generated:decline.schema.json END -->
