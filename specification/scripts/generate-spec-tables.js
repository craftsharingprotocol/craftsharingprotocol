const fs = require('node:fs');
const path = require('node:path');

const spec = path.resolve(__dirname, '../spec');
const region = /^<!-- schema-table: (\S+)(?: \| (.+))? BEGIN -->\n[\s\S]*?^<!-- schema-table END -->$/gm;

function readReference(reference, base, directory) {
  const [filename, fragment = ''] = reference.split('#');
  const file = path.resolve(path.dirname(base), filename || path.basename(base));
  if (path.dirname(file) !== path.resolve(directory) || !file.endsWith('.schema.json')) {
    throw new Error(`Unsupported schema reference: ${reference}`);
  }
  const document = JSON.parse(fs.readFileSync(file, 'utf8'));
  const keys = fragment ? fragment.slice(1).split('/').map(key => key.replaceAll('~1', '/').replaceAll('~0', '~')) : [];
  if (fragment && !fragment.startsWith('/')) throw new Error(`Unsupported fragment: ${reference}`);
  const schema = keys.reduce((value, key) => value?.[key], document);
  if (!schema || typeof schema !== 'object') throw new Error(`Missing schema: ${reference}`);
  return {schema, file};
}

function resolve(schema, file, directory, seen = new Set()) {
  if (!schema.$ref) return {schema, file};
  const identity = `${file}:${schema.$ref}`;
  if (seen.has(identity)) throw new Error(`Cyclic schema reference: ${identity}`);
  const target = readReference(schema.$ref, file, directory);
  const resolved = resolve(target.schema, target.file, directory, new Set([...seen, identity]));
  const {$ref, ...siblings} = schema;
  return {schema: {...resolved.schema, ...siblings}, file: resolved.file};
}

function shape(value, file, directory) {
  const resolved = resolve(value, file, directory);
  let schema = resolved.schema;
  file = resolved.file;
  if (schema.allOf) {
    const variants = schema.allOf.map(part => shape(part, file, directory));
    schema = {...variants[0].schema, ...schema};
    return {schema, file: variants[0].file};
  }
  return {schema, file};
}

function typeOf(value, file, directory) {
  const {schema, file: source} = shape(value, file, directory);
  const union = schema.anyOf || schema.oneOf;
  if (union) return [...new Set(union.map(part => typeOf(part, source, directory)))].join(' or ');
  if (schema.type === 'array') return `${typeOf(schema.items || schema.prefixItems[0], source, directory)}[]`;
  if (schema.type === 'object' && !schema.properties && typeof schema.additionalProperties === 'object') {
    return `map of ${typeOf(schema.additionalProperties, source, directory)}`;
  }
  const type = schema.type || (schema.enum ? typeof schema.enum[0] : typeof schema.const);
  if (type === 'undefined') throw new Error(`Missing field type in ${source}`);
  return Array.isArray(type) ? type.join(' or ') : type;
}

