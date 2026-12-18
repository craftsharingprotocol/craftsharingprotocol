const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {canonicalJson, encodeCraftDocument, readExample, render} = require('../scripts/generate-examples');
const root = path.resolve(__dirname, '..');
const conformance = path.join(root, 'conformance');
const cases = name => JSON.parse(fs.readFileSync(path.join(conformance, 'cases', name), 'utf8')).tests;
const fixture = ({source}) => fs.readFileSync(path.join(conformance, source));
const guide = () => fs.readFileSync(path.join(root, 'docs/MINIMAL.md'), 'utf8');
const source = file => fs.readFileSync(path.join(root, 'docs', file), 'utf8');
const messages = markdown => [...markdown.matchAll(/^```json\n([\s\S]*?)\n```$/gm)].map(([, json]) => JSON.parse(json));
const request = (markdown, method) => messages(markdown).find(message => message.method === method);

test('the CRAFT.md encoder matches the canonical frontmatter conformance cases', () => {
  const valid = cases('data-model/canonical_craft_document.json').filter(entry => entry.valid);
  assert.ok(valid.length > 0);
  for (const {id, input} of valid) {
    assert.deepEqual(encodeCraftDocument(input.metadata, input.body), fixture(input.expected_serialization), id);
  }
});

test('canonical JSON matches the RFC 8785 conformance cases', () => {
  for (const {id, input, valid} of cases('protocol/canonical_json.json')) {
    if (valid) assert.equal(canonicalJson(input.value), fixture(input.expected_serialization).toString('utf8'), id);
    else assert.throws(() => canonicalJson(input.value), id);
  }
});

test('committed MINIMAL.md examples are fresh and rendering is idempotent', () => {
  const text = guide();
  assert.equal(render(text), text);
});

test('a specification version bump updates every computed value and keeps the references in step', () => {
  const text = guide();
  const output = render(text, readExample, '99.0.0');
  assert.equal(render(output, readExample, '99.0.0'), output);
  const [before, after] = [text, output].map(markdown => messages(markdown).find(message => message.result).result.craft);
  for (const craft of [after.revision.metadata, after.revision.manifest, after.index]) assert.equal(craft.csp_spec, '99.0.0');
  for (const stale of [before.revision.manifest.craft_document.sha256, before.revision.digest, before.index_digest]) {
    assert.equal(output.includes(stale), false, stale);
  }
  const [fetch, undeprecate] = ['crafts/fetch', 'crafts/undeprecate'].map(method => request(output, method));
  assert.ok(fetch.params.craft_uri.endsWith('@' + after.revision.digest));
  assert.ok(Object.hasOwn(after.index.revisions, after.revision.digest));
  assert.equal(undeprecate.params.expected_index_digest, after.index_digest);
});

test('placeholders must be known and must not feed the value they help compute, but a Craft body keeps its own braces', () => {
  const edit = (from, to) => file => source(file).replace(from, to);
  assert.throws(() => render(guide(), edit('{{index_digest}}', '{{index_digset}}')), /unknown placeholder \{\{index_digset\}\}/);
  assert.throws(() => render(guide(), edit('"retry-helper"', '"{{revision_digest}}"')), /revision metadata cannot contain/);
  assert.throws(() => render(guide(), edit('"Maintenance paused"', '"{{index_digest}}"')), /index cannot contain/);
  assert.throws(() => render(guide(), edit('Retry carefully.', 'See {{revision_digest}}.')), /revision content cannot contain/);
  assert.throws(() => render(guide(), edit('Retry carefully.', 'Write {{csp_spec}}.')), /revision content cannot contain \{\{csp_spec\}\}/);
  assert.ok(render(guide(), edit('Retry carefully.', 'Render {{user}} carefully.')).includes('Render {{user}} carefully.'));
});

