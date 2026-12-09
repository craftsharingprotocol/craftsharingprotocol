const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const Ajv = require('ajv/dist/2020');
const {bundleOpenRpc} = require('../scripts/bundle-openrpc');
const storeMetadataMessages = require('./fixtures/store_metadata_rpc.json');
const schemaDir = path.resolve(__dirname, '../spec/schemas');
const catalogs = ['common.schema.json', 'crafts_catalog.schema.json']
  .map(name => [name, JSON.parse(fs.readFileSync(path.join(schemaDir, name), 'utf8')).$defs]);
const rpc = JSON.parse(fs.readFileSync(path.resolve(schemaDir, '../openrpc-src.json'), 'utf8'));
const contracts = [...catalogs, ['openrpc-src.json', rpc.components.schemas]];
const alphabet = '0123456789abcdefghjkmnpqrstvwxyz';
const digest = 'sha256:' + 'a'.repeat(64);

test('standard store layout uses snake_case JSON filenames', () => {
  const model = fs.readFileSync(path.resolve(schemaDir, '../data-model.md'), 'utf8');
  const layout = model.match(/```\n(\.csp_store\/[\s\S]*?)\n```/);
  assert.ok(layout, 'The data model declares the standard file representation');
  const filenames = [...layout[1].matchAll(/^\s+([^\s/]+\.json)\s/gm)].map(([, name]) => name);
  assert.ok(filenames.length > 0, 'The storage layout includes JSON documents');
  for (const filename of filenames) {
    assert.match(filename, /^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*\.json$/, filename);
  }
});

test('retrieval and store metadata messages satisfy the declared operation schemas', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({strict: false, validateSchema: false});
  const base = 'https://csp.test/protocol-examples';
  ajv.addSchema(bundle, base);
  const guide = fs.readFileSync(path.resolve(__dirname, '../docs/MINIMAL.md'), 'utf8');
  const retrievalMessages = [...guide.matchAll(/^```json\n([\s\S]*?)\n```$/gm)].map(([, json]) => JSON.parse(json));
  assert.ok(retrievalMessages.some(message => message.method === 'crafts/fetch'), 'The guide includes a Fetch request');
  const requests = new Map();
  for (const message of [...retrievalMessages, ...storeMetadataMessages]) {
    assert.equal(message.jsonrpc, '2.0');
    assert.ok(Number.isInteger(message.id));
    if (message.method) {
      const index = bundle.methods.findIndex(method => method.name === message.method);
      assert.notEqual(index, -1, message.method);
      const method = bundle.methods[index];
      requests.set(message.id, method);
      for (const parameter of method.params.filter(param => param.required)) {
        assert.ok(Object.hasOwn(message.params, parameter.name), `${message.method}.${parameter.name}`);
      }
      for (const [name, value] of Object.entries(message.params)) {
        const param = method.params.findIndex(parameter => parameter.name === name);
        assert.notEqual(param, -1, `${message.method}.${name}`);
        const validate = ajv.getSchema(`${base}#/methods/${index}/params/${param}/schema`);
        assert.ok(validate(value), JSON.stringify(validate.errors));
      }
    } else {
      assert.ok(Object.hasOwn(message, 'result'));
      const method = requests.get(message.id);
      assert.ok(method, `No request for response ${message.id}`);
      const index = bundle.methods.indexOf(method);
      const validate = ajv.getSchema(`${base}#/methods/${index}/result/schema`);
      assert.ok(validate(message.result), JSON.stringify(validate.errors));
    }
  }
});

