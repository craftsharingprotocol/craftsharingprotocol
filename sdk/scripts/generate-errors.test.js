const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawnSync} = require('node:child_process');
const {render} = require('./generate-errors');
const sdk = JSON.parse(fs.readFileSync(path.join(__dirname, '../error_codes.json'), 'utf8'));
const CODES = 'src/csp_sdk/errors/_codes.py';
const CLASSES = 'src/csp_sdk/errors/_classes.py';
const INIT = 'src/csp_sdk/errors/__init__.py';

function contract() {
  const models = Object.fromEntries(Object.keys(sdk['model-errors']).map(name => [name, {
    description: `Portable meaning of ${name}.`,
    errors: sdk['model-errors'][name] === 'PublicationPolicyError' ? ['InvalidSubmission'] : ['InvalidSubmission', 'InvalidStoredData'],
  }]));
  const errors = {
    NotFound: {code: 1001, message: 'not-found'},
    AlreadyExists: {code: 1002, message: 'already-exists'},
    PermissionDenied: {code: 1003, message: 'permission-denied'},
    InvalidSubmission: {code: 1006, message: 'invalid-submission'},
    InvalidStoredData: {code: 1008, message: 'invalid-stored-data'},
    Unavailable: {code: 1009, message: 'unavailable'},
    Unauthenticated: {code: 1010, message: 'unauthenticated'},
  };
  return {
    components: {errors, schemas: {ErrorDetails: {properties: {
      reason: {type: 'string'},
      parameter: {type: 'string', 'x-csp-restricted': true},
      retry_after: {type: 'integer', 'x-csp-restricted': true},
    }}}},
    methods: [
      {name: 'crafts/fetch', 'x-csp-read-only': true, errors: [{$ref: '#/components/errors/NotFound'}]},
      {name: 'crafts/publish', errors: [{$ref: '#/components/errors/NotFound'}]},
    ],
    'x-csp-search-failures': ['PermissionDenied', 'Unavailable'],
    'x-csp-jsonrpc-errors': [
      {code: -32602, name: 'InvalidParameter', action: 'fix_request', fields: ['parameter'], message: 'Invalid params', description: 'Bad params.'},
      {code: -32603, action: 'contact_operator', retryable: true, message: 'Internal error', description: 'Server failure.'},
    ],
    'x-csp-errors': Object.fromEntries(Object.keys(errors).map(name => [name, {
      description: `${name} meaning.`, action: 'retry_later', example: ['Trigger.', 'Response.'],
      ...(name === 'Unavailable' ? {fields: ['retry_after'], retryable: true} : {}),
    }])),
    'x-csp-client-errors': {
      UnsupportedScheme: {
        description: 'No trusted backend registration matches the requested URI scheme.',
        action: 'configure_backend',
        details: {reason: 'backend_scope_mismatch', resource: {kind: 'store'}},
      },
    },
    'x-csp-error-actions': {
      fix_request: 'Fix it.', retry_later: 'Retry later.', configure_backend: 'Configure.',
      upgrade: 'Upgrade.', contact_operator: 'Report it.',
    },
    'x-csp-resource-kinds': {store: 'A store.', revision: 'A revision.', file: 'A file.'},
    'x-csp-error-reasons': {
      backend_scope_mismatch: {description: 'Wrong scope.', errors: ['InvalidParameter', 'UnsupportedScheme']},
      invalid_path: {description: 'Unsafe path.', errors: ['InvalidParameter']},
      authentication_changed: {description: 'Account changed.', errors: ['Unauthenticated']},
      duplicate_name: {description: 'Name already taken.', errors: ['AlreadyExists']},
      ...models,
    },
  };
}

