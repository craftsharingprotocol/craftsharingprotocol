const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const VALUE = /^[a-z][a-z0-9_]{0,63}$/;
const CODES = 'src/csp_sdk/errors/_codes.py';
const CLASSES = 'src/csp_sdk/errors/_classes.py';
const INIT = 'src/csp_sdk/errors/__init__.py';

function contract(source, sdk) {
  const wire = source.components.errors;
  const client = source['x-csp-client-errors'] || {};
  const named = source['x-csp-jsonrpc-errors'].filter(error => error.name);
  const local = sdk['operation-errors'];
  const errors = {};
  for (const [name, error] of Object.entries(wire)) {
    const entry = source['x-csp-errors'][name];
    if (!entry) throw new Error(`Missing definition for ${name}`);
    errors[name] = {...entry, client: false};
  }
  for (const error of named) errors[error.name] = {...error, client: false};
  for (const [name, error] of [...Object.entries(client), ...Object.entries(local)]) {
    if (Object.hasOwn(errors, name)) throw new Error('Duplicate error name');
    errors[name] = {description: error.description, action: error.action, client: true};
  }
  const names = [...Object.keys(wire), ...named.map(error => error.name), ...Object.keys(client), ...Object.keys(local)];
  if (new Set(names).size !== names.length) throw new Error('Duplicate error name');
  const numbers = Object.values(wire).map(error => error.code);
  if (new Set(numbers).size !== numbers.length) throw new Error('Duplicate RPC error code');
  const actions = source['x-csp-error-actions'];
  for (const error of source['x-csp-jsonrpc-errors']) {
    if (!Object.hasOwn(actions, error.action)) throw new Error(`Unknown client action for ${error.code}: ${error.action}`);
  }
  for (const [name, error] of Object.entries(errors)) {
    if (!Object.hasOwn(actions, error.action)) throw new Error(`Unknown client action for ${name}: ${error.action}`);
    if (/\\|"""/.test(error.description)) throw new Error(`Description cannot become a docstring: ${name}`);
  }
  const properties = source.components.schemas.ErrorDetails.properties;
  const restricted = Object.keys(properties).filter(field => properties[field]['x-csp-restricted']);
  for (const [name, error] of Object.entries(errors)) {
    for (const field of error.fields || []) {
      if (!restricted.includes(field)) throw new Error(`Unknown restricted detail field for ${name}: ${field}`);
    }
    if (error.retryable !== undefined && error.retryable !== true) throw new Error(`Invalid retryable marker for ${name}`);
  }
  const searchFailures = source['x-csp-search-failures'];
  if (!searchFailures?.includes('Unavailable') || searchFailures.some(name => !wire[name])) throw new Error('Invalid search failures');
  const reasons = source['x-csp-error-reasons'];
  const resources = source['x-csp-resource-kinds'];
  for (const [label, values] of [['reason', Object.keys(reasons)], ['resource kind', Object.keys(resources)]]) {
    if (!values.length || values.some(value => !VALUE.test(value))) throw new Error(`Invalid ${label}`);
  }
  const allowed = Object.fromEntries(names.map(name => [name, []]));
  for (const [reason, entry] of Object.entries(reasons)) {
    if (!entry.errors?.length) throw new Error(`Missing error codes for reason: ${reason}`);
    for (const name of entry.errors) {
      if (!Object.hasOwn(allowed, name)) throw new Error(`Unknown error ${name}`);
      if (allowed[name].includes(reason)) throw new Error(`Duplicate reasons for ${name}`);
      allowed[name].push(reason);
    }
  }
  for (const [name, error] of Object.entries(client)) {
    const reason = error.details?.reason;
    if (reason !== undefined && !allowed[name].includes(reason)) throw new Error(`Unknown failure reason: ${reason}`);
  }
  for (const [name, category] of Object.entries(sdk['model-errors'])) {
    if (!Object.hasOwn(reasons, name)) throw new Error(`Unknown model failure reason: ${name}`);
    const targets = category === 'PublicationPolicyError' ? ['InvalidSubmission'] : ['InvalidSubmission', 'InvalidStoredData'];
    for (const target of targets) {
      if (!allowed[target]?.includes(name)) throw new Error(`Model failure reason ${name} must refine ${target}`);
    }
  }
  return {wire, errors, names, actions, reasons, resources, allowed, restricted, searchFailures};
}

function render(source, sdk) {
  const {wire, errors, names, actions, reasons, resources, allowed, restricted, searchFailures} = contract(source, sdk);
  const properties = source.components.schemas.ErrorDetails.properties;
  const snake = field => field.replace(/[A-Z]/g, letter => `_${letter.toLowerCase()}`);
  const constant = name => name.replace(/([a-z0-9])([A-Z])/g, '$1_$2').toUpperCase();
  const quoted = value => JSON.stringify(value);
  const enumeration = (name, description, values) => [
    '', '', `class ${name}(StrEnum):`, `    """${description}"""`, '',
    ...values.map(value => `    ${constant(value)} = ${quoted(value)}`),
  ];
  const lines = [
    '"""Generated error definitions. See README.md to regenerate."""', '', 'from enum import StrEnum',
    ...enumeration('CspErrorCode', 'Stable error names from the CSP error contract and SDK-local failures.', names),
    ...enumeration('ErrorAction', 'The next step a client should take after an error.', Object.keys(actions)),
    ...enumeration('ErrorReason', 'Catalogued portable refinements of error codes.', Object.keys(reasons)),
    ...enumeration('ResourceKind', 'Portable CSP resources identified by errors.', Object.keys(resources)),
    '', '', 'CLIENT_ERRORS: frozenset[CspErrorCode] = frozenset(', '    {',
  ];
  for (const name of names.filter(name => errors[name].client)) lines.push(`        CspErrorCode.${constant(name)},`);
  lines.push('    }', ')', '', 'ERROR_ACTIONS: dict[CspErrorCode, ErrorAction] = {');
  for (const name of names) lines.push(`    CspErrorCode.${constant(name)}: ErrorAction.${constant(errors[name].action)},`);
  lines.push('}', '', 'JSONRPC_ACTIONS: dict[int, ErrorAction] = {');
  for (const error of source['x-csp-jsonrpc-errors']) lines.push(`    ${error.code}: ErrorAction.${constant(error.action)},`);
  lines.push('}', '', 'ACTION_TEXT: dict[ErrorAction, str] = {');
  for (const [name, text] of Object.entries(actions)) lines.push(`    ErrorAction.${constant(name)}: ${quoted(text)},`);
  lines.push('}', '', 'ERROR_REASONS: dict[CspErrorCode, frozenset[ErrorReason]] = {');
  for (const name of names.filter(name => allowed[name].length)) {
    lines.push(`    CspErrorCode.${constant(name)}: frozenset(`, '        {');
    for (const reason of allowed[name]) lines.push(`            ErrorReason.${constant(reason)},`);
    lines.push('        }', '    ),');
  }
  lines.push('}', '', 'RESTRICTED_FIELDS: dict[str, frozenset[CspErrorCode]] = {');
  for (const field of restricted) {
    const owners = names.filter(name => (errors[name].fields || []).includes(field));
    lines.push(`    ${quoted(field)}: frozenset({${owners.map(name => `CspErrorCode.${constant(name)}`).join(', ')}}),`);
  }
  const retryable = names.filter(name => errors[name].retryable);
  lines.push('}', '', `RETRYABLE: frozenset[CspErrorCode] = frozenset({${retryable.map(name => `CspErrorCode.${constant(name)}`).join(', ')}})`);
  lines.push('', 'SEARCH_FAILURES: frozenset[CspErrorCode] = frozenset(', '    {');
  for (const name of searchFailures) lines.push(`        CspErrorCode.${constant(name)},`);
  lines.push('    }', ')', '', 'ERROR_NAMES: dict[int, str] = {');
  for (const [name, error] of Object.entries(wire)) lines.push(`    ${error.code}: ${quoted(name)},`);
  lines.push('}', '', 'ERROR_MESSAGES: dict[int, str] = {');
  for (const error of Object.values(wire)) lines.push(`    ${error.code}: ${quoted(error.message)},`);
  lines.push('}', '', 'METHOD_ERRORS: dict[str, tuple[int, ...]] = {');
  for (const method of source.methods) {
    const codes = (method.errors || []).map(ref => {
      const name = ref.$ref.split('/').at(-1);
      if (!wire[name]) throw new Error(`Unknown error ${name}`);
      return wire[name].code;
    });
    if (codes.length === 1) lines.push(`    ${quoted(method.name)}: (${codes[0]},),`);
    else if (codes.length) lines.push(`    ${quoted(method.name)}: (${codes.join(', ')}),`);
    else lines.push(`    ${quoted(method.name)}: (),`);
  }
  lines.push('}', '');
  const methodSets = {
    READ_METHODS: method => method['x-csp-read-only'],
    REPLAYABLE_METHODS: method => !method['x-csp-read-only'],
  };
  for (const [name, include] of Object.entries(methodSets)) {
    lines.push(`${name}: frozenset[str] = frozenset(`, '    {');
    for (const method of source.methods.filter(include)) lines.push(`        ${quoted(method.name)},`);
    lines.push('    }', ')', '');
  }

  const python = name => (name.endsWith('Error') ? name : `${name}Error`);
  const classes = [
    '"""Generated operation error classes. See README.md to regenerate."""', '',
    'from typing import Literal', '',
    'from csp_sdk.errors._base import ClientError, OperationError',
    'from csp_sdk.errors._codes import CspErrorCode, ErrorReason',
    'from csp_sdk.errors._details import BackendDetail, Resource',
  ];
  for (const name of names.filter(name => allowed[name].length)) {
    const values = allowed[name].map(reason => `ErrorReason.${constant(reason)}`);
    if (values.length === 1) classes.push('', `${name}Reason = Literal[${values[0]}]`);
    else classes.push('', `${name}Reason = Literal[`, ...values.map(value => `    ${value},`), ']');
  }
  for (const name of names) {
    const fields = [];
    if (allowed[name].length) fields.push(['reason', `${name}Reason | None`]);
    for (const field of errors[name].fields || []) fields.push([snake(field), `${properties[field].type === 'integer' ? 'int' : 'str'} | None`]);
    fields.push(['resource', 'Resource | None']);
    fields.push(['backend', 'BackendDetail | None']);
    classes.push('', '',
      `class ${python(name)}(${errors[name].client ? 'ClientError' : 'OperationError'}):`,
      `    """${errors[name].description}"""`, '',
      `    code = CspErrorCode.${constant(name)}`, '',
      fields.length > 4 ? '    def __init__(  # noqa: PLR0913  The keywords mirror the allowed ErrorDetails fields.' : '    def __init__(',
      '        self,', '        message: str,', '        *,',
      ...fields.map(([field, type]) => `        ${field}: ${type} = None,`),
      '    ) -> None:');
    const args = ['message', ...fields.map(([field]) => `${field}=${field}`)].join(', ');
    if (`        super().__init__(${args})`.length <= 120) classes.push(`        super().__init__(${args})`);
    else classes.push('        super().__init__(', `            ${args}`, '        )');
  }
  classes.push('');

  const reasonNames = names.filter(name => allowed[name].length).map(name => `${name}Reason`);
  const exported = [
    'ACTION_TEXT', 'ERROR_ACTIONS', 'JSONRPC_ACTIONS', 'BackendDetail', 'ClientError', 'CspErrorCode', 'ErrorAction', 'ErrorDetails', 'ErrorReason',
    'OperationError', 'Resource', 'ResourceKind', 'describe', 'document', ...names.map(python),
    ...reasonNames,
  ].sort((a, b) => {
    const rank = name => (/^[A-Z0-9_]+$/.test(name) ? 0 : /^[A-Z]/.test(name) ? 1 : 2);
    return rank(a) - rank(b) || (a < b ? -1 : a > b ? 1 : 0);
  });
  const init = [
    '"""The CSP error contract: names, actions, reasons, details, and typed errors.', '',
    'Generated from the OpenRPC contract. See README.md to regenerate.', '"""', '',
    'from csp_sdk.errors._base import ClientError, OperationError',
    'from csp_sdk.errors._classes import (', ...[...names.map(python), ...reasonNames].sort().map(name => `    ${name},`), ')',
    'from csp_sdk.errors._codes import (', '    ACTION_TEXT,', '    ERROR_ACTIONS,', '    JSONRPC_ACTIONS,', '    CspErrorCode,', '    ErrorAction,', '    ErrorReason,', '    ResourceKind,', ')',
    'from csp_sdk.errors._details import BackendDetail, ErrorDetails, Resource',
    'from csp_sdk.errors._view import describe, document', '',
    '__all__ = [', ...exported.map(name => `    ${quoted(name)},`), ']', '',
  ];

  const docs = [
    '# SDK error codes', '',
    'Portable wire errors, client errors, actions, and reasons are defined in the [error reference](../../specification/spec/protocol-errors.md).', '',
    '## Python error classes', '',
    'Each error name has one class in `csp_sdk.errors`. Client errors never cross the RPC boundary.', '',
    '| Name | Python class | Client action | Meaning |', '| --- | --- | --- | --- |',
  ];
  for (const name of names) {
    docs.push(`| \`${name}\` | \`${python(name)}\` | \`${errors[name].action}\` | ${errors[name].description} |`);
  }
  docs.push('', '## Python model exceptions', '', '| Reason | Python exception |', '| --- | --- |');
  for (const [name, category] of Object.entries(sdk['model-errors'])) docs.push(`| \`${name}\` | \`${category}\` |`);
  return {[CODES]: lines.join('\n'), [CLASSES]: classes.join('\n'), [INIT]: init.join('\n'), 'docs/errors.md': docs.join('\n') + '\n'};
}

function main() {
  const args = process.argv.slice(2);
  if (args.length !== 3 || args[0] !== '--spec' || !args[1] || !['--check', '--write'].includes(args[2])) {
    throw new Error('Usage: node scripts/generate-errors.js --spec <openrpc.json> <--check|--write>');
  }
  const outputs = render(
    JSON.parse(fs.readFileSync(path.resolve(args[1]), 'utf8')),
    JSON.parse(fs.readFileSync(path.join(root, 'error_codes.json'), 'utf8'))
  );
  for (const [file, content] of Object.entries(outputs)) {
    const target = path.join(root, file);
    if (args[2] === '--write') {
      fs.mkdirSync(path.dirname(target), {recursive: true});
      fs.writeFileSync(target, content);
    } else if (!fs.existsSync(target) || fs.readFileSync(target, 'utf8') !== content) throw new Error(`Stale SDK error contract: ${file}`);
  }
}
if (require.main === module) main();
module.exports = {render};
