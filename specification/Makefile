.PHONY: check check-corpus check-contracts check-errors check-tooling error-contract spec-examples openrpc-bundle spec-glossary spec-tables spec-uri-schemas

check: check-errors check-tooling check-contracts check-corpus

check-corpus:
	./conformance/check.py

check-contracts:
	node --test tests/contracts.test.js

check-errors:
	node scripts/generate-errors.js --check
	node --test tests/generate-errors.test.js

check-tooling:
	node scripts/generate-glossary.js --check
	node scripts/generate-spec-tables.js --check
	node scripts/generate-examples.js --check
	node scripts/bundle-openrpc.js --check
	node --test tests/generate-glossary.test.js tests/generate-spec-tables.test.js tests/generate-examples.test.js tests/bundle-openrpc.test.js tests/generate-uri-schemas.test.js

error-contract:
	node scripts/generate-errors.js --write

spec-examples:
	node scripts/generate-examples.js --write

openrpc-bundle:
	node scripts/bundle-openrpc.js --write

spec-glossary:
	node scripts/generate-glossary.js --write

spec-tables:
	node scripts/generate-spec-tables.js --write

spec-uri-schemas:
	node scripts/generate-uri-schemas.js spec/schemas
