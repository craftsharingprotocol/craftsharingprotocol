const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const generateUriSchemas = require('../scripts/generate-uri-schemas');

const schemaDir = path.resolve(__dirname, '../spec/schemas');
const rpc = JSON.parse(fs.readFileSync(path.join(schemaDir, '../openrpc-src.json'), 'utf8'));
const store = JSON.parse(fs.readFileSync(path.join(schemaDir, 'store_metadata.schema.json'), 'utf8'));
const common = JSON.parse(fs.readFileSync(path.join(schemaDir, 'common.schema.json'), 'utf8'));
const contracts = [['common.schema.json', common.$defs], ['openrpc-src.json', rpc.components.schemas], ['store_metadata.schema.json', {StoreUri: store.properties.uri}]];
const digest = 'sha256:' + 'a'.repeat(64);

function patternFor(definition) {
  if (definition.$ref) {
    const [file, pointer] = definition.$ref.split('#/');
    definition = pointer.split('/').reduce((value, key) => value[key], JSON.parse(fs.readFileSync(path.join(schemaDir, file.replace(/^schemas\//, '')), 'utf8')));
  }
  assert.equal(typeof definition.pattern, 'string');
  return new RegExp(definition.pattern);
}

function idForms(suffix) {
  return {
    CraftId: [`craft_${suffix}`],
    CraftUri: [`csp+https://github.com/alice/work#craft_${suffix}`, `csp+https://github.com/alice/work#craft_${suffix}@${digest}`],
    PinnedCraftUri: [`csp+https://github.com/alice/work#craft_${suffix}@${digest}`],
  };
}

test('URI schema patterns match the shared grammar source', () => {
  for (const [file, generated] of generateUriSchemas(schemaDir)) {
    assert.equal(fs.readFileSync(path.join(schemaDir, file), 'utf8'), generated,
      `${file}: run make spec-uri-schemas`);
  }
});

test('URI schemes follow RFC 3986 without relaxing other URI components', () => {
  const forms = {
    StoreUri: ['csp+https://github.com/Alice/Work'],
    ...idForms('4z3gq4mysx9j79mr9dby5grfgq'),
  };
  for (const [file, definitions] of contracts) {
    for (const [name, values] of Object.entries(forms)) {
      if (!name.endsWith('Uri') || !definitions[name]) continue;
      const pattern = patternFor(definitions[name]);
      for (const value of values) {
        for (const scheme of ['csp+https', 'CSP+HTTPS', 'Csp+HTTPS', 'csp+Custom.V1-2']) {
          const uri = value.replace(/^csp\+https:/, scheme + ':');
          assert.equal(pattern.test(uri), true, `${file} ${name}: ${uri}`);
        }
        for (const scheme of ['', '1gh', '+gh', 'gh_https', 'gh%20', 'égh']) {
          const uri = value.replace(/^csp\+https:/, scheme + ':');
          assert.equal(pattern.test(uri), false, `${file} ${name}: ${uri}`);
        }
        assert.equal(pattern.test(value.replace('craft_', 'CRAFT_')),
          name === 'StoreUri', `${file} ${name}: resource prefix case`);
      }
    }
  }
});

test('file URI schemas accept RFC 8089 forms and enforce its authority and absolute path rules', () => {
  const forms = { StoreUri: ['csp+https://github.com/alice/work'], ...idForms('4z3gq4mysx9j79mr9dby5grfgq') };
  const valid = [
    'csp+file:/srv/crafts', 'csp+file:///srv/crafts', 'csp+file://localhost/srv/crafts',
    'csp+FILE://LOCALHOST/srv/team%20crafts', 'csp+file:/', 'csp+file:///', 'csp+file://server.example/share',
    'csp+file://[::1]/srv/crafts', 'csp+file://[2001:db8::1]/srv/crafts',
    'csp+file://[::ffff:192.0.2.1]/srv/crafts', 'csp+file://[v1.example]/srv/crafts',
    'csp+file:///C:/crafts',
  ];
  const invalid = [
    'csp+file:relative', 'csp+file:', 'csp+file://', 'csp+file://localhost', 'csp+file:////srv/crafts',
    'csp+file://user@localhost/srv/crafts', 'csp+file://localhost:80/srv/crafts',
    'csp+file://[not-ip]/srv/crafts', 'csp+file://[1:2:3]/srv/crafts', 'csp+file://[::1::2]/srv/crafts',
    'csp+file://[fe80::1%25en0]/srv/crafts', 'csp+file:///srv/a b', 'csp+file:///srv/a%2',
    'csp+file:///srv/a?query', 'csp+file:///srv/a\\b', 'csp+file:///srv/a\n',
    'csp+file:///srv/a%2Fb', 'csp+file:///srv/a//b', 'csp+file:///srv/crafts/',
    'csp+file:///srv/../crafts', 'csp+file:///srv/%2E%2e/crafts',
    'csp+file:///srv/a%5Cb', 'csp+file:///srv/a%00b', 'csp+file://%61ttacker.example/share',
  ];
  for (const [file, definitions] of contracts) {
    for (const [name, values] of Object.entries(forms)) {
      if (!name.endsWith('Uri') || !definitions[name]) continue;
      const pattern = patternFor(definitions[name]);
      for (const value of values) {
        for (const [stores, expected] of [[valid, true], [invalid, false]]) {
          for (const store of stores) {
            const uri = value.replace('csp+https://github.com/alice/work', store);
            assert.equal(pattern.test(uri), expected, `${file} ${name}: ${JSON.stringify(uri)}`);
          }
        }
      }
    }
  }
});

test('store search prefix schemas accept scheme case without changing locations', () => {
  const pattern = patternFor(rpc.components.schemas.StoreUriPrefix);
  for (const value of ['csp+https://github.com/', 'csp+https://github.com/Alice/', 'csp+https://[::1]:8443/Team/', 'csp+FILE:///srv/Team/', 'csp+demo://Team/a%2fb']) {
    assert.equal(pattern.test(value), true, value);
  }
  for (const value of ['1csp+https://github.com/', 'gh:/alice/', 'csp+FILE:///srv/Team/?query', 'csp+https://github.com/alice/#fragment']) {
    assert.equal(pattern.test(value), false, value);
  }
});

test('HTTP endpoint patterns enforce the portable registration corpus in JavaScript', () => {
  const registration = JSON.parse(fs.readFileSync(path.join(schemaDir, 'backend_registration.schema.json'), 'utf8'));
  const properties = registration.$defs.HttpRegistration.allOf[1].properties;
  const endpoint = patternFor(registration.$defs.HttpEndpoint);
  const corpus = JSON.parse(fs.readFileSync(path.join(schemaDir, '../../conformance/cases/protocol/schema.json'), 'utf8'));
  const cases = corpus.tests.filter(c => c.input.schema === 'backend_registration.schema.json' && c.input.data.transport === 'http');
  assert.ok(cases.length > 0);
  for (const c of cases) {
    const valid = ['endpoint_template', 'backend_endpoint'].every(name => {
      const value = c.input.data[name];
      return value === undefined || (endpoint.test(value) && new RegExp(properties[name].pattern).test(value));
    });
    assert.equal(valid, c.valid, c.id);
  }
});

test('source URL patterns validate generic authority syntax and IP literals', () => {
  const evidence = JSON.parse(fs.readFileSync(path.join(schemaDir, 'evidence.schema.json'), 'utf8'));
  const pattern = patternFor(evidence.$defs.AbsoluteUrl);
  const corpus = JSON.parse(fs.readFileSync(path.join(schemaDir, '../../conformance/cases/data-model/schema.json'), 'utf8'));
  const cases = corpus.tests.filter(c => c.id.startsWith('evidence-url-authority-'));
  assert.ok(cases.length > 0);
  for (const c of cases) {
    assert.equal(pattern.test(c.input.data[0].references[0].value), c.valid, c.id);
  }
});
