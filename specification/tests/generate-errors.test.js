const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawnSync} = require('node:child_process');
const {render} = require('../scripts/generate-errors');
const root = path.resolve(__dirname, '..');
const source = JSON.parse(fs.readFileSync(path.join(root, 'spec/openrpc-src.json'), 'utf8'));

test('committed portable documentation matches the canonical registry', () => {
  assert.deepEqual(Object.keys(render(source)), ['spec/protocol-errors.md']);
  for (const [file, content] of Object.entries(render(source))) {
    assert.equal(fs.readFileSync(path.join(root, file), 'utf8'), content, file);
  }
});

test('the reason catalogue documents every reason, its errors, and resource kinds', () => {
  assert.equal(Object.hasOwn(source, 'x-sdk-errors'), false);
  for (const key of ['x-model-errors', 'x-error-descriptions', 'x-error-examples']) assert.equal(Object.hasOwn(source, key), false);
  const docs = render(source)['spec/protocol-errors.md'];
  for (const [name, entry] of Object.entries(source['x-csp-error-reasons'])) {
    assert.ok(docs.includes(`| \`${name}\` | ${entry.errors.map(error => `\`${error}\``).join(', ')} | ${entry.description} |`), name);
  }
  for (const [kind, description] of Object.entries(source['x-csp-resource-kinds'])) {
    assert.ok(docs.includes(`| \`${kind}\` | ${description} |`));
  }
  for (const field of ['resource.kind', 'resource.path', 'parameter', 'retry_after', 'backend.namespace', 'backend.reason', 'backend.metadata']) {
    assert.ok(docs.includes(`| \`${field}\` |`), field);
  }
  assert.doesNotMatch(docs, /InvalidDataError|IntegrityError|PublicationPolicyError|## SDK operation errors|resourceKind/);
});

test('error detail patterns preserve the table column count', () => {
  const docs = render(source)['spec/protocol-errors.md'];
  const parameter = docs.split('\n').find(line => line.startsWith('| `parameter` |'));
  assert.equal(parameter?.split(/(?<!\\)\|/).length, 5);
});

test('reasons must reference known errors without duplicates', () => {
  for (const errors of [undefined, [], ['Absent'], ['InvalidStoredData', 'InvalidStoredData']]) {
    const changed = structuredClone(source);
    changed['x-csp-error-reasons'].missing_file.errors = errors;
    assert.throws(() => render(changed), /Missing or duplicate errors|Unknown error/);
  }
  const invalid = structuredClone(source);
  invalid['x-csp-error-reasons']['Bad reason'] = {description: 'Bad.', errors: ['NotFound']};
  assert.throws(() => render(invalid), /Invalid reason/);
});

test('every error declares a known client action', () => {
  const docs = render(source)['spec/protocol-errors.md'];
  for (const [name, entry] of Object.entries(source['x-csp-errors'])) {
    assert.ok(docs.includes(`| \`${name}\` | \`${entry.action}\` |`), name);
  }
  for (const mutate of [
    changed => {changed['x-csp-errors'].NotFound.action = 'guess';},
    changed => {delete changed['x-csp-errors'].NotFound;},
    changed => {changed['x-csp-client-errors'].UnsupportedScheme.action = 'guess';},
  ]) {
    const changed = structuredClone(source);
    mutate(changed);
    assert.throws(() => render(changed), /client action|Missing description/);
  }
});

test('catalogue checks reject orphans, unused actions, unknown fields, and unsafe text', () => {
  const mutations = [
    [changed => {changed['x-csp-errors'].Absent = changed['x-csp-errors'].NotFound;}, /Unknown error Absent/],
    [changed => {changed['x-csp-error-actions'].unused = 'Never assigned.';}, /Unused client action: unused/],
    [changed => {changed['x-csp-errors'].NotFound.fields = ['reason'];}, /Unknown restricted detail field for NotFound/],
    [changed => {changed['x-csp-errors'].NotFound.description = 'Absent | present';}, /table or MDX syntax/],
    [changed => {changed['x-csp-jsonrpc-errors'][0].action = 'guess';}, /Unknown client action for -32700/],
    [changed => {changed['x-csp-errors'].Unavailable.fields = [];}, /No error allows restricted detail field: retry_after/],
    [changed => {changed['x-csp-errors'].NotFound.retryable = false;}, /Invalid retryable marker for NotFound/],
    [changed => {changed['x-csp-errors'].Unavailable.retryable = 'yes';}, /Invalid retryable marker for Unavailable/],
    [changed => {changed['x-csp-jsonrpc-errors'].at(-1).retryable = 1;}, /Invalid retryable marker for -32603/],
    [changed => {changed['x-csp-jsonrpc-errors'][3].retryable = false;}, /Invalid retryable marker for InvalidParameter/],
    [changed => {changed['x-csp-jsonrpc-errors'].at(-1).fields = ['parameter'];}, /Unnamed JSON-RPC error cannot carry fields: -32603/],
    [changed => {changed.components.schemas.ErrorDetails.properties.reason.description = 'A <b> reason.';}, /table or MDX syntax/],
    [changed => {changed['x-csp-search-failures'] = ['PermissionDenied'];}, /Invalid search failures/],
    [changed => {changed['x-csp-search-failures'].push('Misspelled');}, /Invalid search failures/],
  ];
  for (const [mutate, message] of mutations) {
    const changed = structuredClone(source);
    mutate(changed);
    assert.throws(() => render(changed), message);
  }
});

