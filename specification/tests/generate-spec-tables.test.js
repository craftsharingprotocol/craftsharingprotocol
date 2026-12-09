const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {execFileSync, spawnSync} = require('node:child_process');
const {render} = require('../scripts/generate-spec-tables');
const root = path.resolve(__dirname, '..');
const region = (reference, caption) => `<!-- schema-table: ${reference}${caption ? ` | ${caption}` : ''} BEGIN -->\n\n<!-- schema-table END -->`;

test('committed data-model tables are fresh and rendering is idempotent', () => {
  const text = fs.readFileSync(path.join(root, 'spec/data-model.md'), 'utf8');
  assert.equal(render(text), text);
  assert.equal(render(render(text)), text);
});

test('schema links resolve on GitHub and the schema index lists every published schema', () => {
  for (const source of ['data-model.md', 'schemas/README.md']) {
    const text = fs.readFileSync(path.join(root, 'spec', source), 'utf8');
    const links = [...text.matchAll(/\]\(([^)]+\.schema\.json)\)/g)];
    assert.ok(links.length > 0);
    for (const [, href] of links) {
      const filename = path.posix.basename(href);
      assert.ok(fs.statSync(path.join(root, 'spec/schemas', filename)).isFile());
      const base = 'https://github.test/org/repo/blob/revision/spec/';
      assert.equal(new URL(href, base + source).href, base + 'schemas/' + filename);
    }
    if (source === 'schemas/README.md') {
      assert.deepEqual(links.map(([, href]) => path.posix.basename(href)).sort(),
        fs.readdirSync(path.join(root, 'spec/schemas')).filter(name => name.endsWith('.schema.json')).sort());
    }
  }
});

test('generation follows referenced fields, nested constraints, and requiredness', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-spec-tables-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  const field = {type: 'string', minLength: 2, maxLength: 8, description: 'Safe | <text> {value}'};
  const schema = {type: 'object', properties: {names: {type: 'array', minItems: 1, uniqueItems: true, items: {$ref: 'field.schema.json'}, description: field.description}}, required: ['names']};
  fs.writeFileSync(path.join(dir, 'field.schema.json'), JSON.stringify(field));
  fs.writeFileSync(path.join(dir, 'test.schema.json'), JSON.stringify(schema));
  const before = render(region('test.schema.json'), dir);
  assert.match(before, /\| Field \| Description \| Required \| Type \| Constraints \|/);
  assert.match(before, /Safe &#124; &lt;text&gt; &#123;value&#125; \| yes \| string\[\] \| min 1 item; unique items; each: min 2 characters; max 8 characters/);
  field.maxLength = 9;
  fs.writeFileSync(path.join(dir, 'field.schema.json'), JSON.stringify(field));
  assert.notEqual(render(before, dir), before);
  assert.match(before, /Safe &#124; &lt;text&gt; &#123;value&#125;/);
});

test('invalid regions and unresolved or unsupported references fail loudly', () => {
  for (const text of ['', '<!-- schema-table: craft_index.schema.json BEGIN -->', region('missing.schema.json'), region('craft_index.schema.json#/$defs/Missing'), region('../openrpc-src.json'), region('https://example.com/a.schema.json')]) {
    assert.throws(() => render(text));
  }
});

test('CLI check fails for stale output and write mode repairs it', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-spec-table-cli-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  fs.mkdirSync(path.join(dir, 'scripts'), {recursive: true});
  fs.mkdirSync(path.join(dir, 'spec/schemas'), {recursive: true});
  const script = path.join(dir, 'scripts/generate-spec-tables.js');
  fs.copyFileSync(path.join(root, 'scripts/generate-spec-tables.js'), script);
  const schema = {type: 'object', properties: {id: {type: 'string', description: 'Stable identity.'}}, required: ['id']};
  fs.writeFileSync(path.join(dir, 'spec/schemas/test.schema.json'), JSON.stringify(schema));
  const caption = '**`resource.items[]`**';
  fs.writeFileSync(path.join(dir, 'spec/data-model.md'), region('test.schema.json', caption));
  assert.equal(spawnSync(process.execPath, [script, '--check']).status, 1);
  for (const args of [['--invalid'], ['--write', '--check'], ['--write', '--write']]) {
    const result = spawnSync(process.execPath, [script, ...args], {encoding: 'utf8'});
    assert.equal(result.status, 1);
    assert.match(result.stderr, /Usage:/);
    assert.equal(fs.readFileSync(path.join(dir, 'spec/data-model.md'), 'utf8'), region('test.schema.json', caption));
  }
  execFileSync(process.execPath, [script, '--write']);
  execFileSync(process.execPath, [script, '--check']);
  execFileSync(process.execPath, [script]);
  const output = fs.readFileSync(path.join(dir, 'spec/data-model.md'), 'utf8');
  assert.match(output, /Stable identity/);
  assert.ok(output.includes(`${caption} ([JSON Schema](schemas/test.schema.json))`));
  execFileSync(process.execPath, [script, '--write']);
  assert.equal(fs.readFileSync(path.join(dir, 'spec/data-model.md'), 'utf8'), output);
});