test('store writes require complete inline metadata and reject encoded or versioned submissions', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({strict: false, validateSchema: false});
  const base = 'https://csp.test/store-submissions';
  ajv.addSchema(bundle, base);
  for (const name of ['stores/create', 'stores/update']) {
    const index = bundle.methods.findIndex(method => method.name === name);
    const method = bundle.methods[index];
    const validate = ajv.compile({
      type: 'object',
      properties: Object.fromEntries(method.params.map((param, offset) =>
        [param.name, {$ref: `${base}#/methods/${index}/params/${offset}/schema`}])),
      required: method.params.filter(param => param.required).map(param => param.name),
      additionalProperties: false,
    });
    const request = storeMetadataMessages.find(message => message.method === name);
    assert.ok(request, `${name} needs a complete request fixture`);
    const {params} = request;
    assert.ok(validate(params), JSON.stringify(validate.errors));
    const encoded = Buffer.from(JSON.stringify(params.metadata)).toString('base64');
    for (const value of [JSON.stringify(params.metadata), encoded, null,
      {...params.metadata, 'csp_spec': '0.19.0'}, {...params.metadata, uri: params['store_uri']}, {}]) {
      assert.equal(validate({...params, metadata: value}), false, `${name}: ${JSON.stringify(value)}`);
    }
    const legacy = {...params, storeMetadataBase64: encoded};
    assert.equal(validate(legacy), false, `${name}: legacy parameter alongside inline metadata`);
    delete legacy.store_metadata;
    assert.equal(validate(legacy), false, `${name}: legacy parameter alone`);
    if (name === 'stores/create') {
      const validateResult = ajv.getSchema(`${base}#/methods/${index}/result/schema`);
      const result = storeMetadataMessages.find(message => message.id === request.id && message.result)?.result;
      assert.ok(validateResult(result), JSON.stringify(validateResult.errors));
      for (const field of ['uri', 'metadata_digest', 'audience']) {
        const missing = {...result.store};
        delete missing[field];
        assert.equal(validateResult({store: missing}), false, `Create acknowledgement requires store.${field}`);
      }
      assert.equal(validateResult(result.store), false);
      assert.equal(validateResult({store: {...result.store, unexpected: true}}), false);
      assert.equal(validateResult({...result, unexpected: true}), false);
    }
    if (name === 'stores/update') {
      assert.equal(validate({...params, expectedStoreMetadata: encoded}), false);
      assert.equal(validate({...params, expectedStoreMetadata: params.metadata}), false);
      assert.equal(validate({...params, expected_Store_Metadata_Digest: params.metadata}), false);
    }
  }
});

function patternFor(definition) {
  if (definition.$ref) {
    const [refFile, name] = definition.$ref.split('#/$defs/');
    const file = path.basename(refFile);
    return patternFor(catalogs.find(([filename]) => filename === file)[1][name]);
  }
  assert.equal(typeof definition.pattern, 'string');
  return new RegExp(definition.pattern);
}

function encodeUuid(hex) {
  const bits = BigInt('0x' + hex.replaceAll('-', '')).toString(2).padStart(130, '0');
  return bits.match(/.{5}/g).map(group => alphabet[parseInt(group, 2)]).join('');
}

function idForms(suffix) {
  return {
    CraftId: [`craft_${suffix}`],
    CraftUri: [`csp+https://github.com/alice/work#craft_${suffix}`, `csp+https://github.com/alice/work#craft_${suffix}@${digest}`],
    PinnedCraftUri: [`csp+https://github.com/alice/work#craft_${suffix}@${digest}`],
  };
}

function checkSuffix(suffix, valid) {
  for (const [file, definitions] of contracts) {
    for (const [name, values] of Object.entries(idForms(suffix))) {
      if (!definitions[name]) continue;
      const pattern = patternFor(definitions[name]);
      for (const value of values) {
        assert.equal(pattern.test(value), valid, `${file} ${name}: ${value}`);
      }
    }
  }
}

test('ID and URI schemas preserve UUIDv4 TypeID values at the 128-bit boundaries', () => {
  const vectors = [
    ['00000000-0000-4000-8000-000000000000', '00000000008008000000000000'],
    ['ffffffff-ffff-4fff-bfff-ffffffffffff', '7zzzzzzzzz9zzvzzzzzzzzzzzz'],
    ['9f1c2e4a-7b3d-4c8e-9a61-2d5f8b0c3e17', '4z3gq4mysx9j79mr9dby5grfgq'],
    ['88a1e8a3-13cc-47f2-a801-3fcb45dc0a0f', '48m7ma64yc8zsag09zsd2xr2gf'],
  ];
  for (const [uuid, suffix] of vectors) {
    assert.equal(encodeUuid(uuid), suffix);
    checkSuffix(suffix, true);
  }
});

test('ID and URI schemas enforce the UUID version and variant bits', () => {
  for (const fill of ['0', 'f']) {
    for (let version = 0; version < 16; version++) {
      for (let variant = 0; variant < 16; variant++) {
        const hex = fill.repeat(12) + version.toString(16) + fill.repeat(3)
          + variant.toString(16) + fill.repeat(15);
        checkSuffix(encodeUuid(hex), version === 4 && variant >= 8 && variant <= 11);
      }
    }
  }
});

