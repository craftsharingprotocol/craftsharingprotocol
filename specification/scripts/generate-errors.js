const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const VALUE = /^[a-z][a-z0-9_]{0,63}$/;
const code = value => `\`${value}\``;

const UNSAFE = /[|<>{}\\]/;

function catalogue(source) {
  const wire = source.components.errors;
  const client = source['x-csp-client-errors'] || {};
  const jsonrpc = source['x-csp-jsonrpc-errors'];
  const named = jsonrpc.filter(error => error.name);
  const names = [...Object.keys(wire), ...Object.keys(client), ...named.map(error => error.name)];
  if (new Set(names).size !== names.length) throw new Error('Duplicate error name');
  const actions = source['x-csp-error-actions'];
  const used = new Set();
  const action = (name, value) => {
    if (!Object.hasOwn(actions, value)) throw new Error(`Unknown client action for ${name}: ${value}`);
    used.add(value);
  };
  for (const error of jsonrpc) {
    action(error.name || error.code, error.action);
    if (!error.name && error.fields) throw new Error(`Unnamed JSON-RPC error cannot carry fields: ${error.code}`);
  }
  for (const [name, error] of Object.entries(client)) action(name, error.action);
  for (const name of Object.keys(source['x-csp-errors'])) if (!wire[name]) throw new Error(`Unknown error ${name}`);
  for (const name of Object.keys(wire)) {
    const entry = source['x-csp-errors'][name];
    if (!entry?.description || entry.example?.length !== 2) throw new Error(`Missing description or example for ${name}`);
    action(name, entry.action);
  }
  const unused = Object.keys(actions).filter(name => !used.has(name));
  if (unused.length) throw new Error(`Unused client action: ${unused.join(', ')}`);
  const properties = source.components.schemas.ErrorDetails.properties;
  const restricted = Object.fromEntries(
    Object.entries(properties).filter(([, field]) => field['x-csp-restricted']).map(([field]) => [field, []]));
  for (const [name, entry] of [...Object.entries(source['x-csp-errors']), ...named.map(error => [error.name, error])]) {
    for (const field of entry.fields || []) {
      if (!Object.hasOwn(restricted, field)) throw new Error(`Unknown restricted detail field for ${name}: ${field}`);
      restricted[field].push(name);
    }
  }
  for (const [name, entry] of [...Object.entries(source['x-csp-errors']), ...jsonrpc.map(error => [error.name || error.code, error])]) {
    if (entry.retryable !== undefined && entry.retryable !== true) throw new Error(`Invalid retryable marker for ${name}`);
  }
  for (const [field, owners] of Object.entries(restricted)) {
    if (!owners.length) throw new Error(`No error allows restricted detail field: ${field}`);
  }
  for (const [label, values] of [['reason', Object.keys(source['x-csp-error-reasons'])], ['resource kind', Object.keys(source['x-csp-resource-kinds'])]]) {
    if (values.some(value => !VALUE.test(value))) throw new Error(`Invalid ${label}`);
  }
  for (const [reason, entry] of Object.entries(source['x-csp-error-reasons'])) {
    if (!entry.errors?.length || new Set(entry.errors).size !== entry.errors.length) {
      throw new Error(`Missing or duplicate errors for reason: ${reason}`);
    }
    for (const name of entry.errors) if (!names.includes(name)) throw new Error(`Unknown error ${name}`);
  }
  for (const [name, error] of Object.entries(client)) {
    const reason = error.details?.reason;
    if (reason !== undefined && !source['x-csp-error-reasons'][reason]?.errors.includes(name)) {
      throw new Error(`Unknown reason for ${name}: ${reason}`);
    }
  }
  const searchFailures = source['x-csp-search-failures'];
  if (!searchFailures?.includes('Unavailable') || searchFailures.some(name => !wire[name])) throw new Error('Invalid search failures');
  const prose = [
    ...Object.values(source['x-csp-errors']).flatMap(entry => [entry.description, ...entry.example]),
    ...jsonrpc.map(error => error.description), ...Object.values(client).map(error => error.description),
    ...Object.values(source['x-csp-error-reasons']).map(entry => entry.description),
    ...Object.values(actions), ...Object.values(source['x-csp-resource-kinds']),
    ...fields(source.components.schemas, source.components.schemas.ErrorDetails).map(row => row[2]),
  ];
  if (prose.some(text => UNSAFE.test(text))) throw new Error('Catalogue text must not contain table or MDX syntax');
  return {client, restricted};
}

