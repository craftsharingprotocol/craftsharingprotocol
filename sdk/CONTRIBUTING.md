# Work on the Python SDK

Run the following commands from `sdk/` with uv, Node.js and the supported Python interpreters installed.

| Task | Command |
| --- | --- |
| Run unit tests | `make test` |
| Run lint, type checks and unit tests | `make check` |
| Test supported Python versions | `make test-matrix` |
| Run conformance against the adjacent specification | `make test-conformance CSP_SPEC_ROOT=../specification CSP_SPEC_REVISION="$(git -C ../specification rev-parse HEAD)"` |
| Regenerate SDK error metadata and its reference | `node scripts/generate-errors.js --spec ../specification/spec/openrpc.json --write` |

For an external specification checkout, set `CSP_SPEC_ROOT` to its path and
`CSP_SPEC_REVISION` to the expected full commit SHA. See the [SDK Makefile](Makefile)
for build and property-test targets.
