---
sidebar_position: 11
---
# Audit records

CSP records every auditor's result and the files they inspected. The record stays in the consumer's vault. [Auditor registry](auditors.yml.md) · [Craft data model](../../../../../specification/spec/data-model.md#purpose)

## Security agent reply

The default `security` auditor runs an isolated audit agent with no tools. The agent writes no files. Its final message is the verdict as JSON:

```json
{
  "cleared": false,
  "findings": [
    {
      "file": "scripts/deploy.sh",
      "severity": "critical",
      "category": "secret",
      "description": "Hard-coded API token on line 14."
    }
  ],
  "message": "Blocked on one hard-coded credential."
}
```

A critical finding blocks clearance. The auditor adds CSP's own static findings and returns the result to CSP. A finding that names no inspected file blocks the whole craft, with its text kept in the message. A reply with an `error`, or one that fails validation, is an audit error.

<!-- generated:audit_agent_reply.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `cleared` | boolean | yes |  | Whether the audit passed. False blocks the craft from progressing. |
| `findings` | object[] | no |  | What the audit agent flagged. Any critical finding blocks progression. |
| `message` | string | no |  | Summary of the verdict, or the reason it blocked. Empty if there is nothing to report. |

**`findings[]`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `file` | string | yes |  | Path of the offending file, relative to the craft directory |
| `severity` | string | yes |  | How serious the audit agent judged the finding to be |
| `category` | string | yes |  | Kind of risk found, such as a secret, PII, or prompt injection |
| `description` | string | yes |  | What the audit agent found and why it is a risk |

<!-- generated:audit_agent_reply.schema.json END -->

## Vault record

The CLI stores one record per audited content and context at `<vault_root>/data/craft-state/<craft_id>/audits/<context>/<content_hash>.audit.yaml`. For a revision, the filename uses the hexadecimal SHA-256 of the pinned manifest. Each key in `audited_files` names a file present during this one inspection. For example, an audit of the guide can produce this record even when the manifest lists a supporting script.

```yaml
schema_version: 1
audited_files:
  CRAFT.md:
    sha256: 40cc615b6387d11d320ca408534d835b564a4fd038d29dc185da40637c93ea8e
    executable: false
  craft_manifest.json:
    sha256: 391bc2b17b79f04637bcc5029871e7db82555558dcea7b94d10717aca88b7e89
    executable: false
auditors:
  - auditor: security
    version: "1"
    cleared: true
    findings: []
    message: ""
destinations:
  csp+https://github.com/example/team-crafts:
    store_metadata_digest: sha256:9f2b6c1e0d4a8b3f7e5c2a1d6b9e0f4c3a8d7b2e1f6c5a0d9b4e3f8c7a2d1b6e
    store_audience:
      scope: organization
```

A craft is cleared when every auditor cleared it and no finding is critical.

### Destinations

An audit belongs to the stores it was run for. Auditing a working copy from `csp craft clean` records the stores the copy was prepared for and the conditions each store reported. Publishing or updating to a store other than the draft store requires a cleared record that lists that store with the same conditions. No audience covers another, so a verdict for one `public` store does not clear a different one.

A folder that is not a prepared working copy, or a copy edited after cleaning, is recorded with no destinations. Its verdict clears no publication. Clean the craft for the target store and audit the working copy again.

### Contexts

The same content can have two records, because audience rules change the verdict.

- `local`: audits that guard your own use, before `csp craft show`, import, or `csp craft audit <CraftUri>`. They have no destinations. Only local use reads them.
- `publication`: audits of a folder or working copy with `csp craft audit <path>`. Only publish and update read them.

Neither replaces or reuses the other. Records outside these directories are ignored, so a craft with only such a record is audited again.

### Reuse and registry changes

A record describes one completed pipeline run over the exact files it lists. It does not prove that its auditors match the current `auditors.yml`.

- Every newly executed audit runs all auditors currently registered. `csp craft audit` always runs them and replaces the saved record.
- A saved record may have been produced before the registry changed. Adding, removing, or editing a registration does not invalidate it. An added auditor does not run on content that already has a record, and a removed auditor does not discard a blocking record.
- Changed content, or a record that does not cover every requested file, is never reused.
- A missing, empty, or invalid `auditors.yml` is an error even when a record exists.

This is an interim limitation. A solution for per-auditor reuse and clearance against the current registry is in development. Until then, run `csp craft audit` after changing `auditors.yml`.

<!-- generated:audit_record.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `schema_version` | integer | yes | must be `1` | Audit record format version. |
| `audited_files` | map of object | yes |  | Every file present during the inspection. |
| `auditors` | object[] | yes | min 1 item | Each auditor's result, in name order. All must clear the craft. |
| `destinations` | map of object | yes |  | Stores the audited working copy was prepared for, keyed by store URI. The verdict clears publication only to these stores, while their conditions are unchanged. |

**`audited_files.*`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `sha256` | string | yes | pattern `^[0-9a-f]{64}$` |  |
| `executable` | boolean | yes |  |  |

**`auditors[]`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `auditor` | string | yes | pattern `^[a-z][a-z0-9_-]{0,63}$` | Registered id of the auditor. |
| `version` | string | yes | min 1 char | Registered version when it ran. |
| `cleared` | boolean | yes |  | Whether this auditor cleared the craft. |
| `findings` | object[] | yes |  | What this auditor flagged. |
| `message` | string | yes |  | Summary of the assessment or the reason it blocked. |

**`destinations.*`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `store_metadata_digest` | string | yes | pattern `^sha256:[0-9a-f]{64}$` |  |
| `store_audience` | object | no |  |  |

**`auditors[].findings[]`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `file` | string | yes | pattern `^(?!/)(?!.*\\)(?!.*(?:^\|/)\.{1,2}(?:/\|$))[^/\u0000]+(?:/[^/\u0000]+)*$` | Inspected file the finding concerns, relative to the craft. |
| `severity` | string | yes | one of `warning`, `critical` | A critical finding blocks clearance. |
| `category` | string | yes | min 1 char | Kind of risk, such as a secret or company policy. |
| `description` | string | yes | min 1 char | What the auditor found and why it matters. |

**`destinations.*.store_audience`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `scope` | string | yes | one of `personal`, `shared`, `organization`, `public` |  |

<!-- generated:audit_record.schema.json END -->

The CLI hashes the bytes staged in `.scratch/audit/run-<random>/revision/`. It records the executable flag declared in the staged manifest for each inspected file. The manifest itself is non-executable. A script declared executable stays non-executable on disk during inspection. CSP removes the scratch directory after the audit.

## When a verdict covers a request

- A guide read can deliver the reviewed `CRAFT.md` body and frontmatter. Supporting files listed in its manifest inventory have only been named.
- Selecting any other file requires one passing inspection of the whole revision. The audited manifest's hash must match the revision digest. The remaining paths must match the pinned manifest's complete file list, with the same hash and executable flag for each path. A finding in an unrequested sibling can block delivery. After clearance, the caller receives only the requested selection.
- A verdict saved at `<content_hash>.yaml` by an earlier CSP version is not read. It requires a fresh audit.

`csp craft audit ./draft/` and `csp craft audit ./draft/CRAFT.md` audit a local revision. CSP generates the manifest for a draft that lacks one. `csp craft audit <CraftUri>` explicitly fetches and audits the complete remote revision, including its supporting files.