test('ID and URI schemas reject noncanonical encodings and resource types', () => {
  const suffix = '4z3gq4mysx9j79mr9dby5grfgq';
  for (const invalid of [
    suffix.toUpperCase(), suffix.slice(1), suffix + '0', suffix + '=',
    '8' + suffix.slice(1), 'z' + suffix.slice(1),
    ...['i', 'l', 'o', 'u', '-'].map(char => suffix.slice(0, -1) + char),
    '9f1c2e4a-7b3d-4c8e-9a61-2d5f8b0c3e17',
  ]) checkSuffix(invalid, false);

  for (const [file, definitions] of contracts) {
    for (const [name, values] of Object.entries(idForms(suffix))) {
      if (!definitions[name]) continue;
      const pattern = patternFor(definitions[name]);
      for (const value of values) {
        for (const invalid of [
          value.replace(/craft_/, 'user_'),
          value.replace(/craft_/, prefix => prefix.toUpperCase()),
          value.replace(/craft_/, ''),
          ...['\n', '\r', '\u2028', ' '].map(char => value + char),
        ]) assert.equal(pattern.test(invalid), false, `${file} ${name}: ${JSON.stringify(invalid)}`);
      }
    }
    if (definitions.PinnedCraftUri) {
      assert.equal(patternFor(definitions.PinnedCraftUri).test(`csp+https://github.com/alice/work#craft_${suffix}`), false);
    }
  }
});

test('error pointers identify bounded field paths and array positions', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({strict: false, validateSchema: false});
  ajv.addSchema(bundle, 'https://csp.test/error-pointer');
  const validate = ajv.getSchema('https://csp.test/error-pointer#/components/schemas/ErrorDetails');
  for (const parameter of [
    '/store_uris', '/store_uris/0', '/craft_uri', '/metadata/curator/uri', '/metadata/tags/0',
    '/query/text', '/revision/document', '/revision/assets',
  ]) {
    assert.equal(validate({parameter}), true, parameter);
  }
  for (const parameter of [
    '/store_uris/01', '/store_uris/-1', '/store_uris/99999999999999999',
    '/metadata/curator/private.uri', '/metadata/curator//uri', '/metadata' + '/name'.repeat(8), 'query.text',
  ]) {
    assert.equal(validate({parameter}), false, parameter);
  }
});

test('Craft search requires a nonempty unique store URI array when supplied', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({ strict: false, validateSchema: false });
  ajv.addSchema(bundle, 'https://csp.test/multi-read');
  const name = 'crafts/search';
  const first = 'csp+https://github.com/alice/one';
  const second = 'csp+https://github.com/alice/two';
  const index = bundle.methods.findIndex(method => method.name === name);
  const param = bundle.methods[index].params.findIndex(param => param.name === 'store_uris');
  const validate = ajv.getSchema('https://csp.test/multi-read#/methods/' + index + '/params/' + param + '/schema');
  assert.ok(validate([first, second]), name);
  assert.ok(validate([first]), name);
  const uris = Array.from({length: 1001}, (_, index) => first.replace('/one', '/store-' + index));
  assert.ok(validate(uris), name + ': SDK policy does not constrain the portable shape');
  for (const invalid of [[], first, [first, first], [first, null], [first, 'invalid-uri']]) {
    assert.equal(validate(invalid), false, name + ': ' + JSON.stringify(invalid));
  }
});