test('no example may have a placeholder filled in a Craft body, not only the Fetch response', () => {
  const extra = 'examples/minimal/publish-response.json';
  const markdown = `${guide()}\n<!-- example: ${extra} BEGIN -->\n<!-- example END -->\n`;
  const published = text => JSON.stringify({jsonrpc: '2.0', id: 7, result: {craft: {revision: {content: {text}}}}});
  for (const name of ['index_digest', 'csp_spec']) {
    const read = file => file === extra ? published(`See {{${name}}}`) : source(file);
    assert.throws(() => render(markdown, read), new RegExp(`publish-response\\.json: the example revision content cannot contain \\{\\{${name}\\}\\}`), name);
  }
  assert.ok(render(markdown, file => file === extra ? published('Render {{user}}') : source(file)).includes('Render {{user}}'));
});

test('a Craft body or asset text sent to be published or fetched as an asset is never filled or scanned', () => {
  const extra = 'examples/minimal/publish-request.json';
  const markdown = `${guide()}\n<!-- example: ${extra} BEGIN -->\n<!-- example END -->\n`;
  const shapes = [
    ['revision document', text => ({method: 'crafts/publish', params: {revision: {document: text}}})],
    ['asset scripts/run\\.sh text', text => ({method: 'crafts/update', params: {revision: {document: 'x', assets: {'scripts/run.sh': {text}}}}})],
    ['asset text', text => ({result: {asset: {size: 1, text}}})],
  ];
  for (const [what, shape] of shapes) {
    const read = text => file => file === extra ? JSON.stringify({jsonrpc: '2.0', id: 8, ...shape(text)}) : source(file);
    for (const name of ['index_digest', 'csp_spec']) {
      assert.throws(() => render(markdown, read(`Write {{${name}}}`)), new RegExp(`publish-request\\.json: the example ${what} cannot contain \\{\\{${name}\\}\\}`), `${what} ${name}`);
    }
    assert.ok(render(markdown, read('Render {{user}}')).includes('Render {{user}}'), what);
  }
});

test('a file named by more than one example region is rejected', () => {
  const file = 'examples/minimal/undeprecate-request.json';
  const markdown = `${guide()}\n<!-- example: ${file} BEGIN -->\n<!-- example END -->\n`;
  assert.throws(() => render(markdown), /undeprecate-request\.json: more than one example region names this file/);
});

