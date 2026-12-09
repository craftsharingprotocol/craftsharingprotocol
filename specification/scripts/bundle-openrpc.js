const fs = require('node:fs');
const path = require('node:path');
const { fileURLToPath, pathToFileURL } = require('node:url');
const standardSchemas = new Map([
  ['https://raw.githubusercontent.com/open-rpc/spec/v1.4.1/spec/1.4/schema.json',
    ['openrpc-1_4', '@open-rpc/spec/1_4/schema.json']],
  ['https://meta.json-schema.tools/', ['json-schema', '@json-schema-tools/meta-schema']],
]);

function pointer(document, fragment) {
  if (fragment && !fragment.startsWith('/')) throw new Error(`Expected a JSON pointer: #${fragment}`);
  return fragment.split('/').slice(1).reduce((value, part) => {
    const key = part.replace(/~1/g, '/').replace(/~0/g, '~');
    if (value === null || typeof value !== 'object' || !Object.hasOwn(value, key)) {
      throw new Error(`Unresolved reference: #${fragment}`);
    }
    return value[key];
  }, document);
}

function bundleOpenRpc(source) {
  const entry = fs.realpathSync(source);
  const directory = path.dirname(entry);
  const documents = new Map();
  const imports = new Map();
  const definitions = {};
  const standards = new Map();

  function read(file) {
    if (!documents.has(file)) documents.set(file, JSON.parse(fs.readFileSync(file, 'utf8')));
    return documents.get(file);
  }

  const reserved = new Set(Object.keys(read(entry).components?.schemas || {}));

  function reference(ref, file) {
    const url = new URL(ref, standards.get(file)?.url || pathToFileURL(file));
    const fragment = decodeURIComponent(url.hash.slice(1));
    url.hash = '';
    const standard = standardSchemas.get(url.href);
    if (url.search || (url.protocol !== 'file:' && !standard)) {
      throw new Error(`Expected a local or pinned standard schema reference: ${ref}`);
    }
    const target = standard ? require.resolve(standard[1]) : fs.realpathSync(fileURLToPath(url));
    if (standard && !standards.has(target)) {
      // Pinned packages make discovery's standard schema available without network access.
      const resource = require(standard[1]);
      const { $id, ...schema } = resource.jsonSchema || resource;
      documents.set(target, schema);
      standards.set(target, { url: url.href, name: standard[0] });
    }
    const relative = standards.get(target)?.name || path.relative(directory, target);
    if (!standard && (relative.startsWith('..') || path.isAbsolute(relative))) {
      throw new Error(`Schema reference escapes source directory: ${ref}`);
    }
    const value = pointer(read(target), fragment);
    if (target === entry) return `#${fragment}`;
    const identity = `${target}#${fragment}`;
    if (!imports.has(identity)) {
      const identityName = `${relative.replace(/\.schema\.json$/, '')}__${fragment}`;
      const name = standards.has(target)
        ? identityName.replace(/[^a-zA-Z0-9_-]/g, '_')
        : identityName.split(/[^a-zA-Z0-9]+/).filter(Boolean)
          .map(part => part[0].toUpperCase() + part.slice(1)).join('');
      if (reserved.has(name)) throw new Error(`Bundled schema name collision: ${name}`);
      reserved.add(name);
      imports.set(identity, name);
      definitions[name] = visit(value, target);
    }
    return `#/components/schemas/${imports.get(identity)}`;
  }

  function visit(value, file) {
    if (Array.isArray(value)) return value.map(item => visit(item, file));
    if (value === null || typeof value !== 'object') return value;
    // CSP uses file-relative JSON pointers. Fail rather than silently change a new resource scope.
    if (['$id', '$anchor', '$dynamicRef'].some(key => typeof value[key] === 'string')) {
      throw new Error(`Unsupported schema resource scope in ${file}`);
    }
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [
      key, key === '$ref' && typeof item === 'string' ? reference(item, file) : visit(item, file),
    ]));
  }

  const document = visit(read(entry), entry);
  document.components = {
    ...document.components,
    schemas: { ...document.components?.schemas, ...definitions },
  };
  return document;
}

function checkOpenRpc(source, artifact) {
  const bytes = fs.readFileSync(artifact, 'utf8');
  if (bytes !== JSON.stringify(bundleOpenRpc(source), null, 2) + '\n') {
    throw new Error('spec/openrpc.json is stale. Run make openrpc-bundle and commit the result.');
  }
  return bytes;
}

module.exports = { bundleOpenRpc, checkOpenRpc };

if (require.main === module) {
  try {
    const source = path.resolve(__dirname, '../spec/openrpc-src.json');
    const artifact = path.resolve(__dirname, '../spec/openrpc.json');
    const args = process.argv.slice(2);
    if (args.length > 1 || (args.length && !['--write', '--check'].includes(args[0]))) {
      throw new Error('Usage: node scripts/bundle-openrpc.js [--write|--check]');
    }
    if (args[0] === '--check') checkOpenRpc(source, artifact);
    else {
      const bytes = JSON.stringify(bundleOpenRpc(source), null, 2) + '\n';
      if (args[0] === '--write') fs.writeFileSync(artifact, bytes);
      else process.stdout.write(bytes);
    }
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
