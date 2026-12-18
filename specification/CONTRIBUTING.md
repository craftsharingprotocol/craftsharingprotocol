# Contributing to the CSP specification

Run these commands from the directory containing this file. The checks require
Node.js, npm, and [uv](https://docs.astral.sh/uv/).

```sh
npm ci
make check
```

## Where to edit

| Requirement | Source |
| --- | --- |
| Resource identity, integrity, lifecycle, and relationships | [Data model](spec/data-model.md) |
| Resource fields, descriptions, requiredness, and structural constraints | [JSON Schemas](spec/schemas/README.md) |
| RPC signatures, projections, field meanings, defaults, bounds, and error allocations | [Edit the OpenRPC source](spec/openrpc-src.json) |
| Authorization, ordering, concurrency, recovery, and transport | [Protocol](spec/protocol.md) |
| Discovery presentation, adoption, and use | [Client requirements](spec/client-requirements.md) |

Resource schemas are shared by the data model and OpenRPC. Keep the OpenRPC
descriptions readable on their own. Use the prose chapters for behavior and
consumer obligations. Conformance cases derive their expectations from the
specification. See the [corpus guide](conformance/README.md) before editing
fixtures or adding cases.

For wire contract proposals, see the [proposed API design principles](docs/adr/0002-api-design-principles.md)
and the other [architecture decision records](docs/adr/).

## Section links

Use explicit lowercase, hyphen-separated IDs for the data model and protocol.
Place `<a id="craft-metadata"></a>` on its own line immediately above the
heading, with a blank line between them. Link to the ID as `#craft-metadata`
or `data-model.md#craft-metadata`. Keep the ID stable when the heading changes.

For an RPC section, replace `/` and `.` in the method name with `-`.
For example, link `crafts/assets/fetch` as `#crafts-assets-fetch` and
`rpc.discover` as `#rpc-discover`.

## Regenerate artifacts

To include a term in the glossary, place `<!-- glossary -->` and a blank line
before its definition in the data model or protocol. Start the definition with
`**Term.**` and keep it in one paragraph in a numbered section with a stable
anchor. The paragraph can wrap across source lines. Run `make spec-glossary`
and commit the generated page.

After changing the OpenRPC source or resource schemas, run:

```sh
make spec-tables error-contract openrpc-bundle
```

Commit the regenerated data-model field tables, error reference, and OpenRPC
bundle. The OpenRPC generator resolves file-relative JSON pointers within
`spec/` and embeds the standard discovery schemas from the locked npm
dependencies. `make check` verifies artifact freshness, the contracts and
their examples, and the portable corpus.

The JSON examples in `docs/MINIMAL.md` are generated from the files that their
`<!-- example: … -->` markers name under `docs/examples/`. Edit those files,
not the blocks in the guide. Write `{{csp_spec}}` where the specification
version belongs; the generator fills it in from `VERSION`. Write
`{{craft_document_sha256}}`, `{{craft_document_size}}`, `{{revision_digest}}`,
or `{{index_digest}}` where a computed value belongs. The generator parses each
file as JSON before it fills placeholders, so write every placeholder inside a
JSON string. A string that holds only a number placeholder becomes a bare
number: write `"size": "{{craft_document_size}}"` to get `"size": 385`. After
editing an example or bumping the specification version, run
`make spec-examples` and commit the updated guide.

## Publish a specification release

Compatible changes keep the stored format and binding version. Incompatible
core field or behavior changes require a new specification version. Before 1.0,
increment the minor version. From 1.0 onward, increment the major version. An
optional core field is incompatible when strict readers reject it. Existing
extension entries use the current version.

After the specification changes have landed on `main`, prepare release notes for
that commit. Summarize the contract changes and link to the versioned docs and
schemas. From the repository root, run:

```sh
./scripts/release_spec.sh origin/main release-notes.md
```

The command reads `specification/VERSION` at that commit, publishes its `spec-v`
tag, and creates the GitHub Release. GitHub's default latest release remains
available for the plugin and CLI channel.
