# Build a CSP backend

A CSP backend serves Crafts from a storage system. It owns storage, credentials,
and access control. Start with a read-only backend that serves an existing store.
Use the same [specification revision](../README.md#version-ownership-and-compatibility)
for the protocol, schemas, and test fixtures.

1. **Map one store to your storage system.** Start with one Craft and one published revision.
   Use the [storage layout](../spec/data-model.md#storage-layout) and the [worked Fetch response](MINIMAL.md#verified-retrieval-example) for a sample index and published revision.
2. **Serve the read operations over stdio.** Implement the [required methods](../spec/protocol.md#capabilities) using the [OpenRPC contract](../spec/openrpc.json).
   Call `rpc.discover` and check that the response includes the binding version, message limits, and all six required methods.
   The [Python backend tutorial](../../sdk/docs/build-a-backend.md) shows how to register the file backend’s storage callbacks.
3. **Verify the read path.** Enforce [store access](../spec/protocol.md#audience-and-authorization) and verify the manifest and Craft bytes before returning a revision.
   Start [CSP Inspector](../../tools/inspector/README.md#start) with your URI prefix and backend command.
   Send `crafts/search` for your store. Take a hit's `craft.uri`, append `@` and its `craft.revision.digest`,
   and send the resulting URI as `craft_uri` to `crafts/fetch`.
   Check that `revision.metadata.id` and `revision.digest` under `result.craft` match the ID and digest in your pin.
4. **Test cases that can fail.** Use the [conformance cases](../conformance/README.md)
   for document and integrity checks. Add integration tests for a denied store
   read and a corrupted revision.

If you read local files, follow the [safe file access rules](../spec/data-model.md#safe-file-access).
If you return file URLs, follow the [download URL rules](../spec/protocol.md#download-urls).

To add writes, follow the [write guarantees](../spec/protocol.md#write-guarantees)
and the rules for the methods you support. Test preconditions and recovery
before advertising a write method.

## Check Search coverage

For a request that searches two stores for `retry` with `limit: 1`, suppose the first store has two matches and the second is unavailable. A conforming [Search response](../spec/protocol.md#report-coverage-and-failures) returns one hit, one `result_limit` omission, and the second store's `Unavailable` error.
