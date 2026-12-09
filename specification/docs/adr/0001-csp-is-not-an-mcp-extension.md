# 0001. CSP is not an MCP extension

* **Status:** Accepted
* **Confidence:** Medium

## Decision
CSP is a standalone JSON-RPC 2.0 protocol, defined by its own [OpenRPC](../../spec/openrpc.json) contract. It is not specified as an extension of the Model Context Protocol. Standing alone lets CSP ship as a draft without depending on another protocol, and keeps its clients open beyond agents.

## Context & Forces
- Agents reach CSP through the CSP plugin and CLI.
- CSP is a pre-release draft and may change.
- Clients are not only agents. A backend can be hosted as an HTTP API for an app.

## Alternatives Considered
* **Define CSP as an MCP extension:** Backends become MCP servers. *Pros:* inherits MCP's HTTP transport and authorization. *Cons:* every backend and consumer depends on MCP's lifecycle, transports, and spec versions while CSP is still a draft.
* **Keep CSP standalone:** Chosen. *Pros:* no protocol dependency, any client can use it. *Cons:* CSP must specify its own HTTP transport and authentication.

## Consequences
- CSP must specify its own HTTP transport and authentication.
- CSP can still adopt the MCP authorization profile for that transport without becoming an extension.