test('restricted detail fields are documented on the errors that allow them', () => {
  const docs = render(source)['spec/protocol-errors.md'];
  assert.match(docs, /\| 1009 \| `Unavailable` \| `retry_later` \| yes \| `retry_after` \|/);
  assert.match(docs, /\| -32602 \| Invalid params \| `InvalidParameter` \| `fix_request` \| no \| `parameter` \|/);
  assert.match(docs, /\| 1012 \| `Revoked` \| `fix_request` \| no \| `default_revision_digest` \|/);
  assert.match(docs, /\| `default_revision_digest` \| `CraftRevisionDigest` \|/);
  assert.match(docs, /appear only on the errors whose Fields column lists them\.\n/);
  assert.doesNotMatch(docs, /outcome|reconcile|MutationOutcomeUnknown/);
});

test('the Retry column marks exactly the retryable errors', () => {
  const docs = render(source)['spec/protocol-errors.md'];
  assert.match(docs, /\| Code \| Message \| Name \| Client action \| Retry \| Fields \| Possible causes \|/);
  assert.match(docs, /\| Code \| Name \| Client action \| Retry \| Fields \| Meaning \|/);
  for (const error of source['x-csp-jsonrpc-errors']) {
    const row = docs.split('\n').find(line => line.startsWith(`| ${error.code} | ${error.message} | `));
    assert.equal(row?.split(' | ')[4], error.code === -32603 ? 'yes' : 'no', String(error.code));
  }
  const retryable = Object.entries(source['x-csp-errors']).filter(([, entry]) => entry.retryable).map(([name]) => name);
  assert.deepEqual(retryable, ['Unavailable']);
  for (const [name, error] of Object.entries(source.components.errors)) {
    assert.ok(docs.includes(`| ${error.code} | \`${name}\` | \`${source['x-csp-errors'][name].action}\` | ${retryable.includes(name) ? 'yes' : 'no'} |`), name);
  }
  const marked = structuredClone(source);
  marked['x-csp-errors'].NotFound.retryable = true;
  assert.match(render(marked)['spec/protocol-errors.md'], /\| 1001 \| `NotFound` \| `check_resource` \| yes \|/);
});

test('the contract numbers its twelve application errors from 1001', () => {
  const names = ['NotFound', 'AlreadyExists', 'PermissionDenied', 'ReadOnly', 'UnsupportedSpecVersion', 'InvalidSubmission',
    'PreconditionFailed', 'InvalidStoredData', 'Unavailable', 'Unauthenticated', 'Deleted', 'Revoked'];
  assert.deepEqual(Object.entries(source.components.errors).map(([name, error]) => [name, error.code]),
    names.map((name, index) => [name, 1001 + index]));
  for (const reason of ['local_data', 'audience_mismatch']) assert.ok(source['x-csp-error-reasons'][reason].errors.includes('InvalidSubmission'), reason);
  assert.equal(Object.hasOwn(source['x-csp-error-actions'], 'reconcile'), false);
  assert.equal(Object.hasOwn(source.components.schemas.ErrorDetails.properties, 'outcome'), false);
});

test('the protocol links to the canonical error reference', () => {
  const protocol = fs.readFileSync(path.join(root, 'spec/protocol.md'), 'utf8');
  assert.match(protocol.split('<a id="errors"></a>')[1], /\]\(protocol-errors\.md\)/);
});

test('duplicate numeric identities cannot silently replace another error', () => {
  const changed = structuredClone(source);
  changed.components.errors.Other = {...changed.components.errors.NotFound};
  assert.throws(() => render(changed), /Duplicate RPC error code/);
});

