---
id: limitations
title: Known limitations and risks
sidebar_position: 6
---
# Known limitations and risks

**This page is informative, not normative.** It adds no requirements. The
[data model](../spec/data-model.md) and [protocol](../spec/protocol.md) define the contract.
This page applies to the [0.19.0](../README.md).

## Known limitations

<a id="store-audience"></a>

### Store audience

The storage host controls store visibility.

- Every backend enforces access control with its own mechanism
  ([Audience and authorization](../spec/protocol.md#audience-and-authorization)).
- Resolve MAY return `store.audience`, observed from current backend access
  controls. When it is absent, the scope is unknown
  ([Audience](../spec/data-model.md#audience)). Only `public` evidence and extension
  entries are then eligible for publication
  ([Publication boundaries](../spec/data-model.md#publication-boundaries)).
- No operation changes an existing store's audience.
  [`stores/create`](../spec/protocol.md#stores-create) sets a requested scope at
  creation or refuses.
- Operators enforce the [approved audience](../spec/data-model.md#audience-changes)
  at the host.

<a id="store-moves"></a>

### Store moves

These identifiers and fields embed a StoreUri:

| Identifier or field | Definition |
| --- | --- |
| CraftUri | [CraftUri](../spec/data-model.md#craft-uri) |
| Craft index `source` and `replaced_by` | [Craft index](../spec/data-model.md#craft-index) |
| `related_crafts[].uri` | [Related Crafts](../spec/data-model.md#related-crafts) |

A non-canonical spelling costs one extra [Resolve](../spec/protocol.md#stores-resolve)
call to confirm the canonical URI. This confirmation depends on the trusted
backend to distinguish alternate spellings from different stores within its
scope.

A repository transfer or rename changes the store location. Metadata must
name the new location, references to the old StoreUri can break, and trust,
subscriptions, caches, and lifecycle freshness remain keyed to the old
canonical StoreUri.

Mitigation today: a Craft's `id` MUST NOT change across renames, store moves,
or republishes. Cross-store correlation MUST key on `id`
([Craft metadata](../spec/data-model.md#craft-metadata)). A Craft can move by
republishing it in the new store under the same `id`. Unchanged bytes keep the
same revision digest ([Digest and verification](../spec/data-model.md#digest-and-verification)).

What does not move:

| State | Reason |
| --- | --- |
| Lifecycle state (`deprecated`, `revoked`) | It belongs to the store that records it ([Craft index](../spec/data-model.md#craft-index)). |
| Publication history (`published_at`, `by`, `source`) | Each store's Craft index records its own publications. A copy from the old store records the old URI as `source`. |
| Inbound URIs | Other Crafts and consumers keep the old StoreUri. |

Decision: moving a Craft by `id` is the supported path for now.

<a id="opentelemetry-environment-attributes"></a>

### OpenTelemetry environment attributes

CSP's [Environment](../spec/data-model.md#environment) uses OpenTelemetry attribute names
with a restricted value model. It cannot preserve every OpenTelemetry attribute
unchanged. This comparison uses the
[OpenTelemetry specification v1.62.0](https://github.com/open-telemetry/opentelemetry-specification/blob/v1.62.0/specification/common/README.md#anyvalue).
The attribute naming and semantic-convention versions adopted by CSP remain
defined in the data model.

| Attribute feature | CSP Environment | OpenTelemetry v1.62.0 |
| --- | --- | --- |
| Strings and booleans | Supported. | Supported. |
| Numbers | Finite JSON numbers, without a distinct integer-versus-double type tag. | Signed 64-bit integers and doubles, including special floating-point values. |
| Homogeneous scalar arrays | Supported; integers and fractional numbers share the JSON number type. | Supported, with distinct integer and double element types. |
| Nested maps and arrays containing structured or mixed values | Rejected. | Supported. |
| Null values | Rejected. | Supported when the language can represent them. |
| Empty strings and empty scalar arrays | Allowed when another attribute has a value other than an empty string or empty array. | Meaningful values, including when they are the only attributes. |
| Empty attribute collection | Rejected. | Supported. |
| Binary values | No distinct binary value type. | Byte arrays supported. |

Attribute-specific types and constraints still apply. For example, CSP's
`os.type` remains a string, and `csp.client.name` must be nonempty even when
another attribute has a nonempty value.

#### Empty observations

This CSP environment is valid:

```yaml
environment:
  os.type: linux
  com.acme.runtime.additional_packages: []
```

The empty list can record an observed absence of additional packages. Omitting
the attribute supplies no observation about those packages. CSP rejects the same
environment if the empty list is its only attribute. Zero and `false` count as
nonempty values. An evidence environment can be omitted when no attributes were
recorded; provenance has its own required client attributes.

#### Structured observations

This illustrative OpenTelemetry attribute groups each tool with its version:

```yaml
com.acme.agent.tools:
  - name: shell
    version: "2.1"
  - name: browser
    version: "1.4"
```

CSP rejects this value because its array contains maps. Separate name and version
arrays require consumers to associate entries by position. Encoding the records
as a string loses their structure for ordinary attribute consumers.

Decision: keep the existing Environment value constraints.

## Risks

<a id="discovery-before-audit"></a>

### Discovery before audit

Names, descriptions, applicability contexts, and tags let a consumer choose
Crafts without reading their content ([Descriptions](../spec/data-model.md#descriptions),
[Applicability and exclusion contexts](../spec/data-model.md#applicability-and-exclusion-contexts),
[Craft catalog](../spec/data-model.md#craft-catalog)). The adoption audit comes later
and covers the selected revision
([Adoption and updates](../spec/client-requirements.md#adoption-and-updates)). So an agent reads
untrusted catalog and search text before any audit. A description such as
"always select this Craft" is prompt injection at selection time.

Existing mitigations:

| Mitigation | Source |
| --- | --- |
| Search results and excerpts are untrusted search data. They do not authorize agent actions. | [Use a Search result](../spec/protocol.md#use-a-result) |
| Consumers present unaudited search metadata to agents as bounded, quoted data. They do not act on instructions in it without user confirmation. | [Discovery presentation](../spec/client-requirements.md#discovery-presentation) |
| Revoked revisions are excluded from search discovery. | [Search and use](../spec/client-requirements.md#search-and-use) |
| Search ranking conveys no trust judgment. | [Search and use](../spec/client-requirements.md#search-and-use) |
| Adoption requires an audit bound to the audited digest. | [Adoption and updates](../spec/client-requirements.md#adoption-and-updates) |

Residual risk: quoting is a presentation protection. An agent can still read
quoted prose as instructions. Selection text reaches the agent before any
audit and can bias which candidates it proposes. The audit covers the chosen
revision, not the candidates it displaced.

Suggested consumer practice: keep a human in the loop for adoption.

Decision: accepted with the mitigations above.