test('SDK generation emits names, actions, reasons, tables, typed classes, and exports', () => {
  const source = contract();
  const before = JSON.stringify(source);
  const outputs = render(source, sdk);
  assert.deepEqual(Object.keys(outputs), [CODES, CLASSES, INIT, 'docs/errors.md']);
  const codes = outputs[CODES];
  assert.match(codes, /NOT_FOUND = "NotFound"/);
  assert.match(codes, /INVALID_PARAMETER = "InvalidParameter"/);
  assert.match(codes, /TRANSPORT_ERROR = "TransportError"/);
  assert.match(codes, /class ErrorAction\(StrEnum\):/);
  assert.match(codes, /CspErrorCode\.UNAVAILABLE: ErrorAction\.RETRY_LATER/);
  assert.match(codes, /CspErrorCode\.TRANSPORT_ERROR: ErrorAction\.RETRY_LATER/);
  assert.match(codes, /-32602: ErrorAction\.FIX_REQUEST/);
  assert.match(codes, /1001: "NotFound"/);
  assert.match(codes, /"crafts\/fetch": \(1001,\)/);
  const client = codes.slice(codes.indexOf('CLIENT_ERRORS:')).split(')\n')[0];
  assert.match(client, /UNSUPPORTED_SCHEME/);
  assert.match(client, /TRANSPORT_ERROR/);
  assert.doesNotMatch(client, /NOT_FOUND|INVALID_PARAMETER/);
  const classes = outputs[CLASSES];
  assert.match(classes, /class NotFoundError\(OperationError\):/);
  assert.match(classes, /class TransportError\(ClientError\):/);
  assert.match(classes, /class UnsupportedSchemeError\(ClientError\):/);
  assert.match(classes, /UnauthenticatedReason = Literal\[ErrorReason\.AUTHENTICATION_CHANGED\]/);
  assert.match(classes, /AlreadyExistsReason = Literal\[ErrorReason\.DUPLICATE_NAME\]/);
  assert.match(classes, /InvalidSubmissionReason = Literal\[[^\]]*ErrorReason\.LOCAL_DATA,[^\]]*ErrorReason\.AUDIENCE_MISMATCH,/);
  assert.match(classes, /class UnavailableError[\s\S]*?retry_after: int \| None = None/);
  assert.match(classes, /class InvalidParameterError[\s\S]*?parameter: str \| None = None/);
  assert.doesNotMatch(classes.slice(classes.indexOf('class NotFoundError'), classes.indexOf('class AlreadyExistsError')), /reason:/);
  assert.match(outputs[INIT], /"NotFoundError",/);
  for (const [name, category] of Object.entries(sdk['model-errors'])) {
    assert.ok(outputs['docs/errors.md'].includes(`| \`${name}\` | \`${category}\` |`));
  }
  assert.doesNotMatch(outputs['docs/errors.md'], /Portable meaning of/);
  assert.equal(JSON.stringify(source), before);
});

test('restricted fields and retryable errors come from the contract', () => {
  const outputs = render(contract(), sdk);
  const codes = outputs[CODES];
  assert.match(codes, /"parameter": frozenset\(\{CspErrorCode\.INVALID_PARAMETER\}\)/);
  assert.match(codes, /"retry_after": frozenset\(\{CspErrorCode\.UNAVAILABLE\}\)/);
  assert.match(codes, /^RETRYABLE: frozenset\[CspErrorCode\] = frozenset\(\{CspErrorCode\.UNAVAILABLE\}\)$/m);
  assert.doesNotMatch(codes, /FIXED_OUTCOMES|not_applied|RECONCILE/);
  assert.doesNotMatch(outputs[CLASSES], /outcome|Outcome/);
  assert.doesNotMatch(outputs[INIT], /Outcome/);
  const marked = contract();
  marked['x-csp-errors'].NotFound.retryable = true;
  assert.match(render(marked, sdk)[CODES], /^RETRYABLE: frozenset\[CspErrorCode\] = frozenset\(\{CspErrorCode\.NOT_FOUND, CspErrorCode\.UNAVAILABLE\}\)$/m);
  const changed = contract();
  changed['x-csp-errors'].NotFound.fields = ['reason'];
  assert.throws(() => render(changed, sdk), /Unknown restricted detail field for NotFound: reason/);
  for (const value of [false, 'yes']) {
    const invalid = contract();
    invalid['x-csp-errors'].NotFound.retryable = value;
    assert.throws(() => render(invalid, sdk), /Invalid retryable marker for NotFound/);
  }
});

test('read methods and search failure codes come from the contract', () => {
  const codes = render(contract(), sdk)[CODES];
  const reads = codes.slice(codes.indexOf('READ_METHODS:')).split(')\n')[0];
  assert.match(reads, /"crafts\/fetch"/);
  assert.doesNotMatch(reads, /crafts\/publish/);
  const failures = codes.slice(codes.indexOf('SEARCH_FAILURES:')).split(')\n')[0];
  assert.match(failures, /PERMISSION_DENIED,\n        CspErrorCode\.UNAVAILABLE,/);
  for (const list of [['PermissionDenied'], ['Unavailable', 'Absent']]) {
    const changed = contract();
    changed['x-csp-search-failures'] = list;
    assert.throws(() => render(changed, sdk), /Invalid search failures/);
  }
});

