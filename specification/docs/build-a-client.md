# Build a CSP client

A CSP client lets users and agents find and use Crafts. Start with a read-only
experience that searches one store and opens a verified Craft. Use the same
[specification revision](../README.md#version-ownership-and-compatibility)
as the backend you test against.

1. **Connect to a trusted backend.** Try the [Python SDK example](../../sdk/docs/build-a-client.md#connect-to-a-file-store).
   It starts a local backend, searches for `retry`, and prints the verified Craft's name and digest.
   In your client, start a [registered backend](../spec/protocol.md#backend-registration)
   over [stdio](../spec/protocol.md#stdio). Use [`rpc.discover`](../spec/protocol.md#rpc-discover)
   to check the binding version and available methods before making other calls.
2. **Find a Craft.** Follow the [read sequence](MINIMAL.md#consumer) to resolve a configured store and search or list its Crafts.
   For a Search hit, append `@` and `hit.craft.revision.digest` to `hit.craft.uri` to pin the revision you found.
   Show previews as data and label lifecycle state as described in the
   [client requirements](../spec/client-requirements.md#discovery-presentation).
3. **Fetch and verify the selected revision.** Follow the
   [verified retrieval example](MINIMAL.md#verified-retrieval-example)
   to check the Craft, manifest, and any assets you retrieve. Apply the
   [lifecycle rules](../spec/client-requirements.md#search-and-use) before using the revision.
   Before adopting it, [audit the content and bind the verdict to its digest](../spec/client-requirements.md#adoption-and-updates).
4. **Test what users see when a check fails.** Cover an unsupported binding
   version, a digest mismatch, and a revoked revision. Reuse the
   [conformance cases](../conformance/README.md) for parsing, integrity, and
   index history.