function example(source, restricted, name, data) {
  const reason = source['x-csp-error-reasons'][data.reason];
  if (data.reason !== undefined && !reason?.errors.includes(name)) throw new Error(`Example reason not allowed for ${name}`);
  if (data.resource && !Object.hasOwn(source['x-csp-resource-kinds'], data.resource.kind)) throw new Error('Example resource kind');
  for (const field of Object.keys(data)) {
    if (restricted[field] && !restricted[field].includes(name)) throw new Error(`Example field not allowed for ${name}: ${field}`);
  }
  const error = source.components.errors[name];
  return ['```json', JSON.stringify({jsonrpc: '2.0', id: 1, error: {code: error.code, message: error.message, data}}, null, 2), '```'];
}

function fields(schemas, schema, prefix = '') {
  const rows = [];
  for (const [name, field] of Object.entries(schema.properties)) {
    if (field.$ref) {
      const type = field.$ref.split('/').at(-1);
      const target = schemas[type];
      rows.push([`${prefix}${name}`, target.properties ? 'object' : code(type), field.description ?? target.description]);
      if (target.properties) rows.push(...fields(schemas, target, `${prefix}${name}.`));
      continue;
    }
    const values = field.enum ? field.enum.map(code).join(', ')
      : field.pattern ? code(field.pattern.replaceAll('|', '\\|'))
      : field.minimum !== undefined ? `${field.type} ${field.minimum} to ${field.maximum}`
      : field.type;
    rows.push([`${prefix}${name}`, values, field.description]);
  }
  return rows;
}

