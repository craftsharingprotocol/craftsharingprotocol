.DEFAULT_GOAL := help

.PHONY: help bootstrap check check-secrets check-spec check-sdk check-backend-file check-backend-github
.PHONY: test-spec test-csp-cli test-tox test-sdk test-python-sdk-conformance
.PHONY: test-backend-file test-backend-conformance test-inspector test-plugin test-e2e
.PHONY: docs-dev docs-build cli-reference plugin-package schemas error-contract spec-examples openrpc-bundle spec-tables spec-glossary spec-uri-schemas

help: ## List public development commands
	@awk 'BEGIN {FS = ":.*## "} /^[a-z][a-z0-9-]*:.*## / {printf "  %-30s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

bootstrap: ## Install locked CLI, plugin test, specification, and website dependencies
	./scripts/require_node.sh .
	uv sync --locked --project implementations/clients/cli --group dev
	uv sync --locked --project implementations/plugins/tests
	npm ci --no-audit --prefix specification
	npm ci --no-audit --prefix website

check: check-secrets check-spec test-csp-cli check-sdk test-python-sdk-conformance check-backend-file check-backend-github test-backend-conformance test-inspector test-plugin test-e2e ## Run public validation after bootstrap

check-secrets: ## Scan the checkout with Gitleaks
	gitleaks dir --config .gitleaks.toml --redact --no-banner .

check-spec: ## Check specification contracts, generators, and conformance cases
	$(MAKE) -C specification check
	node sdk/scripts/generate-errors.js --spec specification/spec/openrpc-src.json --check

test-spec: ## Run the specification conformance corpus
	$(MAKE) -C specification check-corpus

test-csp-cli: ## Run the CLI test suite
	$(MAKE) -C implementations/clients/cli test

test-tox: ## Run the CLI test suite across supported Python versions
	$(MAKE) -C implementations/clients/cli test-matrix

check-sdk: ## Check the Python SDK
	$(MAKE) -C sdk check

test-sdk: ## Run the SDK test suite across supported Python versions
	$(MAKE) -C sdk test-matrix

test-python-sdk-conformance: ## Test the Python SDK against this checkout's specification
	$(MAKE) -C sdk test-conformance CSP_SPEC_ROOT="$(CURDIR)/specification" CSP_SPEC_REVISION="$$(git rev-parse HEAD)"

check-backend-file: ## Check the file backend
	$(MAKE) -C implementations/backends/file check

test-backend-file: ## Run file backend tests across supported Python versions
	$(MAKE) -C implementations/backends/file test-matrix

check-backend-github: ## Check the GitHub backend
	$(MAKE) -C implementations/backends/github check

test-backend-conformance: ## Run portable backend conformance against a disposable file store
	cd tools/conformance && uv run --locked pytest tests -q

test-inspector: ## Run Inspector Python and JavaScript tests
	$(MAKE) -C tools/inspector check

test-plugin: ## Run plugin tests that require no live agent sessions
	cd implementations/plugins/tests && uv run --locked pytest -n 4

test-e2e: ## Run the e2e harness unit tests (no model, key or agent CLI)
	cd tools/e2e && uv run --locked pytest tests/unit -q

docs-dev: ## Start a local documentation preview after bootstrap
	npm --prefix website run start

docs-build: ## Test and build the static documentation site after bootstrap
	npm --prefix website run build

cli-reference: ## Regenerate the CLI command reference and plugin bundle
	cd implementations/clients/cli && uv run --locked python -m csp_cli_tools.command_reference
	$(MAKE) plugin-package

plugin-package: ## Regenerate the portable plugin manifest and CLI references
	./scripts/build_plugin_package.py

schemas: ## Regenerate workspace schemas and reference tables
	cd implementations/clients/cli && uv run --locked python -m csp_cli_tools.schemas
	cd implementations/clients/cli && uv run --locked python -m csp_cli_tools.field_tables
	cd implementations/clients/cli && uv run --locked python -m csp_cli_tools.notice_doc

error-contract: ## Regenerate portable and SDK error definitions
	$(MAKE) -C specification error-contract
	node sdk/scripts/generate-errors.js --spec specification/spec/openrpc-src.json --write

openrpc-bundle: ## Regenerate the published OpenRPC bundle
	$(MAKE) -C specification openrpc-bundle

spec-tables: ## Regenerate specification field tables
	$(MAKE) -C specification spec-tables

spec-glossary: ## Regenerate the specification glossary
	$(MAKE) -C specification spec-glossary

spec-examples: ## Regenerate the JSON examples in the Minimal implementation guide
	$(MAKE) -C specification spec-examples

spec-uri-schemas: ## Regenerate specification and SDK URI patterns
	node specification/scripts/generate-uri-schemas.js specification/spec/schemas sdk/src/csp_sdk/model/_uri_patterns.py