test('a placeholder inside a longer string or in a key is filled as text', () => {
  const edit = to => file => source(file).replace('"reason": "Maintenance resumed"', to);
  assert.match(render(guide(), edit('"reason": "size is \\"{{craft_document_size}}"')), /"reason": "size is \\"\d+"/);
  assert.match(render(guide(), edit('"{{craft_document_size}}": "Maintenance resumed"')), /"\d+": "Maintenance resumed"/);
});

test('example regions must be well formed and name files in docs/examples', () => {
  assert.throws(() => render(guide().replace('<!-- example END -->', '')), /malformed example region/);
  assert.throws(() => render(guide().replace('examples/minimal/fetch-request.json', '../spec/openrpc-src.json')), /docs\/examples/);
  assert.throws(() => readExample('examples/minimal/fetch-requst.json'), /missing file.*fetch-requst\.json/);
  assert.throws(() => readExample('examples/minimal'), /must name a file in docs\/examples/);
});

test('the Fetch response is the one answering the crafts/fetch request, so another result with a craft is left alone', () => {
  const extra = 'examples/minimal/delete-response.json';
  const markdown = `${guide()}\n<!-- example: ${extra} BEGIN -->\n<!-- example END -->\n`;
  const deleted = JSON.stringify({jsonrpc: '2.0', id: 5, result: {craft: {deleted: true}}});
  const output = render(markdown, file => file === extra ? deleted : source(file));
  assert.equal(output.slice(0, guide().length), guide());
  const unanswered = file => file.endsWith('fetch-response.json') ? source(file).replace('"id": 3', '"id": 9') : source(file);
  assert.throws(() => render(guide(), unanswered), /response to the crafts\/fetch request \(id 3\)/);
});

test('a Fetch response example must hold every field the computed values read', () => {
  for (const field of ['revision', 'revision.manifest', 'revision.content.text', 'index']) {
    const read = file => {
      if (!file.endsWith('fetch-response.json')) return source(file);
      const json = JSON.parse(source(file));
      const keys = field.split('.');
      delete keys.slice(0, -1).reduce((value, key) => value[key], json.result.craft)[keys.at(-1)];
      return JSON.stringify(json);
    };
    assert.throws(() => render(guide(), read), new RegExp(`missing result\\.craft\\.${field.replaceAll('.', '\\.')}$`), field);
  }
});

test('a Fetch response example field the computed values read must have the right type', () => {
  for (const [field, value, type] of [
    ['revision.manifest', null, 'object'], ['revision.metadata', null, 'object'], ['index', null, 'object'],
    ['revision', [], 'object'], ['revision.content.text', 7, 'string'],
  ]) {
    const read = file => {
      if (!file.endsWith('fetch-response.json')) return source(file);
      const json = JSON.parse(source(file));
      const keys = field.split('.');
      keys.slice(0, -1).reduce((parent, key) => parent[key], json.result.craft)[keys.at(-1)] = value;
      return JSON.stringify(json);
    };
    assert.throws(() => render(guide(), read), new RegExp(`result\\.craft\\.${field.replaceAll('.', '\\.')} must be a JSON ${type}`), field);
  }
});

test('example files must really be inside docs/examples, so a symlink cannot read files elsewhere', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-examples-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  const docs = path.join(dir, 'docs');
  fs.mkdirSync(path.join(docs, 'examples/linked'), {recursive: true});
  fs.mkdirSync(path.join(dir, 'outside'));
  fs.writeFileSync(path.join(dir, 'outside/secret.json'), '{"token": "secret"}');
  fs.writeFileSync(path.join(docs, 'examples/inside.json'), '{}');
  try {
    fs.symlinkSync(path.join(docs, 'examples/inside.json'), path.join(docs, 'examples/alias.json'), 'file');
    fs.symlinkSync(path.join(dir, 'outside/secret.json'), path.join(docs, 'examples/secret.json'), 'file');
    fs.symlinkSync(path.join(dir, 'outside'), path.join(docs, 'examples/linked/outside'), 'dir');
  } catch (error) {
    // Windows without Developer Mode refuses unprivileged symlinks.
    if (error.code !== 'EPERM') throw error;
    t.skip('this platform does not allow creating symlinks');
    return;
  }
  assert.equal(readExample('examples/inside.json', docs), '{}');
  assert.equal(readExample('examples/alias.json', docs), '{}');
  for (const file of ['examples/secret.json', 'examples/linked/outside/secret.json', '../outside/secret.json']) {
    assert.throws(() => readExample(file, docs), /must name a file in docs\/examples/, file);
  }
});

test('a digest written out literally must equal the computed one, so it cannot go stale on a version bump', () => {
  const craft = messages(guide()).find(message => message.result).result.craft;
  const literals = [
    ['"digest": "{{revision_digest}}"', `"digest": "${craft.revision.digest}"`, /result\.craft\.revision\.digest is/],
    ['"index_digest": "{{index_digest}}"', `"index_digest": "${craft.index_digest}"`, /result\.craft\.index_digest is/],
    ['"{{revision_digest}}": {', `"${craft.revision.digest}": {`, /index\.revisions has no entry/],
    ['@{{revision_digest}}"', `@${craft.revision.digest}"`, /fetch-request\.json: the craft_uri pin is/],
    ['"expected_index_digest": "{{index_digest}}"', `"expected_index_digest": "${craft.index_digest}"`, /undeprecate-request\.json: params\.expected_index_digest is/],
    ['"sha256": "{{craft_document_sha256}}"', `"sha256": "${craft.revision.manifest.craft_document.sha256}"`, /craft_document\.sha256 is/],
    ['"size": "{{craft_document_size}}"', `"size": ${craft.revision.manifest.craft_document.size}`, /craft_document\.size is/],
  ];
  // The bumped version is longer, so CRAFT.md changes size as well as hash.
  for (const [from, to, error] of literals) {
    const read = file => source(file).replace(from, to);
    assert.equal(render(guide(), read), guide(), to);
    assert.throws(() => render(guide(), read, '99.0.10'), error, to);
  }
  const unpinned = file => source(file).replace('@{{revision_digest}}', '');
  assert.throws(() => render(guide(), unpinned), /the craft_uri pin is undefined/);
});

