const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const docs = path.resolve(__dirname, '../docs');
const guide = path.join(docs, 'MINIMAL.md');
const specVersion = () => fs.readFileSync(path.resolve(__dirname, '../VERSION'), 'utf8').trim();
const region = /^<!-- example: (\S+) BEGIN -->\n[\s\S]*?^<!-- example END -->$/gm;
const placeholder = /\{\{([a-z0-9_]+)\}\}/g;
const wholePlaceholder = /^"\{\{([a-z0-9_]+)\}\}"$/;
const stringLiteral = /("(?:[^"\\]|\\.)*")(\s*:)?/g;
const unresolved = /\{\{[^}]*\}\}/;
const revisionNames = new Set(['craft_document_sha256', 'craft_document_size', 'revision_digest']);
const names = new Set(['csp_spec', ...revisionNames, 'index_digest']);
const plainKey = /^[a-z][a-z0-9_.-]*$/;
const reservedKeys = new Set(['false', 'true', 'null', 'y', 'n', 'yes', 'no', 'on', 'off']);
const yamlEscape = /[\u007f-\u009f\u2028\u2029\ufeff\ufffe\uffff]/g;
const maxSimpleKeyBytes = 1024;

// RFC 8785: JSON.stringify already writes its string literals and numbers.
function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`;
  if (value !== null && typeof value === 'object') {
    return `{${Object.keys(value).sort().map(key => `${canonicalJson(key)}:${canonicalJson(value[key])}`).join(',')}}`;
  }
  if (typeof value === 'string' && !value.isWellFormed()) throw new Error('Canonical JSON cannot encode an unpaired surrogate');
  if (typeof value === 'number' && !Number.isFinite(value)) throw new Error(`Canonical JSON cannot encode ${value}`);
  if (value !== null && !['string', 'number', 'boolean'].includes(typeof value)) {
    throw new Error(`Canonical JSON cannot encode a ${typeof value}`);
  }
  return JSON.stringify(value);
}

function digest(bytes) {
  return 'sha256:' + crypto.createHash('sha256').update(bytes).digest('hex');
}

const nonEmpty = value => value !== null && typeof value === 'object' && Object.keys(value).length > 0;

function yamlScalar(value) {
  if (value !== null && typeof value === 'object') return Array.isArray(value) ? '[]' : '{}';
  const token = canonicalJson(value);
  if (typeof value === 'string') {
    return token.replace(yamlEscape, char => `\\u${char.charCodeAt(0).toString(16).padStart(4, '0')}`);
  }
  if (typeof value === 'number' && !token.includes('.')) {
    if (token.includes('e')) return token.replace('e', '.0e');
    if (Math.abs(value) > Number.MAX_SAFE_INTEGER) return token + '.0';
  }
  return token;
}

function yamlLines(value, indent) {
  if (!nonEmpty(value)) return [indent + yamlScalar(value)];
  const items = Array.isArray(value)
    ? value.map(item => ['-', item])
    : Object.keys(value).sort().map(key => {
      const encoded = plainKey.test(key) && !reservedKeys.has(key) ? key : yamlScalar(key);
      return [Buffer.byteLength(encoded) <= maxSimpleKeyBytes ? `${encoded}:` : `? ${encoded}\n${indent}:`, value[key]];
    });
  return items.flatMap(([prefix, item]) => nonEmpty(item)
    ? [indent + prefix, ...yamlLines(item, indent + '  ')]
    : [`${indent}${prefix} ${yamlScalar(item)}`]);
}

// data-model.md#publication: the bytes a publisher hashes for CRAFT.md.
function encodeCraftDocument(metadata, body) {
  if (metadata === null || typeof metadata !== 'object' || Array.isArray(metadata)) {
    throw new Error('CRAFT.md frontmatter must be a mapping');
  }
  if (typeof body !== 'string' || !body.isWellFormed()) throw new Error('CRAFT.md body must be a well-formed string');
  return Buffer.from(`---\n${yamlLines(metadata, '').join('\n')}\n---\n${body}`, 'utf8');
}

// Real paths are compared too, so a symlink in docs/examples/ cannot point outside it.
function readExample(file, base = docs) {
  const examples = path.join(base, 'examples');
  const source = path.resolve(base, file);
  if (source.startsWith(examples + path.sep) && !fs.existsSync(source)) {
    throw new Error(`Example region names a missing file; it must exist in docs/examples/: ${file}`);
  }
  if (!source.startsWith(examples + path.sep)
    || !fs.realpathSync(source).startsWith(fs.realpathSync(examples) + path.sep)
    || !fs.statSync(source).isFile()) {
    throw new Error(`Example region must name a file in docs/examples/: ${file}`);
  }
  return fs.readFileSync(source, 'utf8');
}

// JSON.parse rounds an integer past 2^53 silently, and the digests would then be for a value the SDK refuses.
function exactIntegers(file) {
  return (key, value, {source} = {}) => {
    // Past the double range JSON.parse gives Infinity, which BigInt cannot take.
    if (typeof value === 'number' && /^-?\d+$/.test(source ?? '') && (!Number.isFinite(value) || BigInt(source) !== BigInt(value))) {
      throw new Error(`${file}: the integer ${source} cannot be represented exactly`);
    }
    return value;
  };
}

function parse(file, text) {
  try {
    return JSON.parse(text, exactIntegers(file));
  } catch (error) {
    throw new Error(`${file}: ${error.message}`);
  }
}

// Placeholders are filled inside JSON string literals only. One that is a whole string value takes
// the value's JSON form, so a number loses its quotes; inside a longer string or a key it stays text.
function fill(text, values) {
  return text.replace(stringLiteral, (_, literal, colon = '') => {
    const whole = !colon && literal.match(wholePlaceholder);
    if (whole && Object.hasOwn(values, whole[1])) return JSON.stringify(values[whole[1]]);
    return literal.replace(placeholder, (match, name) => Object.hasOwn(values, name)
      ? JSON.stringify(String(values[name])).slice(1, -1)
      : match) + colon;
  });
}

// A computed placeholder left unfilled here would feed the value it helps compute.
function settled(value, what, file) {
  const name = [...JSON.stringify(value).matchAll(placeholder)].find(([, found]) => names.has(found));
  if (name) throw new Error(`${file}: the example ${what} cannot contain ${name[0]}`);
  return value;
}

// The computed values read into each of these, so null or a value of the wrong type must fail here, by name.
const requiredFields = [
  ['revision', 'object'], ['revision.metadata', 'object'], ['revision.manifest', 'object'],
  ['revision.content', 'object'], ['revision.content.text', 'string'], ['index', 'object'],
];

function requireFields(craft, file) {
  for (const [name, type] of requiredFields) {
    const value = name.split('.').reduce((parent, key) => parent?.[key], craft);
    if (value === undefined) throw new Error(`${file}: the Fetch response is missing result.craft.${name}`);
    const fits = type === 'object' ? value !== null && typeof value === 'object' && !Array.isArray(value) : typeof value === type;
    if (!fits) throw new Error(`${file}: result.craft.${name} must be a JSON ${type}, not ${JSON.stringify(value)}`);
  }
}

// Each example is one JSON-RPC message, so it must parse to an object.
function message(file, text) {
  const value = parse(file, text);
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${file}: an example must be a JSON object`);
  }
  return value;
}