test('resource-addressed Craft and store calls use singular URI parameters', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({strict: false, validateSchema: false});
  ajv.addSchema(bundle, 'https://csp.test/single-read');
  const craft = 'csp+https://github.com/alice/one#craft_4z3gq4mysx9j79mr9dby5grfgq';
  for (const method of bundle.methods) {
    const field = method.name.startsWith('crafts/') && method.name !== 'crafts/search' ? 'craft_uri' : 'store_uri';
    const param = method.params.findIndex(param => param.name === field);
    if (param < 0) continue;
    const index = bundle.methods.indexOf(method);
    const validate = ajv.getSchema(`https://csp.test/single-read#/methods/${index}/params/${param}/schema`);
    const pinned = ['crafts/revisions/revoke', 'crafts/revisions/unrevoke', 'crafts/revisions/delete', 'crafts/assets/fetch'].includes(method.name);
    const uri = field === 'craft_uri' ? craft + (pinned ? '@' + digest : '') : 'csp+https://github.com/alice/one';
    assert.equal(validate(uri), true, method.name);
    if (['crafts/publish', 'crafts/update', 'crafts/deprecate', 'crafts/undeprecate'].includes(method.name)) {
      assert.equal(validate(craft + '@' + digest), false, method.name);
    }
    for (const invalid of [[uri], [], null, 'invalid-uri']) assert.equal(validate(invalid), false, method.name);
    assert.ok(!method.params.some(param => ['craft', 'store', 'craft-uris'].includes(param.name)), method.name);
  }
  const resolve = bundle.methods.find(method => method.name === 'stores/resolve');
  assert.equal(resolve.params[0].name, 'store_uri');
  assert.equal(resolve.result.schema.properties?.stores, undefined);
});

test('Craft asset retrieval requires a pinned revision, safe path and lossless result', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({strict: false, validateSchema: false});
  ajv.addSchema(bundle, 'https://csp.test/craft-file');
  const index = bundle.methods.findIndex(method => method.name === 'crafts/assets/fetch');
  const root = `https://csp.test/craft-file#/methods/${index}`;
  const uri = ajv.getSchema(root + '/params/0/schema');
  const craft = 'csp+https://github.com/alice/one#craft_4z3gq4mysx9j79mr9dby5grfgq';
  assert.equal(uri(craft), false);
  assert.equal(uri(craft + '@' + digest), true);
  const pathSchema = ajv.getSchema(root + '/params/1/schema');
  for (const invalid of ['CRAFT.md', 'craft_manifest.json', 'craft_index.json', '../example.yml', '/example.yml', 'content//file', 'content/./file', 'content\\file']) {
    assert.equal(pathSchema(invalid), false, invalid);
  }
  const result = ajv.getSchema(root + '/result/schema');
  const url = 'https://storage.example/file';
  for (const form of [{text: ''}, {base64: ''}, {url}, {url: 'file:///tmp/file'}]) {
    assert.equal(result({asset: {size: 0, ...form}}), true);
    assert.equal(result({asset: form}), false);
    assert.equal(result({size: 0, ...form}), false);
  }
  const {name, required, schema} = bundle.methods[index].params[2];
  assert.deepEqual({name, required, schema}, {
    name: 'accept', required: false, schema: {
      type: 'array', minItems: 1, uniqueItems: true,
      items: {type: 'string', enum: ['text', 'base64', 'url']},
      default: ['text', 'base64'],
    },
  });
  const accept = ajv.getSchema(root + '/params/2/schema');
  for (const input of [['text'], ['base64'], ['url'], ['url', 'text', 'base64']]) {
    assert.equal(accept(input), true);
  }
  for (const input of [null, true, 'url', [], ['url', 'url'], ['stream']]) {
    assert.equal(accept(input), false);
  }
  for (const asset of [
    {size: 0}, {size: 0, text: null}, {size: 0, text: '', base64: ''},
    {size: 0, text: '', executable: false},
    {size: 0, text: '', 'craft_uri': craft + '@' + digest}, {size: 0, text: '', path: 'references/example.txt'},
    {size: -1, text: ''}, {size: '0', text: ''}, {size: true, text: ''},
    {size: 0, url: 'http://storage.example/file'}, {size: 0, text: '', url},
  ]) {
    assert.equal(result({asset}), false, JSON.stringify(asset));
  }
});

