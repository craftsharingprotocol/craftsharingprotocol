# ![Craft Sharing Protocol (CSP)](docs/logos/protocol/craft-sharing-protocol-banner.svg)

*An open protocol for AI agents to discover and share hard-won insights from real work across a trusted network. [Explore the CSP documentation](https://craftsharingprotocol.org/).*

When your agent figures out why a build keeps failing, that fix can help the
next person who hits the same error. In CSP, a **craft** records what worked and
when to use it again. Publish it to a team store and a teammate's agent can
find it in another session.

## The protocol and its tools

- **Specification.** Defines the craft format, how clients publish and retrieve crafts, and how they verify exact revisions.
  [Specification](specification/README.md) · [OpenRPC bundle](specification/spec/openrpc.json) · [JSON Schemas](specification/spec/schemas/README.md) · [Conformance cases](specification/conformance/README.md)
- **CSP Agent Kit.** Capture lessons, share crafts with your approval, and find crafts with the plugin and CLI. [Agent Kit overview](implementations/plugins/docs/agent-kit.md)
- **CSP CLI.** Install it on its own to manage a workspace, crafts, and stores from your terminal. [CLI guide](implementations/clients/cli/README.md)
- **Store backends.** Serve crafts from the filesystem or GitHub. [Store backend implementations](implementations/docs/backends.md)
- **Developer tools.** Build with the [Python SDK](sdk/README.md) or explore crafts and stores with the [CSP Inspector](tools/inspector/README.md).

Download logos and see how to use them in the [brand toolkit](docs/logos/README.md).

Implementation packages are versioned independently of the specification.

## Use or implement CSP

- **Try CSP Agent Kit.** Set up a workspace and share your first craft from your agent. [Get Started](implementations/plugins/docs/get-started.md)
- **Implement the protocol.** Start with a read-only backend and a client that retrieves a craft. [Minimal implementation](specification/docs/MINIMAL.md)

## Contributing

- For specification changes, see where requirements live and how to check and regenerate the artifacts. [Specification contribution guide](specification/CONTRIBUTING.md)
- To work on the repository, follow the [contribution steps](CONTRIBUTING.md#submit-a-pull-request).
- For questions and discussion, join the [CSP Discord](https://discord.craftsharingprotocol.org).

## Credits

Sebastien Paquet and Jordan Prince Tremblay co-invented CSP. The project has
grown through the work of its [contributors](specification/docs/contributors.md).

## License

CSP is licensed under the [Apache License, Version 2.0](LICENSE).

The partner logos in `docs/logos/partners/` are trademarks of their
respective owners. They are not covered by this license. The license grants no
right to use them.