function render(source) {
  const wire = source.components.errors;
  const range = source['x-csp-error-code-range'];
  if (!range || !Number.isInteger(range.minimum) || !Number.isInteger(range.maximum)
      || range.minimum < 1 || range.minimum >= range.maximum) throw new Error('Invalid CSP error range');
  const numbers = Object.values(wire).map(error => error.code);
  if (new Set(numbers).size !== numbers.length) throw new Error('Duplicate RPC error code');
  for (const number of numbers) {
    if (!Number.isInteger(number) || number < range.minimum || number > range.maximum) throw new Error('Invalid CSP error allocation');
  }
  for (const method of source.methods) {
    const names = (method.errors || []).map(ref => ref.$ref.split('/').at(-1));
    for (const name of names) if (!wire[name]) throw new Error(`Unknown error ${name}`);
    if (method['x-csp-read-only'] !== undefined && method['x-csp-read-only'] !== true) throw new Error(`Invalid read-only marker: ${method.name}`);
  }
  const {client, restricted} = catalogue(source);
  const extra = name => Object.keys(restricted).filter(field => restricted[field].includes(name)).map(code).join(', ');
  const retry = entry => (entry.retryable ? 'yes' : 'no');
  const errors = source['x-csp-errors'];
  const schemas = source.components.schemas;
  const docs = [
    '---', 'displayed_sidebar: specification', '---',
    '# Protocol errors', '',
    '<!--',
    'Generated file. Do not edit directly.',
    'Generated by scripts/generate-errors.js from openrpc-src.json. Edit the source and run make error-contract to regenerate.',
    '-->', '',
    'Messages are display text. Branch on codes, client actions, and catalogued reasons. See [Handle the error](protocol.md#handle-the-error) for client behavior.', '',
    'Every error is retryable or final.', '',
    '- **Final.** The request changed nothing.',
    '- **Retryable.** A mutation may have been applied. Follow the operation’s [recovery rules](protocol.md#failures-and-recovery) before sending another request.', '',
    `CSP owns these meanings across every backend. CSP reserves application error codes ${range.minimum} through ${range.maximum}, inclusive, outside the JSON-RPC reserved range. Codes are allocated contiguously from ${range.minimum + 1}. Append new codes within the CSP range. After release, never renumber or reuse an allocation. Standard JSON-RPC errors retain their standard meanings. The unreleased binding remains version ${source.info.version}.`, '',
    '## JSON-RPC errors', '',
    'These [standard JSON-RPC errors](https://www.jsonrpc.org/specification#error_object) can occur for any method, independently of its listed CSP application errors. Possible causes below include validation and transport checks. Error names identify errors in the reason catalogue.', '',
    '| Code | Message | Name | Client action | Retry | Fields | Possible causes |', '| --- | --- | --- | --- | --- | --- | --- |'
  ];
  for (const error of source['x-csp-jsonrpc-errors']) {
    docs.push(`| ${error.code} | ${error.message} | ${error.name ? code(error.name) : ''} | ${code(error.action)} | ${retry(error)} | ${error.name ? extra(error.name) : ''} | ${error.description} |`);
  }
  docs.push('', '## CSP application errors', '', '| Code | Name | Client action | Retry | Fields | Meaning |', '| --- | --- | --- | --- | --- | --- |');
  for (const [name, error] of Object.entries(wire)) {
    docs.push(`| ${error.code} | ${code(name)} | ${code(errors[name].action)} | ${retry(errors[name])} | ${extra(name)} | ${errors[name].description} |`);
  }
  docs.push('', '## Client errors', '',
    'Clients MUST expose these standard error names and details when rejecting an operation before dispatch. Language-specific exception types are implementation-defined. These errors have no numeric JSON-RPC code and MUST NOT be returned as backend RPC errors.', '',
    '| Name | Client action | Meaning | Details |', '| --- | --- | --- | --- |');
  for (const [name, error] of Object.entries(client)) {
    docs.push(`| ${code(name)} | ${code(error.action)} | ${error.description} | \`${JSON.stringify(error.details)}\` |`);
  }
  docs.push('', '## Client actions', '',
    'Clients can present the action without recognizing the reason. The operation’s recovery rules govern whether a client may retry.', '',
    '| Action | Meaning |', '| --- | --- |');
  for (const [name, description] of Object.entries(source['x-csp-error-actions'])) docs.push(`| ${code(name)} | ${description} |`);
  docs.push('', '## Classification examples', '', '| Error | Trigger | Client response |', '| --- | --- | --- |');
  for (const name of Object.keys(wire)) docs.push(`| ${code(name)} | ${errors[name].example[0]} | ${errors[name].example[1]} |`);
  const details = schemas.ErrorDetails;
  docs.push('', '## Error details', '',
    `${details.description} ${Object.keys(restricted).map(code).join(' and ')} appear only on the errors whose Fields column lists them.`, '',
    '| Field | Values | Meaning |', '| --- | --- | --- |');
  for (const [name, values, description] of fields(schemas, details)) docs.push(`| ${code(name)} | ${values} | ${description} |`);
  docs.push('', '### Resource kinds', '', '| Kind | Meaning |', '| --- | --- |');
  for (const [name, description] of Object.entries(source['x-csp-resource-kinds'])) docs.push(`| ${code(name)} | ${description} |`);
  docs.push('', '### Reasons', '',
    'A known `error.data.reason` refines only its listed errors. Reasons describe the failure without echoing submitted values. Clients must accept valid new reasons and keep the enclosing error.', '',
    '| Reason | Errors | Meaning |', '| --- | --- | --- |');
  for (const [name, entry] of Object.entries(source['x-csp-error-reasons'])) {
    docs.push(`| ${code(name)} | ${entry.errors.map(code).join(', ')} | ${entry.description} |`);
  }
  docs.push('', '**Example.** A published manifest does not match its digest.', '',
    ...example(source, restricted, 'InvalidStoredData', {reason: 'manifest_digest_mismatch', resource: {kind: 'craft_manifest', path: 'craft_manifest.json'}}));
  docs.push('', '### Backend details', '',
    '`error.data.backend` carries backend-specific context, such as a GitHub rate limit or a POSIX error number. Each backend documents its `namespace` and the reasons it defines there. See [Build the error response](protocol.md#build-the-error-response) for disclosure and diagnostic logging rules.', '',
    ...example(source, restricted, 'Unavailable', {retry_after: 42, backend: {namespace: 'github', reason: 'rate_limited', metadata: {http_status: 429}}}));
  return {'spec/protocol-errors.md': docs.join('\n') + '\n'};
}

function main() {
  const args = process.argv.slice(2);
  if (args.length > 1 || (args.length && !['--write', '--check'].includes(args[0]))) {
    throw new Error('Usage: node scripts/generate-errors.js [--check|--write]');
  }
  const outputs = render(JSON.parse(fs.readFileSync(path.join(root, 'spec/openrpc-src.json'), 'utf8')));
  for (const [file, content] of Object.entries(outputs)) {
    const target = path.join(root, file);
    if (args[0] === '--write') fs.writeFileSync(target, content);
    else if (!fs.existsSync(target) || fs.readFileSync(target, 'utf8') !== content) throw new Error(`Stale error contract: ${file}`);
  }
}
if (require.main === module) main();
module.exports = {render};