test('Craft Fetch and write acknowledgements use the complete Craft index', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({strict: false, validateSchema: false});
  ajv.addSchema(bundle, 'https://csp.test/craft-projection');
  const methodIndex = bundle.methods.findIndex(method => method.name === 'crafts/fetch');
  const result = ajv.getSchema(`https://csp.test/craft-projection#/methods/${methodIndex}/result/schema`);
  const revision = {
    digest,
    manifest: {csp_spec: '0.19.0', craft_document: {sha256: '0'.repeat(64), size: 0}},
    metadata: {
      csp_spec: '0.19.0',
      id: 'craft_4z3gq4mysx9j79mr9dby5grfgq',
      name: 'portable-name',
      description: 'A portable Craft',
      kinds: ['procedure'],
      provenance: [{
        action: 'created', at: '2026-10-20T12:00:00.000Z', by: 'github.com/alice',
        environment: {'csp.client.name': 'sdk', 'csp.client.version': '0.1.0'},
      }],
    },
    content: {
      text: '',
    },
  };
  const index = {
    csp_spec: '0.19.0', id: revision.metadata.id,
    default_revision_digest: digest, updated_at: '2026-10-21T12:00:00.000Z',
    revisions: {[digest]: {'published_at': '2026-10-20T12:00:00.000Z', by: 'github.com/alice'}},
  };
  const store_Metadata = {uri: 'csp+https://github.com/alice/store', name: 'store', description: 'Crafts',
    guidelines: 'Review before use', tags: [], curator: {uri: 'github.com/alice'}};
  const response = (craft) => ({craft: {index_digest: digest, ...craft}});
  assert.equal(result(response({revision, index})), true);
  const legacy = {csp_spec: '0.19.0', files: {'CRAFT.md': {
    ...revision.manifest.craft_document, media_type: 'text/markdown', executable: false,
  }}};
  assert.equal(result(response({revision: {...revision, manifest: legacy}, index})), false);
  assert.equal(result({craft: {revision, index}}), false);
  const without = (record, key) => Object.fromEntries(Object.entries(record).filter(([field]) => field !== key));
  for (const invalid of [
    {revision, publication: index},
    {revision, store_Metadata, index},
    {craftDirectory: {files: []}, index},
    {revision: {...revision, metadata: 'name: portable-name'}, index},
    {revision: {...revision, revision: digest}, index},
    {revision: {...revision, content: {...revision.content, entrypoint: 'CRAFT.md'}}, index},
    {revision, index: without(index, 'id')},
    {revision, index: without(index, 'csp_spec')},
    {revision, index: {...index, name: 'store-name'}},
    {revision: {...revision, content: {...revision.content, files: []}}, index},
    {revision: {...revision, manifest: JSON.stringify(revision.manifest)}, index},
    {revision: {...revision, manifest: without(revision.manifest, 'csp_spec')}, index},
    {revision: {...revision, metadata: without(revision.metadata, 'csp_spec')}, index},
  ]) assert.equal(result(response(invalid)), false, JSON.stringify(invalid));
  const mutations = ['crafts/publish', 'crafts/update', 'crafts/deprecate', 'crafts/undeprecate',
    'crafts/revisions/revoke', 'crafts/revisions/unrevoke', 'crafts/revisions/delete'];
  for (const name of mutations) {
    const method = bundle.methods.findIndex(method => method.name === name);
    const acknowledge = ajv.getSchema(`https://csp.test/craft-projection#/methods/${method}/result/schema`);
    assert.equal(acknowledge(response({index})), true, name);
    assert.equal(acknowledge(response({index, revision: {digest}})), false, name);
    assert.equal(acknowledge(response({index: without(index, 'csp_spec')})), false, name);
    assert.equal(acknowledge({craft: {index}}), false, name);
  }
  const deletion = bundle.methods.findIndex(method => method.name === 'crafts/delete');
  const acknowledgeDeletion = ajv.getSchema(`https://csp.test/craft-projection#/methods/${deletion}/result/schema`);
  const tombstone = {
    csp_spec: index.csp_spec, id: index.id, updated_at: index.updated_at,
    deleted: {at: index.updated_at, by: 'github.com/alice'},
  };
  assert.equal(acknowledgeDeletion({craft: {tombstone}}), true);
  assert.equal(acknowledgeDeletion({craft: {index: tombstone}}), false);
  assert.equal(acknowledgeDeletion({craft: {tombstone: without(tombstone, 'csp_spec')}}), false);
  assert.equal(bundle.components.schemas.CraftDirectory, undefined);
  assert.equal(bundle.components.schemas.FetchedFiles, undefined);
});