test('every known mutation is replayable', () => {
  const codes = render(contract(), sdk)[CODES];
  const replayable = codes.slice(codes.indexOf('REPLAYABLE_METHODS:')).split(')\n')[0];
  assert.deepEqual([...replayable.matchAll(/"([^"]+)"/g)].map(match => match[1]), ['crafts/publish']);
});

test('model reasons must keep refining the errors the SDK maps them to', () => {
  const changed = contract();
  changed['x-csp-error-reasons'].local_data.errors = ['InvalidStoredData'];
  assert.throws(() => render(changed, sdk), /Model failure reason local_data must refine InvalidSubmission/);
  const docstring = contract();
  docstring['x-csp-errors'].NotFound.description = 'Bad \\ text.';
  assert.throws(() => render(docstring, sdk), /cannot become a docstring: NotFound/);
});

test('reason refinements follow the single catalogue', () => {
  const source = contract();
  source['x-csp-resource-kinds'].future_resource = 'A new resource.';
  source['x-csp-error-reasons'].future_failure = {description: 'A new failure.', errors: ['InvalidStoredData']};
  const codes = render(source, sdk)[CODES];
  assert.match(codes, /FUTURE_FAILURE = "future_failure"/);
  assert.match(codes, /FUTURE_RESOURCE = "future_resource"/);
  const refinements = codes.slice(codes.indexOf('ERROR_REASONS:')).split('ERROR_NAMES:')[0];
  assert.match(refinements, /CspErrorCode\.INVALID_STORED_DATA: frozenset\([\s\S]*ErrorReason\.FUTURE_FAILURE/);
  assert.match(refinements, /CspErrorCode\.UNSUPPORTED_SCHEME: frozenset\(\n        \{\n            ErrorReason\.BACKEND_SCOPE_MISMATCH,/);
  assert.doesNotMatch(refinements, /CspErrorCode\.NOT_FOUND/);
});

test('local SDK additions do not change portable definitions', () => {
  const source = contract();
  const changed = structuredClone(sdk);
  changed['operation-errors'].LocalFailure = {description: 'A local SDK failure.', action: 'retry_later'};
  const original = render(source, sdk);
  const generated = render(source, changed);
  assert.match(generated[CODES], /LOCAL_FAILURE = "LocalFailure"/);
  assert.match(generated[CLASSES], /class LocalFailureError\(ClientError\):/);
  assert.match(generated['docs/errors.md'], /LocalFailure/);
  for (const name of ['ERROR_NAMES', 'ERROR_MESSAGES', 'METHOD_ERRORS']) {
    const table = output => output[CODES].slice(output[CODES].indexOf(`${name}:`)).split('}\n')[0];
    assert.equal(table(generated), table(original), name);
  }
});

test('invalid vocabularies, actions, and references fail generation', () => {
  const mutations = [
    [source => {source['x-csp-error-reasons'].missing_file.errors = ['Absent'];}, /Unknown error Absent/],
    [source => {delete source['x-csp-error-reasons'].missing_file.errors;}, /Missing error codes/],
    [source => {source['x-csp-error-reasons'].missing_file.errors.push('InvalidStoredData');}, /Duplicate reasons for InvalidStoredData/],
    [source => {source['x-csp-resource-kinds']['bad kind'] = 'Bad.';}, /Invalid resource kind/],
    [source => {source['x-csp-errors'].NotFound.action = 'guess';}, /Unknown client action for NotFound/],
    [source => {delete source['x-csp-jsonrpc-errors'][1].action;}, /Unknown client action for -32603/],
    [source => {delete source['x-csp-errors'].NotFound;}, /Missing definition for NotFound/],
    [source => {source['x-csp-client-errors'].UnsupportedScheme.details.reason = 'invalid_path';}, /Unknown failure reason: invalid_path/],
    [source => {delete source['x-csp-error-reasons'].missing_file;}, /Unknown model failure reason: missing_file/],
    [source => {source.methods[0].errors = [{$ref: '#/components/errors/Absent'}];}, /Unknown error Absent/],
    [source => {source.components.errors.Other = {...source.components.errors.NotFound};}, /Missing definition for Other|Duplicate RPC error code/],
  ];
  for (const [mutate, message] of mutations) {
    const source = contract();
    mutate(source);
    assert.throws(() => render(source, sdk), message);
  }
  const local = structuredClone(sdk);
  local['operation-errors'].NotFound = {description: 'A local SDK failure.', action: 'retry_later'};
  assert.throws(() => render(contract(), local), /Duplicate error name/);
});

test('CLI consumes an external contract without requiring a sibling repository', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-sdk-error-generator-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  const root = path.join(dir, 'sdk');
  fs.mkdirSync(path.join(root, 'scripts'), {recursive: true});
  const script = path.join(root, 'scripts/generate-errors.js');
  fs.copyFileSync(path.join(__dirname, 'generate-errors.js'), script);
  fs.writeFileSync(path.join(root, 'error_codes.json'), JSON.stringify(sdk));
  const spec = path.join(dir, 'published-contract.json');
  const bytes = JSON.stringify(contract());
  fs.writeFileSync(spec, bytes);
  const run = (...args) => spawnSync(process.execPath, [script, ...args], {cwd: root, encoding: 'utf8'});
  assert.equal(run('--spec', spec, '--check').status, 1);
  assert.equal(run('--spec', spec, '--write').status, 0);
  assert.equal(run('--spec', spec, '--check').status, 0);
  const artifact = path.join(root, 'docs/errors.md');
  fs.writeFileSync(artifact, 'stale');
  assert.equal(run('--spec', spec, '--check').status, 1);
  assert.equal(fs.readFileSync(artifact, 'utf8'), 'stale');
  for (const args of [[], ['--write'], ['--spec', spec, '--invalid'], ['--spec', spec, '--check', '--write']]) {
    const result = run(...args);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Usage:/);
    assert.equal(fs.readFileSync(artifact, 'utf8'), 'stale');
  }
  assert.equal(run('--spec', spec, '--write').status, 0);
  assert.equal(run('--spec', spec, '--check').status, 0);
  assert.equal(fs.readFileSync(spec, 'utf8'), bytes);
});
