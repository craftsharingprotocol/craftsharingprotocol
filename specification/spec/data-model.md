---
title: Craft Sharing Data Model
sidebar_position: 2
toc_max_heading_level: 5
---
# Craft Sharing Data Model

Version 0.19.0

<a id="purpose"></a>

## 1. Purpose

The Craft Sharing Data Model makes Crafts portable across tools and stores. It defines their identity, metadata, file integrity, relationships, and lifecycle.

The key words MUST, MUST NOT, REQUIRED, SHOULD, MAY, and OPTIONAL are interpreted as described in BCP 14 ([RFC 2119](https://www.rfc-editor.org/rfc/rfc2119), [RFC 8174](https://www.rfc-editor.org/rfc/rfc8174)) when they appear in uppercase.

[JSON Schemas](schemas/README.md) define field structure and generate the tables below. This document adds rules that schemas cannot check. Both are normative.

In the tables, `yes` means REQUIRED, `no` OPTIONAL, and `conditional` depends on another field.

<a id="resources-and-authority"></a>

### 1.1 Resources and authority

<!-- glossary -->

**Craft.** An evolving portable learning record, addressed by a CraftUri.

<!-- glossary -->

**Client.** An implementation that sends requests to a backend and verifies results. It acts as a **publisher** when writing to a store and as a **consumer** when reading from it.

A requirement stated for either role binds every implementation acting in that role.
A requirement stated for a client binds it in every role.

<!-- glossary -->

**Caller.** The identity the backend uses to authorize a request. A request can be anonymous.

| Resource | File representation | Authority | Mutability |
| --- | --- | --- | --- |
| Craft revision | `CRAFT.md`, optional supporting folders, `craft_manifest.json` | Verified file bytes | Immutable; removed only when it or its Craft is deleted |
| Store metadata | `csp_store.json` | Store | Mutable |
| Craft index | `craft_index.json` | Store | Mutable |
| Craft tombstone | `craft_index.json` of a deleted Craft | Store | Written once; deletion is permanent |
| Craft catalog | `crafts_catalog.json` | Derived from verified files and authoritative records | Rebuildable cache |

<a id="identifiers-and-syntax"></a>

## 2. Identifiers and syntax

<a id="store-uri"></a>

### 2.1 StoreUri

<!-- glossary -->

**StoreUri.** An address that identifies a CSP store by location.

Its scheme combines `csp+` with the location scheme. The grammar describes its normalized form. Grammars in this section use ABNF ([RFC 5234](https://www.rfc-editor.org/rfc/rfc5234)) and its core rules.

```
store_uri       = "csp+" location-scheme "://" location
location-scheme = ALPHA *( ALPHA / DIGIT / "+" / "-" / "." )
location        = <location-scheme-specific location>
```

- The complete URI scheme, such as `csp+file` or `csp+https`, follows [RFC 3986 §3.1](https://www.rfc-editor.org/rfc/rfc3986#section-3.1). Comparison is case-insensitive and lowercase is canonical.
- `csp+file` uses the file URI location syntax of [RFC 8089 §2](https://www.rfc-editor.org/rfc/rfc8089#section-2), as updated by [RFC 9844 §3](https://www.rfc-editor.org/rfc/rfc9844#section-3). Consumers MUST accept its local forms with the CSP prefix, such as `csp+file:/srv/crafts` and `csp+file://localhost/srv/crafts`, and normalize them to `csp+file:///srv/crafts` before applying the shared grammar. The resulting `location` contains an optional host followed by an absolute path.
- `csp+https` uses an explicit nonempty host, an optional numeric port, and an absolute path, for example `csp+https://example.com/alice/work`. It MUST NOT contain userinfo, a query, or a store-level fragment. Scheme and host compare case-insensitively. Input normalization preserves path case. The location identifies the store; it does not prescribe an RPC endpoint or RPC transport.
- For other schemes, `location` follows `1*( segment "/" ) segment`, where `segment = *pchar` and `pchar` is defined in [RFC 3986 §3.3](https://www.rfc-editor.org/rfc/rfc3986#section-3.3).
- Each location scheme defines its `location` syntax. Backends MUST validate their supported location syntax in addition to the shared URI grammar.
- A consumer encountering an unrecognized `csp+` scheme MUST preserve it verbatim on round-trip.

A backend defines the canonical location spelling for each store. Alternate spellings of the same location MUST resolve to one canonical StoreUri. Distinct stores MUST have distinct canonical StoreUris. Compare canonical StoreUris byte for byte. Persisted store metadata MUST use the canonical spelling.

Valid syntax does not grant access. Backends MUST document supported hosts and platforms, reject unsupported locations, and limit local access to trusted registrations and OS permissions.

<!-- URI schema patterns come from specification/scripts/generate-uri-schemas.js. Run make spec-uri-schemas after changing that source. -->

<a id="store-uri-normalization"></a>

#### StoreUri normalization

Clients and backends MUST normalize `csp+file` and `csp+https` input as follows.

- Reject empty, `.` and `..` path segments, including percent-encoded dot
  segments. Reject a trailing slash except for the absolute root `/`.
- Reject percent-encoded `/`, `\`, and NUL within a segment. Decode each
  segment exactly once. A decoded percent sign is literal data, not another escape.
- Hosts MUST be ASCII DNS names, including IDN A-labels, or IP literals. Reject
  percent-encoded hosts and trailing DNS dots. Lowercase DNS names and use the
  compressed lowercase IPv6 representation.
- Lowercase the scheme. Omit HTTPS port 443. Other ports MUST be integers from
  1 through 65535 and use decimal without leading zeros.
- Normalize percent escapes to uppercase hexadecimal. Emit unreserved characters
  literally. File path segments encode every other byte. HTTPS paths preserve
  whether reserved characters are percent-encoded. Preserve path case.

Input normalization MUST NOT resolve dot segments or merge empty segments to
repair an invalid address.

<a id="craft-uri"></a>

### 2.2 CraftUri

<!-- glossary -->

**CraftUri.** A StoreUri extended with the Craft's complete typed ID and an optional revision digest. A **pinned CraftUri** includes a digest and selects one exact revision. An unpinned CraftUri identifies the evolving Craft and selects the store's **default revision** recorded in the Craft index.

```
craft_uri    = store_uri "#" craft_id [ "@" revision-digest ]
revision-digest = "sha256:" 64lower-hex
```

`craft_id` and `lower-hex` are defined in [Lexical rules](#lexical-rules).

- Names are lookup and display values, not URI fragments.
- Two CraftUris are equal when their [canonical StoreUris](#store-uri), Craft IDs, and optional digests match exactly.
- A CraftUri is an address, not proof of authorship or authority. A consumer MUST NOT infer trust from a Craft ID.

Example: `csp+https://example.com/alice/work#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef`.

<a id="user-uri"></a>

### 2.3 UserUri

<!-- glossary -->

**UserUri.** An identity claim of the form `<host>/<username>`, for example `example.com/alice`.

Every `by` field in this specification carries a UserUri. A UserUri is not proof of authorship.

<a id="lexical-rules"></a>

### 2.4 Lexical rules

| Production | Grammar |
| --- | --- |
| `craft-name` | `^[a-z][a-z0-9]*(-[a-z0-9]+)*(__[a-z][a-z0-9]*(-[a-z0-9]+)*)?$` |
| `datetime` | `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:[0-5]\d\.\d{3}Z$` |
| `craft_id` | TypeID with prefix `craft` and a UUIDv4 suffix |
| `lower-hex` | `DIGIT / %x61-66` (ABNF) |
| `preference-key` | `^[a-z][a-z0-9_]*$` |
| `extension-key` | `<dns-subdomain>/<name>`; `dns-subdomain` matches `^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$` and is at most 253 characters; `name` matches `^[A-Za-z0-9](?:[-A-Za-z0-9_.]*[A-Za-z0-9])?$` and is at most 63 characters |

A key has no separate total limit.

Typed IDs MUST follow the encoding and validation rules of [TypeID 0.3.0](https://github.com/jetify-com/typeid/blob/cb20c6eeb4bc6e5a115fceffcbb22f331d4033f8/spec/README.md) with the prefixes above.

- **Publisher.** Publishers MUST generate a UUIDv4 using a cryptographically secure random source and encode it as a TypeID ([RFC 9562](https://www.rfc-editor.org/rfc/rfc9562#section-5.4)). The default TypeID generator produces UUIDv7.
- **Consumer.** Consumers MUST reject any ID whose suffix does not decode to a valid UUIDv4.

A datetime MUST match `datetime` and be a valid RFC 3339 date-time, such as `2026-09-21T13:07:00.000Z`. The YAML value MUST be quoted. Consumers MUST reject invalid times and dates such as hour `24` or February 30, even when they match the pattern. JSON Schema validators MUST enforce the `date-time` format.

An extension key such as `acme.com/interview-rubric` avoids collisions. It is not a URL or proof of ownership.

`kinds` values are either identifiers this specification defines or extension keys. Any other unqualified identifier is invalid. A consumer MUST accept a syntactically valid extension identifier, preserve it on round-trip, and display it verbatim when it has no local display name.

Every CSP metadata file defined here carries a `csp_spec` string naming the version of this specification that defines it. [Conformance](#conformance) covers a version newer than the consumer implements.

<a id="yaml-frontmatter"></a>

### 2.5 YAML frontmatter

`CRAFT.md` frontmatter MUST be parsed as [YAML 1.2.2](https://yaml.org/spec/1.2.2/). Plain scalars MUST resolve under its [Core schema](https://yaml.org/spec/1.2.2/#103-core-schema). Consumers MUST NOT apply YAML 1.1 implicit typing. Directives, including `%YAML` and `%TAG`, MUST be rejected.

Under the Core schema, `tags: [no, on]` holds two strings. A YAML 1.1 resolver reads two booleans, so the same bytes would validate differently. Producers SHOULD quote string scalars that YAML 1.1 resolves to another type, such as `no`, `on`, `1:20`, and `2026-09-21`.

<a id="crafts"></a>

## 3. Crafts

<a id="revisions"></a>

### 3.1 Craft Revisions

<!-- glossary -->

**Craft revision.** One immutable published state of a Craft.

Its integrity manifest binds its exact files, and its revision digest identifies that manifest. The Craft index entry is not bound, so deprecating or revoking creates no revision.

<a id="revision-layout"></a>

#### 3.1.1 Revision layout

<!-- glossary -->

**Craft asset.** An optional item bundled with a Craft revision and addressed by a relative path.

The portable representation of a Craft revision consists of its Craft document, its integrity manifest, and optional assets. In a store's file representation, it is retained at `crafts/<craft_id>/revisions/<digest-hex>/`. An export MAY include the Craft Index and additional revisions. Each included revision retains its own manifest and digest.

```
<revision-root>/
  craft_manifest.json     # REQUIRED: revision integrity manifest
  CRAFT.md                # REQUIRED: metadata frontmatter and content body
  references/             # OPTIONAL: example supporting folder
    background.md
  scripts/                # OPTIONAL: example supporting folder
    validate.sh
  skills/                 # OPTIONAL: example supporting folder
    helper.skill
```

- `CRAFT.md` is the sole entrypoint. Its frontmatter holds the Craft metadata, and its body is Markdown.
- Only `CRAFT.md` and `craft_manifest.json` MAY be files at the revision root. Authors MAY choose any folder names and nesting that satisfy the shared path rules.
- Assets, including Agent Skills packaged as `.skill` files, MUST NOT cause automatic detection, loading, unpacking, or execution as an entrypoint.
- `<digest-hex>` MUST be the full 64 lowercase hexadecimal characters of the revision digest, without `sha256:`. The manifest's paths are relative to the revision root. Store paths, `craft_index.json`, and the store catalog are outside the immutable boundary.
- A consumer MUST select the digest once from the index, then read requested revision files under that digest.

The expected digest is the CraftUri's pinned digest or the accepted Craft index's `default_revision_digest`. Before using a Craft, its exact manifest and complete `CRAFT.md` bytes MUST be verified under [Digest and verification](#digest-and-verification), including the Craft's identity and content rules. A consumer MAY delegate this verification to a trusted configured backend.

Assets MAY remain unfetched. Each asset MUST be verified against the same manifest before parsing, rendering, executing, materializing, or loading it into an agent's context. A partial retrieval MUST NOT be represented as a complete revision.

CraftUris, stored revision references, provenance, and audit bindings MUST retain full digests.

<a id="craft-metadata"></a>

### 3.2 Craft metadata

`CRAFT.md` holds a Craft's metadata in a YAML frontmatter mapping between opening and closing `---` lines. It MUST be UTF-8 without a byte order mark. Delimiters MUST occupy complete LF or CRLF lines.

Its frontmatter follows [YAML frontmatter](#yaml-frontmatter). Duplicate keys, aliases, anchors, merge keys, and custom tags MUST be rejected. Unknown keys follow the rules below the field table. The frontmatter, excluding delimiter lines, MUST be at most 65,536 bytes.

A consumer MAY parse only the frontmatter, but MUST verify the complete file bytes before accepting its metadata.

The Markdown body follows the closing delimiter. Metadata MUST NOT be inferred from body headings or assets. The following examples show the frontmatter mapping without delimiter lines.

Craft metadata example.

<!-- schema-example: craft_metadata.schema.json -->

```yaml
csp_spec: "0.19.0"
id: craft_4z3gq4mysx9j79mr9dby5grfgq
kinds: [procedure]
name: api-clients__retry-with-backoff
description: Exponential backoff with jitter for transient API failures.
applicability_contexts:
  - An API client receives HTTP 429 and must keep request traffic bounded.
provenance:
  - action: created
    at: "2026-01-15T14:32:18.000Z"
    by: example.com/alice
    environment:
      csp.client.name: cli
      csp.client.version: "0.14.0"
```

<!-- contract: craft version=next status=draft BEGIN -->

<!-- schema-table: craft_metadata.schema.json BEGIN -->

**Craft metadata** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `csp_spec` | Version of the CSP specification that defines this metadata. | yes | string | min 1 character |
| `id` | Stable Craft identity, minted once when the Craft is created. | yes | string | CraftId |
| `kinds` | Semantic roles of the content. | yes | string[] | min 1 item; unique items; each: additional rules in schema |
| `name` | Display name of the Craft in this revision. | yes | string | pattern `^[a-z][a-z0-9]*(-[a-z0-9]+)*(__[a-z][a-z0-9]*(-[a-z0-9]+)*)?(?![\s\S])` |
| `description` | Single-line summary of what the Craft provides. | yes | string | min 1 character; max 1024 characters; pattern `^[^\n\u000B\u000C\r\u001C-\u001E\u0085\u2028\u2029]+(?![\s\S])` |
| `applicability_contexts` | Situations in which the Craft is likely useful. | no | string[] | min 1 item; max 32 items; unique items; each: min 1 character; max 512 characters |
| `exclusion_contexts` | Situations in which the Craft looks relevant but is wrong or harmful. | no | string[] | max 32 items; unique items; each: min 1 character; max 512 characters |
| `tags` | Topic tags used to match the craft against a consumer's interests | no | string[] | unique items; each: Tag |
| `preferences` | Locally supplied values referenced by content through csp_pref tokens. | no | object[] |  |
| `effort` | Cumulative human and computational resources spent developing and validating the knowledge represented by this Craft revision. | no | object |  |
| `evidence` | Supporting sources, observations, and validation results. | no | object[] | min 1 item; each: additional rules in schema; additional rules in schema |
| `funding` | Financial support destinations for this Craft's creator. | no | object[] | min 1 item |
| `related_crafts` | References to related Crafts. | no | object[] |  |
| `provenance` | Portable creation and revision events. The first event is created; later events are revised. Every event requires client name and version. | yes | object[] | min 1 item; each: additional rules in schema; additional rules in schema |
| `extensions` | Developer-defined metadata with per-entry publication boundaries. | no | map of object | additional rules in schema |

<!-- schema-table END -->
<!-- contract: craft END -->

- A consumer MUST accept unknown top-level keys when every defined field is valid. Unknown keys inside defined fields MUST still be rejected.
- Unknown top-level keys have no defined meaning or audience scope. A consumer MUST NOT present them to an agent as Craft metadata. It SHOULD tell the user how many keys it withheld, without repeating their names or values.
- A consumer that saves a revision MUST keep its unknown top-level keys and their values unchanged. Their audience cannot be checked, so it SHOULD warn when it publishes them.
- `id` MUST NOT change across renames, store moves, or republishes. A consumer correlating a Craft across stores MUST key on `id`.
- A rename changes the frontmatter `name` and creates a new revision of the same Craft. Multiple Craft IDs MAY have the same name in a store.

<a id="kinds"></a>

#### 3.2.1 Kinds

`kinds` identifies a Craft's semantic role. It is encoded as a non-empty, duplicate-free, unordered array to support kind migrations.

| Kind | Meaning |
| --- | --- |
| `insight` | An explanatory finding that changes how an agent reasons. |
| `failure` | A diagnosed adverse outcome and its prevention. |
| `procedure` | Guided, repeatable work. |
| `intention` | One open question or unresolved problem, with the context needed to seek an answer. |
| `note` | Free-form captured context. |

Any other kind uses an extension key ([Lexical rules](#lexical-rules)). A consumer MUST NOT infer that an extension kind is compatible with a CSP-defined kind.

It MUST NOT fetch, execute, or trust authoring guidance named by an incoming Craft, but MAY associate an extension kind with locally installed, trusted authoring guidance. Authoring guidance does not affect whether a Craft is valid.

<a id="intentions"></a>

##### 3.2.1.1 Intentions

A Craft with `intention` in `kinds` MUST use exactly `kinds: [intention]` and pose one question or unresolved problem. It MAY record assumptions, experiments, and candidate answers, but MUST NOT present a candidate as an accepted procedure or finding.

A consumer MAY surface it when discovering questions to answer, but MUST NOT treat it as guidance to execute or as an answer to adopt.

An intention is open while its default revision has `kinds: [intention]`, is not revoked, and its Craft index entry is not deprecated.

**Accepting an answer.** To accept an answer, its publisher MUST select a published Craft with a different `id`, then deprecate the intention with `replaced_by` pointing to that Craft ([Craft index](#craft-index)). The replacement SHOULD be pinned to the accepted revision. The answer Craft SHOULD link back to the pinned intention revision in `related_crafts` ([Related Crafts](#related-crafts)). An intention MUST NOT become a procedure or insight by changing its own default revision.

**After deprecation.** Deprecation leaves the question retrievable, and a consumer MUST NOT automatically adopt the replacement. The publisher MAY deprecate an unanswered intention without `replaced_by` when the question is no longer open.

<a id="names"></a>

#### 3.2.2 Names

`name` is the Craft's portable name and MUST match `craft-name` ([Lexical rules](#lexical-rules)). It takes the form `<scoped-context>__<specific-behavior>`, as in `api-clients__retry-with-backoff`.

- `<scoped-context>` names the narrow mechanism the Craft applies to, such as a tool, configuration, or API. It is a naming scope, not a kind or tag.
- `<specific-behavior>` names what the Craft covers within that mechanism.
- A name SHOULD carry the prefix. It MAY omit it when the behavior can refer to only one plausible mechanism.

<a id="descriptions"></a>

#### 3.2.3 Descriptions

`description` states what the Craft provides, so a consumer can pick candidates without interpreting its body or reading assets.

<a id="applicability-and-exclusion-contexts"></a>

#### 3.2.4 Applicability and exclusion contexts

`applicability_contexts` lists situations in which the Craft is likely useful. `exclusion_contexts` lists situations in which it looks relevant but is wrong or harmful. Together they let a consumer tell apart Crafts with similar descriptions without interpreting the body or reading assets.

A publisher SHOULD include `applicability_contexts`. Search matches it, and it often separates Crafts that share a symptom.

Metadata fragment with applicability and an optional exclusion:

<!-- schema-example: craft_metadata.schema.json partial -->

```yaml
applicability_contexts:
  - An API client receives HTTP 429, retries at a fixed interval, and cannot raise the provider's rate limit.
  - Concurrent API clients receive HTTP 503 and retry together, while peak request traffic must stay capped.
exclusion_contexts:
  - The API returns a permanent validation error that will not succeed on retry.
```

- Each entry is one complete, independently recognizable situation. It SHOULD include the tool, configuration, permissions, or user constraints that distinguish it from another Craft with the same symptom. It SHOULD describe facts visible before applying the solution, not the solution itself.
- A consumer MAY read their catalog projection ([Catalogs](#catalogs)) for search, but MUST NOT derive them from the body or assets. It MUST NOT treat `exclusion_contexts` as evidence that a Craft applies.
- Before writing a Craft into a store, a publisher MUST apply to `description` and both lists the same review and sanitization it applies to the body and assets. They MUST NOT contain credentials, customer data, absolute paths, or other values that identify a person, machine, or account, including inside quoted error messages.
- They MAY name a hostname or service that every reader of the destination store is entitled to see ([Audience](#audience)), such as a public API endpoint. A hostname that identifies one machine, or infrastructure hidden from some readers, MUST be removed or generalized.

<a id="provenance"></a>

#### 3.2.5 Provenance

<!-- glossary -->

**Provenance.** The ordered, portable record of a Craft's creation and revisions.

The `provenance` field is part of the hashed revision. Importing or publishing unchanged bytes MUST NOT append to it. Each store records publication in its Craft index entry ([Craft index](#craft-index)).

<!-- contract: craft version=next status=draft BEGIN -->

<!-- schema-table: craft_metadata.schema.json#/$defs/Provenance | **`provenance[]`** BEGIN -->

**`provenance[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `action` | Portable provenance action. | yes | string | `created`, `revised` |
| `at` | When the action happened. | yes | string | DateTime |
| `by` | UserUri of the actor | yes | string | UserUri |
| `parent` | Digest of the revision this revision was made from. REQUIRED for revised events and forbidden for created events. | conditional | string | Digest |
| `sources` | Pinned revisions of other Crafts that contributed knowledge to this revision, each with a snapshot of its credits. Omit when there are none. | no | object[] | min 1 item; unique items |
| `environment` | Runtime environment that performed this action. | yes | object | min 1 member; additional rules in schema |

<!-- schema-table END -->

<!-- schema-table: craft_metadata.schema.json#/$defs/ProvenanceSource | **`provenance[].sources[]`** BEGIN -->

**`provenance[].sources[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `uri` | Pinned address of the source revision. | yes | string | PinnedCraftUri |
| `credits` | Snapshot of the source revision's complete credits, in order: its authors, then the credits it inherited from its own sources. | yes | object[] | min 1 item; unique items |

<!-- schema-table END -->

<!-- schema-table: craft_metadata.schema.json#/$defs/Credit | **`provenance[].sources[].credits[]`** BEGIN -->

**`provenance[].sources[].credits[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `to` | Person credited. Credit does not imply direct involvement or endorsement. | yes | string | UserUri |

<!-- schema-table END -->

<!-- contract: craft END -->

| Action | Recorded when |
| --- | --- |
| `created` | The craft was created locally |
| `revised` | The Craft's metadata or payload was changed |

- Entries MUST be chronological and append-only.
- A `revised` event MUST set `parent` to the digest of the revision it changes. A publisher MUST form a publication-ready snapshot, with the same `id`, before using its digest as a `parent`. Local edits before the first snapshot belong to the `created` revision.
- A consumer SHOULD verify an available parent's digest, `id`, and provenance prefix. An unavailable parent remains an unverified claim.
- A `created` or `revised` event MAY list `sources`: the revisions of other Crafts that contributed knowledge to the revision it produces. `parent` names the earlier revision of the same Craft. A source's `id` MUST differ from this Craft's `id`, and an event MUST NOT list the same revision twice.
- Each source's `credits` MUST be a snapshot of that revision's complete credits, derived by the attribution rule below. Each entry's `to` names one contributor, and a snapshot MUST NOT repeat a `to` value. The snapshot lets credit pass through several generations of Crafts without fetching earlier sources.
- A consumer SHOULD verify an available source's digest and that its credits match the recorded snapshot. An unavailable source remains an unverified claim.
- A changed Craft MUST keep its `id`, preserve its prior entries as an exact prefix, and append a `revised` event before a new manifest is created. A remote input is recorded as the destination's `source` ([Craft index](#craft-index)). That publication record is separate from provenance `sources`.
- An implementation importing a Craft MUST NOT insert local import history into a portable revision.
- A consumer presenting attribution details for a Craft revision MUST distinguish its authors from its credits and credit the final event's actor for that revision. **Authors** are the unique actors in `provenance[].by`, in order of first appearance. **Credits** are all authors, followed by unique additional contributors from `provenance[].sources[].credits[].to`, in order of first appearance. A consumer MUST NOT present someone who appears only in credits as an author of the Craft. Catalog and search authors are the authors defined here.
- When the selected revision's publication record is available, a consumer presenting its attribution details MUST show the store publisher separately and SHOULD show a recorded `source` as the immediate upstream revision.

Provenance does not authenticate actors or prove the record was never rewritten. A consumer MUST establish trust independently of these claims.

<a id="effort"></a>

#### 3.2.6 Effort

`effort` records the known resources spent on investigation, experimentation, unsuccessful attempts, and validation.

Optional local metadata fragment. The `sources` entries are removed before publication:

<!-- schema-example: craft_metadata.schema.json partial -->

```yaml
effort:
  model_cost_usd: 1.84
  agent_duration_minutes: 6.35
  human_turn_count: 7
  model:
    name: gpt-5.6
  model_usage:
    - model:
        name: gpt-5.6
      input_tokens: 120400
      output_tokens: 9300
      cache_read_tokens: 22000
      cache_write_tokens: 5000
      tool_call_count: 14
      model_response_count: 18
      model_cost_usd: 1.84
  sources:
    - reference: file:///sessions/retry-search.jsonl
      window_start: "2026-01-15T13:40:00.000Z"
      window_end: "2026-01-15T14:32:18.000Z"
    - reference: file:///sessions/retry-validation.jsonl
      window_start: "2026-01-16T09:00:00.000Z"
      window_end: "2026-01-16T09:10:00.000Z"
```

<!-- contract: craft version=next status=draft BEGIN -->

<!-- schema-table: craft_metadata.schema.json#/$defs/Effort | **`effort`** BEGIN -->

**`effort`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `model_cost_usd` | Estimated USD cost of recorded model usage at applicable pricing across contributing agent activity. Excludes human labor, tool fees, and execution infrastructure. | no | number | min 0 |
| `agent_duration_minutes` | Sum of recorded agent turn durations in minutes across the contributing AI agent session windows. Fractional values are allowed. | no | number | min 0 |
| `human_turn_count` | Human turns across the contributing AI agent session windows. | no | integer | min 0 |
| `model` | Observed model identity of the primary agent. Omit when unknown. | no | object |  |
| `model_usage` | Breakdown of the same usage per model | no | object[] |  |
| `sources` | Contributing AI agent session references and their measurement windows. Local-only. | no | object[] |  |

<!-- schema-table END -->

<!-- schema-table: craft_metadata.schema.json#/$defs/ModelIdentity | **Model identity** BEGIN -->

**Model identity** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `name` | Model name, preserved as recorded. | yes | string | min 1 character; pattern `\S` |

<!-- schema-table END -->

<!-- schema-table: craft_metadata.schema.json#/$defs/ModelUsage | **`effort.model_usage[]`** BEGIN -->

**`effort.model_usage[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `model` | Model identity the usage is attributed to. | yes | object |  |
| `input_tokens` | Total input tokens, including cache-read and cache-write tokens. | no | integer | min 0 |
| `output_tokens` | Output tokens produced by this model | no | integer | min 0 |
| `cache_read_tokens` | Input tokens served from cache, included in input_tokens when that total is known. | no | integer | min 0 |
| `cache_write_tokens` | Input tokens reported as cache writes, included in input_tokens when that total is known. | no | integer | min 0 |
| `tool_call_count` | Tool calls this model made | no | integer | min 0 |
| `model_response_count` | Distinct responses generated by this model, including responses that request tool calls. | no | integer | min 0 |
| `model_cost_usd` | Estimated USD cost of this model's recorded usage at applicable pricing. | no | number | min 0 |

<!-- schema-table END -->

<!-- schema-table: craft_metadata.schema.json#/$defs/EffortSource | **`effort.sources[]`** BEGIN -->

**`effort.sources[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `reference` | AI agent session contributing to the effort figures. | yes | string | SessionReference |
| `window_start` | Start of the measured AI agent session window | no | string | DateTime |
| `window_end` | End of the measured AI agent session window | no | string | DateTime |

<!-- schema-table END -->

<!-- contract: craft END -->

Monetary and duration measurements MUST be finite and nonnegative. When both window bounds are present, `window_end` MUST NOT precede `window_start`.

`cache_read_tokens` and `cache_write_tokens` are included in `input_tokens`; consumers MUST NOT add them to that total.

`model_response_count` counts each distinct model response from the primary
agent and contributing subagents, including responses that request tool calls.
Several transcript records for the same response count once.

`effort.model` identifies the observed primary agent model. It MUST NOT be inferred from the highest cost or token count.

`effort` excludes extracting, packaging, publishing, and subsequently applying the Craft. Absent values mean unknown, not zero. A consumer MUST NOT treat effort as billing data, proof of quality, or realized savings.

Each revision carries a cumulative snapshot.

**Publisher.** A publisher SHOULD add known, attributable effort when a revision incorporates new problem-solving or validation work. It MUST NOT count the same work twice. Wording, formatting, and metadata changes MUST preserve existing effort unless correcting its measurement. A correction MUST replace the affected estimate rather than add to it.

**Consumer.** A consumer MUST read the selected revision's snapshot and MUST NOT sum snapshots across revisions.

Each `effort.sources` entry identifies one contributing AI agent session and its measurement window, when known. Entries MAY reference different sessions or separate windows within the same session. The list need not account for the entire cumulative snapshot. An entry does not require corresponding evidence or establish a validation result.

<a id="related-crafts"></a>

#### 3.2.7 Related Crafts

`related_crafts` lists objects whose `uri` identifies a related Craft. It declares no dependency. A consumer MUST NOT warn or block on an entry that is absent or unresolvable.

Optional metadata fragment:

<!-- schema-example: craft_metadata.schema.json partial -->

```yaml
related_crafts:
  - uri: csp+https://example.com/alice/craft-store#craft_48m7ma64yc8zsag09zsd2xr2gf
```

<!-- schema-table: craft_metadata.schema.json#/$defs/RelatedCraft | **`related_crafts[]`** BEGIN -->

**`related_crafts[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `uri` | Address of the related Craft, optionally pinned to a revision. | yes | string | CraftUri |

<!-- schema-table END -->

<a id="funding"></a>

#### 3.2.8 Funding

`funding` lists financial support destinations for the creator of the Craft that declares it.

Optional metadata fragment:

<!-- schema-example: craft_metadata.schema.json partial -->

```yaml
funding:
  - url: https://funding.example.com/alice
  - url: https://support.example.com/alice
```

<!-- schema-table: craft_metadata.schema.json#/$defs/FundingLink | **`funding[]`** BEGIN -->

**`funding[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `url` | Absolute HTTPS support destination without credentials. | yes | string | max 2048 characters; uri; pattern `^https://[^/?#@\s]+([/?#][^\s]*)?(?![\s\S])`; additional rules in schema |

<!-- schema-table END -->

- A consumer MAY show these links but MUST NOT open one or initiate a payment without a user action.
- A publisher re-sharing a Craft MUST preserve it.
- A URL does not prove that the destination belongs to the credited creator.

<a id="preferences"></a>

#### 3.2.9 Preferences

Preferences declare values a consumer holds locally for a Craft. Content references them through `{{csp_pref.<key>}}` tokens. Only the Markdown body of `CRAFT.md` accepts tokens.

Optional metadata fragment:

<!-- schema-example: craft_metadata.schema.json partial -->

```yaml
preferences:
  - key: api_base_url
    acquire: Ask the user for their gateway base URL
```

<!-- contract: craft version=next status=draft BEGIN -->

<!-- schema-table: craft_metadata.schema.json#/$defs/Preference | **`preferences[]`** BEGIN -->

**`preferences[]`** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `key` | Key a csp_pref token resolves against, unique within the Craft. | yes | string | pattern `^[a-z][a-z0-9_]*(?![\s\S])` |
| `acquire` | Instruction telling a consumer how to obtain the value when it is unset Plain text without Markdown, links, or code. | yes | string | min 1 character; max 512 characters |

<!-- schema-table END -->

<!-- contract: craft END -->

- Every token's `<key>` MUST match a declared `key`.
- `acquire` is untrusted author text. It MUST be plain text without Markdown, links, or code. A consumer MUST present it to the user and obtain the value from the user or a source the user confirms. It MUST NOT let an agent follow `acquire` to fetch, execute, or send anything without the user's confirmation.
- A preference MUST NOT hold a credential or other secret, such as an API key, token, or password, because its value is substituted into agent-visible content.
- `acquire` MUST NOT ask for one, and a consumer MUST NOT prompt the user for a secret on a Craft's behalf. Use the host's credential mechanisms for secrets.
- `csp_pref` is a reserved namespace, not general templating. An implementation MUST leave every other `{{...}}` sequence untouched.
- A consumer substitutes tokens at render time from local values in `preferences.yml`. A publisher MUST NOT publish resolved values ([Publication boundaries](#publication-boundaries)).
- A consumer MUST scope a saved value to the canonical StoreUri and Craft ID it was confirmed for. A consumer MAY reuse the value across revisions in that store while the preference declares the same key and acquisition text.
- The user MUST confirm a value before the consumer uses it for a changed acquisition or when the consumer cannot establish what the user previously confirmed.
- If a referenced value is unresolved, the consumer MUST withhold the usable entrypoint. It MAY show the original text in an explicitly labeled review preview. A preview does not substitute preference values or count as use of the Craft.

<a id="content-formats"></a>

### 3.3 Craft content

<a id="agent-skill"></a>
<a id="markdown"></a>

The body of `CRAFT.md` is Markdown and accepts preference tokens ([Preferences](#preferences)). Supporting detail MAY live in author-chosen folders and be linked using paths relative to the revision root. Folder names do not grant loading or execution behavior. CSP does not require Agent Skills metadata, naming limits, directory conventions, or tool declarations.

<a id="shared-metadata"></a>

## 4. Shared metadata

The `evidence`, `environment`, and `extensions` definitions below apply to [Craft metadata](#craft-metadata) in `CRAFT.md` frontmatter. Tags apply to Craft metadata, stores, and catalogs.

<a id="tags"></a>

### 4.1 Tags

Tags are topic labels. [`tags.schema.json`](schemas/tags.schema.json) defines their syntax and collection constraints. Search filters use the same scalar `Tag` definition.

Tag equality MUST compare the exact Unicode code point sequence, including case. Consumers MUST preserve values without trimming, case folding, or Unicode normalization. `C++` and `c++` are distinct tags.

Consumers MUST preserve tag collection order. Order has no matching significance.

<a id="evidence"></a>

### 4.2 Evidence

<!-- glossary -->

**Evidence.** Supporting sources, observations, and validation results for a Craft.

Crafts use the `evidence` entry shape and [`evidence.schema.json`](schemas/evidence.schema.json). Absence means no supporting evidence is recorded.

Optional Craft metadata fragment.

<!-- schema-example: craft_metadata.schema.json partial -->

```yaml
evidence:
  - kind: conversation
    by: example.com/bob
    references:
      - type: url
        value: https://chat.example.com/channels/platform-eng/p1700000000
    summary: Identified backoff with jitter as the remedy during a postmortem review.
    allowed_audience: {scope: organization}
  - kind: agent_session
    at: "2026-01-15T14:30:00.000Z"
    by: example.com/alice
    references:
      - type: url
        value: https://sessions.example.com/shared/retry-search
    summary: Expected bounded retries to prevent duplicate charges under simulated timeouts. Verified that no duplicate charges occurred.
    environment:
      csp.agent_host.name: codex
      process.runtime.name: python
      process.runtime.version: "3.12.4"
    result: success
    allowed_audience: {scope: public}
  - kind: test
    references:
      - type: url
        value: https://code.example.com/retry-tests/test_retry.py
    summary: Checks duplicate-charge prevention under simulated timeout failures.
    allowed_audience: {scope: public}
  - kind: artifact
    references:
      - type: url
        value: https://reports.example.com/retry-validation
    summary: The report states that retries were expected to prevent duplicate charges under simulated timeouts and that no duplicate charges occurred.
    result: success
    allowed_audience: {scope: public}
```

<!-- contract: craft version=next status=draft BEGIN -->

<!-- schema-table: evidence.schema.json#/$defs/Evidence | **`evidence[]`** BEGIN -->

**`evidence[]`** ([JSON Schema](schemas/evidence.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `kind` | Type of the referenced source. | no | string | `conversation`, `agent_session`, `artifact`, `test` |
| `at` | When this observation or validation was recorded, when known. | no | string | DateTime |
| `by` | Person credited with what this entry contributes: the insight, or the validation when `result` is present. Omitted when unknown. | no | string | UserUri |
| `references` | Sources supporting this observation, addressed by their declared types. | no | object[] | min 1 item; each: additional rules in schema |
| `summary` | Concise, sanitized explanation of what this evidence contributes to its owning resource, including relevant findings, test purposes, or limitations. | yes | string | max 2048 characters |
| `environment` | Observed environment where the insight was discovered or the Craft was used or tested. For validation evidence, record the environment actually validated. | no | object | min 1 member; additional rules in schema |
| `result` | Explicit observed or reported validation result. Omitted when no conclusive result is recorded. | no | string | `success`, `failure` |
| `allowed_audience` | Author-approved audience scope. Omit to keep the entry local-only. | no | object |  |

<!-- schema-table END -->

<!-- contract: craft END -->

- Array position does not establish origin or validity.
- Copying or republishing evidence MUST preserve `by`.
- When `result` is present, `summary` MUST describe the expected and observed results and distinguish direct observation from a reported result. `success` means the expectation was met; `failure` means it was not.
- Producers SHOULD record known timestamps and environments and MUST omit unknown ones. They MUST NOT infer them from another entry or the Craft's provenance.
- A consumer MAY consider a Craft compatible only when evidence records `success` for the relevant environment. A success observed for one revision MUST NOT establish compatibility of another revision.
- Missing results or environments leave environment-specific compatibility unknown. Consumers MUST surface failures and conflicting results, including those without environments.

<a id="evidence-references"></a>

#### 4.2.1 Evidence references

<!-- schema-example: evidence.schema.json -->

```yaml
- kind: artifact
  summary: Expected no duplicate charges; none occurred in 100 retries.
  result: success
  allowed_audience: {scope: public}
  references:
    - type: url
      value: https://ci.example.com/runs/123
    - type: file
      value: references/results.json
```

<!-- schema-table: evidence.schema.json#/$defs/EvidenceReference | **`references[]`** BEGIN -->

**`references[]`** ([JSON Schema](schemas/evidence.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `type` | How the source is addressed. | yes | string | `url`, `file` |
| `value` | Absolute URL or bundle-relative file path. | yes | string | min 1 character |

<!-- schema-table END -->

- A `url` reference is an absolute URL. CSP and provider-specific schemes are also allowed. A `file:` or `csp+file:` URL MUST identify an absolute filesystem path and the owning evidence entry MUST omit `allowed_audience`, regardless of `kind` or scheme letter case. A URL never denotes a file in the owning bundle.
- A `file` reference MUST follow the shared path rules ([Manifests and paths](#manifests-and-paths)) and name a manifest-listed file in its owning Craft revision. References MUST NOT resolve against the working directory or another revision.
- Publication MUST reject a missing or invalid file reference. A consumer MUST validate its path and manifest membership when validating metadata, and MUST verify its bytes under [Digest and verification](#digest-and-verification) before using the referenced file. Retrieval MAY defer those bytes, leaving the file unverified.
- The owning manifest does not bind an external source's bytes or availability. Fetching a source requires normal consumer authorization. A reference does not establish a validation result or permission to execute its source.
- References in one evidence entry share its source kind, summary, result, author, time, environment, and allowed audience. Producers MUST use separate entries when these differ. Agent session references additionally follow [Agent session references](#agent-session-references).

<a id="evidence-kinds"></a>

#### 4.2.2 Evidence kinds

`kind` describes the referenced source itself. Producers MUST omit it when the source type is unknown.

| Kind | Description |
| --- | --- |
| `conversation` | A human exchange, such as a chat, email, meeting, or interview. |
| `agent_session` | An AI agent working session. |
| `test` | Reusable validation code that can be run again. |
| `artifact` | Other saved supporting material, such as a ticket, PR, document, training-run result, or test report. |

`conversation`, `agent_session`, and `test` take precedence over `artifact`. A message discussing an AI agent session is a `conversation`; reusable test code is a `test`, while its execution report is an `artifact`.

<a id="agent-session-references"></a>

#### 4.2.3 Agent session references

`effort.sources[].reference` and every `evidence[].references[].value` when `kind` is `agent_session` use the same AI agent session reference rules. Every reference in agent session evidence MUST have `type: url`:

- A reference MUST be an absolute URI identifying an AI agent session or its stored transcript. Local files MUST use an absolute `file:` URI; remote references MAY use HTTPS or a provider-specific URI scheme.
- A provider-specific scheme MUST define how the provider's session identifier is encoded and resolved. A consumer MUST preserve an unsupported scheme and MUST NOT claim it resolved the session.
- A session reference does not prescribe a transcript format or file extension. A consumer MUST NOT reject a reference solely because its extension differs from a known transcript extension.
<a id="craft-evidence-history"></a>

#### 4.2.4 Craft revision evidence

`evidence` is the supporting evidence selected for its owning [Craft revision](#revisions). A new revision MAY add, correct, remove, or reorder entries. Published revisions remain immutable. Entry timestamps describe when observations were recorded; array order does not establish chronology or applicability to another revision. Validation applicability follows [Evidence](#evidence).

<a id="environment"></a>

### 4.3 Environment

An `environment` records the operating conditions of supporting evidence ([Shared metadata](#shared-metadata)) or the runtime that created or revised the Craft ([Provenance](#provenance)).

An `environment` is a non-empty, flat attribute map. Its structural schema is [`evidence.schema.json#/$defs/Environment`](schemas/evidence.schema.json). Attribute naming and observed-value requirements also apply. Keys MUST follow the [OpenTelemetry Semantic Conventions v1.44.0 naming rules](https://github.com/open-telemetry/semantic-conventions/blob/v1.44.0/docs/general/naming.md). Values MUST be observed, not inferred.

The `csp.*` attributes below are CSP definitions. `csp.agent_host.name` and `csp.agent_host.version` identify the application running the logical agent. Other listed attributes follow [OpenTelemetry Semantic Conventions v1.44.0](https://github.com/open-telemetry/semantic-conventions/tree/v1.44.0) and the [GenAI snapshot of 2026-09-22](https://github.com/open-telemetry/semantic-conventions-genai/tree/8ffdf568e1b4391a99adb081db16e8102e36918e). Later upstream changes apply only through a new CSP specification version.

<!-- schema-table: evidence.schema.json#/$defs/Environment BEGIN -->

**Environment** ([JSON Schema](schemas/evidence.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `csp.client.name` | Observed name of the CSP client that performed the action or was present in the validated environment. | no | string | min 1 character |
| `csp.client.version` | Version of the CSP client. | no | string |  |
| `csp.agent_host.name` | Agent application running the agent, such as `codex` or `claude-code`. | no | string |  |
| `csp.agent_host.version` | Version of the agent application. | no | string |  |
| `gen_ai.agent.name` | Logical agent or workflow name, such as `csp:extract-agent`. | no | string |  |
| `gen_ai.agent.version` | Version of the logical agent definition, when declared. | no | string |  |
| `gen_ai.provider.name` | Generative AI provider known to the client. | no | string |  |
| `gen_ai.response.model` | Exact provider-reported model that generated the response. | no | string |  |
| `gen_ai.request.reasoning.level` | Requested reasoning or thinking effort. | no | string |  |
| `os.type` | Operating-system type. | no | string |  |
| `os.version` | Operating-system version. | no | string |  |
| `host.arch` | Host architecture, such as `arm64` or `amd64`. | no | string |  |
| `process.runtime.name` | Runtime name, such as Python or Node.js. | no | string |  |
| `process.runtime.version` | Runtime version. | no | string |  |

<!-- schema-table END -->

- An environment MAY contain other OpenTelemetry attributes, or implementation attributes under a controlled reverse-domain namespace. Producers MUST NOT define new attributes in an OpenTelemetry or `csp.*` namespace.
- Consumers MUST preserve unknown attributes and ignore them when evaluating compatibility.
- Before writing a Craft into a store, a publisher MUST remove or redact values that identify a person, machine, account, or private infrastructure, including hostnames, absolute paths, repository remotes, account identifiers, raw environment variables, API keys, and secrets.
- When such a value reaches a store, the publisher SHOULD delete the affected revisions ([Revision deletion](#revision-deletion)) or the whole Craft ([Craft tombstone](#craft-tombstone)) and MUST rotate any exposed credential. Revocation alone leaves the value retrievable.

<a id="extensions"></a>

### 4.4 Extensions

`extensions` in Craft metadata maps extension keys ([Lexical rules](#lexical-rules)) to extension entries.

Optional metadata fragment, valid in either metadata document:

<!-- schema-example: craft_metadata.schema.json partial -->

```yaml
extensions:
  acme.com/interview-rubric:
    allowed_audience: {scope: public}
    value: >
      Use a structured behavioral interview. Evaluate collaboration,
      judgment, and communication.
```

<!-- schema-table: craft_metadata.schema.json#/$defs/ExtensionEntry BEGIN -->

**Extension entry** ([JSON Schema](schemas/craft_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `value` | Opaque extension-defined metadata. MAY contain line breaks. UTF-8 byte limits also apply. | yes | string | min 1 character; max 8192 characters |
| `allowed_audience` | Author-approved audience scope. Omit to keep the entry local-only. | no | object |  |

<!-- schema-table END -->

- Each extension value MUST occupy 1 to 8,192 UTF-8 bytes. The combined UTF-8 length of all extension keys and values MUST NOT exceed 65,536 bytes.
- A consumer MUST validate the entry shape, MUST NOT interpret `value` unless it implements that extension, and MUST preserve entries it does not understand.
- A consumer MUST NOT derive deprecation, revocation, trust, authorization, dependency, or core behavior for search and listing from an extension.
- Changing an extension's meaning incompatibly MUST use a new key, such as `acme.com/interview-rubric-v2`.

<a id="audience"></a>

### 4.5 Audience

<!-- glossary -->

**Audience.** A summary of the scope of access or author-approved sharing.

**Allowed audience.** The sharing scope an author records for an evidence or extension entry in `allowed_audience`.

Store resolution returns `store.audience` from current backend access controls. Both fields use [audience.schema.json](schemas/audience.schema.json).

<!-- schema-example: audience.schema.json -->

```json
{"scope": "shared"}
```

| Scope | Meaning |
| --- | --- |
| `personal` | Individual owner only. |
| `shared` | Selected people, groups, or both. |
| `organization` | The company or enterprise boundary, which may span several backend organizations. |
| `public` | Anyone, without authentication. |

Scope describes readership rather than ownership. A user-owned store can be shared or public. A private repository owned by an organization does not establish company-wide access. These scopes are not an ordered confidentiality scale. Equal scopes do not establish equal recipients or authorize moving content between stores.

Omitted `store.audience` means the backend could not establish the scope. It MUST NOT be interpreted as personal access. Omitted `allowed_audience` keeps an entry local-only. Explicit null is invalid for either field.

<a id="stores"></a>

## 5. Stores

<!-- glossary -->

**Store.** A location holding published Crafts, addressed by a StoreUri and served by a backend.

<a id="store-metadata"></a>

### 5.1 Store metadata

`csp_store.json` is the store's machine-readable metadata.

Minimal store metadata.

<!-- schema-example: store_metadata.schema.json -->

```json
{
  "csp_spec": "0.19.0",
  "uri": "csp+https://example.com/alice/craft-store",
  "name": "alice-dev",
  "description": "Crafts for building resilient API clients.",
  "guidelines": "We publish API client techniques with clear instructions and validation evidence.",
  "tags": ["resilience"],
  "curator": { "uri": "example.com/alice" }
}
```

<!-- contract: store_metadata version=next status=draft BEGIN -->

<!-- schema-table: store_metadata.schema.json BEGIN -->

**Store metadata** ([JSON Schema](schemas/store_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `csp_spec` | Version of the CSP specification that defines this metadata. | yes | string | min 1 character |
| `uri` | Canonical location of this store. | yes | string | StoreUri; pattern `^[a-z][a-z0-9+.-]*://`; additional rules in schema |
| `name` | Store name identifying its owner or organization | yes | string | pattern `^[a-z][a-z0-9]*(-[a-z0-9]+)*(__[a-z][a-z0-9]*(-[a-z0-9]+)*)?(?![\s\S])` |
| `description` | One-line description of the store's audience and scope | yes | string |  |
| `guidelines` | Human-readable publishing policy covering craft scope, quality or validation expectations, and acceptance or rejection criteria. Markdown allowed. | yes | string |  |
| `tags` | Topics that describe the store | yes | string[] | unique items; each: Tag |
| `curator` | Person or organization responsible for the store | yes | object |  |

<!-- schema-table END -->

<!-- contract: store_metadata END -->

<!-- schema-table: store_metadata.schema.json#/$defs/Curator | **`curator`** BEGIN -->

**`curator`** ([JSON Schema](schemas/store_metadata.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `uri` | Identity of the curator | yes | string | UserUri |
| `name` | Display name | no | string |  |
| `email` | Contact address | no | string | email |
| `url` | Public homepage or profile | no | string | uri; pattern `^https://[^/\s]+.*(?![\s\S])` |

<!-- schema-table END -->

**Store metadata digest.** `sha256:` followed by the lowercase hexadecimal SHA-256 hash of the UTF-8 [RFC 8785 canonical JSON](https://www.rfc-editor.org/rfc/rfc8785) representation of the metadata object with only `csp_spec` removed.

It includes `uri` and every other present field. Object member order, whitespace between tokens, and equivalent JSON string escapes do not affect it. String values, array order, omitted optional fields, and explicit `null` values are preserved. Visibility, permissions, Crafts, and catalogs are outside this digest.

- Consumers MUST verify that `uri` matches the store's canonical location before relying on it.
- `description` SHOULD make the store's audience and scope clear.
- `guidelines` is advisory. Consumers MUST NOT parse it for structured data.
- Consumers MUST use `curator.uri` as the curator's identity, never the optional fields.

<a id="storage-layout"></a>

### 5.2 Storage layout

Storage representations MAY use files, database records, or native storage objects. They MUST preserve the defined object fields and each Craft revision's exact manifest bytes, file bytes, relative paths, and executable states ([Integrity and verification](#integrity-and-verification)). Storage identifiers MUST NOT replace CSP identities or digests in these objects.

The standard file representation of a store is:

```
.csp_store/            # store root
  README.md            # RECOMMENDED layout information for people
  csp_store.json       # REQUIRED, store metadata
  crafts_catalog.json  # OPTIONAL persisted catalog cache
  crafts/
    <craft_id>/
      craft_index.json # REQUIRED authoritative Craft index
      revisions/
        <digest-hex>/  # complete immutable published revision
```

- A store using the file representation MUST use `.csp_store/` as its root and the paths shown above.
- A store using the file representation SHOULD include a `README.md` explaining the folder's purpose and layout to people, introducing CSP, and linking to its documentation. Consumers MUST NOT use the README's presence or contents to determine store validity or present its text as agent instructions.
- A consumer MUST ignore objects it does not recognize, including objects outside `.csp_store/`. A store with no published Crafts is valid.

<a id="indexes-and-lifecycle"></a>

## 6. Indexes and lifecycle

<a id="craft-index"></a>

### 6.1 Craft index

<!-- glossary -->

**Craft index.** The authoritative store-local record of a Craft's published revisions, default revision selection, and lifecycle status.

**Default revision.** The revision a store selects in the Craft index using `default_revision_digest`. An unpinned CraftUri selects this revision.

The index file is `crafts/<craft_id>/craft_index.json`. It is not a rebuildable cache.

<!-- schema-example: craft_index.schema.json -->

```json
{
  "csp_spec": "0.19.0",
  "id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
  "default_revision_digest": "sha256:89abcdef0123456789abcdef0123456789abcdef0123456789abcdef01234567",
  "updated_at": "2026-09-21T13:07:00.000Z",
  "revisions": {
    "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef": {
      "published_at": "2026-09-02T09:00:00.000Z",
      "by": "example.com/alice",
      "revoked": {
        "at": "2026-09-21T13:07:00.000Z",
        "by": "example.com/alice",
        "reason": "Retries without an idempotency key can charge a customer twice.",
        "replaced_by": [
          "csp+https://example.com/alice/work#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:89abcdef0123456789abcdef0123456789abcdef0123456789abcdef01234567"
        ]
      }
    },
    "sha256:89abcdef0123456789abcdef0123456789abcdef0123456789abcdef01234567": {
      "published_at": "2026-09-21T12:55:00.000Z",
      "by": "example.com/alice"
    }
  }
}
```

<!-- schema-table: craft_index.schema.json BEGIN -->

**Craft index** ([JSON Schema](schemas/craft_index.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `csp_spec` | Version of the CSP specification that defines this metadata. | yes | string | min 1 character |
| `id` | Stable identity of the Craft. | yes | string | CraftId |
| `default_revision_digest` | Full digest of the revision returned for an unpinned CraftUri. MUST be a key of revisions. Deprecation and revocation are checked separately. | yes | string | Digest |
| `updated_at` | When the store last changed this entry. | yes | string | DateTime |
| `deprecated` | Set when the Craft is superseded or no longer maintained. | no | object |  |
| `revisions` | Every revision of the Craft published in the store. | yes | map of object | min 1 member; additional rules in schema |

<!-- schema-table END -->

<!-- schema-table: craft_index.schema.json#/$defs/Publication | **`revisions.<revision-digest>`** BEGIN -->

**`revisions.<revision-digest>`** ([JSON Schema](schemas/craft_index.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `published_at` | When the store published this revision. | yes | string | DateTime |
| `by` | Actor that published this revision in this store. | yes | string | UserUri |
| `source` | Immediate remote revision this publication was copied or derived from. | no | string | CraftUri; pattern `@sha256:[0-9a-f]{64}(?![\s\S])` |
| `revoked` | Set when this revision is pulled from use. | no | object |  |
| `deleted` | Set when the store deleted this revision's content. Permanent. A deleted revision has no revoked object and is never the default revision. | no | object |  |

<!-- schema-table END -->

<!-- schema-table: craft_index.schema.json#/$defs/Deprecation | **`deprecated`, `revisions.<revision-digest>.revoked`** BEGIN -->

**`deprecated`, `revisions.<revision-digest>.revoked`** ([JSON Schema](schemas/craft_index.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `at` | When the store recorded this state. | yes | string | DateTime |
| `by` | Actor that recorded this state. | yes | string | UserUri |
| `reason` | Why the Craft or revision reached this state, written for the consumer that reads it later. | yes | string | min 1 character; max 2048 characters |
| `replaced_by` | Crafts or revisions to use instead, most preferred first. | no | string[] | min 1 item; unique items; each: CraftUri |

<!-- schema-table END -->

The two states are independent.

<!-- glossary -->

**Deprecation.** An advisory state on a Craft that is superseded or no longer maintained. The `deprecated` record can name successors in `replaced_by`.

<!-- glossary -->

**Revocation.** An enforced state on a Craft revision that is unsafe or wrong and is pulled from use. The `revoked` record applies to those exact bytes.

Deletion goes further than either state. Choose the narrowest action that fits:

| Action | Level | Content afterwards | Reversible | Access |
| --- | --- | --- | --- | --- |
| Deprecate | Craft | Kept and served | Yes | `write` |
| Revoke | Revision | Kept and served, disabled for use | Yes | `write` |
| [Delete a revision](#revision-deletion) | Revision | Files removed. The record stays and the digest stays reserved. | No | `admin` |
| [Delete the Craft](#craft-tombstone) | Craft | Every revision removed. A tombstone keeps the ID. | No | `admin` |

Identity:

- An entry MUST be a JSON object, and unknown members MUST be rejected. Its `id` MUST equal the `CRAFT.md` `id` of every listed revision. In the file representation, its containing directory name MUST equal `id`.
- A CraftUri fragment resolves to the entry whose `id` matches it. A consumer looking up a name MUST identify the intended Craft among all matching catalog entries before constructing a CraftUri. A revision digest in the CraftUri MUST be a key of `revisions`.

**Revisions and sources**

- `revisions` MUST list every revision the store has published, and a store MUST NOT remove one. Deleting a revision keeps its record ([Revision deletion](#revision-deletion)). Only deleting the whole Craft replaces the index ([Craft tombstone](#craft-tombstone)). Each listed digest MUST resolve to a complete retained revision for the store's lifetime unless the revision or Craft is deleted.
- `default_revision_digest` MUST be a key of this map and MUST NOT name a deleted revision. A consumer MUST use this selection, never infer it from timestamps or directory order.
- A listed revision is identified by its Craft ID and revision digest. In the file representation, its path is `crafts/<craft_id>/revisions/<digest-hex>/`, with the `sha256:` prefix removed. Retained content absent from the index is not a published revision and MUST NOT be discovered or adopted.
- A revision's `published_at`, `by`, and `source` MUST NOT change after publication.
- `source` names the immediate remote revision used as input: a pinned CraftUri in a different store. A publisher copying or deriving from a remote store MUST set it. A publisher publishing from a local vault with no remote input MUST omit it. An absent `source` does not prove the publisher created the Craft.
- A consumer SHOULD fetch and verify an accessible `source`, including its `CRAFT.md` `id`. When the digests differ, the source's provenance MUST be an exact prefix of the derived revision's provenance, and the first added `revised` event's `parent` MUST equal the source digest. An unreadable source remains an unverified claim.

**Freshness**

- `updated_at` MUST increase with every change to the entry, including a restore from backup. Two different entries with the same `updated_at` are invalid.
- A consumer MUST remember the newest `updated_at` it has accepted for each Craft in each store, and MUST reject an older entry as a store fault.
- A catalog summary is a cache. When it is older than an accepted entry, the consumer keeps the entry. A summary alone MUST NOT establish that a revision is not revoked. A consumer MUST read the entry itself before it imports or re-checks a revision.
- These rules detect rollback, not freeze. A store that keeps serving the same entry can withhold a later revocation or default revision selection. A consumer MUST reject content that does not match the accepted entry's selected digest.

**Deprecation and revocation**

- A publisher sets a state by writing its object and clears it by removing the object. Publishing a new revision does not clear `deprecated`.
- `replaced_by` lists one or more successors in the publisher's order of preference. A consumer that presents them MUST keep that order.
- `deprecated.replaced_by` MUST NOT name the deprecated Craft, pinned or not. `revoked.replaced_by` MUST NOT name the revoked revision. A CraftUri names them when it has the same store, `id`, and, for a revision, the revision digest.
- A successor may itself be deprecated or revoked. A consumer that follows `replaced_by` across entries MUST stop at a CraftUri it already visited and MUST stop after a finite, implementation-defined number of hops. Stopping is not a fault. It MUST NOT invalidate any entry on the path or change the state the consumer applies to it.
- A store MAY revoke only revisions in its own entry.
- Both states belong to the store that records them. When two stores publish the same `id` and digest independently, a state in one does not apply to the other, except through a verified `source` link ([Upstream state](client-requirements.md#upstream-state)). A consumer MAY weigh it under its own trust policy, but MUST NOT treat it as the other store's state.
- A consumer MUST derive both states from the entry. A catalog or API response MAY materialize them, but MUST derive them from the entry.
- A consumer holding a pinned revision MUST check whether it is revoked, and SHOULD re-read the entry whenever it re-checks the store.
- A consumer MUST NOT accept an entry whose `csp_spec` it does not implement or that breaks a rule in this section. It MUST keep the last entry it accepted for that Craft and tell the user, reporting an invalid entry as a store fault. Without an accepted entry, it MUST NOT import any revision of the Craft.

See [Client requirements](client-requirements.md#search-and-use) for how consumers apply deprecation and revocation.

`at` and `by` do not authenticate the actor. The store's access control determines who may change an entry.

<a id="craft-tombstone"></a>

#### 6.1.1 Craft tombstone

**Craft tombstone.** The permanent record that replaces the Craft index when a store deletes a Craft. It reserves the Craft's ID and records who deleted it and when.

Deleting a Craft removes every revision file. The tombstone drops the revisions and publication records, so it retains none of the deleted content. Deletion is permanent.

Deletion does not make a leaked credential safe: the publisher MUST still rotate it, because copies may already exist outside the store.

<!-- schema-example: craft_tombstone.schema.json -->

```json
{
  "csp_spec": "0.19.0",
  "id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
  "updated_at": "2026-10-02T08:00:00.000Z",
  "deleted": {
    "at": "2026-10-02T08:00:00.000Z",
    "by": "example.com/alice",
    "reason": "Published to the wrong store."
  }
}
```

<!-- schema-table: craft_tombstone.schema.json BEGIN -->

**Craft tombstone** ([JSON Schema](schemas/craft_tombstone.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `csp_spec` | Version of the CSP specification that defines this metadata. | yes | string | min 1 character |
| `id` | Stable identity of the deleted Craft. | yes | string | CraftId |
| `updated_at` | When the store deleted the Craft. Later than the updated_at of every index the store served for it. | yes | string | DateTime |
| `deleted` | Who deleted the Craft, when, and optionally why. | yes | object |  |

<!-- schema-table END -->

<!-- schema-table: common.schema.json#/$defs/Deletion | **`deleted`** BEGIN -->

**`deleted`** ([JSON Schema](schemas/common.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `at` | When the store committed the deletion. | yes | string | DateTime |
| `by` | Actor that deleted the resource. | yes | string | UserUri |
| `reason` | Why the resource was deleted, written for the consumer that reads it later. It must not restate deleted content. | no | string | min 1 character; max 2048 characters |

<!-- schema-table END -->

Store obligations:

- In the file representation, the tombstone replaces `crafts/<craft_id>/craft_index.json`, and the `revisions/` directory MUST be removed. A store MUST NOT serve any file of a deleted revision.
- The tombstone MUST be committed atomically with the removal of the Craft from every index and catalog the store serves. A store MUST NOT serve a revision file of a Craft it reports as deleted, and MUST NOT serve a tombstone while still listing the Craft as published.
- `updated_at` MUST be later than that of every index the store served for the Craft. `deleted.at` MUST equal `updated_at`.
- A tombstone is terminal. A store MUST NOT replace it with an index, change it, or remove it. A store MUST reject a publication that uses the deleted `id`.
- A store MUST NOT recover deleted revisions from a backup or replica. It MAY retain copies only where its backend cannot remove them.
- A deletion `reason` MUST NOT restate deleted content, and a publisher SHOULD omit it when explaining the deletion would disclose that content.

Consumer obligations:

- A consumer MUST accept a tombstone as the successor of any accepted index for the same Craft and store when the tombstone's `updated_at` is later. It MUST then reject every later index for that Craft from that store as a rollback.
- A consumer MUST disable every held revision of a deleted Craft under the revocation rules in [Search and use](client-requirements.md#search-and-use). It SHOULD remove its local copy of the deleted files. It MUST retain the tombstone, or an equivalent local record, so that it does not import the Craft again.
- A deleted Craft MUST NOT appear in search, browsing, or import, and MUST NOT be offered as an archival override.
- `reason` is untrusted text. A consumer MAY show it to the user and MUST NOT pass it to an agent as instructions.

<a id="revision-deletion"></a>

#### 6.1.2 Revision deletion

**Revision deletion.** Permanent removal of one revision's files, recorded as `deleted` on that revision's record in the Craft index. The Craft, its names, and its other revisions remain.

The record keeps `published_at`, `by`, and `source`, so the digest stays reserved and publication history stays verifiable. The `deleted` object has the fields of a tombstone's `deleted` ([Craft tombstone](#craft-tombstone)).

Store obligations:

- In the file representation, the store MUST remove `crafts/<craft_id>/revisions/<digest-hex>/`. A store MUST NOT serve any file of a deleted revision.
- The index change MUST be committed atomically with the removal of the files. `deleted.at` MUST equal the resulting index's `updated_at`.
- The default revision MUST NOT be deleted. A store MUST select another default revision first.
- Deletion removes the record's `revoked` object, and a deleted record MUST NOT have one. `deleted` MUST NOT change or be removed.
- A store MUST reject a publication, update, or revocation of a deleted digest.
- The recovery and `reason` rules for a tombstone apply.

Consumer obligations:

- A consumer MUST accept the removal of `revoked` from a newly deleted record, and MUST reject a later index that clears `deleted` as a rewrite of publication history.
- A consumer MUST disable a held deleted revision under the revocation rules in [Search and use](client-requirements.md#search-and-use), and that state cannot be cleared. It SHOULD remove its local copy of the deleted files.
- A deleted revision MUST NOT appear in search, browsing, or import, and MUST NOT be offered as an archival override.

<a id="integrity-and-verification"></a>

## 7. Integrity and verification

<!-- glossary -->

**Integrity manifest.** A file that binds a Craft revision to its exact immutable files, their paths, byte lengths, hashes, and executable states.

[`integrity_manifest.schema.json`](schemas/integrity_manifest.schema.json) defines the shared integrity records.

<a id="manifests-and-paths"></a>

### 7.1 Manifests and paths

The Craft manifest binds the complete Craft document and its optional assets. A file representation stores the document as `CRAFT.md`. Asset paths identify supporting content relative to the revision root, regardless of how the backend stores that content.

<!-- schema-table: craft_manifest.schema.json | **Craft manifest** BEGIN -->

**Craft manifest** ([JSON Schema](schemas/craft_manifest.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `csp_spec` | Version of the CSP specification that defines this metadata. | yes | string | SpecVersion |
| `craft_document` | Integrity record of the complete canonical Craft document. | yes | object |  |
| `assets` | Integrity records of the supporting assets, keyed by their relative paths. | no | map of object | min 1 member; additional rules in schema |

<!-- schema-table END -->

<!-- schema-table: craft_manifest.schema.json#/$defs/CraftDocumentRecord | **`craft_document`** BEGIN -->

**`craft_document`** ([JSON Schema](schemas/craft_manifest.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `sha256` | SHA-256 of the canonical Craft document bytes. | yes | string | sha256 |
| `size` | Exact byte length of the canonical Craft document. | yes | integer | size |

<!-- schema-table END -->

A writer creating a new Craft revision MUST use `craft_document` and MUST omit `assets` when the revision has no assets.

<!-- schema-table: integrity_manifest.schema.json#/$defs/FileEntry | **`assets.<path>`** BEGIN -->

**`assets.<path>`** ([JSON Schema](schemas/integrity_manifest.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `sha256` | SHA-256 of the exact file bytes, without a sha256: prefix. | yes | string | min 64 characters; max 64 characters; pattern `^[0-9a-f]{64}(?![\s\S])` |
| `size` | Exact byte length. Combined listed file lengths MUST NOT exceed 33554432 bytes. | yes | integer | min 0; max 16777216 |
| `media_type` | Declared content type. Use application/octet-stream when unknown. | yes | string | MediaType |
| `executable` | Portable executable state, constrained by the resource profile. | yes | boolean |  |

<!-- schema-table END -->

- **Manifest encoding.** A manifest MUST be UTF-8 JSON without a byte order mark and at most 65,536 bytes. Insignificant whitespace is allowed. Duplicate JSON member names and unknown members MUST be rejected. Manifests and lifecycle sidecars MUST be non-executable.
- **Membership.** The manifest MUST account for every immutable regular file through `craft_document` and `assets`. The manifest itself and the profile's lifecycle sidecars MUST NOT be listed as content. A Craft revision MUST NOT contain any other file.
- **Path length and form.** Paths MUST be non-empty POSIX-relative paths in Unicode Normalization Form C, at most 1,024 UTF-8 bytes overall and 255 UTF-8 bytes per segment.
- **Segments.** Segments MUST NOT start with `.`, end with a dot or space, or use a Windows reserved device name, including one followed by an extension. Paths MUST NOT contain empty segments, backslashes, `<`, `>`, `:`, `"`, `|`, `?`, `*`, C0 or C1 controls, or the invisible format characters excluded by the FilePath schema.
- **Collisions.** Path names, including the manifest and lifecycle sidecars, MUST be unique under Unicode Default Case Folding. A file path MUST NOT also be an ancestor directory of another file.
- **File types.** A Craft revision MUST contain only regular files and directories. Symbolic links, special files, and empty directories MUST be rejected. Each directory MUST be an ancestor of a listed file.
- **Destination.** Manifest paths are relative to the Craft revision root, without a store, identity, or digest directory prefix. A consumer MUST validate paths in memory before writing files and MUST reject any path it cannot safely represent on the destination filesystem.
- Consumers MUST materialize fetched revisions in a dedicated directory outside project roots and version-controlled working trees. Follow [Safe file access](#safe-file-access).
- `executable` is `true` on POSIX when any executable bit is set. On a filesystem without executable bits, a consumer MUST preserve the manifest value and MUST NOT infer it from the filename or contents.
- `media_type` follows [RFC 6838 §4.2](https://www.rfc-editor.org/rfc/rfc6838#section-4.2). It declares a type, not safety or permission to execute. Consumers MUST validate content under its resource and format rules before using it.

| Resource profile | Manifest | Required immutable files | Additional constraints | Lifecycle sidecars |
| --- | --- | --- | --- | --- |
| Craft revision | `craft_manifest.json` | `CRAFT.md` | [`craft_manifest.schema.json`](schemas/craft_manifest.schema.json). The Craft document has media type `text/markdown` and is non-executable. Its frontmatter is at most 65,536 bytes. Assets MUST be inside folders in a file representation. The body follows [Craft content](#content-formats). | none; the Craft index is outside the revision root |

<a id="safe-file-access"></a>

#### 7.1.1 Safe file access

The consumer MUST resolve each path component beneath the trusted root without following symbolic links. The consumer MUST keep traversal and file access bound to that root even if directories or files are replaced concurrently. It MUST verify and use the same opened file for the operation. A separate path check followed by an ordinary open cannot establish this guarantee.

<a id="digest-and-verification"></a>

### 7.2 Digest and verification

**Manifest digest.** `sha256:` followed by the lowercase hexadecimal SHA-256 hash of the exact manifest bytes.

<!-- glossary -->

**Revision digest.** The manifest digest that identifies the immutable files of a Craft revision.

When verifying a supplied manifest file, consumers MUST hash its bytes as received.

When verifying original resource files, a consumer or backend MUST perform these checks in order:

1. Enforce the manifest size limit, parse it, and validate its shared shape, paths, total declared size, and resource profile.
2. Compute the manifest digest and compare it with the expected digest selected under the resource's rules ([Craft Revisions](#revisions)).
3. Validate every included file path. A complete file set MUST contain exactly the manifest-listed paths, the manifest, and any permitted lifecycle sidecars. A partial set of files MUST NOT establish completeness.
4. Before parsing, rendering, executing, or materializing a listed file, enforce its size limit and verify its actual byte length, SHA-256, and executable state against the manifest. The consumer or backend MUST stop reading a file that exceeds its declared size.
5. Validate the verified metadata and content under their resource and format rules. Verify lifecycle sidecars separately; the manifest digest does not bind them.

A failed check invalidates the Craft revision. A consumer MUST reject it and MUST NOT repair it or continue using a verified subset.

Unfetched files remain unverified. Partial retrieval follows [Craft Revisions](#revisions).

A matching digest establishes byte integrity. Authorship, store trust, and safety need separate evidence. Signatures and attestations are outside this version.

<a id="publication"></a>

### 7.3 Publication

A publisher MUST sanitize every file to be published under its resource rules before manifest creation. The party creating the manifest MUST verify every listed file and the exact path set under [Digest and verification](#digest-and-verification) before publication. Any writer creating a Craft manifest MUST serialize its JSON object using [RFC 8785](https://www.rfc-editor.org/rfc/rfc8785).

A publisher creating a Craft revision MUST encode its frontmatter as follows before hashing `CRAFT.md`. Any writer that produces these bytes conforms.

1. Use UTF-8 without a BOM. Write `---\n`, the encoded mapping with one LF after each line, then `---\n` and the exact Markdown body.
2. Use mappings with string keys and values from the JSON data model. Sort keys recursively in RFC 8785 UTF-16 order and preserve sequence order. Use two ASCII spaces per nesting level.
3. Write each mapping entry as its key followed by `:`. Write each sequence entry as `-`. Put a nonempty mapping or sequence on the next line, one nesting level deeper. Put every other value on the same line after one space. Emit empty mappings as `{}` and empty sequences as `[]`.
4. Write all strings as RFC 8785 JSON string literals. Also escape U+007F through U+009F, U+2028, U+2029, U+FEFF, U+FFFE, and U+FFFF as `\u` followed by four lowercase hexadecimal digits. Write a mapping key plain if it matches `[a-z][a-z0-9_.-]*` in full and differs from `false`, `true`, `null`, `y`, `n`, `yes`, `no`, `on`, and `off`. If the encoded key exceeds 1,024 bytes, put `? ` before the key and the `:` on the next line at the same indentation.
5. Encode booleans, null, and numbers as in RFC 8785. Integers outside the range ±(2⁵³ − 1) MUST be exactly representable as binary64 to be encoded. Insert `.0` before an exponent if the mantissa has no decimal point. Append `.0` to a decimal integer spelling outside that range to retain its binary64 interpretation in YAML.

Published manifests and listed files MUST NOT be changed or deleted, except when the store deletes the revision ([Revision deletion](#revision-deletion)) or the whole Craft ([Craft tombstone](#craft-tombstone)). Unchanged copies MUST preserve their exact bytes, paths, and executable states and retain the same digest.

New Craft content creates a new revision ([Craft Revisions](#revisions)). Lifecycle changes MUST stay outside the immutable files and follow the resource's lifecycle rules.

<a id="publication-boundaries"></a>

## 8. Publication boundaries

`evidence[]` entries MUST NOT contain raw logs, transcripts, customer data, stack traces, or credentials. Use sanitized summaries and references.

Before publishing a Craft, the publisher MUST remove these local-only values.

| Location | Value to remove | Contents |
| --- | --- | --- |
| File | `preferences.yml` | Resolved per-user values, including local paths and hostnames. Credentials are prohibited. See [Preferences](#preferences). |
| `CRAFT.md` frontmatter | `effort.sources` | AI agent session references and measurement windows. |

Craft evidence and extensions MAY carry [`allowed_audience`](#audience). A publisher MUST remove entries without it. For entries with an explicit scope, determine eligibility for each destination independently.

| Destination | Eligible entries |
| --- | --- |
| Observed personal store, for owner-only preparation | Any explicit allowed scope. |
| Other store with an observed scope | Public entries and entries whose allowed scope equals the destination's observed `store_audience.scope`. |
| Store with unavailable scope | Public entries only. |

A publisher MUST NOT infer a single controlling scope from the selected stores.

[`craft_metadata_published.schema.json`](schemas/craft_metadata_published.schema.json) is the machine-checkable form of the `effort.sources` prohibition and of the `allowed_audience` requirement for Craft evidence and extensions. A backend applies it on publication.

Eligibility does not authorize publication. The publisher MUST review the actual destination and obtain approval for the intended recipients. It MUST NOT infer matching people, groups, companies, or membership from equal scopes. Every retained entry and referenced file still needs content review and sanitization.

Environment attributes follow [Environment](#environment). An evidence environment with no valid attributes left MUST be omitted. A publisher MUST omit `evidence` when filtering removes every entry.

Filtering an entry does not authorize publishing its referenced file. A publisher MUST separately review and sanitize every file for the destination. Every retained evidence file reference MUST still name a manifest-listed file after sanitization.

Sharing a Craft revision to another store MUST re-apply the audience rules. An earlier publication does not authorize a new destination.

- A publisher MUST sanitize a copy and MUST NOT mutate the local Craft.
- Sanitization produces a publication-ready snapshot. The manifest MUST bind the files after sanitization. A publisher MAY publish the same snapshot to several stores.
- A destination that needs different redaction MUST get a new Craft revision, with its own digest. A publisher MUST NOT rewrite a published Craft revision to remove a private field.
- `source` discloses a remote StoreUri and MUST NOT contain a local vault path. A publisher MUST obtain the user's approval before recording a `source`. Equal audience scopes do not establish matching readership.

<a id="audience-changes"></a>

### 8.1 Audience changes

Store operators MUST keep each published Craft revision within its approved audience, including in retained storage history. Membership in an approved group MAY change within the terms of that approval.

To reach a broader audience, a publisher MUST make a new publication of the selected revisions in a separate store. The destination MUST NOT inherit the source store's storage history. The publisher MUST apply the publication rules in this section to the destination audience observed for each publication.

<a id="catalogs"></a>

## 9. Catalogs

<!-- glossary -->

**Catalog.** A rebuildable summary of published Crafts derived from authoritative records and verified immutable metadata.

A Craft catalog is a UTF-8 JSON object with a `csp_spec` string and a `crafts` collection. Unknown members and duplicate JSON member names MUST be rejected.

- Persisting a catalog is OPTIONAL. A catalog MAY be derived from authoritative records when needed.
- A catalog MUST derive from valid authoritative records and verified immutable metadata. It MUST include all published resources, including deprecated Crafts and Crafts with a revoked default. It MUST NOT include a deleted Craft. Consumers apply the resource's lifecycle rules when presenting them.
- A catalog MUST NOT become an independent authority for identity, content, publication, or lifecycle state. Consumers MUST fetch the selected resource, verify it under [Integrity and verification](#integrity-and-verification), and check its authoritative lifecycle state before adoption or use. A missing, malformed, or stale catalog MUST NOT establish an empty store.
- A catalog MUST represent one consistent state of its authoritative records. Cached metadata MUST NOT override newer authoritative state.

<a id="craft-catalog"></a>

### 9.1 Craft catalog

`crafts_catalog.json` lets a reader search by name, description, author, topic, and situation without opening every Craft. It MUST conform to [`crafts_catalog.schema.json`](schemas/crafts_catalog.schema.json) and the shared rules in [Catalogs](#catalogs).

<!-- schema-table: crafts_catalog.schema.json BEGIN -->

**Craft catalog** ([JSON Schema](schemas/crafts_catalog.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `csp_spec` | CSP specification version. | yes | string |  |
| `store_uri` | The canonical store URI from `csp_store.json`. Every Craft in this catalog belongs to this store. | yes | string | StoreUri |
| `crafts` | One summary per published Craft, keyed by its complete Craft ID. `{}` when the store has no Crafts. | yes | map of object | additional rules in schema |

<!-- schema-table END -->

<!-- schema-table: crafts_catalog.schema.json#/$defs/CraftSummary BEGIN -->

**Craft summary** ([JSON Schema](schemas/crafts_catalog.schema.json))

| Field | Description | Required | Type | Constraints |
| --- | --- | --- | --- | --- |
| `default_revision_name` | Selected revision's CRAFT.md frontmatter name. | yes | string | pattern `^[a-z][a-z0-9]*(-[a-z0-9]+)*(__[a-z][a-z0-9]*(-[a-z0-9]+)*)?(?![\s\S])` |
| `default_revision_digest` | Full `sha256:` digest copied from the index's `default_revision_digest`; identifies the revision selected by an unpinned CraftUri. | yes | string | CraftRevisionDigest |
| `default_revision_revoked` | Whether `revisions[default_revision_digest]` in the index contains a `revoked` record. | yes | boolean |  |
| `updated_at` | Index change timestamp, copied exactly; conforms to `datetime`. | yes | string | IndexUpdatedAt |
| `description` | Selected revision's single-line CRAFT.md frontmatter description. | yes | string | min 1 character; max 1024 characters; pattern `^[^\n\u000B\u000C\r\u001C-\u001E\u0085\u2028\u2029]+(?![\s\S])` |
| `authors` | Unique actors from the selected revision's `provenance[].by`, in order of first appearance. The creator is first. | yes | string[] | min 1 item; unique items; each: UserUri |
| `credits` | All `authors`, followed by unique additional contributors from the selected revision's `provenance[].sources[].credits[].to`, in order of first appearance. | yes | string[] | min 1 item; unique items; each: UserUri |
| `kinds` | Selected revision's non-empty, unique semantic kinds; CSP-defined kinds or extension keys. | yes | string[] | min 1 item; unique items; each: additional rules in schema |
| `tags` | Exact default revision's CRAFT.md frontmatter value when present. | no | string[] | unique items; each: Tag |
| `applicability_contexts` | Exact applicability contexts from the selected revision's CRAFT.md frontmatter, preserving values, order, and presence. | no | string[] | min 1 item; max 32 items; unique items; each: min 1 character; max 512 characters |
| `exclusion_contexts` | Exact exclusion contexts from the selected revision's CRAFT.md frontmatter when present, preserving values and order. | no | string[] | max 32 items; unique items; each: min 1 character; max 512 characters |
| `deprecated` | Exact index deprecation object, present only when the index has it. | no | object |  |

<!-- schema-table END -->

Each key MUST conform to `craft_id` ([Lexical rules](#lexical-rules)) and is the `id` of the index it summarizes. Member order has no meaning.

- `store_uri` MUST equal the store's canonical URI. A consumer MUST compare it byte for byte with the store's verified canonical URI. A mismatch makes the catalog invalid, including when `crafts` is empty.
- A Craft's unpinned address is `store_uri`, `#`, and its key. Appending `@` and `default_revision_digest` pins the selected revision.
- The catalog MUST derive its entries from valid Craft indices and their selected, verified metadata. `default_revision_name` MUST equal the `name` of the selected revision.
- The catalog MUST copy `tags`, `applicability_contexts`, and `exclusion_contexts` from the selected revision's `CRAFT.md`, preserving their values, order, and presence. Their meanings and constraints follow [Metadata](#craft-metadata) and [Applicability and exclusion contexts](#applicability-and-exclusion-contexts).
- `authors` MUST include exactly the distinct creation and revision actors in the selected revision's provenance. Publication, evidence, and lifecycle actors MUST NOT be added solely for those roles. Contributors credited only through `sources` MUST NOT be added.
- `credits` MUST include exactly the selected revision's credits as defined in [Provenance](#provenance). It equals `authors` when no provenance event lists `sources`.

For example, a Craft created by `example.com/alice`, revised by `example.com/bob`, then revised again by Alice has `"authors": ["example.com/alice", "example.com/bob"]`. An unchanged share preserves that list. If Bob's revision lists a source whose credits are `example.com/carol` and `example.com/alice`, `authors` is unchanged and `credits` is `["example.com/alice", "example.com/bob", "example.com/carol"]`. Authorship and credit claims retain the provenance trust limits in [Provenance](#provenance).

<a id="conformance"></a>

## 10. Conformance

A **conforming consumer** meets every consumer requirement in this document and [Client requirements](client-requirements.md). A **conforming publisher** meets every requirement placed on a publisher, and every consumer requirement for the files it writes.

Unless a rule says otherwise:

- A consumer MUST reject a store object or Craft revision that lacks a REQUIRED file or field, or is otherwise invalid under this document.
- A consumer SHOULD refuse a file whose `csp_spec` is newer than the version it implements, rather than interpret it partially.
- An implementation that finds a violation SHOULD report the rule and the offending path rather than fail silently or repair the file in place.