test('listings share cursor pagination and store search uses bounded requests', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const ajv = new Ajv({strict: false, validateSchema: false});
  ajv.addSchema(bundle, 'https://csp.test/continuation');
  const resolve = bundle.methods.find(method => method.name === 'stores/resolve');
  assert.deepEqual(resolve.params.map(param => param.name), ['store_uri']);
  assert.equal(bundle.components.schemas.ResolveUnchanged, undefined);
  assert.deepEqual(resolve.result.schema.required, ['store']);
  assert.deepEqual(bundle.components.schemas.ResolvedStore.required, ['metadata', 'metadata_digest']);
  assert.equal(bundle.components.schemas.Snapshot, undefined);
  const search = bundle.methods.find(method => method.name === 'crafts/search');
  assert.ok(!search.params.some(param => ['offset', 'cursor'].includes(param.name)));
  const searchResult = bundle.components.schemas.CraftSearchResult;
  assert.equal(searchResult.properties.next_cursor, undefined);
  assert.equal(searchResult.properties.snapshot, undefined);
  assert.equal(searchResult.properties.truncated, undefined);
  assert.equal(searchResult.properties.coverage, undefined);
  assert.deepEqual(searchResult.required, ['hits', 'skipped', 'errors']);
  assert.equal(searchResult.properties['skipped-files'], undefined);
  const searchSummary = bundle.components.schemas.CraftSearchSummary;
  assert.equal(searchSummary.properties.aliases, undefined);
  assert.equal(searchSummary.properties.revoked, undefined);
  assert.equal(searchSummary.additionalProperties, false);
  const craftId = 'craft_4z3gq4mysx9j79mr9dby5grfgq';
  const craft = `csp+demo://example/store#${craftId}`;
  const stamp = '2026-09-21T13:07:00.000Z';
  const metadata = {name: 'retry-check', kinds: ['procedure']};
  const revision = {digest, metadata};
  const craftIndex = {id: craftId, updated_at: stamp};
  const validateSearchSummary = ajv.getSchema('https://csp.test/continuation#/components/schemas/CraftSearchSummary');
  const summary = {
    uri: craft, updated_at: stamp, deprecated: false,
    revision: {...revision, metadata: {...metadata, description: 'Retry bounded operations'}, authors: ['github.com/alice']},
  };
  assert.equal(validateSearchSummary(summary), true);
  assert.equal(validateSearchSummary({...summary, name: 'other-name'}), false);
  assert.equal(validateSearchSummary({...summary, revision: {digest, metadata: {}}}), false);
  assert.equal(validateSearchSummary({...summary, index: craftIndex}), false);
  assert.equal(validateSearchSummary({...summary, id: craftId}), false);
  assert.equal(validateSearchSummary({...summary, deprecated: true}), true);
  assert.equal(validateSearchSummary({...summary, deprecated: {at: stamp, by: 'github.com/alice', reason: 'Superseded'}}), false);
  const {deprecated: _status, ...summaryWithoutStatus} = summary;
  assert.equal(validateSearchSummary(summaryWithoutStatus), false);
  assert.equal(validateSearchSummary({...summary, default_revision_revoked: false}), false);
  for (const method of bundle.methods.filter(method => ['crafts/publish', 'crafts/update'].includes(method.name))) {
    assert.ok(!method.params.some(param => ['name', 'index_name'].includes(param.name)), method.name);
  }
  const storeSearch = bundle.methods.find(method => method.name === 'stores/search');
  assert.deepEqual(storeSearch.params.map(param => param.name), ['query', 'limit', 'store_uri_prefix']);
  assert.deepEqual(Object.keys(storeSearch.result.schema.properties), ['hits']);
  assert.equal(bundle.methods.some(method => method.name === 'stores/discover'), false);
  const storeQuery = new Ajv({strict: false}).compile(bundle.components.schemas.StoreSearchQuery);
  for (const text of ['api resilience', 'é'.repeat(256)]) assert.equal(storeQuery({text}), true);
  for (const value of [{}, {text: ''}, {text: ' '}, {text: 'a\nb'}, {text: 'a\0b'},
    {text: 'a'.repeat(257)}, {text: 'api', mode: 'literal'}, {text: 'api', 'case_sensitive': true}]) {
    assert.equal(storeQuery(value), false, JSON.stringify(value));
  }
  const name = 'crafts/list';
  const collection = 'crafts';
  const index = bundle.methods.findIndex(method => method.name === name);
  const method = bundle.methods[index];
  assert.deepEqual(method.params.map(param => param.name), ['store_uri', 'limit', 'cursor'], name);
  assert.equal(method.result.schema.properties.snapshot, undefined, name);
  const param = method.params.findIndex(param => param.name === 'cursor');
  assert.equal(method.params[param].required, false, name);
  const validate = ajv.getSchema(`https://csp.test/continuation#/methods/${index}/params/${param}/schema`);
  const next = ajv.getSchema(`https://csp.test/continuation#/methods/${index}/result/schema/properties/next_cursor`);
  assert.ok(!method.result.schema.required.includes('next_cursor'), name);
  assert.equal(method.params[1].required, false, name);
  assert.deepEqual(method.params[1].schema, {type: 'integer', minimum: 1, maximum: 10000, default: 1000}, name);
  assert.equal(method.result.schema.properties[collection].maxItems, 10000, name);
  assert.deepEqual(method.result.schema.required, [collection], name);
  assert.deepEqual(Object.keys(method.result.schema.properties), [collection, 'next_cursor'], name);
  const entry = ajv.getSchema(`https://csp.test/continuation#/methods/${index}/result/schema/properties/${collection}/items`);
  const row = {uri: craft, revision, updated_at: stamp, deprecated: false, default_revision_revoked: false};
  assert.equal(entry(row), true, name);
  assert.equal(entry({name: row.name, uri: row.uri}), false, name);
  assert.equal(entry({...row, description: 'extra field'}), false, name);
  assert.equal(entry({...row, deprecated: 'false'}), false, name);
  assert.equal(entry({...row, uri: `${row.uri}@${digest}`}), false, name);
  const record = {at: stamp, by: 'github.com/alice', reason: 'Superseded'};
  assert.equal(entry({...row, deprecated: true, default_revision_revoked: true}), true, name);
  assert.equal(entry({...row, deprecated: record}), false, name);
  assert.equal(entry({...row, default_revision_revoked: 'true'}), false, name);
  assert.equal(entry({...row, default_revision_revocation: record}), false, name);
  const {default_revision_revoked: _revoked, ...withoutStatus} = row;
  assert.equal(entry(withoutStatus), false, name);
  assert.equal(entry({...row, revision: {...row.revision, digest: null}}), false, name);
  assert.equal(entry({...row, revision: {digest, metadata: {kinds: ['procedure']}}}), false, name);
  assert.equal(entry({...row, index: craftIndex}), false, name);
  const {deprecated: _deprecated, ...withoutDeprecation} = row;
  assert.equal(entry(withoutDeprecation), false, name);
  const {revision: _revision, ...fields} = row;
  assert.equal(entry(fields), false, name);
  for (const check of [validate, next]) {
    for (const valid of ['a', 'Zm9v_bar-1', 'x'.repeat(512)]) assert.equal(check(valid), true, name);
    for (const invalid of ['', 'a b', 'a/b', 'x'.repeat(513), 0, null, [], {}]) assert.equal(check(invalid), false, name);
  }
});

