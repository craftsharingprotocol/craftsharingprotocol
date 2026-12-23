---
id: minimal-implementation
title: Minimal implementation
sidebar_position: 8
---
# Minimal implementation

A **Craft** has a stable ID. A **revision** is one immutable version of it.
The store's **index** records the current default revision and lifecycle state.
Read a specific revision, verify it, and use the index to decide how to act.

<a id="consumer"></a>

## Read one Craft

Start a [trusted registered backend](../spec/protocol.md#backend-registration) over [stdio](../spec/protocol.md#stdio).
All calls below use JSON-RPC 2.0.

1. Call [`rpc.discover`](../spec/protocol.md#rpc-discover) with no parameters.
   Check that you support `info.version` and that the backend advertises the methods you need.
2. Call [`stores/resolve`](../spec/protocol.md#stores-resolve) with `store_uri` set to `csp+https://github.com/example/store`.
   Verify `result.store.metadata` against `result.store.metadata_digest` and follow the [canonical URI checks](../spec/protocol.md#stores-resolve) before using the URI.
3. Find the Craft ID and default digest with [List](../spec/protocol.md#crafts-list) for one store or [Search](../spec/protocol.md#crafts-search) across stores. To reread a particular revision, use its saved pin as shown below.

<a id="verified-retrieval-example"></a>

### Fetch and verify

Call [`crafts/fetch`](../spec/protocol.md#crafts-fetch) with a pinned URI to read the exact revision.
In this example, you have a pin for an older revision. Since you saved it, the store has published a new default and deprecated the Craft.

<!-- example: examples/minimal/fetch-request.json BEGIN -->
```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "method": "crafts/fetch",
  "params": {
    "craft_uri": "csp+https://github.com/example/store#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:9526c8d70da8a8bb01b41f8f6e09bee063531e67acb42c95402ed2647c35d346"
  }
}
```
<!-- example END -->

Validate the response shape, Craft ID, and revision selection.
The returned index must list the selected digest.

| In `result.craft` | What the client does |
| --- | --- |
| `revision` | Hash the RFC 8785 JSON encoding of `manifest` with SHA-256 and compare it with the pin. [Rebuild `CRAFT.md`](../spec/data-model.md#publication) from `metadata` and exact `content.text`. Check its byte length and SHA-256 against the manifest. |
| `index` | `default_revision_digest` points to the new default. Apply [current lifecycle state](../spec/client-requirements.md#search-and-use) to the selected revision. This Craft is deprecated, so warn before adoption. |
| `index_digest` | Save this digest to make a change against the index you reviewed. |

<details>
<summary>Fetch response</summary>

The illustrative index includes the selected revision and the newer default. The index digest is computed from the index shown.

<!-- example: examples/minimal/fetch-response.json BEGIN -->
```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "result": {
    "craft": {
      "revision": {
        "digest": "sha256:9526c8d70da8a8bb01b41f8f6e09bee063531e67acb42c95402ed2647c35d346",
        "manifest": {
          "csp_spec": "0.19.0",
          "craft_document": {
            "sha256": "98a18572f57ef7a850d33c9a9b5b51fdab1dea47c2eb2d32a9af051f6c966b30",
            "size": 385
          }
        },
        "metadata": {
          "csp_spec": "0.19.0",
          "id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
          "name": "retry-helper",
          "description": "Bound retries",
          "kinds": ["procedure"],
          "applicability_contexts": ["Transient failures"],
          "provenance": [{
            "action": "created",
            "at": "2026-09-21T13:07:00.000Z",
            "by": "github.com/alice",
            "environment": {
              "csp.client.name": "sdk",
              "csp.client.version": "0.1.0"
            }
          }]
        },
        "content": {"text": "Retry carefully.\n"}
      },
      "index": {
        "csp_spec": "0.19.0",
        "id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
        "default_revision_digest": "sha256:f95cef4531ae2df99d463981e0c5281802874fe46aa57514aca820ff41c261d3",
        "updated_at": "2026-09-22T13:07:00.000Z",
        "deprecated": {
          "at": "2026-09-22T13:07:00.000Z",
          "by": "github.com/alice",
          "reason": "Maintenance paused"
        },
        "revisions": {
          "sha256:9526c8d70da8a8bb01b41f8f6e09bee063531e67acb42c95402ed2647c35d346": {
            "published_at": "2026-09-21T13:07:00.000Z",
            "by": "github.com/alice"
          },
          "sha256:f95cef4531ae2df99d463981e0c5281802874fe46aa57514aca820ff41c261d3": {
            "published_at": "2026-09-22T11:07:00.000Z",
            "by": "github.com/alice"
          }
        }
      },
      "index_digest": "sha256:05a7adbb1f28e13de2e5161b487d4cdcba66c4d77a5b64fd5f4b047d65ca194f"
    }
  }
}
```
<!-- example END -->

</details>

If you need an asset, pass the same pinned URI and the asset's path to [`crafts/assets/fetch`](../spec/protocol.md#crafts-assets-fetch).
Verify its bytes against the manifest.
[Audit the content](../spec/client-requirements.md#adoption-and-updates) before adopting the Craft.

<a id="optional-areas"></a>

## Change the Craft's lifecycle state

If discovery advertises [`crafts/undeprecate`](../spec/protocol.md#crafts-undeprecate) and you have write access, you can clear this Craft's deprecation.
Use its unpinned URI and the `index_digest` returned by Fetch.

<!-- example: examples/minimal/undeprecate-request.json BEGIN -->
```json
{
  "jsonrpc": "2.0",
  "id": 4,
  "method": "crafts/undeprecate",
  "params": {
    "craft_uri": "csp+https://github.com/example/store#craft_4z3gq4mysx9j79mr9dby5grfgq",
    "expected_index_digest": "sha256:05a7adbb1f28e13de2e5161b487d4cdcba66c4d77a5b64fd5f4b047d65ca194f",
    "reason": "Maintenance resumed"
  }
}
```
<!-- example END -->

| Outcome | Next action |
| --- | --- |
| Success | Use the returned index and digest. The index changes when deprecation clears, and its default revision stays the same. |
| `PreconditionFailed` | Fetch and review the current index before submitting another change. |
| Reply lost | You may [retry the identical mutation](../spec/protocol.md#idempotent-retries) with the same acting account, within a retry bound. If deprecation is already cleared, the backend returns the current index without another change. |

<a id="read-only-backend"></a>

## Serve a read-only store

Use the [file-store layout](../spec/data-model.md#storage-layout) for the store metadata, Craft index, and revision files.
Implement the [required methods](../spec/protocol.md#capabilities).
[Build a backend](build-a-backend.md) walks through setup and validation.
