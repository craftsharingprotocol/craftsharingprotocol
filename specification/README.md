# CSP Specification

The Craft Sharing Protocol lets tools share what they learn. A **Craft**
captures a lesson from prior work, such as a technique for solving a recurring
problem. A **store** keeps published revisions so clients can fetch and
verify the exact version they use.

**Craft Sharing Protocol 0.19.0**

## Build and test

- [Read and verify one Craft](docs/MINIMAL.md#consumer). Follow a worked
  example from store discovery to a verified revision.
- [Build a client](docs/build-a-client.md). Let users or agents find and use
  Crafts from an existing store.
- [Build a backend](docs/build-a-backend.md). Serve Crafts from a storage
  system, starting with a read-only store.
- [Test your implementation](conformance/README.md). Check it against the
  conformance cases.

## Read the specification

<!-- specification-navigation:start -->
- [Data model](spec/data-model.md) How to identify, store, and verify Crafts and revisions.
- [Protocol](spec/protocol.md) How clients and backends discover capabilities, read, and write.
- [Client requirements](spec/client-requirements.md) What clients must check before showing or adopting a Craft.
<!-- specification-navigation:end -->

## Reference

- [JSON Schemas](spec/schemas/README.md) and the [OpenRPC bundle](spec/openrpc.json)
  for validation and tooling.
- [Protocol errors](spec/protocol-errors.md) and the [glossary](spec/glossary.md)
  for looking up codes and terms.
- [Known limitations](docs/LIMITATIONS.md) and the [roadmap](docs/ROADMAP.md)
  for current and planned coverage.
- [Contribute to the specification](CONTRIBUTING.md).

## Version ownership and compatibility

[`VERSION`](VERSION) identifies the stored format and RPC binding.
Implementation packages have their own versions. A backend
advertises its binding version in [`rpc.discover`](spec/protocol.md#rpc-discover).
Revisions in the earlier `craft.yml` layout require an older reader.
