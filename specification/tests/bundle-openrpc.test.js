const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { bundleOpenRpc, checkOpenRpc } = require('../scripts/bundle-openrpc');
const { spawnSync } = require('node:child_process');
const { validateOpenRPCDocument } = require('@open-rpc/schema-utils-js');

function lookup(document, ref) {
  assert.ok(ref.startsWith('#'), `External reference: ${ref}`);
  return decodeURIComponent(ref.slice(1)).split('/').slice(1).reduce((value, part) => {
    const key = part.replace(/~1/g, '/').replace(/~0/g, '~');
    assert.ok(Object.hasOwn(value, key), `Missing reference: ${ref}`);
    return value[key];
  }, document);
}

function references(document) {
  const result = [];
  function visit(value) {
    if (!value || typeof value !== 'object') return;
    if (typeof value.$ref === 'string') result.push(value.$ref);
    Object.values(value).forEach(visit);
  }
  visit(document);
  return result;
}

function fixture(t, schemas) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-openrpc-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  for (const [name, value] of Object.entries(schemas)) {
    fs.writeFileSync(path.join(directory, name), JSON.stringify(value));
  }
  return path.join(directory, 'rpc.json');
}

test('the complete contract is valid OpenRPC, deterministic and independently resolvable', () => {
  const source = path.resolve(__dirname, '../spec/openrpc-src.json');
  const original = fs.readFileSync(source, 'utf8');
  const bundle = bundleOpenRpc(source);
  const validation = validateOpenRPCDocument(bundle);
  assert.equal(validation, true, validation.message);
  assert.equal(bundle.openrpc, '1.4.1');
  const discovery = bundle.methods.find(method => method.name === 'rpc.discover');
  assert.ok(lookup(bundle, discovery.result.schema.$ref).properties.methods);
  assert.deepEqual(bundle.methods.map(method => method.name), JSON.parse(original).methods.map(method => method.name));
  assert.equal(bundle.openrpc, JSON.parse(original).openrpc);
  assert.deepEqual(bundle.info, JSON.parse(original).info);
  const refs = references(bundle);
  assert.ok(refs.length > 0, 'Shared references are retained');
  refs.forEach(ref => lookup(bundle, ref));
  assert.equal(JSON.stringify(bundleOpenRpc(source)), JSON.stringify(bundle));
  assert.equal(fs.readFileSync(source, 'utf8'), original);
  assert.equal(checkOpenRpc(source, path.resolve(__dirname, '../spec/openrpc.json')),
    JSON.stringify(bundle, null, 2) + '\n');
});