test('every write example that carries expected_index_digest must carry the computed one', () => {
  const craft = messages(guide()).find(message => message.result).result.craft;
  const extra = 'examples/minimal/deprecate-request.json';
  const markdown = `${guide()}\n<!-- example: ${extra} BEGIN -->\n<!-- example END -->\n`;
  const deprecate = digest => JSON.stringify({jsonrpc: '2.0', id: 5, method: 'crafts/deprecate', params: {expected_index_digest: digest}});
  const read = digest => file => file === extra ? deprecate(digest) : source(file);
  assert.ok(render(markdown, read('{{index_digest}}')).includes(craft.index_digest));
  assert.equal(render(markdown, read(craft.index_digest)), render(markdown, read('{{index_digest}}')));
  assert.throws(() => render(markdown, read(craft.index_digest), '99.0.0'), /deprecate-request\.json: params\.expected_index_digest is/);
});

test('a write after another write guards the index that write returned, not the fetched one', () => {
  const [undeprecated, deprecate] = ['examples/minimal/undeprecate-response.json', 'examples/minimal/deprecate-request.json'];
  const markdown = [guide(), ...[undeprecated, deprecate].map(file => `<!-- example: ${file} BEGIN -->\n<!-- example END -->\n`)].join('\n');
  const {index} = JSON.parse(source('examples/minimal/fetch-response.json')).result.craft;
  delete index.deprecated;
  const response = (digest = '{{index_digest}}', shown = index) => JSON.stringify({jsonrpc: '2.0', id: 4, result: {craft: {index: shown, index_digest: digest}}});
  const deprecation = digest => JSON.stringify({jsonrpc: '2.0', id: 5, method: 'crafts/deprecate', params: {
    craft_uri: 'csp+https://github.com/example/store#craft_4z3gq4mysx9j79mr9dby5grfgq', expected_index_digest: digest, reason: 'Paused again',
  }});
  const read = (written = response(), guard = '{{index_digest}}') => file =>
    file === undeprecated ? written : file === deprecate ? deprecation(guard) : source(file);
  const output = render(markdown, read());
  const [fetched, returned] = messages(output).filter(message => message.result).map(message => message.result.craft.index_digest);
  assert.notEqual(returned, fetched);
  assert.equal(request(output, 'crafts/undeprecate').params.expected_index_digest, fetched);
  assert.equal(request(output, 'crafts/deprecate').params.expected_index_digest, returned);
  assert.equal(render(output, read()), output);
  assert.throws(() => render(markdown, read(response(), fetched)), /deprecate-request\.json: params\.expected_index_digest is/);
  assert.throws(() => render(markdown, read(response(fetched))), /undeprecate-response\.json: result\.craft\.index_digest is/);
  assert.throws(() => render(markdown, read(response(undefined, {...index, updated_at: '{{index_digest}}'}))), /undeprecate-response\.json: the example index cannot contain \{\{index_digest\}\}/);
});

test('a write response shown before the Fetch response does not carry past it', () => {
  const earlier = 'examples/minimal/publish-response.json';
  const fetched = '<!-- example: examples/minimal/fetch-response.json BEGIN -->';
  const markdown = guide().replace(fetched, `<!-- example: ${earlier} BEGIN -->\n<!-- example END -->\n\n${fetched}`);
  assert.notEqual(markdown, guide());
  const {index} = JSON.parse(source('examples/minimal/fetch-response.json')).result.craft;
  const published = {jsonrpc: '2.0', id: 9, result: {craft: {index: {...index, updated_at: '2026-01-01T00:00:00Z'}, index_digest: '{{index_digest}}'}}};
  const output = render(markdown, file => file === earlier ? JSON.stringify(published) : source(file));
  const [returned, shown] = messages(output).filter(message => message.result).map(message => message.result.craft.index_digest);
  assert.notEqual(returned, shown);
  assert.equal(request(output, 'crafts/undeprecate').params.expected_index_digest, shown);
});

