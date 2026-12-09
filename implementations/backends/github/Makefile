.PHONY: check check-full lint typecheck test test-matrix test-properties build

check: lint typecheck test

check-full: lint typecheck test-matrix build

lint:
	uv run --locked ruff format --check src/ tests/ benchmarks/
	uv run --locked ruff check src/ tests/ benchmarks/

typecheck:
	uv run --locked pyrefly check src/

test:
	uv run --locked pytest tests/ -q --tb=short

test-matrix:
	uv run --locked tox p --parallel 2 --parallel-no-spinner --skip-missing-interpreters false $(if $(CSP_TOX_ENVS),-e $(CSP_TOX_ENVS))

test-properties:
	uv run --locked tox run -e properties

build:
	uv build --no-sources
