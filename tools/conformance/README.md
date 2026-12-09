# Conformance Test Runner

The `csp-conformance` command starts your backend and checks how it responds
to writes. Each test creates a new Craft. Use a disposable store.

## Test your own backend

Try the suite with the installed POSIX file backend first. You need uv, Python
3.11 or later within the supported range, and macOS or Linux.

### 1. Install the tools

Start in an empty folder. uv installs the SDK, the example backend, and the
runner from Git. The runner includes the cases, schemas and fixtures from its
specification revision.

```sh title="Terminal"
uv init --bare --python 3.11
repo=git+https://github.com/craftsharingprotocol/craftsharingprotocol.git
uv add "csp-sdk @ ${repo}#subdirectory=sdk" \
       "csp-backend-file @ ${repo}#subdirectory=implementations/backends/file" \
       "csp-conformance @ ${repo}#subdirectory=tools/conformance"
```

### 2. Create a disposable store

```sh title="Terminal"
uv run python -m csp_sdk.examples.create_demo_store practice
```

The final line shows the store address. Copy it for the next step. Save this
[registration](examples/file.json) as `file.json` in the same folder.
It tells the runner which command to start and which identity can write.

```json
{
  "transport": "stdio",
  "uri_prefixes": ["csp+file://"],
  "command": ["csp-backend-file", "serve", "--stdio", "--root", "practice", "--user-uri", "example.com/author"]
}
```

### 3. Run the four write tests

Replace the example URI below with the one printed in step 2.

```sh title="Terminal"
uv run csp-conformance --registration file.json --suite craft-writes \
  --store csp+file:///home/alex/project/practice/demo
```

A successful run prints the specification commit and one `PASS` per case:

```text
PASS stale-deprecation
PASS fetch-unpinned-asset
PASS publish-pinned-asset
PASS retry-update
```

The runner exits with status 0 when all selected tests pass. To investigate one
case, add `--case retry-update`. A missing backend method or failed check exits
with status 1.

## Use another backend

Create a disposable writable store on that backend. In `file.json`, set
`command` to its stdio executable and arguments, and `uri_prefixes` to the
addresses it serves. Run the same command with your store URI. For GitHub, see
the [example registration](examples/github.json) and [backend setup](../../implementations/backends/github/README.md).

The [specification conformance cases](../../specification/conformance/README.md#writable-backend-cases)
describe the behavior each test checks. To test another committed specification,
pass `--spec /path/to/specification`.