const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);

// Every field that carries a Craft body or asset text, as [what, holder, key]: a fetched one or one sent to be published.
function bodies(value) {
  const found = [];
  const add = (what, holder, key) => {
    if (isObject(holder) && typeof holder[key] === 'string') found.push([what, holder, key]);
  };
  add('revision content', value.result?.craft?.revision?.content, 'text');
  add('revision document', value.params?.revision, 'document');
  const assets = value.params?.revision?.assets;
  if (isObject(assets)) for (const [name, asset] of Object.entries(assets)) add(`asset ${name} text`, asset, 'text');
  add('asset text', value.result?.asset, 'text');
  return found;
}

// Each value is hashed from inputs that earlier values have already filled in.
function derive(sources, version) {
  const messages = [...sources].map(([file, text]) => [file, message(file, text)]);
  // A Craft body is shown as written and is never scanned for placeholders, in any example, so none may be filled in it.
  for (const [file, value] of messages) {
    for (const [what, holder, key] of bodies(value)) settled(holder[key], what, file);
  }
  // The Fetch response is the one answering the crafts/fetch request: another method's result may hold a craft too.
  const fetches = messages.filter(([, value]) => value.method === 'crafts/fetch');
  if (fetches.length !== 1) throw new Error('Exactly one example must be a crafts/fetch request');
  const [[request, {id}]] = fetches;
  const responses = messages.filter(([, value]) => !Object.hasOwn(value, 'method') && Object.hasOwn(value, 'result') && value.id === id);
  if (responses.length !== 1) throw new Error(`Exactly one example must be a response to the crafts/fetch request (id ${id})`);
  const [[file, parsed]] = responses;
  // These name the fetched revision, so another revision shown with them would print the fetched one's values, unchecked.
  for (const [other, value] of messages) {
    const revision = value.result?.craft?.revision;
    if (other === file || revision === undefined) continue;
    const name = [...JSON.stringify(revision).matchAll(placeholder)].find(([, found]) => revisionNames.has(found));
    if (name) throw new Error(`${other}: result.craft.revision is not the fetched revision, so it cannot contain ${name[0]}`);
  }
  if (!parsed.result?.craft) throw new Error(`${file}: the Fetch response is missing result.craft`);
  requireFields(parsed.result.craft, file);
  const response = sources.get(file);
  const values = {csp_spec: version};
  const craft = () => parse(file, fill(response, values)).result.craft;
  const {metadata, content} = craft().revision;
  const document = encodeCraftDocument(settled(metadata, 'revision metadata', file), content.text);
  values.craft_document_sha256 = digest(document).slice('sha256:'.length);
  values.craft_document_size = document.length;
  values.revision_digest = digest(canonicalJson(settled(craft().revision.manifest, 'manifest', file)));
  values.index_digest = digest(canonicalJson(settled(craft().index, 'index', file)));
  return {request, response: file, scopes: scopes(sources, messages, file, values)};
}

