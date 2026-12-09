# CSP conformance cases

These language-neutral cases exercise requirements of the CSP 0.19.0.
Use the [same revision](../README.md#version-ownership-and-compatibility)
for the cases, schemas, and specification.

| Type of test | What it checks |
| --- | --- |
| [Data model](cases/data-model/) | Can an implementation parse Craft documents, validate metadata and verify revision bytes? |
| [Protocol](cases/protocol/) | Do requests, responses, digests and errors agree with the protocol? The writable backend cases below exercise a running server. |
| [Client requirements](cases/client-requirements/) | Does a client detect which paths changed between two revisions before adopting an update? |

To run the writable backend cases against the file implementation or your own
server, follow the [conformance tool guide](../../tools/conformance/README.md).

## Data model

The suites include valid and invalid inputs. For example, a parser must reject
the duplicate key in `{"a":1,"a":2}`.

## Protocol

### Writable backend cases

Run the `craft-writes` cases against an initialized, disposable store. Discover the
methods needed for the selected cases before making any writes. For each case,
read the supplied Craft document bytes, assign a fresh ID and unique name,
preserve the body, and publish the resulting revision. Perform each observation through RPC.

| Case | Required behavior |
| --- | --- |
| [publish-pinned-asset](cases/protocol/craft_writes_publish.json) | Include the supplied asset at `asset_path` as nonexecutable Markdown. Require the acknowledged digest to match the submitted revision. Fetch by revision pin and compare the committed index, manifest, Craft bytes, and separately fetched asset bytes with the publication. |
| [retry-update](cases/protocol/craft_writes_update.json) | Update revision A to B with `revised_body` and a revised provenance event whose parent is A. Retry the identical update with A's original index digest and require the same committed index. Reselect A with that stale digest and require `PreconditionFailed`. Verify the index is unchanged, B is the default, and both pinned revisions retain their bytes. |
| [fetch-unpinned-asset](cases/protocol/craft_writes_asset.json) | Publish the supplied nonexecutable Markdown asset. Request it by path with an unpinned Craft URI and require the expected error, reason, and resource kind. Repeat with the published revision pin and require the original bytes. |
| [stale-deprecation](cases/protocol/craft_writes.json) | Deprecate with the supplied reason and a well-formed stale index digest. Require the expected error and parameter, then fetch and verify the full index and digest are unchanged. Repeat with the current digest and verify the committed index, changed digest, and deprecation reason. |

For the two rejection cases, `valid` describes the unpinned asset request or the
stale deprecation. Each case leaves its published Craft in the store.

<details id="store-resolution-cases">
<summary>Manual store resolution cases</summary>

Exercise [Resolve](../spec/protocol.md#stores-resolve) against a scripted backend
registered for `csp+https://example.com/teams/`. The client requests
`csp+https://example.com/teams/Work`. Each reply carries valid store metadata
and a matching digest. The replies below show the metadata `uri`.

- **In-scope alternate spelling.** Both replies return `csp+https://example.com/teams/work`. Accept that canonical URI and reuse its existing trust, subscription, cache, and freshness keys.
- **Outside registration scope.** The first reply returns `csp+https://example.com/other/work`. Reject after one call and leave store state untouched, even if another registration serves that URI.
- **Confirmation changes URI.** The first reply returns `csp+https://example.com/teams/work`. The confirmation returns `csp+https://example.com/teams/Work`. Reject after two calls and leave store state untouched.

</details>

## Client requirements

The [client-requirements suite](cases/client-requirements/) checks which paths changed between two revision manifests during adoption and updates.

## Case format

Each JSON suite beneath `cases/` contains `format_version` (currently `1`),
`spec_version`, `operation`, `description`, and a non-empty `tests` array.
Each test has a unique `id` within its file, a `description`, a `rule` reference
relative to the `spec/` directory, an `input`, and a boolean `valid` expectation.
The machine-readable contract is [suite.schema.json](suite.schema.json).
`valid` applies only to the named operation. A successful parsing or schema
case does not establish that a complete CSP resource is valid.

Each suite exercises one operation. Schema cases are grouped by resource or shared definition.

Readers must reject unsupported case-format versions and report unsupported
operations explicitly. Do not silently count an unexecuted case as passing.
Error text and implementation-specific exception names are not compared.

An input byte value is exactly one of:

- `{"source": "fixtures/reference-revision/CRAFT.md"}`: read the file relative
  to this directory as bytes.
- `{"hex": "ff"}`: decode lowercase hexadecimal byte pairs separated by single
  spaces. Use only for short encoding tests, such as invalid UTF-8 or a byte
  order mark. The case format limits this representation to 32 bytes.

Prefer named, readable fixture files. Metadata byte fixtures are YAML; parsing cases
retain literal duplicate keys and whitespace; revision files preserve the exact
bytes used by their expected hashes. Hex keeps otherwise invisible encoding
errors visible during review.

Never parse and reserialize those bytes before validation. The fixture directory
has Git text conversion disabled so line endings cannot change on checkout.
An input file's `executable` flag is explicit and independent of checkout mode.

| Operation | Input and expected behavior |
| --- | --- |
| `schema` | Resolve `schema` relative to `../spec/schemas/`, including its optional JSON Pointer fragment. Validate `data` with JSON Schema Draft 2020-12. Enable format checking. Resolve references locally, without network retrieval. |
| `parse_object` | Decode `bytes` using `encoding` (`json` or `yaml`). Enforce the supplied byte `limit`, strict UTF-8, an object root, and the cited parser rules. YAML inputs represent the frontmatter mapping before resource validation. |
| `metadata` | Validate the supplied `bytes` as the YAML mapping extracted from `CRAFT.md` frontmatter, including semantic checks. |
| `metadata_history` | Parse the semantic `parent` and `child` metadata objects, then require identity, parent digest, and provenance preservation. Evidence is selected independently for each revision. |
| `revision` | Verify the complete `files` array against `expected_digest`. Every file supplies `path`, `bytes`, and `executable`. Follow the specification's verification order. |
| `content` | Verify the manifest and complete `CRAFT.md` in `files` against `expected_digest`, then verify any supplied assets. Unfetched files do not establish completeness or prevent use of verified content. |
| `manifest_diff` | Compare validated manifest inventories and report every differing path, including mode and media-type changes. |
| `index_digest` | Serialize the complete `index` using RFC 8785. Compare its bytes with `expected_serialization` and its SHA-256 with `expected_digest`; reject a mismatch. |
| `canonical_json` | Serialize the `value` object using RFC 8785 and compare its exact bytes with `expected_serialization`. Invalid Unicode or unsupported numeric values MUST be rejected. This operation checks serialization, not resource validity. |
| `canonical_craft_document` | Serialize `metadata` and `body` under [Publication](../spec/data-model.md#publication) and compare the exact bytes with `expected_serialization`. |
| `index_history` | In a fresh consumer state, parse and accept the ordered `entries` for `store` and Craft `id`. All entries before the final one are valid setup. `valid` describes acceptance of the final entry. Rejection must preserve the last accepted state. These entries are semantic JSON objects, not integrity-sensitive byte fixtures. |

## Checking the corpus

From the specification's `conformance/` directory, run:

```sh title="Terminal"
uv run check.py
```

The specification owns corpus consistency, rule references, structural schema
cases, and annotated data-model examples. The checker runs independently with
its declared dependencies. Each implementation runs the same cases against its own operations.

## Coverage

This corpus covers strict parsing, resource and shared-definition schemas, Craft
metadata semantics, revision ancestry and evidence selection, complete Craft revision
integrity, and consumer index freshness and publication history. Schema cases include
optional fields that an implementation may omit.
The reference revision's expected digest is fixed independently of the SDK.

It does not yet cover every normative requirement. In particular, full Store
semantics, all content formats, publication sanitization, filesystem
materialization, and backend authorization, atomicity,
durability, and recovery need further cases or integration tests. Passing this
corpus alone is not a claim of full CSP conformance.

Add expectations from the normative specification, including valid and invalid
examples. Do not generate expected validity by asking the implementation under
test. Changes to fixture bytes require deliberate review of affected hashes.
