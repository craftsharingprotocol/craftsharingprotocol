.PHONY: check test

check: test

test:
	uv run --locked pytest tests/ -q --tb=short
	npm ci --ignore-scripts --no-audit --no-fund
	npm test
