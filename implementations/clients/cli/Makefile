.PHONY: test test-unit test-integration test-architecture test-properties test-matrix coverage

TEST_WORKERS ?= 4
PYTEST_ARGS ?=

test:
	uv run --locked pytest tests/ -q --tb=short -n $(TEST_WORKERS) $(PYTEST_ARGS)

test-unit:
	uv run --locked pytest tests/unit -q --tb=short $(PYTEST_ARGS)

test-integration:
	uv run --locked pytest tests/integration -q --tb=short -n $(TEST_WORKERS) $(PYTEST_ARGS)

test-architecture:
	uv run --locked pytest tests/architecture -q --tb=short $(PYTEST_ARGS)

test-properties:
	uv run --locked pytest tests/property -q --tb=short $(PYTEST_ARGS)

test-matrix:
	uv run --locked tox p --parallel 2 --parallel-no-spinner --skip-missing-interpreters false $(if $(CSP_TOX_ENVS),-e $(CSP_TOX_ENVS))

coverage:
	$(MAKE) test PYTEST_ARGS="--cov=csp --cov-report=term-missing --cov-report=html $(PYTEST_ARGS)"