test('store updates require a full metadata digest and return the committed digest', () => {
  const bundle = bundleOpenRpc(path.resolve(schemaDir, '../openrpc-src.json'));
  const index = bundle.methods.findIndex(method => method.name === 'stores/update');
  const update = bundle.methods[index];
  assert.deepEqual(update.params.map(param => param.name), ['store_uri', 'metadata', 'expected_metadata_digest']);
  const ajv = new Ajv({strict: false, validateSchema: false});
  ajv.addSchema(bundle, 'https://csp.test/store-update');
  const validate = ajv.getSchema(`https://csp.test/store-update#/methods/${index}/params/2/schema`);
  assert.equal(validate(digest), true);
  for (const invalid of [null, {}, [], 'sha256:abc', 'sha256:' + 'A'.repeat(64), digest + '\n']) {
    assert.equal(validate(invalid), false);
  }
  const validateResult = ajv.getSchema(`https://csp.test/store-update#/methods/${index}/result/schema`);
  assert.equal(validateResult({store: {metadata_digest: digest}}), true);
  assert.equal(validateResult({store_metadata_digest: digest}), false);
  assert.equal(validateResult({store: {}}), false);
  assert.equal(validateResult({store: {metadata_digest: 'sha256:abc'}}), false);
  assert.equal(validateResult({store: {metadata_digest: digest, unexpected: true}}), false);
  assert.equal(validateResult({store: {metadata_digest: digest}, unexpected: true}), false);
});