test('CSP descriptions stand alone and OpenRPC matches the protocol methods', () => {
  const source = path.resolve(__dirname, '../spec/openrpc-src.json');
  const bundle = bundleOpenRpc(source);
  assert.doesNotMatch(JSON.stringify(bundle), /(?:protocol|data-model)\.md|(?:protocol|data-model)\s+(?:§|section)/i);
  const protocol = fs.readFileSync(path.resolve(__dirname, '../spec/protocol.md'), 'utf8');
  const methodSections = protocol.split(/^#{2,4} /m)
    .map(section => section.match(/^[\d.]+ `([^`]+)`\n([\s\S]*)$/))
    .filter(Boolean);
  const methods = methodSections.map(([, method]) => method);
  assert.equal(methods.length, new Set(methods).size);
  const rpcMethods = new Set(bundle.methods.map(method => method.name));
  assert.deepEqual(rpcMethods, new Set(methods));
  const writeMethods = bundle.methods.filter(method => !method['x-csp-read-only']).map(method => method.name);
  const methodsWithRetryRules = methodSections.filter(([, , section]) => /^\*\*Retry\.\*\* .+/m.test(section))
    .map(([, method]) => method);
  assert.deepEqual(methodsWithRetryRules.sort(), writeMethods.sort());
  const model = fs.readFileSync(path.resolve(__dirname, '../spec/data-model.md'), 'utf8');
  assert.doesNotMatch(model, /\bprotocol(?:-errors)?\.md\b|\bopenrpc(?:-src|\.source)?\.json\b/i);
});

test('data model and protocol headings use lowercase hyphen-separated anchors', () => {
  for (const file of ['data-model.md', 'protocol.md']) {
    const text = fs.readFileSync(path.resolve(__dirname, '../spec', file), 'utf8');
    const anchors = [...text.matchAll(/^<a id="([^"]+)"><\/a>\n\n#{2,6} /gm)].map(([, id]) => id);
    assert.ok(anchors.length, file);
    for (const id of anchors) assert.match(id, /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/, file);
  }
});

test('RPC method anchors match method names and the required capability links', () => {
  const protocol = fs.readFileSync(path.resolve(__dirname, '../spec/protocol.md'), 'utf8');
  const methods = new Map([...protocol.matchAll(/^<a id="([^"]+)"><\/a>\n\n#{3,4} [\d.]+ `([^`]+)`$/gm)]
    .map(([, anchor, method]) => [anchor, method]));
  const source = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../spec/openrpc-src.json'), 'utf8'));
  const expected = new Map(source.methods.map(({name}) => [name.replace(/[./]/g, '-'), name]));
  assert.deepEqual(methods, expected);
  const list = protocol.match(/^<a id="capabilities"><\/a>\n\n#{3,4} [\d.]+ Capabilities\n\n[^\n]+\n\n((?:- .*\n)+)/m)?.[1] ?? '';
  const required = [...list.matchAll(/^- \[`([^`]+)`\]\(#([^)]+)\)$/gm)];
  assert.ok(required.length > 0, 'Missing required methods');
  assert.equal(required.length, list.trimEnd().split('\n').length);
  assert.equal(required.length, new Set(required.map(([, method]) => method)).size);
  for (const [, method, anchor] of required) {
    assert.equal(methods.get(anchor), method);
  }
});

test('freshness checks reject changed or missing artifacts and changed source schemas', t => {
  const source = fixture(t, { 'rpc.json': { methods: [] } });
  const artifact = path.join(path.dirname(source), 'openrpc.json');
  const bytes = JSON.stringify(bundleOpenRpc(source), null, 2) + '\n';
  fs.writeFileSync(artifact, bytes);
  assert.equal(checkOpenRpc(source, artifact), bytes);
  fs.writeFileSync(artifact, '{}\n');
  assert.throws(() => checkOpenRpc(source, artifact), /stale.*make openrpc-bundle/);
  fs.writeFileSync(artifact, bytes);
  fs.writeFileSync(source, JSON.stringify({ methods: [{ name: 'new.method' }] }));
  assert.throws(() => checkOpenRpc(source, artifact), /stale/);
  fs.unlinkSync(artifact);
  assert.throws(() => checkOpenRpc(source, artifact), /ENOENT/);
});

test('CLI writes and checks the artifact and reports stale files without changing them', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-openrpc-cli-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  fs.mkdirSync(path.join(root, 'scripts'), {recursive: true});
  fs.mkdirSync(path.join(root, 'spec/schemas'), { recursive: true });
  const script = path.join(root, 'scripts/bundle-openrpc.js');
  fs.copyFileSync(path.join(__dirname, '../scripts/bundle-openrpc.js'), script);
  fs.writeFileSync(path.join(root, 'spec/openrpc-src.json'), '{"methods":[]}');
  const run = (...args) => spawnSync(process.execPath, [script, ...args], { encoding: 'utf8' });
  assert.equal(run('--write').status, 0);
  const artifact = path.join(root, 'spec/openrpc.json');
  assert.equal(run().stdout, fs.readFileSync(artifact, 'utf8'));
  assert.equal(run('--check').status, 0);
  fs.writeFileSync(artifact, '{}\n');
  const stale = run('--check');
  assert.equal(stale.status, 1);
  assert.match(stale.stderr, /make openrpc-bundle/);
  assert.equal(fs.readFileSync(artifact, 'utf8'), '{}\n');
  for (const args of [['--invalid'], ['--write', '--check'], ['--write', '--write']]) {
    const result = run(...args);
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Usage:/);
    assert.equal(fs.readFileSync(artifact, 'utf8'), '{}\n');
  }
});

test('shared imports retain sibling constraints, escaped pointers and recursive references', t => {
  const source = fixture(t, {
    'rpc.json': { components: { schemas: {
      First: { $ref: 'shared.json#/$defs/Node', description: 'First use', minProperties: 1 },
      Second: { $ref: 'shared.json#/$defs/Node' },
      Escaped: { $ref: 'shared.json#/$defs/a~1b~0c' },
    } } },
    'shared.json': { $defs: {
      Node: { type: 'object', properties: { child: { $ref: '#/$defs/Node' } } },
      'a/b~c': { type: 'integer', minimum: 3 },
    } },
  });
  const bundle = bundleOpenRpc(source);
  const schemas = bundle.components.schemas;
  assert.equal(schemas.First.$ref, schemas.Second.$ref);
  assert.equal(schemas.First.description, 'First use');
  assert.equal(schemas.First.minProperties, 1);
  const node = lookup(bundle, schemas.First.$ref);
  assert.equal(node.properties.child.$ref, schemas.First.$ref);
  assert.deepEqual(lookup(bundle, schemas.Escaped.$ref), { type: 'integer', minimum: 3 });
  references(bundle).forEach(ref => lookup(bundle, ref));
  assert.doesNotThrow(() => JSON.stringify(bundle));
});

test('missing files and pointers fail instead of producing an incomplete export', t => {
  for (const ref of ['absent.json', '#/absent', 'shared.json#/$defs/absent']) {
    const source = fixture(t, { 'rpc.json': { $ref: ref }, 'shared.json': { $defs: {} } });
    assert.throws(() => bundleOpenRpc(source), /ENOENT|Unresolved reference/);
  }
});

test('network references and unsupported resource scopes fail explicitly', t => {
  for (const value of [
    { $ref: 'https://example.invalid/schema.json' },
    { $id: 'https://example.invalid/schema.json' },
    { $anchor: 'Item' },
    { $dynamicRef: '#Item' },
    { $ref: '#Item' },
  ]) {
    const source = fixture(t, { 'rpc.json': value });
    assert.throws(() => bundleOpenRpc(source), /Expected a local|Unsupported schema|Expected a JSON pointer/);
  }
});

test('store submissions use errors for the data being validated', () => {
  const bundle = bundleOpenRpc(path.resolve(__dirname, '../spec/openrpc-src.json'));
  const errors = name => bundle.methods.find(method => method.name === name).errors.map(ref => lookup(bundle, ref.$ref).code);
  const {InvalidSubmission, UnsupportedSpecVersion} = bundle.components.errors;
  for (const name of ['stores/create', 'stores/update']) {
    assert.ok(errors(name).includes(InvalidSubmission.code), name);
    assert.ok(errors(name).includes(UnsupportedSpecVersion.code), name);
  }
});