// A write result returns the new index, and each one shown is its own example's index.
const shownIndex = value => !Object.hasOwn(value, 'method') && isObject(value.result?.craft?.index);

// {{index_digest}} names the index shown last, in guide order: the Fetch response's from where it is
// shown until a write response shows a new one, so a write after another write guards the index that write returned.
function scopes(sources, messages, fetched, values) {
  let shown = values.index_digest;
  return new Map(messages.map(([file, value]) => {
    if (file === fetched) {
      shown = values.index_digest;
    } else if (shownIndex(value)) {
      const {index_digest, ...rest} = values;
      shown = digest(canonicalJson(settled(parse(file, fill(sources.get(file), rest)).result.craft.index, 'index', file)));
    }
    return [file, {...values, index_digest: shown}];
  }));
}

// Placeholders only fill in digests and the version, so one written out literally would go stale unnoticed: each must equal its computed value.
function checkReferences(messages, request, response, scopes) {
  const values = scopes.get(response);
  const expect = (file, field, actual, name) => {
    const computed = scopes.get(file)[name];
    if (actual !== computed) {
      throw new Error(`${file}: ${field} is ${JSON.stringify(actual)}, not the computed ${computed}; write {{${name}}}`);
    }
  };
  const {revision, index, index_digest} = messages.get(response).result.craft;
  expect(response, 'result.craft.revision.digest', revision.digest, 'revision_digest');
  expect(response, 'result.craft.index_digest', index_digest, 'index_digest');
  // The size and hash feed the revision digest, so a stale one would leave every digest after it wrong too.
  const document = revision.manifest.craft_document;
  expect(response, 'result.craft.revision.manifest.craft_document.sha256', document?.sha256, 'craft_document_sha256');
  expect(response, 'result.craft.revision.manifest.craft_document.size', document?.size, 'craft_document_size');
  // A version written out literally would go stale the same way, and the digests would still agree with it.
  for (const [field, value] of [['revision.metadata', revision.metadata], ['revision.manifest', revision.manifest], ['index', index]]) {
    expect(response, `result.craft.${field}.csp_spec`, value.csp_spec, 'csp_spec');
  }
  if (index.revisions === null || typeof index.revisions !== 'object' || !Object.hasOwn(index.revisions, values.revision_digest)) {
    throw new Error(`${response}: result.craft.index.revisions has no entry for the computed ${values.revision_digest}; key it {{revision_digest}}`);
  }
  // The fetched revision is not the default one, so the request must pin it.
  const uri = messages.get(request).params?.craft_uri;
  expect(request, 'the craft_uri pin', typeof uri === 'string' ? /#[^#]*@([^@]*)$/.exec(uri)?.[1] : undefined, 'revision_digest');
  // Every write example guards the index shown last, so each one that carries the digest must carry its computed one.
  for (const [file, value] of messages) {
    if (value.method === 'crafts/undeprecate' || Object.hasOwn(value.params ?? {}, 'expected_index_digest')) {
      expect(file, 'params.expected_index_digest', value.params?.expected_index_digest, 'index_digest');
    }
    if (file !== response && shownIndex(value)) {
      expect(file, 'result.craft.index_digest', value.result.craft.index_digest, 'index_digest');
    }
  }
}

function render(markdown, read = readExample, version = specVersion()) {
  const files = [...markdown.matchAll(region)].map(([, file]) => file);
  const starts = markdown.match(/^<!-- example: /gm) || [];
  const ends = markdown.match(/^<!-- example END -->$/gm) || [];
  if (!files.length || files.length !== starts.length || files.length !== ends.length) {
    throw new Error('Missing or malformed example region in MINIMAL.md');
  }
  // Each file is filled for its own place in the guide, so a second region naming it would show values from the first one's place.
  const repeated = files.find((file, n) => files.indexOf(file) !== n);
  if (repeated) throw new Error(`${repeated}: more than one example region names this file; copy it to a new file instead`);
  const sources = new Map(files.map(file => [file, read(file)]));
  const {request, response, scopes} = derive(sources, version);
  const filled = new Map([...sources].map(([file, source]) => {
    const text = fill(source, scopes.get(file)).trimEnd();
    // A Craft body may hold template syntax of its own, so only its braces go unchecked.
    const scanned = parse(file, text);
    for (const [, holder, key] of bodies(scanned)) holder[key] = '';
    const name = JSON.stringify(scanned).match(unresolved);
    if (name) throw new Error(`${file}: unknown placeholder ${name[0]}`);
    return [file, text];
  }));
  checkReferences(new Map([...filled].map(([file, text]) => [file, parse(file, text)])), request, response, scopes);
  return markdown.replace(region, (_, file) => `<!-- example: ${file} BEGIN -->\n\`\`\`json\n${filled.get(file)}\n\`\`\`\n<!-- example END -->`);
}

if (require.main === module) {
  const args = process.argv.slice(2);
  if (args.length > 1 || (args.length && !['--write', '--check'].includes(args[0]))) {
    throw new Error('Usage: node scripts/generate-examples.js [--check|--write]');
  }
  const before = fs.readFileSync(guide, 'utf8');
  const after = render(before);
  if (args[0] === '--write') fs.writeFileSync(guide, after);
  else if (before !== after) throw new Error('Stale MINIMAL.md examples. Edit docs/examples/ and run make spec-examples.');
}
module.exports = {canonicalJson, encodeCraftDocument, readExample, render};
