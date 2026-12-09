import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import Ajv from 'ajv';
import {constraints, isSharedType, methodGroups, methodId, referenceToc, resolve, schemaFields, typeInfo} from './model.mjs';

const document = JSON.parse(fs.readFileSync(new URL('../../../../specification/spec/openrpc.json', import.meta.url)));

test('every contract method appears once and every type link has a visible shared type', () => {
  const methods = methodGroups(document).flatMap(group => group.methods);
  assert.deepEqual(methods.map(method => method.name).sort(), document.methods.map(method => method.name).sort());
  const toc = referenceToc(document);
  assert.equal(new Set(toc.map(entry => entry.id)).size, toc.length);
  for (const method of methods) {
    assert.ok(toc.some(entry => entry.id === methodId(method.name)));
    for (const error of method.errors || []) assert.ok(Number.isInteger(resolve(document, error).code));
  }
  function inspect(value) {
    if (!value || typeof value !== 'object') return;
    if (typeof value.$ref === 'string') {
      resolve(document, value);
      const {reference} = typeInfo(document, value);
      if (reference) assert.ok(isSharedType(reference) && Object.hasOwn(document.components.schemas, reference));
    }
    for (const child of Object.values(value)) inspect(child);
  }
  inspect(document);
});

test('field projections preserve reference descriptions, allOf requiredness, and falsy constraints', () => {
  const contract = {components: {schemas: {
    Limit: {type: 'integer', minimum: 0, default: 0, description: 'Result count.'},
    Base: {type: 'object', properties: {limit: {$ref: '#/components/schemas/Limit'}}, required: ['limit']},
  }}};
  const fields = schemaFields(contract, {allOf: [{$ref: '#/components/schemas/Base'}], properties: {active: {type: 'boolean', default: false}}});
  const limit = fields.find(field => field.name === 'limit');
  assert.equal(limit.required, true);
  assert.equal(fields.find(field => field.name === 'active').required, false);
  assert.equal(resolve(contract, limit.schema).description, 'Result count.');
  assert.equal(constraints(contract, limit.schema), 'default: 0; minimum: 0');
  assert.equal(constraints(contract, fields[0].schema), 'default: false');
  assert.deepEqual(typeInfo(contract, {type: 'array', items: limit.schema}), {label: 'Limit[]', reference: 'Limit'});
  assert.deepEqual(typeInfo(contract, {anyOf: [{type: 'string'}, {type: 'integer'}]}), {label: 'string | integer'});
  assert.deepEqual(typeInfo(contract, {type: 'array', items: {anyOf: [{type: 'string'}, {type: 'integer'}]}}), {label: '(string | integer)[]'});
});

test('local JSON pointers preserve siblings and booleans; bad references fail loudly', () => {
  const contract = {components: {schemas: {'a/b~c': {type: 'string', description: 'Original.'}, Deny: false,
    Loop: {$ref: '#/components/schemas/Loop'}}}};
  assert.equal(resolve(contract, {$ref: '#/components/schemas/a~1b~0c', description: 'Override.'}).description, 'Override.');
  assert.equal(resolve(contract, {$ref: '#/components/schemas/Deny'}), false);
  assert.deepEqual(typeInfo(contract, false), {label: 'never'});
  for (const ref of ['remote.json#/type', '#/components/schemas/Missing', '#/components/schemas/Loop']) {
    assert.throws(() => resolve(contract, {$ref: ref}), /reference/);
  }
});

test('reference siblings retain both the URI grammar and the revision-pin constraint', () => {
  const publication = document.components.schemas['SchemasCraftIndexDefsPublication'];
  const schema = resolve(document, publication.properties.source);
  const validate = new Ajv({strict: false}).compile(schema);
  const uri = 'csp+https://github.com/alice/work#craft_4z3gq4mysx9j79mr9dby5grfgq';
  assert.equal(validate(uri), false);
  assert.equal(validate(`${uri}@sha256:${'a'.repeat(64)}`), true);
  assert.equal(validate(`not-a-craft-uri@sha256:${'a'.repeat(64)}`), false);
});
