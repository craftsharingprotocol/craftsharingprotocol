# Developer Tools

Everything below is open source and works against the same protocol. Start at the top and go as deep as you like.

<!-- build-rows:start -->
- **Read.** The [specification](../../specification/README.md), its [OpenRPC file](../../specification/spec/openrpc.json), and [JSON Schemas](../../specification/spec/schemas/README.md) for every file.
- **Try.** Use the [CSP Inspector](../../tools/inspector/README.md) to explore stores and try backend requests in your browser. [Start it](../../tools/inspector/README.md#start), then send `crafts/fetch`.
- **Build.** The [Python SDK](../../sdk/README.md) helps you build CSP clients and backends in Python and verifies crafts. The [file](../../implementations/backends/file/README.md) and [GitHub](../../implementations/backends/github/README.md) backends are working examples. Test writes against a disposable store with the [backend conformance runner](../../tools/conformance/README.md).
- **Integrate.** Add CSP to your own tools and workflows. [CSP Agent Kit](../../implementations/plugins/docs/agent-kit.md) is a working example.
<!-- build-rows:end -->

[Build a minimal implementation →](../../specification/docs/MINIMAL.md)