function constraints(value, file, directory) {
  const {schema, file: source} = shape(value, file, directory);
  if (value.$ref?.includes('#/$defs/') && ['string', 'number', 'integer', 'boolean'].includes(schema.type)) {
    const {$ref, ...siblings} = value;
    return [value.$ref.split('/').at(-1), constraints(siblings, file, directory)].filter(Boolean).join('; ');
  }
  const parts = [];
  if (schema.enum) parts.push(schema.enum.map(item => `\`${item}\``).join(', '));
  if (Object.hasOwn(schema, 'const')) parts.push(`exactly \`${JSON.stringify(schema.const)}\``);
  for (const [low, high, unit] of [['minLength', 'maxLength', 'characters'], ['minItems', 'maxItems', 'items'], ['minProperties', 'maxProperties', 'members']]) {
    if (schema[low] !== undefined) parts.push(`min ${schema[low]} ${schema[low] === 1 ? unit.slice(0, -1) : unit}`);
    if (schema[high] !== undefined) parts.push(`max ${schema[high]} ${schema[high] === 1 ? unit.slice(0, -1) : unit}`);
  }
  if (schema.minimum !== undefined) parts.push(`min ${schema.minimum}`);
  if (schema.maximum !== undefined) parts.push(`max ${schema.maximum}`);
  if (schema.uniqueItems) parts.push('unique items');
  if (schema.format) parts.push(schema.format);
  if (schema.pattern) {
    // Long lexical patterns remain readable in the linked machine contract.
    parts.push(schema.pattern.length > 90 ? 'pattern in schema' : `pattern \`${schema.pattern}\``);
  }
  if (schema.items) {
    const item = constraints(schema.items, source, directory);
    if (item) parts.push(`each: ${item}`);
  }
  if (schema.anyOf || schema.oneOf || schema.allOf || schema.if || schema.not || schema.prefixItems || schema.propertyNames) {
    parts.push('additional rules in schema');
  }
  if (Object.hasOwn(schema, 'default')) parts.push(`default \`${JSON.stringify(schema.default)}\``);
  return parts.join('; ');
}

function cell(value) {
  return value.split('`').map((part, index) => index % 2
    ? part.replaceAll('|', '\\|')
    : part.replaceAll('|', '&#124;').replaceAll('{', '&#123;').replaceAll('}', '&#125;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'))
    .join('`').replace(/\s*\n\s*/g, ' ');
}

function table(reference, directory, caption) {
  const {schema, file} = readReference(reference, path.join(directory, 'entry.schema.json'), directory);
  if (!schema.properties) throw new Error(`Table requires object properties: ${reference}`);
  const label = (schema.title || reference.split('/').at(-1).replace(/\.schema\.json$/, ''))
    .replace(/^CSP /, '').replace(/([a-z])([A-Z])/g, '$1 $2').replaceAll('-', ' ')
    .toLowerCase().replace(/^./, first => first.toUpperCase());
  const lines = [
    `${caption || `**${cell(label)}**`} ([JSON Schema](schemas/${reference.split('#')[0]}))`,
    '', '| Field | Description | Required | Type | Constraints |', '| --- | --- | --- | --- | --- |',
  ];
  for (const [name, value] of Object.entries(schema.properties)) {
    const resolved = shape(value, file, directory).schema;
    if (!resolved.description) throw new Error(`Missing field description: ${reference}.${name}`);
    const conditional = schema.allOf?.some(part => part.then?.required?.includes(name));
    const required = schema.required?.includes(name) ? 'yes' : conditional ? 'conditional' : 'no';
    lines.push(`| \`${name}\` | ${cell(resolved.description)} | ${required} | ${cell(typeOf(value, file, directory))} | ${cell(constraints(value, file, directory))} |`);
  }
  return lines.join('\n');
}

function render(markdown, directory = path.join(spec, 'schemas')) {
  const starts = markdown.match(/^<!-- schema-table:/gm) || [];
  const ends = markdown.match(/^<!-- schema-table END -->$/gm) || [];
  let count = 0;
  const output = markdown.replace(region, (_, reference, caption) => {
    count++;
    return `<!-- schema-table: ${reference}${caption ? ` | ${caption}` : ''} BEGIN -->\n\n${table(reference, directory, caption)}\n\n<!-- schema-table END -->`;
  });
  if (!count || count !== starts.length || count !== ends.length) throw new Error('Missing or malformed schema-table region');
  return output;
}

if (require.main === module) {
  const args = process.argv.slice(2);
  if (args.length > 1 || (args.length && !['--write', '--check'].includes(args[0]))) {
    throw new Error('Usage: node scripts/generate-spec-tables.js [--check|--write]');
  }
  const file = path.join(spec, 'data-model.md');
  const before = fs.readFileSync(file, 'utf8');
  const after = render(before);
  if (args[0] === '--write') fs.writeFileSync(file, after);
  else if (before !== after) throw new Error('Stale data model tables. Run make spec-tables.');
}
module.exports = {render};
