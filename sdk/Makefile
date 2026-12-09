.PHONY: check check-full lint typecheck test test-matrix test-properties test-conformance build

check: lint typecheck test

check-full: lint typecheck test-matrix build

lint:
	node --test scripts/generate-errors.test.js
	uv run --locked ruff format --check src/ tests/
	uv run --locked ruff check src/ tests/

typecheck:
	uv run --locked pyrefly check src/

test:
	uv run --locked pytest tests/unit/ -q --tb=short

test-matrix:
	uv run --locked tox p --parallel 2 --parallel-no-spinner --skip-missing-interpreters false $(if $(CSP_TOX_ENVS),-e $(CSP_TOX_ENVS))

test-properties:
	uv run --locked tox run -e properties

test-conformance:
	@test -n "$(CSP_SPEC_ROOT)" || { echo "Set CSP_SPEC_ROOT to a pinned specification checkout" >&2; exit 1; }
	@test -n "$(CSP_SPEC_REVISION)" || { echo "Set CSP_SPEC_REVISION to the expected specification commit" >&2; exit 1; }
	CSP_SPEC_REVISION="$(CSP_SPEC_REVISION)" CSP_SPEC_ROOT="$(abspath $(CSP_SPEC_ROOT))" uv run --locked pytest tests/integration/ -q --tb=short

build:
	uv build --no-sources