test('client errors are documented separately from numeric RPC allocations', () => {
  const docs = render(source)['spec/protocol-errors.md'];
  const client = source['x-csp-client-errors'].UnsupportedScheme;
  assert.match(docs, /## Client errors/);
  assert.ok(docs.includes(client.description));
  assert.ok(docs.includes(JSON.stringify(client.details)));
  assert.equal(Object.hasOwn(source.components.errors, 'UnsupportedScheme'), false);
  assert.equal(Object.hasOwn(client, 'code'), false);
  const changed = structuredClone(source);
  changed['x-csp-client-errors'].NotFound = client;
  assert.throws(() => render(changed), /Duplicate error name/);
  changed['x-csp-client-errors'] = {InvalidParameter: client};
  assert.throws(() => render(changed), /Duplicate error name/);
  changed['x-csp-client-errors'] = {UnsupportedScheme: {...client, details: {reason: 'invalid_path'}}};
  assert.throws(() => render(changed), /Unknown reason for UnsupportedScheme/);
  changed['x-csp-client-errors'] = source['x-csp-client-errors'];
  changed.methods[0].errors = [{$ref: '#/components/errors/UnsupportedScheme'}];
  assert.throws(() => render(changed), /Unknown error/);
});

test('examples carry only the restricted fields their error allows', () => {
  const changed = structuredClone(source);
  changed['x-csp-errors'].Unavailable.fields = [];
  changed['x-csp-errors'].NotFound.fields = ['retry_after'];
  assert.throws(() => render(changed), /Example field not allowed for Unavailable: retry_after/);
});

test('reads are marked, and reads and mutations list errors under the same rules', () => {
  const reads = source.methods.filter(method => method['x-csp-read-only']).map(method => method.name);
  assert.ok(reads.includes('crafts/fetch') && !reads.includes('crafts/publish'));
  const read = structuredClone(source);
  read.methods.find(method => method.name === 'crafts/fetch').errors.push({$ref: '#/components/errors/Unavailable'});
  assert.doesNotThrow(() => render(read));
  const mutation = structuredClone(source);
  const publish = mutation.methods.find(method => method.name === 'crafts/publish');
  publish.errors = publish.errors.filter(ref => !ref.$ref.endsWith('/Unavailable'));
  assert.doesNotThrow(() => render(mutation));
  const marker = structuredClone(source);
  marker.methods.find(method => method.name === 'crafts/fetch')['x-csp-read-only'] = 'yes';
  assert.throws(() => render(marker), /Invalid read-only marker: crafts\/fetch/);
});

test('method declarations cannot reference missing errors', () => {
  const changed = structuredClone(source);
  changed.methods[0].errors = [{$ref: '#/components/errors/Misspelled'}];
  assert.throws(() => render(changed), /Unknown error/);
});

test('allocations stay within the CSP application error range', () => {
  const {minimum, maximum} = source['x-csp-error-code-range'];
  for (const code of [-32700, -32602, -32099, -32001, -32000, 0, minimum - 1, maximum + 1, minimum + 1.5]) {
    const changed = structuredClone(source);
    changed.components.errors.NotFound.code = code;
    assert.throws(() => render(changed), /allocation/);
  }
});

test('missing or invalid error ranges cannot generate a contract', () => {
  for (const range of [undefined, {minimum: 0, maximum: 1999}, {minimum: 1000.5, maximum: 1999}, {minimum: 1999, maximum: 1000}]) {
    const changed = structuredClone(source);
    changed['x-csp-error-code-range'] = range;
    assert.throws(() => render(changed), /error range/);
  }
});

test('unreleased allocations are contiguous and declarations follow registry order', () => {
  const entries = Object.values(source.components.errors);
  assert.deepEqual(entries.map(error => error.code), entries.map((_, index) => source['x-csp-error-code-range'].minimum + 1 + index));
  const order = Object.keys(source.components.errors);
  for (const method of source.methods) {
    const names = (method.errors || []).map(ref => ref.$ref.split('/').at(-1));
    assert.deepEqual(names, [...names].sort((a, b) => order.indexOf(a) - order.indexOf(b)), method.name);
  }
});

test('CLI checks without mutation, repairs stale outputs, and rejects invalid modes', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-error-contract-cli-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  for (const name of ['scripts', 'spec']) {
    fs.mkdirSync(path.join(dir, name), {recursive: true});
  }
  const script = path.join(dir, 'scripts/generate-errors.js');
  fs.copyFileSync(path.join(__dirname, '../scripts/generate-errors.js'), script);
  fs.writeFileSync(path.join(dir, 'spec/openrpc-src.json'), JSON.stringify(source));
  const run = (...args) => spawnSync(process.execPath, [script, ...args], {encoding: 'utf8'});
  assert.equal(run('--check').status, 1);
  assert.equal(run('--write').status, 0);
  assert.equal(run('--check').status, 0);
  assert.equal(run().status, 0);
  const artifact = path.join(dir, 'spec/protocol-errors.md');
  fs.writeFileSync(artifact, 'stale');
  assert.equal(run('--check').status, 1);
  assert.equal(fs.readFileSync(artifact, 'utf8'), 'stale');
  for (const args of [['--invalid'], ['--write', '--check'], ['--write', '--write']]) {
    const result = run(...args);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Usage:/);
    assert.equal(fs.readFileSync(artifact, 'utf8'), 'stale');
  }
  assert.equal(run('--write').status, 0);
  assert.equal(run('--check').status, 0);
});