test('a revision shown outside the Fetch response cannot take the fetched revision\'s values', () => {
  const published = 'examples/minimal/publish-response.json';
  const markdown = `${guide()}\n<!-- example: ${published} BEGIN -->\n<!-- example END -->\n`;
  const {index} = JSON.parse(source('examples/minimal/fetch-response.json')).result.craft;
  const read = response => file => file === published ? JSON.stringify(response) : source(file);
  for (const [key, value] of [['digest', '{{revision_digest}}'], ['sha256', '{{craft_document_sha256}}'], ['size', '{{craft_document_size}}'], ['{{revision_digest}}', {}]]) {
    const response = {jsonrpc: '2.0', id: 6, result: {craft: {revision: {[key]: value}}}};
    assert.throws(() => render(markdown, read(response)), /^Error: examples\/minimal\/publish-response\.json: result\.craft\.revision is not the fetched revision, so it cannot contain \{\{/, key);
  }
  // Its index may still list the fetched revision by the computed digest.
  const response = {jsonrpc: '2.0', id: 6, result: {craft: {revision: {digest: 'sha256:' + '0'.repeat(64)}, index, index_digest: '{{index_digest}}'}}};
  assert.doesNotThrow(() => render(markdown, read(response)));
});

test('a placeholder that would feed its own value is reported with the example file', () => {
  const edit = (from, to) => file => source(file).replace(from, to);
  for (const [from, to, what] of [['"retry-helper"', '"{{revision_digest}}"', 'revision metadata'], ['"Maintenance paused"', '"{{index_digest}}"', 'index']]) {
    assert.throws(() => render(guide(), edit(from, to)), new RegExp(`^Error: examples/minimal/fetch-response\\.json: the example ${what} cannot contain`), what);
  }
});

test('an integer JSON cannot represent exactly is rejected, as the SDK rejects it', () => {
  const read = n => file => source(file).replace('"name": "retry-helper",', `"name": "retry-helper", "extensions": {"example.com/n": ${n}},`);
  assert.throws(() => render(guide(), read('9007199254740993')), /fetch-response\.json: the integer 9007199254740993 cannot be represented exactly/);
  assert.throws(() => render(guide(), read('-9007199254740993')), /the integer -9007199254740993 cannot be represented exactly/);
  assert.throws(() => render(guide(), read('1' + '0'.repeat(400))), /the integer 10{400} cannot be represented exactly/);
  assert.doesNotThrow(() => render(guide(), read('9007199254740992')));
});

test('a csp_spec written out literally must equal the specification version, so it cannot go stale on a version bump', () => {
  const version = messages(guide()).find(message => message.result).result.craft.index.csp_spec;
  const fields = ['revision\\.manifest', 'revision\\.metadata', 'index'];
  fields.forEach((field, n) => {
    const read = file => {
      if (file !== 'examples/minimal/fetch-response.json') return source(file);
      let seen = -1;
      return source(file).replace(/"csp_spec": "\{\{csp_spec\}\}"/g, match => ++seen === n ? `"csp_spec": "${version}"` : match);
    };
    assert.equal(render(guide(), read), guide(), field);
    assert.throws(() => render(guide(), read, '99.0.0'), new RegExp(`result\\.craft\\.${field}\\.csp_spec is "${version.replaceAll('.', '\\.')}", not the computed 99\\.0\\.0`), field);
  });
});

test('an example that is not a JSON object is rejected by name', () => {
  const extra = 'examples/minimal/foo.json';
  const markdown = `${guide()}\n<!-- example: ${extra} BEGIN -->\n<!-- example END -->\n`;
  for (const json of ['null', '[]', '"text"', '3']) {
    assert.throws(() => render(markdown, file => file === extra ? json : source(file)), /foo\.json: an example must be a JSON object/, json);
  }
});
