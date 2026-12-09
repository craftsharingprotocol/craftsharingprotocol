# CLI tests

Run these targets from `implementations/clients/cli/`:

| Target | Coverage |
| --- | --- |
| `make test` | Unit, integration, and architecture tests with four workers and work stealing |
| `make test-unit` | Isolated parsing, transformations, and rules with explicit or fake dependencies |
| `make test-integration` | Commands, workspace persistence, real SDK behavior, and backend processes |
| `make test-architecture` | CLI import direction, public exports, and package boundaries |
| `make test-properties` | Hypothesis exploration, run separately from the default suite |
| `make coverage` | Default suite with branch coverage and the configured minimum |
| `make test-matrix` | Default suite on every supported Python version; Python 3.11 includes coverage |

Use `PYTEST_ARGS` for selection or profiling, for example:

```sh
make test-unit PYTEST_ARGS='-k TestOutputMode'
make test-integration PYTEST_ARGS='--durations=20 --durations-min=0.01'
make test TEST_WORKERS=0 PYTEST_ARGS='-k TestCraftCreationRejection'
```

Group related behavior in `Test...` classes. Name test functions for observable
outcomes and type fixture inputs and returns. Use plain functions for standalone
cases. Keep helpers outside test classes and share fixtures through `conftest.py`
or a named helper module. Avoid importing helpers from another test module.

Integration fixtures create fresh mutable state per test. Initialize a real
workspace only when the behavior needs one. Early input rejection should prove
that it fails without initialization or backend access. Retain process tests for
transport, locking, and installed command behavior. The crowded-directory search
case protects scope confinement and belongs in the integration suite.

Architecture checks inspect this component and its checkout tools. MCP owns its
adapter checks. The harness selects component targets, runs compatibility matrices,
and checks repository tooling. Full validation includes every category; focused
targets are for development.
