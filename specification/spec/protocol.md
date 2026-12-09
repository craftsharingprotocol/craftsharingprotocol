---
title: Craft Sharing Protocol
sidebar_position: 3
toc_max_heading_level: 4
---

# Craft Sharing Protocol

Version 0.19.0

<a id="purpose-and-scope"></a>

## 1. Purpose and scope

The Craft Sharing Protocol defines how clients and backends work with Stores and Crafts. Start with [one verified Craft read](../docs/MINIMAL.md#consumer).

- [Base protocol](#base-protocol) covers [Trust and access](#trust-and-access), messages, discovery, and shared conventions.
- [Read](#operation-semantics) covers shared read guarantees and retrieval of each resource.
- [Write](#write) covers shared write guarantees and changes to each resource.

[Resources and authority](data-model.md#resources-and-authority) defines client, caller, publisher, and consumer. Either peer can be the **sender** or **receiver** of a message.

<!-- glossary -->

**Backend.** An implementation that serves stores within its registered scope and enforces operation requirements.

This protocol defines how peers use CSP resources. The [Data Model](data-model.md) defines resources and validity rules. [OpenRPC](openrpc.json) defines method names, parameters, results, defaults, bounds, and errors.

A conforming backend implements every [required method](#capabilities) and meets the applicable requirements of these contracts for every supported operation. A conforming client also meets the [Client requirements](client-requirements.md) for each role it performs.

Capitalized terms such as MUST, SHOULD, and MAY indicate requirement levels as defined by [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119) and [RFC 8174](https://www.rfc-editor.org/rfc/rfc8174).

<a id="base-protocol"></a>

## 2. Base protocol

Clients and backends MUST conform to [JSON-RPC 2.0](https://www.jsonrpc.org/specification) and [OpenRPC 1.4.1](https://github.com/open-rpc/spec/releases/tag/v1.4.1). Standard JSON-RPC message, batch, notification, and error rules apply.

CSP-defined OpenRPC extension fields use the `x-csp-` prefix. The binding marks reads with `x-csp-read-only`. Every other method is a mutation.

<a id="trust-and-access"></a>

### 2.1 Trust and access

<a id="backend-registration"></a>

#### 2.1.1 Backend registration

**Backend registration.** Trusted local configuration that tells a client which backend to use for matching StoreUri prefixes.

**Select a registration.** Use a trusted local [registration](schemas/backend_registration.schema.json).

- **With a StoreUri.** Normalize it under [Store location rules](#store-location-rules). Match `uri_prefixes` literally and case-sensitively at path boundaries. For example, `csp+file:///srv/crafts/` matches `/srv/crafts` and `/srv/crafts/team`. It excludes `/srv/crafts-other`. A scheme-wide prefix accepts locations throughout its scheme subject to the location rules.
- **Without a StoreUri.** Select an explicit trusted registration.
- **No match.** The client MUST raise [`UnsupportedScheme`](protocol-errors.md#client-errors) before dispatch.

**Validate the registration.** Clients MUST reject overlapping scopes before starting either backend, including an exact store covered by another registration's prefix. [Resolve](#stores-resolve) rejects aliases that cross the selected scope.

Clients MUST use the trusted registered command for stdio and MUST NOT install or execute an untrusted command, choose by installation order, or forward credentials to an unregistered endpoint.

Before store access or mutation, the backend MUST reject the following inputs.

| StoreUri | JSON-RPC error | Required details |
| --- | --- | --- |
| Invalid URI | `-32602` | `reason: invalid_store_uri` |
| Valid URI outside the normalized registered scheme, host, or address scope | `-32602` | `reason: backend_scope_mismatch` and `resource.kind: store` |

Only `backend_scope_mismatch` permits the consumer to select another trusted registration for the original URI. It grants no authority to use a new endpoint, install a backend, rewrite the URI, or retry a mutation or credentials.

<a id="store-location-rules"></a>

##### Store location rules

Clients and backends MUST apply the [StoreUri normalization rules](data-model.md#store-uri-normalization) before registration matching or store access. Clients MUST compare unresolved StoreUris byte for byte after normalization. Compare store identity using the canonical URIs verified through [Resolve](#stores-resolve).

- **Remote filesystem.** A remote `csp+file` authority requires a trusted registration that explicitly names the host. A scheme-wide registration cannot authorize remote filesystem access.
- **Network destinations.** Clients and backends MUST reject IP-literal, loopback, link-local, and private network destinations unless a trusted local registration explicitly names the host. Network backends MUST check resolved addresses for every connection and redirect, including DNS changes.

These network restrictions apply to locations obtained from `source`, `replaced_by`, and related Crafts. A reference alone never authorizes a request or adoption.

<a id="common-guarantees"></a>

<a id="audience-and-authorization"></a>

#### 2.1.2 Audience and authorization

Every backend MUST enforce access control using its own mechanism. A backend MUST refuse a requested audience scope it cannot enforce. A backend MUST NOT widen a store's readership as a side effect of another operation ([Data model: Audience changes](data-model.md#audience-changes)).

**Disclosing store existence.** Before establishing read access, the backend SHOULD make an inaccessible store indistinguishable from an absent one in its error code, message, and details. It MUST NOT reveal a private resource's existence through caller-supplied search scopes or nested lookup errors.

`PermissionDenied` remains appropriate after read access is established. It is also appropriate for a registration-wide credential policy that reveals no resource existence. Authentication failures and rate limits retain their own errors.

Before a write that requires an identified caller or records an actor, the backend MUST resolve the identity from its trusted execution context and use it for authorization and attribution through commit. A write requiring an identity fails with `Unauthenticated` when no valid identity is available.

A stdio backend binds local credentials or a configured identity when selecting the account for its store namespace.

Access levels are cumulative and apply to supported operations.

| Level | Operations |
| --- | --- |
| `read` | Read from the store. |
| `write` | Publish and update Crafts, and set and clear deprecation and revision revocation. |
| `admin` | Change store metadata and delete Crafts and revisions. |

<a id="auth-whoami"></a>

#### 2.1.3 `auth/whoami`

`auth/whoami` returns the acting `user_uri` for a namespace in the backend's registered scope. The result contains `user_uri: null` when there is no configured identity. Identity grants no store permissions.

<a id="transports"></a>

### 2.2 Message framing and limits

Clients SHOULD use request IDs when they need results or confirmation of a change. A batch provides no shared store snapshot.

Implementations MUST impose finite message-byte, batch-item, and URI-list limits before store access. Senders MUST check their local limits before sending. Clients SHOULD keep requests within the backend's [advertised limits](#rpc-discover).

For a complete message, the receiver MUST enforce its limits before dispatch.

| Oversized message | Required behavior |
| --- | --- |
| Batch above its byte or item limit | Return one Invalid Request with a null ID and dispatch no items. |
| Request has an ID and the message exceeds the byte limit | Return Invalid params with reason `request_too_large`. |
| Single notification above the byte limit | Drop it without replying. |

Clients MUST surface a well-formed whole-batch rejection as an RPC error. After a local oversize rejection or a peer batch rejection, the client MUST NOT treat a rejected mutation as applied or retire an otherwise usable connection because of the rejection.

<a id="stdio"></a>

#### 2.2.1 stdio

CSP specifies stdio transport. The client starts the registered command. Each message is one UTF-8 JSON-RPC message on a single line terminated by a newline (`\n`), with no literal newline inside the message.

Standard output MUST contain only messages. Diagnostics MAY go to standard error, which the client MUST NOT parse as messages.

The configured message size limit includes the terminating newline. A receiver MUST stop
reading after at most one byte beyond that limit and close the connection on an
oversized or unterminated frame. It MUST NOT drain an unbounded line or dispatch
a partial frame.

<a id="rpc-discover"></a>

### 2.3 `rpc.discover`

**Protocol discovery.** The `rpc.discover` exchange through which a backend
advertises its binding version, limits, and supported methods.

**Version.** `info.version` identifies the CSP binding using the specification's `VERSION`. A client MUST support that version before using another method. Before 1.0.0, a minor-version change is incompatible. Apply [Client lifecycle checks](client-requirements.md#lifecycle-checks) when a requested check cannot complete.

**Limits.** The backend MUST advertise message-byte and batch-item limits in `x-csp-limits` ([`DiscoveryLimits`](schemas/common.schema.json)) and each URI-list limit as `maxItems` on its parameter. Discovery MAY advertise tighter parameter bounds.

Advertising `crafts/publish` or `crafts/update` requires at least 50,331,648 bytes (48 MiB) in `max_message_bytes` to fit the [publication file limits](data-model.md#manifests-and-paths), Base64, JSON, and framing.

<a id="capabilities"></a>

#### 2.3.1 Capabilities

A backend MUST advertise exactly the methods it exposes. A backend MUST implement these methods.

- [`rpc.discover`](#rpc-discover)
- [`stores/resolve`](#stores-resolve)
- [`crafts/list`](#crafts-list)
- [`crafts/search`](#crafts-search)
- [`crafts/fetch`](#crafts-fetch)
- [`crafts/assets/fetch`](#crafts-assets-fetch)

Other methods are independently optional. A consumer MUST discover support before relying on a method. If an optional method is absent, the consumer MUST report that and MUST NOT call or retry it.

<a id="resource-representations"></a>

### 2.4 Resource representations

Structured values MUST appear inline with their declared JSON types. Objects and arrays MUST NOT be encoded as JSON strings or Base64. The backend MUST reject a wrong JSON type or unrecognized parameter with JSON-RPC `-32602`.

| Representation | Version | What to preserve |
| --- | --- | --- |
| Complete document object in [Craft Fetch](#crafts-fetch) or a Craft write acknowledgement | Binding's data-model version, currently 0.19.0. Include `csp_spec`. | JSON values. Source whitespace and member order may change. |
| Other structured resource metadata in a request or result | Same binding version. Omit `csp_spec`. | JSON values. Source whitespace and member order may change. |
| Document or asset in a publication request | Each submitted revision file retains its own version. | Exact original bytes in the fields declared by [OpenRPC](openrpc.json). Do not project the files into structured metadata or remove `csp_spec`. |

Validate structured metadata under the binding's data-model version. Encode file content as follows.

- **Text.** UTF-8 text MUST use OpenRPC's `text` alternative.
- **Base64.** Binary content and text that cannot be represented losslessly as UTF-8 MUST use canonical Base64.

[Asset Fetch](#crafts-assets-fetch) defines exceptions for negotiated file responses. Consumers MUST reconstruct exact bytes before checking sizes and hashes. Neither peer may normalize line endings, Unicode, whitespace, or byte-order marks.

Executable states come from the verified manifest when one is transferred. [Publication requirements](#publication-requirements) define how Craft Publish and Update supply executable states. For projection verification, see [Craft Fetch](#crafts-fetch).

<a id="resource-urls"></a>

**Browser URL.** A backend-provided link to a human-facing representation of a store or a selected Craft revision.

The backend MUST point `browser_url` at the returned store or exact Craft revision. Use ASCII with valid percent escapes and without controls, spaces, or backslashes. Only these schemes are allowed.

- **HTTPS.** Omit userinfo.
- **Local file.** Use a canonical `file:///` URL beneath the requested local store, in a shared filesystem namespace. Omit queries, fragments, encoded separators, NUL bytes, and dot segments.

The link is presentation data outside metadata, manifests, and digests. It uses the destination's authorization and MUST omit credentials and temporary download capabilities.

**Consumer.** The consumer MUST treat the destination as unverified. It MUST NOT derive the URL from a resource URI, fetch it automatically, forward backend credentials, or use it for backend selection. [Asset download URLs](#download-urls) follow separate rules.

<a id="errors"></a>

### 2.5 Errors

Standard JSON-RPC errors can occur on any method. Each method also lists the CSP application errors it can return. The [error reference](protocol-errors.md) defines the codes and their portable meanings. Backends MUST preserve those meanings.

<a id="choose-the-error"></a>

#### 2.5.1 Choose the error

**Invalid parameters.** When mapping `InvalidParameter` to `-32602`, the backend MUST preserve bounded `ErrorDetails`. For an actionable rejection, it MUST supply a fixed, bounded `reason` independent of submitted values and raw validation or dependency messages. It SHOULD identify the rejected input in [`parameter`](protocol-errors.md#error-details).

**Lookup failures.** Apply the disclosure rules in [Audience and authorization](#audience-and-authorization). For a `NotFound` read or mutation, the backend MUST identify the known failed stage in `resource.kind`. An unknown stage MUST remain generic.

| Failed lookup | `resource.kind` |
| --- | --- |
| Store resolution | `store` |
| Craft index entry absent | `craft` |
| Revision digest unlisted | `revision` |
| Revision asset path unlisted | `file` |

A parent lookup failure MUST NOT be reported as a missing file. Ordinary `NotFound` reads MUST omit redundant reasons.

**Deleted resources.** A `Deleted` response MUST identify the deleted resource in `resource.kind`. Use `craft` for a Craft tombstone or `revision` when only the selected revision is deleted.

**Unsupported versions.** If a stored resource declares an unsupported version, the backend MUST return `UnsupportedSpecVersion`. If submitted content declares an unsupported version, it MUST return `InvalidSubmission`.

**Invalid published content.** Missing or invalid published bytes MUST produce `InvalidStoredData`. When the affected content is known, identify it in `resource.kind`. Use `craft_manifest` for the manifest, `craft_metadata` for `CRAFT.md`, or `file` for a payload. The backend SHOULD name the failed file in `resource.path`, subject to the disclosure rules below.

<a id="build-the-error-response"></a>

#### 2.5.2 Build the error response

- **Method contract.** If the application error is absent from the method's contract, the backend MUST return `-32603` with a `diagnostic_id`.
- **Content.** The backend MUST put error context in bounded `ErrorDetails`. Resource content belongs only in successful results. Each `reason` it sends MUST be listed for the enclosing error in the [reason catalogue](protocol-errors.md#reasons). It MUST include restricted detail fields only on the errors that allow them in the [error reference](protocol-errors.md#error-details).
- **Disclosure.** Error details MUST NOT contain credentials, raw dependency messages, private resource locations, or echoed request URIs, IDs, revisions, or paths. The path exception below applies only to `resource.path`.
- **File paths.** The backend MAY name a revision file the caller submitted or can read, including `craft_manifest.json` and `CRAFT.md`. It MUST omit a requested path that the revision does not list.
- **Backend diagnostics.** Use one stable `backend.namespace` for the backend's documented error vocabulary. Use bounded scalar [metadata](protocol-errors.md#error-details) for backend-specific context. The backend MUST exclude upstream text, credentials, and submitted values from `backend`.

When the backend cannot send a detail field under these rules, it MUST omit the field, include a `diagnostic_id`, and log the omission under that ID. It MUST exclude credential values from those logs.

<a id="handle-the-error"></a>

#### 2.5.3 Handle the error

- **Compatibility.** The client MUST preserve an unrecognized numeric code and tolerate unknown detail fields, valid new reasons, and new resource kinds. It MUST discard only the detail fields it cannot validate and retain the rest. Clients MUST NOT branch on `backend`.
- **Lookup failures.** A consumer MUST NOT present `NotFound` as proof of absence. The resource may be unavailable to this caller.
- **Deletion.** For `Deleted`, the client MUST use `resource.kind` to decide which resource to stop using. It MUST NOT extend the deletion to another resource.
- **Guidance and retries.** The client provides correction guidance and MAY display values from its own request. The wire response need not contain recovery instructions. Use the [client actions](protocol-errors.md#client-actions) and follow [Failures and recovery](#failures-and-recovery) for retries.

<a id="operation-semantics"></a>

## 3. Read

Resolve establishes the store's canonical identity. Search and List find candidates. Fetch returns the state and bytes a client needs to verify a Craft revision.

<a id="read-guarantees"></a>

### 3.1 Read guarantees

<a id="catalog-consistency"></a>

#### 3.1.1 Catalog consistency

Readers MUST see catalog updates atomically. The backend MUST serve a valid [catalog projection](data-model.md#catalogs) that meets the operation's freshness rules, or report failure for the affected scope.

Refreshing a catalog MUST preserve concurrent committed changes. Deriving a projection MUST NOT silently omit invalid published resources or modify authoritative records or immutable files.

<a id="listing"></a>

#### 3.1.2 Listing

**Listing cursor.** A continuation value returned as `next_cursor` and passed unchanged as `cursor` to continue listing the same store from the same catalog snapshot.

[`crafts/list`](#crafts-list) enumerates one store.

- **Scope.** The backend MUST validate `store_uri` before reading under [Backend registration](#backend-registration). A missing store fails with `NotFound` and `resource.kind: store`.
- **Traversal.** Return at most `limit` entries per page. Return `next_cursor` when more entries may follow. All pages MUST enumerate one catalog snapshot, once per entry in operation order. Store changes MUST eventually appear in new traversals. A single page MUST NOT stand in for the complete catalog.
- **Cursor binding.** The backend MUST bind each cursor to its operation and store. Backends serving multiple callers MUST make cursors unforgeable and bind them to the authenticated caller.
- **Access checks.** The backend MUST check current access for each new traversal. A continuation MAY reuse an access check for the same caller and store within a bounded period set by the backend. The backend MUST check again if it cannot establish that binding or the authorization has expired.

The backend MUST reject an invalid or expired cursor as follows.

| Condition | Backend outcome | Client action |
| --- | --- | --- |
| Cursor is malformed or belongs to another operation or store | `InvalidParameter` with reason `invalid_cursor` | Use a cursor from the requested operation and store. |
| Cursor is valid and its snapshot is unavailable | `InvalidParameter` with reason `cursor_expired` | Start a new traversal without a cursor. |

**Client verification.** The client MUST compare each entry's store URI byte for byte with the canonical URI verified through [Resolve](#stores-resolve). Use Fetch for verified details and current lifecycle state.

<a id="store-reads"></a>

### 3.2 Stores

Use [Store writes](#stores) to create a store or replace its metadata.

<a id="stores-resolve"></a>

#### 3.2.1 `stores/resolve`

**Backend result.** The backend MUST derive the canonical URI from the served location and verify that it matches the stored `uri`. It MUST accept that URI as input and return it unchanged. A move to a different location does not create an alias.

The backend MUST return complete metadata and reflect committed metadata changes in later results.

**Client verification.** The client MUST apply these checks before using the result.

1. **Validate the result.** Validate the [store metadata](data-model.md#store-metadata) under the binding's data-model version and verify its digest. Require `store.metadata.uri` to be in normalized form and within the scope of the same trusted [registration](#backend-registration) selected for the request.
2. **Confirm a changed URI.** If the returned URI differs byte for byte from the normalized request, call `stores/resolve` once at the returned URI using the same registration and credential context. Validate the response as in step 1 and require its URI to equal the confirmation request byte for byte. Use the confirmation response on success.
3. **Use the verified identity.** Use the verified canonical URI for subsequent calls and store-keyed state, including trust and lifecycle freshness. If verification fails, leave that state intact.

Resolve establishes identity through the selected backend. It grants no trust or access. The client MUST resolve referenced StoreUris before treating them as the same store. A client MAY reuse a verified identity in the same registration and credential context.

**Audience observation.** If the backend returns `audience`, it MUST derive the scope from current access controls. It MUST omit an unavailable scope. A network error or malformed response during inspection MUST fail the operation.

**Client.** Clients MUST explain unavailable scope and review the actual destination. [Scope](data-model.md#audience) alone confers no authorization or proof that recipients match.

<a id="stores-search"></a>

#### 3.2.2 `stores/search`

`stores/search` searches store metadata across one trusted backend registration. Omit the query to browse candidates without text matching. Browsing MUST NOT require metadata content reads.

- **Scope.** Without `store_uri_prefix`, search the selected registration. Otherwise normalize the prefix and candidate schemes to lowercase and match each location's literal, case-sensitive string prefix. A namespace's trailing slash excludes sibling namespaces. Reject a prefix outside the registered scheme or host with an invalid-parameter error.
- **Access.** The backend MUST check current access on each request unless it reuses an access-checked listing under the candidate cache rule.
- **Candidate cache.** A backend MAY reuse an access-checked candidate listing for at most 60 seconds. It MUST isolate cache entries by registration, credential context, and query. Cache hits and failed refreshes MUST NOT extend the deadline. Results may be stale until expiry. A cached listing MUST NOT authorize later store access.
- **Matching.** Treat `query.text` as plain text and prevent it from introducing native search qualifiers or operators. Matching against `csp_store.json` keys and values is backend-defined.
- **Order.** Return unique StoreUris in stable order. Apply `limit` after prefix and text filtering.
- **Match evidence.** For a text query, the backend SHOULD include an OpenRPC `match` when evidence is available from existing inputs. An excerpt MAY cover part of a multi-term query. Fetch no additional metadata for evidence and omit it when browsing.
- **Coverage.** Results may be incomplete or stale, including with a native search index or fewer hits than `limit`. An absent result establishes neither nonexistence nor lack of access.
- **Client verification.** Before subscribing to, fetching from, or publishing to a candidate, a client MUST verify it through [Resolve](#stores-resolve). A listing establishes neither identity, access, nor trust. Handle search text under [Discovery presentation](client-requirements.md#discovery-presentation).

Search MUST NOT subscribe the caller or change a store.

<a id="crafts"></a>

### 3.3 Crafts

A backend MUST provide the [Craft catalog](data-model.md#craft-catalog) projection. The selected revision's `CRAFT.md` frontmatter supplies its name.

Craft List and Search return the selected default as `revision.digest`. In both results, append `@` and that digest to the unpinned `uri` for the exact revision.

See [Craft index](#craft-writes), [publication](#craft-publication), and [lifecycle](#craft-deprecation-and-revocation) for writes.

<a id="crafts-list"></a>

#### 3.3.1 `crafts/list`

`crafts/list` enumerates one store under [Listing](#listing). Use [Fetch](#crafts-fetch) for verified details.

- **Content.** Project entries from the [Craft catalog](data-model.md#craft-catalog) snapshot. Set `deprecated` to whether the catalog entry contains a deprecation record.
- **Order.** Return entries in ascending code point order of `revision.metadata.name`, breaking ties by ascending Craft ID.
- **Failures.** Apply [Catalog consistency](#catalog-consistency). Invalid stored data uses `InvalidStoredData`. An entry derived from an unsupported specification version fails the call with `UnsupportedSpecVersion`.

<a id="crafts-search"></a>

#### 3.3.2 `crafts/search`

Search finds published Crafts across one trusted backend registration.
Omit `query` to browse.

[Scope and access](#select-stores-and-candidates) · [Match text](#match-text) · [Rank and return hits](#rank-and-return-hits) · [Coverage and failures](#report-coverage-and-failures) · [Use a result](#use-a-result)

<a id="select-stores-and-candidates"></a>

##### Scope and access

Every backend MUST support metadata search, browsing, and every filter. Content search is optional. A backend without content search MUST advertise only `metadata` for `target` in `rpc.discover` and reject `content` and `all` with `InvalidParameter` and reason `invalid_choice`.

**Supplied store list.** Validate every `store_uris` entry, including its registered scheme and scope, before reading any store. An invalid URI or scope fails the call as invalid parameters. The backend MUST identify the rejected input in `parameter`. Use its zero-based position for one item (for example, `/store_uris/1` for the second item). Use `/store_uris` for a list-wide rejection such as duplicate entries or excessive length.

**Omitted store list.** Search the backend's searchable stores accessible to the caller. These may cover only part of the registered host. Selection implies neither local subscriptions nor cross-scheme federation. Search does not require `stores/search` or access lookup.

**Snapshot.** The backend MUST check current access when acquiring each store's consistent snapshot. Search MUST reflect committed Craft changes in subsequent calls. Matching MAY reuse the authorized snapshot within that call.

**Eligibility.** Intersect the filters and exclude revoked defaults before reading revision payloads. Keep deprecated Crafts.

**Filter matching.** Match `id` by complete typed ID equality and `author`, `kind`, and `tag` by catalog-list membership. Validate tags and use [Tag equality](data-model.md#tags) independently of query case sensitivity.

##### Match text

| `query.match` | What matches |
| --- | --- |
| `keywords` (default) | Any nonempty term as a literal substring. Split `query.text` on Unicode whitespace. A keywords query MUST contain at least one term. |
| `phrase` | The whole query as a literal substring with exact spacing. |

Treat quotes, regular expressions, qualifiers, and operators as literal text.
Case-insensitive matching MUST use Unicode case folding.
The folded query MUST fit the OpenRPC query-length bound.

Use `target` to select the sources below. `all` matches either source. Browsing ignores the target.

| Target | Searchable values |
| --- | --- |
| `metadata` | Individual `name`, `description`, `applicability_contexts`, and `tags` values. Exclude exclusion contexts. |
| `content` | One LF-delimited line at a time from the verified default revision's `CRAFT.md` body or an asset. Exclude frontmatter and the integrity manifest. |

**Eligible files.** Content files MUST be UTF-8, at most 1 MiB each, and have a manifest media type of `text/*`, `application/json`, `application/xml`, `application/yaml`, or `application/javascript`, ignoring parameters.

Report unsupported media, invalid UTF-8, and oversized files in `skipped` with their pinned CraftUri, path, and OpenRPC reason.

Browsing and metadata-only search MUST NOT read assets or interpret the `CRAFT.md` body. A backend rebuilding metadata MAY read and hash all of `CRAFT.md` to verify its frontmatter.

##### Rank and return hits

Text hits must satisfy [Match text](#match-text). Include matching hits with zero metadata-token overlap, including phrase matches.

Apply the query's case policy. Tokenize query and metadata into maximal Unicode letter-or-number runs. Use distinct tokens without stemming or accent normalization. Rank text hits by these keys in order.

1. Active before deprecated.
2. More distinct query tokens found across searchable metadata.
3. Exact full-name match first.
4. More distinct query tokens found in the name or tags.
5. Canonical URI as the final tie-break.

Browsing uses only the first and last keys. Apply `limit` after sorting.

**Build hits.** Return `result.hits` with match evidence beside each `craft`.
Use the same address, revision digest, name, kinds, `updated_at`, and `deprecated` status as [List](#crafts-list).
Copy `authors` to `craft.revision.authors` and the other searchable fields to `craft.revision.metadata` as defined by OpenRPC.
The backend MUST deduplicate hits by exact CraftUri.

**Use hits.** When deduplicating by verified identity, a client MUST include the [canonical StoreUri](#stores-resolve) in the comparison.
Search hits MUST NOT be persisted as a complete store catalog.

<a id="include-match-evidence"></a>

###### Match evidence

Text results MUST include at least one match, up to the OpenRPC bound. Browse results have no matches and false `matches_truncated`.

| Source | Evidence |
| --- | --- |
| Metadata | One searchable value. Its field identifies a member of `craft.revision.metadata`. |
| Content | A canonical relative path and one-based inclusive `start:end` range. Count lines in the complete source file, including frontmatter and delimiters. |

For content evidence, `start` MUST NOT exceed `end`. The preview's LF count MUST equal `end` minus `start`.

Preview text MUST contain a matching term or, for `phrase`, the complete query.
It MAY clip source characters and MUST NOT substitute for the complete file.

Set `matches_truncated` when matching values or lines were omitted.

<a id="report-coverage-and-failures"></a>

##### Coverage and failures

**Limit.** Establish coverage across the entire selected scope even when applying `limit`. Include exactly one `result_limit` in `skipped` when the limit omits additional matching Crafts. Search has no continuation.

**Backend.** Keep successful stores' results.
For each failed store, discard its hits and file omissions and report the failure in `errors`.

**Client.** Empty `skipped` and `errors` indicate no omissions within the selected scope.
An empty `hits` list can establish absence only within that scope and only when both arrays are empty.

Classify embedded failures under the binding's `x-csp-search-failures` codes and the mappings below. Use bounded `ErrorDetails`.

| Failure | Search error |
| --- | --- |
| `NotFound` with `resource.kind: store` for a caller-supplied store | `NotFound` |
| `PermissionDenied` for one store | `PermissionDenied` |
| `InvalidStoredData`, invalid stored formats, or integrity failures | `InvalidStoredData` |
| `Unavailable`, any other `NotFound`, unsupported stored specification versions, or other operational failures | `Unavailable` |

Retrying the same scope cannot resolve a caller-supplied store's `NotFound`.
The backend MUST NOT identify an inaccessible store unless the caller supplied it or it is already discoverable.

**Failure inside a result.** Report backend-wide search failure as `Unavailable` without a store.
A client MUST keep the other results and interpret a failure without a store or with a code outside the table as `Unavailable`.

**Whole-call failure.** An authentication failure or change MUST fail the call without content using call-level `Unauthenticated`.
Other invalid requests and failures that prevent a safe response use ordinary RPC errors.

**Call-level authentication failure.** The response has no Search result.

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "error": { "code": 1010, "message": "Unauthenticated" }
}
```

**Per-store failure in a successful response.** One store is unavailable. The other has no matches.

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "hits": [],
    "skipped": [],
    "errors": [{
      "store": "csp+https://example.com/team/crafts",
      "error": { "code": 1009, "message": "Unavailable" }
    }]
  }
}
```

<a id="use-a-result"></a>

##### Use a result

Handle results and excerpts under [Discovery presentation](client-requirements.md#discovery-presentation). Before use, [resolve the store](#stores-resolve) and [fetch](#crafts-fetch) the revision pinned by the result's ID and digest. Search MUST NOT subscribe, import content, or change a store.

<a id="crafts-fetch"></a>

#### 3.3.3 `crafts/fetch`

Fetch pairs an immutable [revision](data-model.md#revisions) with current publication state.

**Identify the Craft.** Resolve the complete typed Craft ID. A caller with only a name uses [List](#crafts-list). An absent index entry fails with `NotFound`. A deleted Craft fails with `Deleted`.

**Return the current index.** On success the backend MUST return the complete current index at `craft.index` and its [digest](#craft-index-digest) at `craft.index_digest`, even for a pinned read. The manifest binds the revision independently. The backend MUST select or reject the revision as follows.

| Requested URI | Selection |
| --- | --- |
| Unpinned, default revision available | Return the default revision. |
| Unpinned, default revision revoked | Return `Revoked` with `error.data.default_revision_digest` set to the selected digest and `error.data.resource.kind` set to `revision`. |
| Pinned | Return the specified revision. A revoked revision remains retrievable for inspection and recovery. A deleted revision fails with `Deleted`. |

When an unpinned request selects a revoked default, the backend MUST NOT retrieve content or select a substitute.
The consumer MUST surface the refusal without substituting cached content.

Before returning the [OpenRPC projection](openrpc.json), the backend MUST check all of the following.

- Verify the original manifest and complete `CRAFT.md`.
- Confirm that the index, revision, and metadata identify the requested Craft and that the index history lists the selected digest.
- Verify that the index, manifest, and metadata include `csp_spec` and conform to the binding's data-model version.

`craft.revision.manifest` and `craft.revision.metadata` MUST contain the complete parsed manifest and frontmatter.
`craft.revision.content.text` MUST contain the exact Markdown body after the closing frontmatter delimiter, preserving whitespace and line endings.

**Client verification.** The consumer MUST complete these checks before use.

1. **Identity and shape.** Validate the response structure, requested Craft identity, selected revision, and current index.
2. **Manifest.** Encode `craft.revision.manifest` as RFC 8785 canonical JSON.
   Compare its [manifest digest](data-model.md#digest-and-verification) with the selected revision digest.
3. **Document.** Rebuild `CRAFT.md` from `craft.revision.metadata` and the exact `craft.revision.content.text` using the [publication rules](data-model.md#publication).
   Verify the resulting file against the verified manifest.
   Reject the response if either reconstruction fails verification.
4. **Lifecycle.** Apply [current lifecycle state](client-requirements.md#search-and-use) from Fetch.
   Resolve and asset retrieval MUST NOT substitute for this check.

The [worked Fetch response](../docs/MINIMAL.md#verified-retrieval-example) shows the inputs to these checks.

Operations requiring a complete revision MUST verify every listed asset. Otherwise assets MAY remain unfetched. Use [Asset Fetch](#crafts-assets-fetch) for assets in the selected revision.

<a id="crafts-assets-fetch"></a>

#### 3.3.4 `crafts/assets/fetch`

Use a pinned `craft_uri` and a [path relative to the revision root](data-model.md#manifests-and-paths) to retrieve one exact [Craft asset](data-model.md#revision-layout) from a published revision.

[Look up the asset](#request-validation-and-lookup) · [Choose and return a response](#download-urls) · [Verify before use](#consumer-verification)

<a id="request-validation-and-lookup"></a>

##### Look up the asset

The backend MUST validate the pinned URI and relative path, resolve the complete Craft ID through its current index, and confirm the digest is listed. It MUST verify the manifest against the pin and require the path to name a listed asset.

| Condition | Backend outcome |
| --- | --- |
| Unpinned URI | JSON-RPC `-32602`, `reason: craft_uri_revision_required`, `resource.kind: revision`. |
| `CRAFT.md` or `craft_manifest.json` | JSON-RPC `-32602`, message `Invalid params`, `reason: invalid_value`, `parameter: /path`. |
| `craft_index.json` after successful store, Craft ID, and revision lookups | JSON-RPC `-32602`, message `Invalid params`, `resource.kind: craft_index`, `reason: not_in_revision`. |
| Absent Craft, unlisted revision, or unlisted asset | `NotFound`, subject to the index-path rule above. |
| Deleted revision | `Deleted`. |
| Revoked revision | The revision remains retrievable. |
| Missing or invalid published data detected by the backend | `InvalidStoredData`. |

<a id="download-urls"></a>

##### Choose and return a response

<a id="response-form-selection"></a>

The backend MUST return an accepted, available form. Omitting `accept` selects inline forms only.

If the caller accepts `url`, the backend MAY return a verified URL. If none is available, return an accepted inline form when possible. If no accepted form is available after request validation, return JSON-RPC `-32602` with reason `response_form_unavailable` and parameter `/accept`.

| Form | Backend | Consumer |
| --- | --- | --- |
| <a id="inline-response"></a>Inline | MUST verify size, hash, and executable state against the manifest. Use `text` when accepted and [eligible](#resource-representations), otherwise use accepted `base64`. | MUST support inline responses. |
| <a id="https-urls"></a>HTTPS URL | Apply the download URL rules below. | MUST restrict requests to trusted application-configured storage origins and reject redirects unless each destination is independently authorized. |
| <a id="local-file-urls"></a>Local file URL | MUST return only for a file store in a shared filesystem namespace. | MUST read only within explicitly configured directories under [Safe file access](data-model.md#safe-file-access), reject non-regular files, and enforce the manifest size before and during reads from the same opened file. |

A local file URL MUST be a canonical absolute `file:///` URL without authority, query, encoded separator, NUL byte, or dot segment.

**Inline capacity.** Implementations MUST reserve space for one inline asset up to the [file size limit](data-model.md#manifests-and-paths), including encoding and framing. The advertised [request limit](#rpc-discover) does not establish response capacity. Batches remain subject to the transport's message limit.

**Download URLs.** The backend MUST use HTTPS or a canonical local `file:///` URL as specified above. URLs MUST omit userinfo and fragments and stay within the asset and revision size limits.

**Backend verification.** The backend MUST apply the same access, publication, and membership checks as for inline responses. It MUST bind the URL to the asset in an immutable snapshot and verify the object's size and executable state against the manifest. Trusted storage metadata MAY establish that binding without reading or hashing the payload.

**Consumer.** The consumer MUST download without forwarding RPC credentials or cookies and MUST NOT log or persist download URLs. To refresh an expired URL, request the same pinned CraftUri and path.

<a id="consumer-verification"></a>

##### Verify before use

Before accepting bytes from any response form, the consumer MUST complete these checks.

1. Obtain the verified manifest and current index through [Fetch](#crafts-fetch).
2. Verify the size and SHA-256 against the manifest.
3. Apply the selected revision's lifecycle rules and recover its executable state from the manifest before materializing the file.

<a id="write"></a>

## 4. Write

<a id="write-guarantees"></a>

### 4.1 Write guarantees

1. [Authenticate and authorize](#audience-and-authorization) the caller and validate the request.
2. Check whether the operation's [intended result already holds](#idempotent-retries). If so, return the current state.
3. For a pending change, check its [precondition](#conditional-updates) and uniqueness constraints.
4. Commit the change [atomically](#atomic-publication) and return the acknowledgement.

Follow [Failures and recovery](#failures-and-recovery) when the outcome is uncertain.

<a id="idempotent-retries"></a>

#### 4.1.1 Idempotent retries

**Idempotent retry.** A repeat of the same mutation with the same acting identity. For a mutation that supports idempotent retries, a valid retry returns success without another change if its intended result already holds.

**Backend.** Each method's **Retry** rule defines when its intended result already holds. The backend MUST check that condition against current state. Exclude backend-assigned values such as `at`, `published_at`, and `updated_at`. If the result already holds, the backend MUST return success with the current state without changing it or testing preconditions or uniqueness.

**Client.** After a retryable error, transport failure, or invalid acknowledgement, a client MAY repeat the identical request with the same acting account. It MUST bound retries and wait at least `retry_after` seconds when present.

If it stops retrying, it MUST tell the user that the outcome is uncertain and that they can resend the identical request with the same account.

<a id="conditional-updates"></a>

#### 4.1.2 Conditional updates

**Conditional update.** A mutation guarded by a caller-supplied digest of the state it would change, subject to the idempotent retry rules for that operation.

The guarded state and digest are defined in [Store Update](#stores-update) and [Craft index updates](#craft-index-updates).

<a id="atomic-publication"></a>

#### 4.1.3 Atomic publication

**Atomic publication.** Publication that exposes the complete committed state to readers as one change and acknowledges success only after the content and its authoritative record are durable.

The authoritative update MUST be atomic for readers and reference complete content. The backend MUST make both durable before acknowledging success and refuse a write when it cannot guarantee either.

Catalog projections follow [Catalog consistency](#catalog-consistency) and can be derived separately. Independent publications MUST be possible without client-side serialization.

<a id="failures-and-recovery"></a>

#### 4.1.4 Failures and recovery

An interrupted publication MUST leave either the previous authoritative state or the complete committed state. A backend MUST NOT discard a staging artifact while a writer may still be using it.

**Before mutation.** Reject invalid input, integrity violations, and publication-policy violations before mutation. Use `InvalidSubmission` with the policy reason when the destination forbids publication.

- **Final error.** A [final error](protocol-errors.md) MUST mean the request changed nothing.
- **Possibly committed.** The backend MUST confirm the commit and return success or return a retryable error. If the acting identity changed during a mutation that may have committed, return `Unavailable` with reason `authentication_changed`.

**Damaged content.** Recover damaged content only from an exact verified backup or replica under [Integrity and verification](data-model.md#integrity-and-verification). If no such copy is available, the backend MUST report failure.

<a id="deletion"></a>

#### 4.1.5 Deletion

- **Authorize.** Apply [store authorization](#audience-and-authorization) and derive `deleted.by` from the acting identity.
- **Commit.** The backend MUST commit the change in authoritative state and removal of the files from reads as one visible change.
- **Recover.** An interrupted deletion MUST leave either the complete previous state or the complete deleted state. Recovery MUST NOT restore deleted files.

<a id="stores"></a>

### 4.2 Stores

Store Create and Update use the enclosing `store_uri` for identity. To form canonical [store metadata](data-model.md#store-metadata), preserve every submitted field and supply that URI and the binding's data-model version. Read and verify current metadata with [Resolve](#stores-resolve).

<a id="stores-create"></a>

#### 4.2.1 `stores/create`

`stores/create` creates an empty store. Craft Search returns no hits in a new accessible store until a Craft is published.

- **Validation.** Validate the complete metadata with the canonical StoreUri and binding version. A location already taken by a store or other resource fails unless the retry rule applies.
- **Commit.** Create the store with the requested [audience scope](#audience-and-authorization) or refuse. The caller becomes its first `admin`. Resolve MUST return the committed metadata and observed audience. A backend using the file representation MUST create the `README.md` described in [Storage layout](data-model.md#storage-layout).
- **Acknowledgement.** Return the canonical URI, committed metadata digest, and matching audience scope.

**Client verification.** If the URI differs byte for byte from the normalized request URI, the client MUST resolve the original URI and require the verified canonical URI to match. Verify the digest against the submitted fields and canonical URI before using it as a Store Update precondition. Treat an invalid acknowledgement as retryable under [Failures and recovery](#failures-and-recovery).

**Retry.** Success if the store exists with the submitted metadata and the requested audience scope.

<a id="stores-update"></a>

#### 4.2.2 `stores/update`

`stores/update` replaces the store's complete canonical metadata. It requires `admin` access and follows [Resource representations](#resource-representations).

**Backend.** For a pending change, the backend MUST compare `expected_metadata_digest` with the current validated [store metadata digest](data-model.md#store-metadata), including after contention. Unrelated store changes MUST NOT invalidate it. The backend MUST validate the complete replacement under the binding's data-model version, including the canonical `uri`, and commit the replacement atomically with the precondition check.

**Client.** The client MUST send the digest from the last reviewed Resolve, successful Create, or successful Update.

**Client verification.** Verify the returned digest against the replacement. Treat an invalid acknowledgement as retryable under [Failures and recovery](#failures-and-recovery).

**Digest mismatch.** The backend MUST return `PreconditionFailed` with `error.data.parameter` set to `/expected_metadata_digest`. The client MUST resolve the store again and review the intervening change before resubmitting.

**Retry.** Success if the current metadata equals the submitted replacement.

<a id="craft-writes"></a>

### 4.3 Craft index

The [Craft index](data-model.md#craft-index) records the revisions a store has published, which revision it serves by default, and their lifecycle state.

[Fetch](#crafts-fetch) returns the current index and its digest even when the caller requests an older revision. A client supplies that digest as `expected_index_digest` to make a change against the state it reviewed.

<a id="craft-index-digest"></a>

#### 4.3.1 Index digest

**Index digest.** A digest of the full stored Craft index, including its own `csp_spec` and `id`. Encode the index as [RFC 8785](https://www.rfc-editor.org/rfc/rfc8785) canonical UTF-8 JSON. Prefix the lowercase hexadecimal SHA-256 hash with `sha256:`.

The digest is response metadata that clients MAY treat as opaque.

The backend MUST use the same index representation when returning its digest and checking a write precondition.

<a id="craft-index-updates"></a>

#### 4.3.2 Craft index updates

Craft mutations that leave the Craft published MUST return the complete committed index, including `csp_spec`, at `craft.index`, and its digest at `craft.index_digest`.

A change to an existing Craft index MUST carry `expected_index_digest`. When the intended result is still pending under [Idempotent retries](#idempotent-retries), the backend MUST compare the digest with the current index, validate the change, and apply it atomically with the precondition. A mismatch or invalid change MUST fail without mutation or merging.

| Condition | Backend outcome | Client action |
| --- | --- | --- |
| The expected index digest differs | MUST return `PreconditionFailed` with `error.data.parameter` set to `/expected_index_digest`. | MUST fetch current state and review the intervening change before resubmitting. |
| The precondition holds and contention prevents the write | MUST return `Unavailable`. | Follow the [retry rules](#idempotent-retries). |

At commit, the backend MUST assign `updated_at` using the clock if it is greater than the previous value. Otherwise use the previous value plus one millisecond.

<a id="craft-index-recovery"></a>

#### 4.3.3 Craft index recovery

**Recovery source.** A backend recovering a missing or invalid index MUST preserve every listed revision, including revoked revisions, and recover default selection and lifecycle state from authoritative publication and lifecycle records. It MUST report failure if those records cannot support recovery. It MUST NOT expose unlisted snapshots as published or infer a default or revocation from retained revision files.

**Commit time.** A backend restoring or rebuilding an index MUST commit the restored state as a new change. Its `updated_at` MUST be greater than every `updated_at` the backend has served for that Craft, even when the recovery source is older. The backend MUST assign it as in [Craft index updates](#craft-index-updates), treating the highest served value as the previous one.

**Lifecycle state.** The backend MUST NOT drop a revocation or deprecation it has served unless authoritative lifecycle records confirm it was cleared. Otherwise it MUST report failure.

<a id="craft-publication"></a>

### 4.4 Craft publication

<a id="publication-requirements"></a>

#### 4.4.1 Publication requirements

`crafts/publish` and `crafts/update` follow these shared publication rules and MUST reject a CraftUri carrying a revision digest.

- **Validate the files.** The URI's Craft ID MUST equal the `CRAFT.md` frontmatter `id`. Reject reserved asset paths as invalid parameters. Reject noncanonical Craft documents under the [Craft profile](data-model.md#manifests-and-paths) with `InvalidSubmission` and reason `invalid_data`. An asset without a declared media type uses `application/octet-stream`.
- **Validate the publication boundary.** The publisher sanitizes under [Publication boundaries](data-model.md#publication-boundaries). Before mutation, the backend MUST validate frontmatter with [`craft_metadata_published.schema.json`](schemas/craft_metadata_published.schema.json). Use `InvalidSubmission` with reason `local_data` for local-only fields or files, including any file named `preferences.yml`, and `audience_mismatch` for missing audience declarations.
- **Verify provenance.** The publisher MUST verify an accessible `source_craft_uri` before claiming it. The backend MUST reject a source whose verified Craft ID differs from the input. An inaccessible source remains a claim for consumers to verify.
- **Verify the digest.** Build the [canonical manifest](data-model.md#publication) from the submitted bytes, including file sizes and SHA-256 hashes, under the binding's data-model version. If `expected_revision_digest` is supplied, compare it with the generated manifest's digest even on retries. A mismatch fails with `InvalidSubmission` and reason `manifest_digest_mismatch`.
- **Retain the revision.** Before publication, verify and retain the complete revision under [Integrity and verification](data-model.md#integrity-and-verification). Verify any retained snapshot before reuse, including on a retry.
- **Commit.** The backend MUST commit publication and its index precondition as one change. The same change MUST select the revision and advance `updated_at` under [Craft index updates](#craft-index-updates).
  - For a new revision, record the publication actor, time, and optional `source` in the same change.
  - For a listed digest, preserve its original bytes, manifest-bound properties, publication metadata, and revocation.
- **Verify the acknowledgement.** On success, `craft.index.default_revision_digest` MUST equal the generated manifest's digest. The client MUST verify that equality before accepting the result.

<a id="crafts-publish"></a>

#### 4.4.2 `crafts/publish`

`crafts/publish` creates a Craft with its first complete revision under [Publication requirements](#publication-requirements).

The backend MUST reject it if the store already has an entry for the Craft's `id`, subject to the [idempotent retry rules](#idempotent-retries).

**Retry.** Success if all conditions hold for the entry with the input `id`.

- The generated manifest digest is its only revision and its default revision.
- The recorded publication `by` matches the actor resolved for this call.
- The recorded `source` matches what this request would record.

<a id="crafts-update"></a>

#### 4.4.3 `crafts/update`

`crafts/update` selects a replacement default revision for an existing Craft by stable ID. Follow [Publication requirements](#publication-requirements) and [Craft index updates](#craft-index-updates).

- **Identity.** Resolve the Craft by stable ID. A missing ID fails with `NotFound`.
- **History.** A new revision MUST extend the current default's provenance. The current provenance MUST be an exact prefix of the input's. The first added `revised` event's `parent` MUST be the current default digest. Otherwise reject with `InvalidSubmission` and reason `invalid_data`.
- **Selection.** Preserve the [Craft index](data-model.md#craft-index) history and lifecycle state. Reselecting an older revision restores its name. Selecting a deleted revision fails with `Deleted`.

**Retry.** Success if the default revision is the generated manifest's digest.

<a id="craft-deprecation-and-revocation"></a>

### 4.5 Craft lifecycle

The [Craft index lifecycle rules](data-model.md#craft-index) define deprecation, revocation, and deletion. Setting or clearing lifecycle state follows [Craft index updates](#craft-index-updates).

The backend derives recorded attribution from the acting identity. When setting state with `crafts/deprecate` or `crafts/revisions/revoke`, the backend MUST assign `at` equal to the resulting index's `updated_at`.

Revoke and Unrevoke apply to listed revisions. The backend MUST reject an unlisted revision or return `Deleted` for a deleted revision.

<a id="crafts-deprecate"></a>

#### 4.5.1 `crafts/deprecate`

`crafts/deprecate` sets the whole Craft's `deprecated` object.

**Retry.** Success if `deprecated` has the acting identity and requested fields.

<a id="crafts-undeprecate"></a>

#### 4.5.2 `crafts/undeprecate`

`crafts/undeprecate` removes the whole Craft's `deprecated` object.

**Retry.** Success if the Craft has no `deprecated` record.

<a id="crafts-revisions-revoke"></a>

#### 4.5.3 `crafts/revisions/revoke`

`crafts/revisions/revoke` sets the `revoked` object of one revision.

**Consumer.** Consumers MUST tolerate partial success across separate revision calls.

**Retry.** Success if the revision's `revoked` has the acting identity and requested fields.

<a id="crafts-revisions-unrevoke"></a>

#### 4.5.4 `crafts/revisions/unrevoke`

`crafts/revisions/unrevoke` clears the `revoked` object of one revision.

**Retry.** Success if the revision has no `revoked` record.

<a id="crafts-delete"></a>

#### 4.5.5 `crafts/delete`

`crafts/delete` applies the [Craft index precondition](#craft-index-updates) and [shared deletion guarantees](#deletion). Return the complete [Craft tombstone](data-model.md#craft-tombstone).

**Later operations.** Operations that resolve the Craft's ID MUST fail with `Deleted`, subject to the retry rule below.

**Retry.** Success if the Craft has a tombstone.

<a id="crafts-revisions-delete"></a>

#### 4.5.6 `crafts/revisions/delete`

`crafts/revisions/delete` removes a revision under the [Revision deletion rules](data-model.md#revision-deletion) and [shared deletion guarantees](#deletion).

- **Precondition.** Apply the [Craft index update rules](#craft-index-updates) and reject a revision the index does not list. A request for the default revision MUST fail with `InvalidParameter` and reason `default_revision_deletion`. Use [Update](#crafts-update) to select another default first.
- **Later operations.** Resolving or reusing the deleted digest MUST fail with `Deleted`, subject to the retry rule below. The digest stays reserved even if the caller submits the same bytes again.

**Retry.** Success if the revision is deleted.
