# Build a backend

You can serve Crafts from a database, an object store, or an existing knowledge
service. For example, a team could expose a curated catalog as a read-only CSP
store and keep publishing in the tools it already uses.

Follow the [backend implementation guide](../../../specification/docs/build-a-backend.md)
for the required operations and conformance checks. For a Python backend, use the
[SDK's backend helpers](../../../sdk/docs/build-a-backend.md).

## Connect it to the CSP CLI

Register the backend's launch command and the store URI prefixes it serves in
[`servers.yml`](../../clients/cli/docs/workspace/servers.yml.md).
Run [`csp status`](../../clients/cli/docs/commands/status.md) to check that the
CLI can start the backend and discover its protocol.
